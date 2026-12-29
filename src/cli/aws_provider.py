"""AWS provider: EC2 instances, key pairs, security groups and AMIs for rig.

``AwsRemoteDevManager`` answers the same calls as the Hetzner ``RemoteDevManager``
and returns the same dict shapes (``{"server": {...}}``, ``{"firewall": {...}}``),
so ``RemoteDevEnvironment`` does not care which cloud it runs on.

Mapping:

- Hetzner SSH key → EC2 key pair (its id is the key pair name)
- Hetzner firewall → security group in the region's default VPC
- Hetzner server → EC2 instance (the id is the instance id)
- Hetzner snapshot → AMI

Credentials come from a named AWS profile (``aws_profile`` in ``~/.rig/config``,
exported as ``RIG_AWS_PROFILE``). An ambient ``AWS_PROFILE`` is never used;
without a named profile only keys in the environment (CI) are accepted.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

import boto3
from botocore.exceptions import ClientError

from cli import log
from cli.remote_dev import RemoteDevManager
from cli.storage import StorageManager

AWS_DEFAULT_REGION = "eu-central-1"
AWS_DEFAULT_SERVER_TYPE = "t4g.medium"  # 2 vCPU / 4 GB arm64, like Hetzner's cax11
AWS_DEFAULT_DISK_GB = 50
RIG_TAG = "rig"

# Root must accept the Environment's key before authorize.yml creates the
# workspace user. Ubuntu AMIs disable root login unless cloud-init is told not to.
USER_DATA = "#cloud-config\ndisable_root: false\n"

_UBUNTU_SSM = "/aws/service/canonical/ubuntu/server/{version}/stable/current/{arch}/hvm/ebs-gp3/ami-id"
_UBUNTU_RE = re.compile(r"^ubuntu-(\d\d\.\d\d)$")
_AZ_RE = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d[a-z]$")


def aws_profile_name() -> str | None:
    """The AWS profile rig was told to use (``aws_profile`` / ``RIG_AWS_PROFILE``), if any."""
    return os.getenv("RIG_AWS_PROFILE") or None


def aws_session(profile: str | None = None, region: str | None = None) -> boto3.Session:
    """A boto3 session for the rig-selected AWS profile and region.

    rig creates billed resources, so it never follows an ambient ``AWS_PROFILE``
    (usually another account). Without an explicit profile it uses boto3's
    credential chain only when keys are in the environment (CI); an
    ``AWS_PROFILE`` with no explicit rig profile is refused.
    """
    profile = profile or aws_profile_name()
    if not profile and os.getenv("AWS_PROFILE") and not os.getenv("AWS_ACCESS_KEY_ID"):
        raise ValueError(
            f"AWS_PROFILE={os.getenv('AWS_PROFILE')!r} is set but rig does not use it. "
            "Set aws_profile in ~/.rig/config or RIG_AWS_PROFILE to choose the AWS account explicitly"
        )
    return boto3.Session(
        profile_name=profile,
        region_name=region or os.getenv("RIG_AWS_REGION") or None,
    )


def aws_default_region() -> str:
    """Region from RIG_AWS_REGION, else the AWS profile's region, else eu-central-1."""
    explicit = os.getenv("RIG_AWS_REGION")
    if explicit:
        return explicit
    try:
        return aws_session().region_name or AWS_DEFAULT_REGION
    except Exception:
        return AWS_DEFAULT_REGION


def split_region(location: str | None) -> tuple[str, str | None]:
    """Split ``eu-central-1`` or ``eu-central-1a`` into ``(region, az or None)``."""
    value = (location or "").strip() or aws_default_region()
    if _AZ_RE.match(value):
        return value[:-1], value
    return value, None


def aws_credentials_ok() -> bool:
    """True when boto3 can find credentials for the selected profile."""
    try:
        return aws_session().get_credentials() is not None
    except Exception:
        return False


class AwsStorageManager(StorageManager):
    """State bucket storage on S3 in the AWS account (ADR 0001 layout unchanged)."""

    def __init__(self, profile: str | None = None, region: str | None = None):
        self.hetzner_token = None
        self.endpoint_url = None
        self.region = region or aws_default_region()
        self._session = aws_session(profile, self.region)
        if self._session.get_credentials() is None:
            raise ValueError("AWS credentials missing. Set aws_profile in ~/.rig/config or RIG_AWS_PROFILE")

    def _endpoint_region(self) -> str:
        return self.region

    def _get_s3_client(self):
        from botocore.config import Config

        return self._session.client(
            "s3",
            region_name=self.region,
            config=Config(retries={"max_attempts": 5, "mode": "standard"}, read_timeout=120),
        )

    def create_bucket(self, bucket_name: str, location: str | None = None) -> bool:
        """Create a private bucket in the region (``us-east-1`` takes no constraint)."""
        s3 = self._get_s3_client()
        try:
            kwargs: dict[str, Any] = {"Bucket": bucket_name}
            if self.region != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": self.region}
            s3.create_bucket(**kwargs)
            s3.put_public_access_block(
                Bucket=bucket_name,
                PublicAccessBlockConfiguration={
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
            )
            s3.put_bucket_encryption(
                Bucket=bucket_name,
                ServerSideEncryptionConfiguration={
                    "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
                },
            )
            log.debug("Created S3 bucket %r in %s", bucket_name, self.region)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "BucketAlreadyOwnedByYou":
                return True
            if code == "BucketAlreadyExists":
                return False  # owned by someone else; caller picks a new name
            log.warning("Could not create S3 bucket: %s", exc)
            return False
        return self._wait_for_bucket(s3, bucket_name)


def _tags(items: dict[str, str] | None) -> list[dict[str, str]]:
    return [{"Key": k, "Value": str(v)} for k, v in (items or {}).items()]


def _tag_dict(tags: list[dict[str, str]] | None) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in tags or []}


# EC2 instance state → the Hetzner status names the rest of rig understands.
_STATUS = {
    "pending": "starting",
    "running": "running",
    "stopping": "stopping",
    "stopped": "off",
    "shutting-down": "deleting",
    "terminated": "deleting",
}


class AwsRemoteDevManager(RemoteDevManager):
    """Manages remote development environments on AWS EC2."""

    def __init__(
        self,
        hetzner_token: str | None = None,
        storage_manager: Any | None = None,
        is_test: bool = False,
        workspace_dir: str | None = None,
        profile: str | None = None,
        *,
        region: str | None = None,
        aws_profile: str | None = None,
    ):
        self._init_common(storage_manager, is_test, workspace_dir, profile)
        self.hetzner_token = None
        self.region, self.zone = split_region(region)
        self.session = aws_session(aws_profile, self.region)
        if self.session.get_credentials() is None:
            raise ValueError("AWS credentials missing. Set aws_profile in ~/.rig/config or RIG_AWS_PROFILE")
        self.ec2 = self.session.client("ec2", region_name=self.region)

    def _request(self, method: str, endpoint: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer the Hetzner list endpoints RemoteDevEnvironment looks resources up with."""
        if method == "GET" and endpoint == "/servers":
            return {"servers": self.list_servers()}
        if method == "GET" and endpoint == "/firewalls":
            return {"firewalls": self.list_firewalls()}
        if method == "GET" and endpoint == "/ssh_keys":
            return {"ssh_keys": self.list_ssh_keys()}
        raise NotImplementedError(f"{method} {endpoint} has no AWS equivalent")

    # -- SSH keys -----------------------------------------------------------

    def create_ssh_key(self, name: str, public_key: str) -> dict:
        self.ec2.import_key_pair(
            KeyName=name,
            PublicKeyMaterial=public_key.encode(),
            TagSpecifications=[{"ResourceType": "key-pair", "Tags": _tags({"Name": name, RIG_TAG: "true"})}],
        )
        return {"ssh_key": {"id": name, "name": name}}

    def get_ssh_key_by_name(self, name: str) -> dict | None:
        for key in self.list_ssh_keys():
            if key.get("name") == name:
                return key
        return None

    def delete_ssh_key(self, key_id: str) -> bool:
        try:
            self.ec2.delete_key_pair(KeyName=str(key_id))
            return True
        except Exception:
            return False

    def list_ssh_keys(self) -> list[dict[str, Any]]:
        keys = self.ec2.describe_key_pairs(Filters=[{"Name": "tag:" + RIG_TAG, "Values": ["true"]}])
        return [{"id": k["KeyName"], "name": k["KeyName"]} for k in keys.get("KeyPairs", [])]

    # -- Firewalls (security groups) ---------------------------------------

    def _default_vpc(self) -> str:
        vpcs = self.ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}]).get("Vpcs", [])
        if not vpcs:
            raise RuntimeError(f"No default VPC in {self.region}; rig needs one to place Environments")
        return vpcs[0]["VpcId"]

    @staticmethod
    def _permissions(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Hetzner firewall rules → EC2 ``IpPermissions`` (inbound only)."""
        perms: list[dict[str, Any]] = []
        for rule in rules:
            if rule.get("direction") != "in":
                continue
            proto = str(rule.get("protocol") or "tcp").lower()
            perm: dict[str, Any] = {"IpProtocol": proto}
            if proto == "icmp":
                perm.update(FromPort=-1, ToPort=-1)
            elif proto in ("tcp", "udp"):
                port = str(rule.get("port") or "")
                low, _, high = port.partition("-")
                perm.update(FromPort=int(low), ToPort=int(high or low))
            else:
                continue
            desc = str(rule.get("description") or "")[:255]
            v4 = [{"CidrIp": ip, "Description": desc} for ip in rule.get("source_ips") or [] if ":" not in ip]
            v6 = [{"CidrIpv6": ip, "Description": desc} for ip in rule.get("source_ips") or [] if ":" in ip]
            if proto == "icmp" and v6:
                # ICMPv6 is a different protocol on EC2.
                perms.append({"IpProtocol": "icmpv6", "FromPort": -1, "ToPort": -1, "Ipv6Ranges": v6})
                v6 = []
            if v4:
                perm["IpRanges"] = v4
            if v6:
                perm["Ipv6Ranges"] = v6
            if v4 or v6:
                perms.append(perm)
        return perms

    @staticmethod
    def _rules_from_group(group: dict[str, Any]) -> list[dict[str, Any]]:
        """EC2 ``IpPermissions`` → Hetzner-shaped inbound rules."""
        rules: list[dict[str, Any]] = []
        for perm in group.get("IpPermissions", []):
            proto = perm.get("IpProtocol")
            sources = [r["CidrIp"] for r in perm.get("IpRanges", [])] + [
                r["CidrIpv6"] for r in perm.get("Ipv6Ranges", [])
            ]
            rule: dict[str, Any] = {"direction": "in", "protocol": proto, "source_ips": sources}
            if proto in ("tcp", "udp"):
                low, high = perm.get("FromPort"), perm.get("ToPort")
                rule["port"] = str(low) if low == high else f"{low}-{high}"
            elif proto == "icmpv6":
                rule["protocol"] = "icmp"
            rules.append(rule)
        # Merge the v4/v6 ICMP entries back into one rule, as Hetzner reports it.
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for rule in rules:
            key = (rule["protocol"], rule.get("port", ""))
            if key in merged:
                merged[key]["source_ips"] += rule["source_ips"]
            else:
                merged[key] = rule
        return list(merged.values())

    def create_firewall(
        self,
        name: str,
        allowed_ips: list | None = None,
        extra_rules: list | None = None,
        ports: list[Any] | None = None,
        firewall_cfg: dict[str, Any] | None = None,
        client_ip: str | None = None,
        existing_port_ips: dict[tuple[str, str], list[str]] | None = None,
    ) -> dict[str, Any]:
        from cli.remote_dev import default_firewall_rules

        if allowed_ips is None:
            allowed_ips = ["0.0.0.0/0", "::/0"]
        rules = default_firewall_rules(
            list(allowed_ips),
            extra_rules=extra_rules,
            ports=ports,
            firewall_cfg=firewall_cfg,
            client_ip=client_ip,
            existing_port_ips=existing_port_ips,
        )
        group = self.ec2.create_security_group(
            GroupName=name,
            Description=f"rig environment {name}"[:255],
            VpcId=self._default_vpc(),
            TagSpecifications=[{"ResourceType": "security-group", "Tags": _tags({"Name": name, RIG_TAG: "true"})}],
        )
        group_id = group["GroupId"]
        perms = self._permissions(rules)
        if perms:
            self.ec2.authorize_security_group_ingress(GroupId=group_id, IpPermissions=perms)
        return {"firewall": {"id": group_id, "name": name}}

    def get_firewall(self, firewall_id: Any) -> dict[str, Any]:
        groups = self.ec2.describe_security_groups(GroupIds=[str(firewall_id)]).get("SecurityGroups", [])
        if not groups:
            return {}
        return {"firewall": {"id": groups[0]["GroupId"], "rules": self._rules_from_group(groups[0])}}

    def set_firewall_rules(
        self,
        firewall_id: Any,
        allowed_ips: list[str],
        extra_rules: list[dict[str, Any]] | None = None,
        ports: list[Any] | None = None,
        firewall_cfg: dict[str, Any] | None = None,
        client_ip: str | None = None,
        existing_port_ips: dict[tuple[str, str], list[str]] | None = None,
    ) -> dict[str, Any]:
        from cli.remote_dev import default_firewall_rules

        group_id = str(firewall_id)
        wanted = self._permissions(
            default_firewall_rules(
                list(allowed_ips),
                extra_rules=extra_rules,
                ports=ports,
                firewall_cfg=firewall_cfg,
                client_ip=client_ip,
                existing_port_ips=existing_port_ips,
            )
        )
        current = self.ec2.describe_security_groups(GroupIds=[group_id])["SecurityGroups"][0]
        if current.get("IpPermissions"):
            self.ec2.revoke_security_group_ingress(GroupId=group_id, IpPermissions=current["IpPermissions"])
        if wanted:
            self.ec2.authorize_security_group_ingress(GroupId=group_id, IpPermissions=wanted)
        return {}

    def delete_firewall(self, firewall_id: str) -> bool:
        """Delete a security group, retrying while its instance is still terminating."""
        for _ in range(24):
            try:
                self.ec2.delete_security_group(GroupId=str(firewall_id))
                return True
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") == "InvalidGroup.NotFound":
                    return True
                time.sleep(5)
        return False

    def list_firewalls(self) -> list[dict[str, Any]]:
        groups = self.ec2.describe_security_groups(Filters=[{"Name": "tag:" + RIG_TAG, "Values": ["true"]}])
        return [{"id": g["GroupId"], "name": g["GroupName"]} for g in groups.get("SecurityGroups", [])]

    # -- Instances ----------------------------------------------------------

    def get_server_type_architecture(self, server_type: str) -> str | None:
        try:
            info = self.ec2.describe_instance_types(InstanceTypes=[server_type])["InstanceTypes"][0]
            archs = info["ProcessorInfo"]["SupportedArchitectures"]
            return "arm" if "arm64" in archs else "x86"
        except Exception as exc:
            log.debug("Could not look up architecture for %s: %s", server_type, exc)
            return "arm" if re.match(r"^[a-z]+\d+g[a-z]*\.", server_type) else "x86"

    def _resolve_ami(self, image: str, vm_type: str) -> str:
        """``ami-…`` as is; ``ubuntu-24.04`` via Canonical's public SSM parameter."""
        if str(image).startswith("ami-"):
            return str(image)
        match = _UBUNTU_RE.match(str(image))
        if not match:
            raise ValueError(f"Unsupported AWS image {image!r}: use an ami-… id or ubuntu-XX.XX")
        arch = "arm64" if self.get_server_type_architecture(vm_type) == "arm" else "amd64"
        ssm = self.session.client("ssm", region_name=self.region)
        param = _UBUNTU_SSM.format(version=match.group(1), arch=arch)
        return ssm.get_parameter(Name=param)["Parameter"]["Value"]

    def _subnet_for_zone(self, zone: str) -> str:
        subnets = self.ec2.describe_subnets(
            Filters=[
                {"Name": "availability-zone", "Values": [zone]},
                {"Name": "default-for-az", "Values": ["true"]},
            ]
        ).get("Subnets", [])
        if not subnets:
            raise RuntimeError(f"No default subnet in {zone}")
        return subnets[0]["SubnetId"]

    def create_vm(
        self,
        name: str,
        vm_type: str,
        region: str,
        image: str,
        ssh_key_id: str | None = None,
        firewall_id: str | None = None,
        start_after_create: bool = True,
    ) -> dict:
        _, zone = split_region(region)
        ami = self._resolve_ami(image, vm_type)
        root = self.ec2.describe_images(ImageIds=[ami])["Images"][0]
        disk_gb = int(os.getenv("RIG_AWS_DISK_GB") or AWS_DEFAULT_DISK_GB)
        nic: dict[str, Any] = {"DeviceIndex": 0, "AssociatePublicIpAddress": True, "DeleteOnTermination": True}
        if firewall_id:
            nic["Groups"] = [str(firewall_id)]
        if zone:
            nic["SubnetId"] = self._subnet_for_zone(zone)
        kwargs: dict[str, Any] = {
            "ImageId": ami,
            "InstanceType": vm_type,
            "MinCount": 1,
            "MaxCount": 1,
            "NetworkInterfaces": [nic],
            "UserData": USER_DATA,
            "BlockDeviceMappings": [
                {
                    "DeviceName": root["RootDeviceName"],
                    "Ebs": {"VolumeSize": disk_gb, "VolumeType": "gp3", "DeleteOnTermination": True},
                }
            ],
            "MetadataOptions": {"HttpTokens": "required"},
            "TagSpecifications": [
                {"ResourceType": rt, "Tags": _tags({"Name": name, RIG_TAG: "true"})} for rt in ("instance", "volume")
            ],
        }
        if ssh_key_id:
            kwargs["KeyName"] = str(ssh_key_id)
        instance = self.ec2.run_instances(**kwargs)["Instances"][0]
        return {"server": self._server(instance)}

    @staticmethod
    def _server(instance: dict[str, Any]) -> dict[str, Any]:
        """EC2 instance → Hetzner-shaped server."""
        ip = instance.get("PublicIpAddress")
        placement = instance.get("Placement", {})
        return {
            "id": instance["InstanceId"],
            "name": _tag_dict(instance.get("Tags")).get("Name", ""),
            "status": _STATUS.get(instance.get("State", {}).get("Name", ""), "unknown"),
            "public_net": {"ipv4": {"ip": ip}} if ip else {},
            "server_type": {"name": instance.get("InstanceType")},
            "datacenter": {"name": placement.get("AvailabilityZone")},
            "location": placement.get("AvailabilityZone"),
        }

    def get_vm(self, vm_id: str) -> dict:
        reservations = self.ec2.describe_instances(InstanceIds=[str(vm_id)]).get("Reservations", [])
        for res in reservations:
            for inst in res.get("Instances", []):
                return {"server": self._server(inst)}
        return {}

    def list_servers(self) -> list[dict[str, Any]]:
        pages = self.ec2.get_paginator("describe_instances").paginate(
            Filters=[
                {"Name": "tag:" + RIG_TAG, "Values": ["true"]},
                {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]},
            ]
        )
        return [self._server(i) for page in pages for r in page["Reservations"] for i in r["Instances"]]

    def get_vm_by_name(self, name: str) -> dict | None:
        for server in self.list_servers():
            if server.get("name") == name:
                return server
        return None

    def delete_vm(self, vm_id: str) -> bool:
        """Terminate the instance and wait, so its security group can be deleted."""
        try:
            self.ec2.terminate_instances(InstanceIds=[str(vm_id)])
            self.ec2.get_waiter("instance_terminated").wait(
                InstanceIds=[str(vm_id)], WaiterConfig={"Delay": 5, "MaxAttempts": 60}
            )
            return True
        except Exception as exc:
            log.warning("Could not terminate %s: %s", vm_id, exc)
            return False

    def wait_for_vm_active(self, vm_id: str, timeout: int = 300) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            server = self.get_vm(vm_id).get("server", {})
            status = server.get("status", "")
            if status == "running" and server.get("public_net"):
                return True
            if status in ("deleting", "unknown"):
                return False
            time.sleep(5)
        return False

    # -- Snapshots (AMIs) ---------------------------------------------------

    @staticmethod
    def _image(ami: dict[str, Any]) -> dict[str, Any]:
        """AMI → Hetzner-shaped snapshot image."""
        state = ami.get("State", "")
        return {
            "id": ami["ImageId"],
            "type": "snapshot",
            "description": ami.get("Description") or ami.get("Name", ""),
            "labels": _tag_dict(ami.get("Tags")),
            "status": "available" if state == "available" else "creating" if state == "pending" else state,
            "architecture": "arm" if ami.get("Architecture") == "arm64" else "x86",
            "created": ami.get("CreationDate"),
        }

    def list_snapshots(self) -> list[dict[str, Any]]:
        result = self.ec2.describe_images(Owners=["self"], Filters=[{"Name": "tag:" + RIG_TAG, "Values": ["true"]}])
        return [self._image(a) for a in result.get("Images", [])]

    def create_snapshot(
        self,
        server_id: str,
        description: str,
        labels: dict[str, str] | None = None,
        wait: bool = True,
    ) -> dict[str, Any] | None:
        existing = self.find_snapshot_by_description(description)
        if existing:
            log.info("Snapshot already exists: %s (id=%s)", description, existing.get("id"))
            return existing
        log.info("Creating snapshot %s", description)
        # NoReboot matches Hetzner's live snapshot; the caller flushes the disk first.
        ami_id = self.ec2.create_image(
            InstanceId=str(server_id),
            Name=description[:128],
            Description=description[:255],
            NoReboot=True,
            TagSpecifications=[
                {
                    "ResourceType": rt,
                    "Tags": _tags({**(labels or {}), RIG_TAG: "true", "Name": description[:255]}),
                }
                for rt in ("image", "snapshot")
            ],
        )["ImageId"]
        if wait:
            try:
                self.ec2.get_waiter("image_available").wait(
                    ImageIds=[ami_id], WaiterConfig={"Delay": 15, "MaxAttempts": 80}
                )
            except Exception as exc:
                log.error("Timed out waiting for snapshot %s: %s", ami_id, exc)
                return None
        log.info("Snapshot ready: %s (id=%s)", description, ami_id)
        images = self.ec2.describe_images(ImageIds=[ami_id]).get("Images", [])
        return self._image(images[0]) if images else {"id": ami_id, "description": description}

    def delete_image(self, image_id: str) -> bool:
        try:
            images = self.ec2.describe_images(ImageIds=[str(image_id)]).get("Images", [])
            self.ec2.deregister_image(ImageId=str(image_id))
            for ami in images:
                for mapping in ami.get("BlockDeviceMappings", []):
                    snap = mapping.get("Ebs", {}).get("SnapshotId")
                    if snap:
                        self.ec2.delete_snapshot(SnapshotId=snap)
            return True
        except Exception as exc:
            log.warning("Failed to delete image %s: %s", image_id, exc)
            return False
