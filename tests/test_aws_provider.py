"""AWS provider: EC2 calls are mapped to the Hetzner-shaped dicts rig already uses."""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from cli import aws_provider as ap
from cli.remote_dev import RemoteDevEnvironment, host_block


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


@pytest.fixture
def fake_session(monkeypatch):
    """A boto3 session whose clients are MagicMocks, one per service."""
    clients: dict[str, MagicMock] = {}
    session = MagicMock()
    session.get_credentials.return_value = object()
    session.region_name = "eu-central-1"
    session.client.side_effect = lambda name, **kw: clients.setdefault(name, MagicMock())
    monkeypatch.setattr(ap, "aws_session", lambda profile=None, region=None: session)
    session.clients = clients
    return session


@pytest.fixture
def mgr(fake_session):
    manager = ap.AwsRemoteDevManager(region="eu-central-1b")
    manager.state_bucket = "rig-aaaa1111"
    return manager


def test_split_region_handles_regions_and_zones(monkeypatch):
    assert ap.split_region("eu-central-1") == ("eu-central-1", None)
    assert ap.split_region("eu-central-1b") == ("eu-central-1", "eu-central-1b")
    assert ap.split_region("us-gov-west-1a") == ("us-gov-west-1", "us-gov-west-1a")
    monkeypatch.setenv("RIG_AWS_REGION", "us-east-2")
    assert ap.split_region("") == ("us-east-2", None)


def test_default_region_prefers_env_then_profile(fake_session, monkeypatch):
    monkeypatch.delenv("RIG_AWS_REGION", raising=False)
    assert ap.aws_default_region() == "eu-central-1"
    fake_session.region_name = None
    assert ap.aws_default_region() == ap.AWS_DEFAULT_REGION
    monkeypatch.setenv("RIG_AWS_REGION", "ap-south-1")
    assert ap.aws_default_region() == "ap-south-1"


def test_default_region_survives_a_broken_profile(monkeypatch):
    monkeypatch.delenv("RIG_AWS_REGION", raising=False)

    def boom(*a, **k):
        raise RuntimeError("profile not found")

    monkeypatch.setattr(ap, "aws_session", boom)
    assert ap.aws_default_region() == ap.AWS_DEFAULT_REGION
    assert ap.aws_credentials_ok() is False


def test_credentials_ok_reflects_the_session(fake_session):
    assert ap.aws_credentials_ok() is True
    fake_session.get_credentials.return_value = None
    assert ap.aws_credentials_ok() is False


def test_profile_name_comes_only_from_rig(monkeypatch):
    monkeypatch.delenv("RIG_AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_PROFILE", "ambient")
    assert ap.aws_profile_name() is None
    monkeypatch.setenv("RIG_AWS_PROFILE", "rig-one")
    assert ap.aws_profile_name() == "rig-one"


def test_ambient_aws_profile_is_refused_without_an_explicit_one(monkeypatch):
    monkeypatch.delenv("RIG_AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.setenv("AWS_PROFILE", "bedrock")
    with pytest.raises(ValueError, match="rig does not use it"):
        ap.aws_session()
    assert ap.aws_credentials_ok() is False
    with pytest.raises(ValueError, match="rig does not use it"):
        ap.AwsStorageManager()


def test_explicit_profile_wins_over_an_ambient_one(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "bedrock")
    seen = {}
    monkeypatch.setattr(ap.boto3, "Session", lambda **kw: seen.update(kw) or MagicMock())
    ap.aws_session("remote-development-environments-dev", "eu-central-1")
    assert seen["profile_name"] == "remote-development-environments-dev"
    monkeypatch.setenv("RIG_AWS_PROFILE", "from-rig")
    ap.aws_session()
    assert seen["profile_name"] == "from-rig"


def test_environment_keys_are_accepted_without_a_profile(monkeypatch):
    monkeypatch.delenv("RIG_AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA")
    monkeypatch.setenv("AWS_PROFILE", "bedrock")  # CI may set both; keys decide
    seen = {}
    monkeypatch.setattr(ap.boto3, "Session", lambda **kw: seen.update(kw) or MagicMock())
    ap.aws_session()
    assert seen["profile_name"] is None


def test_session_requires_credentials(fake_session):
    fake_session.get_credentials.return_value = None
    with pytest.raises(ValueError, match="AWS credentials missing"):
        ap.AwsRemoteDevManager(region="eu-central-1")
    with pytest.raises(ValueError, match="AWS credentials missing"):
        ap.AwsStorageManager()


def test_host_block_uses_aws_defaults(fake_session, monkeypatch):
    monkeypatch.delenv("RIG_AWS_REGION", raising=False)
    host = host_block({"host": {"provider": "aws"}})
    assert host["server_type"] == "t4g.medium"
    assert host["availability_zone"] == "eu-central-1"
    assert host["image"] == "ubuntu-24.04"
    assert host_block({"host": {"provider": "aws", "server_type": "m7g.large", "region": "us-east-1"}})[
        "availability_zone"
    ] == ("us-east-1")


def test_environment_builds_the_aws_manager(fake_session):
    env = RemoteDevEnvironment(name="x", config={"host": {"provider": "aws", "availability_zone": "eu-central-1c"}})
    assert isinstance(env.manager, ap.AwsRemoteDevManager)
    assert env.manager.region == "eu-central-1"
    assert env.manager.zone == "eu-central-1c"
    assert env.region == "eu-central-1c"


def test_environment_without_config_follows_the_workspace_provider(fake_session, tmp_path, monkeypatch):
    (tmp_path / "rig.yml").write_text("kind: workspace\nname: ws\nhost:\n  provider: aws\n")
    monkeypatch.chdir(tmp_path)
    assert isinstance(RemoteDevEnvironment(name="x").manager, ap.AwsRemoteDevManager)


def test_environment_without_config_stays_on_hetzner_elsewhere(tmp_path, monkeypatch):
    monkeypatch.setenv("HETZNER_CLOUD_API_TOKEN", "t")
    monkeypatch.chdir(tmp_path)  # no rig.yml
    assert RemoteDevEnvironment(name="x").provider == "hetzner"


# -- key pairs --------------------------------------------------------------


def test_key_pair_lifecycle(mgr):
    out = mgr.create_ssh_key("env-key", "ssh-ed25519 AAA")
    assert out == {"ssh_key": {"id": "env-key", "name": "env-key"}}
    kwargs = mgr.ec2.import_key_pair.call_args.kwargs
    assert kwargs["KeyName"] == "env-key"
    assert kwargs["PublicKeyMaterial"] == b"ssh-ed25519 AAA"

    mgr.ec2.describe_key_pairs.return_value = {"KeyPairs": [{"KeyName": "env-key"}]}
    assert mgr.get_ssh_key_by_name("env-key") == {"id": "env-key", "name": "env-key"}
    assert mgr.get_ssh_key_by_name("other") is None
    assert mgr._request("GET", "/ssh_keys") == {"ssh_keys": [{"id": "env-key", "name": "env-key"}]}

    assert mgr.delete_ssh_key("env-key") is True
    mgr.ec2.delete_key_pair.side_effect = _client_error("Boom")
    assert mgr.delete_ssh_key("env-key") is False


# -- security groups --------------------------------------------------------


def test_permissions_translate_hetzner_rules():
    rules = [
        {
            "direction": "in",
            "protocol": "tcp",
            "port": "22",
            "source_ips": ["1.2.3.4/32", "::/0"],
            "description": "ssh",
        },
        {"direction": "in", "protocol": "icmp", "source_ips": ["0.0.0.0/0", "::/0"]},
        {"direction": "in", "protocol": "udp", "port": "8000-8010", "source_ips": ["10.0.0.0/8"]},
        {"direction": "out", "protocol": "tcp", "port": "443", "source_ips": ["0.0.0.0/0"]},
        {"direction": "in", "protocol": "gre", "source_ips": ["0.0.0.0/0"]},
        {"direction": "in", "protocol": "tcp", "port": "80", "source_ips": []},
    ]
    perms = ap.AwsRemoteDevManager._permissions(rules)
    assert perms[0] == {
        "IpProtocol": "tcp",
        "FromPort": 22,
        "ToPort": 22,
        "IpRanges": [{"CidrIp": "1.2.3.4/32", "Description": "ssh"}],
        "Ipv6Ranges": [{"CidrIpv6": "::/0", "Description": "ssh"}],
    }
    assert {
        "IpProtocol": "icmpv6",
        "FromPort": -1,
        "ToPort": -1,
        "Ipv6Ranges": [{"CidrIpv6": "::/0", "Description": ""}],
    } in perms
    icmp = next(p for p in perms if p["IpProtocol"] == "icmp")
    assert (icmp["FromPort"], icmp["ToPort"]) == (-1, -1)
    udp = next(p for p in perms if p["IpProtocol"] == "udp")
    assert (udp["FromPort"], udp["ToPort"]) == (8000, 8010)
    assert len(perms) == 4  # no egress, no gre, no empty-source rule


def test_rules_round_trip_into_hetzner_shape():
    group = {
        "IpPermissions": [
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "1.2.3.4/32"}]},
            {"IpProtocol": "tcp", "FromPort": 9000, "ToPort": 9010, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
            {"IpProtocol": "icmp", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
            {"IpProtocol": "icmpv6", "Ipv6Ranges": [{"CidrIpv6": "::/0"}]},
        ]
    }
    rules = ap.AwsRemoteDevManager._rules_from_group(group)
    by_key = {(r["protocol"], r.get("port")): r["source_ips"] for r in rules}
    assert by_key[("tcp", "22")] == ["1.2.3.4/32"]
    assert by_key[("tcp", "9000-9010")] == ["0.0.0.0/0"]
    assert by_key[("icmp", None)] == ["0.0.0.0/0", "::/0"]
    assert all(r["direction"] == "in" for r in rules)


def test_create_firewall_makes_a_group_in_the_default_vpc(mgr):
    mgr.ec2.describe_vpcs.return_value = {"Vpcs": [{"VpcId": "vpc-1"}]}
    mgr.ec2.create_security_group.return_value = {"GroupId": "sg-1"}
    out = mgr.create_firewall("env-fw", ["1.2.3.4/32"], ports=[8080])
    assert out == {"firewall": {"id": "sg-1", "name": "env-fw"}}
    assert mgr.ec2.create_security_group.call_args.kwargs["VpcId"] == "vpc-1"
    perms = mgr.ec2.authorize_security_group_ingress.call_args.kwargs["IpPermissions"]
    assert {p["FromPort"] for p in perms} >= {22, 8080}


def test_create_firewall_without_a_default_vpc_fails_clearly(mgr):
    mgr.ec2.describe_vpcs.return_value = {"Vpcs": []}
    with pytest.raises(RuntimeError, match="No default VPC"):
        mgr.create_firewall("env-fw")


def test_get_and_replace_firewall_rules(mgr):
    group = {
        "GroupId": "sg-1",
        "IpPermissions": [{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "9.9.9.9/32"}]}],
    }
    mgr.ec2.describe_security_groups.return_value = {"SecurityGroups": [group]}
    got = mgr.get_firewall("sg-1")["firewall"]
    assert got["rules"][0]["source_ips"] == ["9.9.9.9/32"]

    mgr.set_firewall_rules("sg-1", ["1.1.1.1/32"])
    mgr.ec2.revoke_security_group_ingress.assert_called_once_with(GroupId="sg-1", IpPermissions=group["IpPermissions"])
    new = mgr.ec2.authorize_security_group_ingress.call_args.kwargs["IpPermissions"]
    assert new[0]["IpRanges"][0]["CidrIp"] == "1.1.1.1/32"

    mgr.ec2.describe_security_groups.return_value = {"SecurityGroups": []}
    assert mgr.get_firewall("sg-gone") == {}


def test_replacing_rules_on_an_empty_group_skips_revoke(mgr):
    mgr.ec2.describe_security_groups.return_value = {"SecurityGroups": [{"GroupId": "sg-1", "IpPermissions": []}]}
    mgr.set_firewall_rules("sg-1", ["1.1.1.1/32"])
    mgr.ec2.revoke_security_group_ingress.assert_not_called()


def test_delete_firewall_retries_until_the_instance_is_gone(mgr, monkeypatch):
    monkeypatch.setattr(ap.time, "sleep", lambda s: None)
    mgr.ec2.delete_security_group.side_effect = [_client_error("DependencyViolation"), {}]
    assert mgr.delete_firewall("sg-1") is True
    assert mgr.ec2.delete_security_group.call_count == 2


def test_delete_firewall_treats_missing_as_done_and_gives_up(mgr, monkeypatch):
    monkeypatch.setattr(ap.time, "sleep", lambda s: None)
    mgr.ec2.delete_security_group.side_effect = _client_error("InvalidGroup.NotFound")
    assert mgr.delete_firewall("sg-1") is True
    mgr.ec2.delete_security_group.side_effect = _client_error("DependencyViolation")
    assert mgr.delete_firewall("sg-1") is False


def test_list_firewalls(mgr):
    mgr.ec2.describe_security_groups.return_value = {"SecurityGroups": [{"GroupId": "sg-1", "GroupName": "env-fw"}]}
    assert mgr._request("GET", "/firewalls") == {"firewalls": [{"id": "sg-1", "name": "env-fw"}]}


def test_unknown_requests_are_refused(mgr):
    with pytest.raises(NotImplementedError):
        mgr._request("POST", "/servers", {})


# -- instances --------------------------------------------------------------

INSTANCE = {
    "InstanceId": "i-123",
    "InstanceType": "t4g.medium",
    "State": {"Name": "running"},
    "PublicIpAddress": "3.4.5.6",
    "Placement": {"AvailabilityZone": "eu-central-1b"},
    "Tags": [{"Key": "Name", "Value": "env"}],
}


def test_architecture_lookup(mgr):
    mgr.ec2.describe_instance_types.return_value = {
        "InstanceTypes": [{"ProcessorInfo": {"SupportedArchitectures": ["arm64"]}}]
    }
    assert mgr.get_server_type_architecture("t4g.medium") == "arm"
    mgr.ec2.describe_instance_types.return_value = {
        "InstanceTypes": [{"ProcessorInfo": {"SupportedArchitectures": ["x86_64"]}}]
    }
    assert mgr.get_server_type_architecture("t3.medium") == "x86"
    mgr.ec2.describe_instance_types.side_effect = _client_error("Nope")
    assert mgr.get_server_type_architecture("m7g.large") == "arm"
    assert mgr.get_server_type_architecture("m7i.large") == "x86"


def test_ubuntu_image_name_resolves_through_ssm(mgr, fake_session):
    mgr.ec2.describe_instance_types.return_value = {
        "InstanceTypes": [{"ProcessorInfo": {"SupportedArchitectures": ["arm64"]}}]
    }
    fake_session.clients["ssm"] = MagicMock()
    fake_session.clients["ssm"].get_parameter.return_value = {"Parameter": {"Value": "ami-arm"}}
    assert mgr._resolve_ami("ubuntu-24.04", "t4g.medium") == "ami-arm"
    name = fake_session.clients["ssm"].get_parameter.call_args.kwargs["Name"]
    assert name == "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
    assert mgr._resolve_ami("ami-0abc", "t4g.medium") == "ami-0abc"
    with pytest.raises(ValueError, match="Unsupported AWS image"):
        mgr._resolve_ami("debian-12", "t4g.medium")


def test_create_vm_launches_with_root_login_and_public_ip(mgr, monkeypatch):
    monkeypatch.setattr(mgr, "_resolve_ami", lambda image, vm_type: "ami-1")
    mgr.ec2.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/sda1"}]}
    mgr.ec2.describe_subnets.return_value = {"Subnets": [{"SubnetId": "subnet-1"}]}
    mgr.ec2.run_instances.return_value = {"Instances": [{**INSTANCE, "State": {"Name": "pending"}}]}
    out = mgr.create_vm("env", "t4g.medium", "eu-central-1b", "ubuntu-24.04", ssh_key_id="env-key", firewall_id="sg-1")
    assert out["server"]["id"] == "i-123"
    kw = mgr.ec2.run_instances.call_args.kwargs
    assert "disable_root: false" in kw["UserData"]
    assert kw["KeyName"] == "env-key"
    assert kw["NetworkInterfaces"][0] == {
        "DeviceIndex": 0,
        "AssociatePublicIpAddress": True,
        "DeleteOnTermination": True,
        "Groups": ["sg-1"],
        "SubnetId": "subnet-1",
    }
    assert kw["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == ap.AWS_DEFAULT_DISK_GB
    assert kw["MetadataOptions"] == {"HttpTokens": "required"}


def test_create_vm_without_key_zone_or_group(mgr, monkeypatch):
    monkeypatch.setattr(mgr, "_resolve_ami", lambda image, vm_type: "ami-1")
    monkeypatch.setenv("RIG_AWS_DISK_GB", "120")
    mgr.ec2.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/sda1"}]}
    mgr.ec2.run_instances.return_value = {"Instances": [INSTANCE]}
    mgr.create_vm("env", "t4g.medium", "eu-central-1", "ami-1")
    kw = mgr.ec2.run_instances.call_args.kwargs
    assert "KeyName" not in kw
    assert kw["NetworkInterfaces"] == [
        {"DeviceIndex": 0, "AssociatePublicIpAddress": True, "DeleteOnTermination": True}
    ]
    assert kw["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == 120


def test_zone_without_default_subnet_fails_clearly(mgr):
    mgr.ec2.describe_subnets.return_value = {"Subnets": []}
    with pytest.raises(RuntimeError, match="No default subnet"):
        mgr._subnet_for_zone("eu-central-1b")


def test_get_vm_and_ip_use_hetzner_shape(mgr):
    mgr.ec2.describe_instances.return_value = {"Reservations": [{"Instances": [INSTANCE]}]}
    server = mgr.get_vm("i-123")["server"]
    assert server["status"] == "running"
    assert server["server_type"] == {"name": "t4g.medium"}
    assert server["datacenter"] == {"name": "eu-central-1b"}
    assert mgr.get_vm_ip("i-123") == "3.4.5.6"
    mgr.ec2.describe_instances.return_value = {"Reservations": []}
    assert mgr.get_vm("i-gone") == {}


def test_servers_without_an_ip_or_known_state():
    server = ap.AwsRemoteDevManager._server({"InstanceId": "i-1", "State": {"Name": "weird"}})
    assert server["public_net"] == {}
    assert server["status"] == "unknown"


def test_list_servers_and_lookup_by_name(mgr):
    mgr.ec2.get_paginator.return_value.paginate.return_value = [{"Reservations": [{"Instances": [INSTANCE]}]}]
    assert mgr._request("GET", "/servers")["servers"][0]["id"] == "i-123"
    assert mgr.get_vm_by_name("env")["id"] == "i-123"
    assert mgr.get_vm_by_name("other") is None


def test_delete_vm_waits_for_termination(mgr):
    assert mgr.delete_vm("i-123") is True
    mgr.ec2.terminate_instances.assert_called_once_with(InstanceIds=["i-123"])
    mgr.ec2.get_waiter.return_value.wait.side_effect = RuntimeError("timeout")
    assert mgr.delete_vm("i-123") is False


def test_wait_for_vm_active(mgr, monkeypatch):
    monkeypatch.setattr(ap.time, "sleep", lambda s: None)
    pending = {"Reservations": [{"Instances": [{**INSTANCE, "State": {"Name": "pending"}, "PublicIpAddress": None}]}]}
    running = {"Reservations": [{"Instances": [INSTANCE]}]}
    mgr.ec2.describe_instances.side_effect = [pending, running]
    assert mgr.wait_for_vm_active("i-123") is True
    dead = {"Reservations": [{"Instances": [{**INSTANCE, "State": {"Name": "terminated"}}]}]}
    mgr.ec2.describe_instances.side_effect = [dead]
    assert mgr.wait_for_vm_active("i-123") is False


def test_wait_for_vm_active_times_out(mgr, monkeypatch):
    monkeypatch.setattr(ap.time, "sleep", lambda s: None)
    mgr.ec2.describe_instances.return_value = {"Reservations": []}
    clock = iter([0, 0, 1000])
    monkeypatch.setattr(ap.time, "time", lambda: next(clock))
    assert mgr.wait_for_vm_active("i-123", timeout=10) is False


# -- snapshots (AMIs) -------------------------------------------------------

AMI = {
    "ImageId": "ami-9",
    "State": "available",
    "Name": "rig-1.0-abc",
    "Description": "rig-1.0-abc",
    "Architecture": "arm64",
    "CreationDate": "2026-01-01T00:00:00Z",
    "Tags": [{"Key": "rig", "Value": "true"}],
    "BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-1"}}, {}],
}


def test_snapshots_list_as_available_snapshot_images(mgr):
    mgr.ec2.describe_images.return_value = {"Images": [AMI, {**AMI, "ImageId": "ami-8", "State": "pending"}]}
    images = mgr.list_snapshots()
    assert images[0] == {
        "id": "ami-9",
        "type": "snapshot",
        "description": "rig-1.0-abc",
        "labels": {"rig": "true"},
        "status": "available",
        "architecture": "arm",
        "created": "2026-01-01T00:00:00Z",
    }
    assert images[1]["status"] == "creating"
    assert mgr.find_snapshot_by_description("rig-1.0-abc")["id"] == "ami-9"


def test_create_snapshot_reuses_an_existing_one(mgr):
    mgr.ec2.describe_images.return_value = {"Images": [AMI]}
    assert mgr.create_snapshot("i-123", "rig-1.0-abc")["id"] == "ami-9"
    mgr.ec2.create_image.assert_not_called()


def test_create_snapshot_tags_and_waits(mgr):
    mgr.ec2.describe_images.side_effect = [{"Images": []}, {"Images": [AMI]}]
    mgr.ec2.create_image.return_value = {"ImageId": "ami-9"}
    out = mgr.create_snapshot("i-123", "rig-1.0-abc", labels={"rig-version": "1.0"})
    assert out["id"] == "ami-9"
    kw = mgr.ec2.create_image.call_args.kwargs
    assert kw["NoReboot"] is True and kw["InstanceId"] == "i-123"
    tags = {t["Key"]: t["Value"] for t in kw["TagSpecifications"][0]["Tags"]}
    assert tags["rig"] == "true" and tags["rig-version"] == "1.0"
    mgr.ec2.get_waiter.assert_called_with("image_available")


def test_create_snapshot_without_wait_and_on_timeout(mgr):
    mgr.ec2.describe_images.side_effect = [{"Images": []}, {"Images": []}]
    mgr.ec2.create_image.return_value = {"ImageId": "ami-9"}
    assert mgr.create_snapshot("i-1", "d", wait=False) == {"id": "ami-9", "description": "d"}

    mgr.ec2.describe_images.side_effect = [{"Images": []}]
    mgr.ec2.get_waiter.return_value.wait.side_effect = RuntimeError("timeout")
    assert mgr.create_snapshot("i-1", "d2") is None


def test_delete_image_removes_backing_snapshots(mgr):
    mgr.ec2.describe_images.return_value = {"Images": [AMI]}
    assert mgr.delete_image("ami-9") is True
    mgr.ec2.deregister_image.assert_called_once_with(ImageId="ami-9")
    mgr.ec2.delete_snapshot.assert_called_once_with(SnapshotId="snap-1")
    mgr.ec2.deregister_image.side_effect = _client_error("Nope")
    assert mgr.delete_image("ami-9") is False


# -- S3 state ---------------------------------------------------------------


def test_storage_manager_creates_a_private_encrypted_bucket(fake_session):
    fake_session.clients["s3"] = s3 = MagicMock()
    storage = ap.AwsStorageManager(region="eu-central-1")
    assert storage._endpoint_region() == "eu-central-1"
    assert storage.create_bucket("rig-1") is True
    kw = s3.create_bucket.call_args.kwargs
    assert kw["CreateBucketConfiguration"] == {"LocationConstraint": "eu-central-1"}
    assert s3.put_public_access_block.call_args.kwargs["PublicAccessBlockConfiguration"]["BlockPublicAcls"] is True
    assert s3.put_bucket_encryption.called


def test_storage_manager_us_east_1_takes_no_location_constraint(fake_session):
    fake_session.clients["s3"] = s3 = MagicMock()
    assert ap.AwsStorageManager(region="us-east-1").create_bucket("rig-1") is True
    assert "CreateBucketConfiguration" not in s3.create_bucket.call_args.kwargs


def test_storage_manager_bucket_name_taken_by_someone_else(fake_session):
    fake_session.clients["s3"] = s3 = MagicMock()
    storage = ap.AwsStorageManager(region="eu-central-1")
    s3.create_bucket.side_effect = _client_error("BucketAlreadyExists")
    assert storage.create_bucket("rig-1") is False
    s3.create_bucket.side_effect = _client_error("BucketAlreadyOwnedByYou")
    assert storage.create_bucket("rig-1") is True
    s3.create_bucket.side_effect = _client_error("AccessDenied")
    assert storage.create_bucket("rig-1") is False


# -- config and CLI wiring --------------------------------------------------


def test_profile_carries_the_aws_profile_and_region(tmp_path, monkeypatch):
    import os

    from cli.config import RigConfig, ensure_credentials

    # apply_to_environ writes os.environ directly; work on a copy so nothing leaks.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    for var in ("RIG_AWS_PROFILE", "RIG_AWS_REGION", "HETZNER_CLOUD_API_TOKEN", "HZ_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    config = RigConfig(path=str(tmp_path / "config"), profile="aws-dev")
    config.set_profile({"aws_profile": "remote-development-environments-dev", "aws_region": "eu-central-1"})
    resolved = config.resolve()
    assert resolved["aws_profile"] == "remote-development-environments-dev"
    assert resolved["aws_region"] == "eu-central-1"

    # An AWS-only Profile needs no Hetzner prompts.
    def no_prompt(*a, **k):
        raise AssertionError("prompted")

    assert ensure_credentials(config, input_fn=no_prompt, secret_fn=no_prompt)["aws_profile"]
    assert os.environ["RIG_AWS_PROFILE"] == "remote-development-environments-dev"
    assert os.environ["RIG_AWS_REGION"] == "eu-central-1"


def test_env_overrides_the_stored_aws_profile(tmp_path, monkeypatch):
    from cli.config import RigConfig

    config = RigConfig(path=str(tmp_path / "config"))
    config.set_profile({"aws_profile": "stored"})
    monkeypatch.setenv("RIG_AWS_PROFILE", "from-env")
    assert config.resolve()["aws_profile"] == "from-env"


def _aws_workspace(tmp_path, monkeypatch):
    (tmp_path / "rig.yml").write_text("kind: workspace\nname: ws\nhost:\n  provider: aws\n")
    monkeypatch.chdir(tmp_path)


def test_credential_check_follows_the_workspace_cloud(fake_session, tmp_path, monkeypatch, caplog):
    from cli.main import _provider_credentials

    monkeypatch.delenv("HETZNER_CLOUD_API_TOKEN", raising=False)
    _aws_workspace(tmp_path, monkeypatch)
    assert _provider_credentials() is True
    fake_session.get_credentials.return_value = None
    assert _provider_credentials() is False
    assert "AWS credentials missing or expired" in caplog.text
    caplog.clear()
    assert _provider_credentials("hetzner") is False
    assert "Hetzner credentials missing" in caplog.text
    monkeypatch.setenv("HETZNER_CLOUD_API_TOKEN", "t")
    assert _provider_credentials("hetzner") is True


def test_storage_follows_the_workspace_cloud(fake_session, tmp_path, monkeypatch):
    from cli.main import _new_storage_manager, _workspace_host

    _aws_workspace(tmp_path, monkeypatch)
    assert _workspace_host()["provider"] == "aws"
    storage = _new_storage_manager()
    assert isinstance(storage, ap.AwsStorageManager)
    assert storage.region == "eu-central-1"
    assert _new_storage_manager("aws", "eu-west-1b").region == "eu-west-1"


def test_workspace_host_without_a_rig_yml_is_hetzner(tmp_path, monkeypatch):
    from cli.main import _workspace_host

    monkeypatch.chdir(tmp_path)
    assert _workspace_host()["provider"] == "hetzner"


def test_create_provider_flag_switches_cloud_and_drops_hetzner_sizing(fake_session, tmp_path, monkeypatch):
    from unittest.mock import patch

    from cli.main import main
    from cli.remote_dev import ProjectConfig

    monkeypatch.chdir(tmp_path)
    assert ProjectConfig(str(tmp_path)).init(name="ws", agent_type="opencode")
    monkeypatch.delenv("RIG_AWS_REGION", raising=False)
    captured = {}

    class FakeEnv:
        def __init__(self, name=None, config=None, storage_manager=None):
            captured["config"] = config
            captured["storage"] = storage_manager

        def setup(self, project_dir=None):
            return False

    with patch("cli.main.RemoteDevEnvironment", FakeEnv):
        assert main(["create", "--provider", "aws", "--availability-zone", "eu-west-1a", "--type", "t4g.large"]) == 1

    host = captured["config"]["host"]
    assert host["provider"] == "aws"
    assert host["server_type"] == "t4g.large"
    assert host["availability_zone"] == "eu-west-1a"
    assert host["image"] == "ubuntu-24.04"
    assert captured["storage"].region == "eu-west-1"


def test_create_on_aws_stops_without_credentials(fake_session, tmp_path, monkeypatch):
    from unittest.mock import patch

    from cli.main import main

    _aws_workspace(tmp_path, monkeypatch)
    fake_session.get_credentials.return_value = None
    with patch("cli.main.RemoteDevEnvironment", side_effect=AssertionError("must not start")):
        assert main(["create"]) == 1
