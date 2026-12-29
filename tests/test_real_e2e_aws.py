"""Real AWS tests. They create (and delete) real, billed resources.

Run them in their own pytest process, after ``aws sso login`` for the profile::

    uv run pytest tests/test_real_e2e_aws.py -m e2e

``RIG_AWS_TEST_PROFILE`` (else ``RIG_AWS_PROFILE``) picks the
AWS profile; with none set the local ``remote-development-environments-dev``
profile is used if it exists, else boto3's default credential chain (CI sets
``AWS_ACCESS_KEY_ID`` or uses OIDC). Without working credentials every test
skips, so unit runs are unaffected.

Each test deletes what it creates and a final check fails if anything tagged
with its name is left behind.
"""

import os
import subprocess
import sys
import uuid

import boto3
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from cli.aws_provider import AwsRemoteDevManager, AwsStorageManager  # noqa: E402

LOCAL_DEFAULT_PROFILE = "remote-development-environments-dev"


def _test_profile() -> str | None:
    """AWS profile for these tests, or None for boto3's default credential chain.

    These tests create billed resources, so an ambient ``AWS_PROFILE`` (which
    usually points at some other account) is deliberately ignored. In order:
    ``RIG_AWS_TEST_PROFILE`` (set it empty to force the default chain), then
    ``RIG_AWS_PROFILE``, then the local ``remote-development-environments-dev``
    profile when this machine has it. Otherwise (CI) the default chain finds
    ``AWS_ACCESS_KEY_ID`` / web identity credentials.
    """
    for var in ("RIG_AWS_TEST_PROFILE", "RIG_AWS_PROFILE"):
        if var in os.environ:
            return os.environ[var] or None
    if LOCAL_DEFAULT_PROFILE in boto3.Session().available_profiles:
        return LOCAL_DEFAULT_PROFILE
    return None


PROFILE = _test_profile()
REGION = (
    os.getenv("RIG_AWS_TEST_REGION")
    or os.getenv("RIG_AWS_REGION")
    or os.getenv("AWS_REGION")
    or os.getenv("AWS_DEFAULT_REGION")
    or "eu-central-1"
)
INSTANCE_TYPE = os.getenv("RIG_AWS_TEST_INSTANCE_TYPE", "t4g.nano")

pytestmark = [pytest.mark.e2e, pytest.mark.integration]


def _credentials_work() -> str | None:
    """None when the profile can call AWS, else why it can't."""
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.delenv("AWS_PROFILE", raising=False)  # never fall back to an ambient profile
            boto3.Session(profile_name=PROFILE, region_name=REGION).client("sts").get_caller_identity()
    except Exception as exc:
        return f"AWS credentials ({PROFILE or 'default chain'}) unusable: {type(exc).__name__}"
    return None


@pytest.fixture(scope="module")
def usable_profile():
    """Probe the profile once per module, and only when a test actually runs."""
    reason = _credentials_work()
    if reason:
        pytest.skip(reason)


@pytest.fixture(autouse=True)
def aws_profile(monkeypatch, usable_profile):
    if PROFILE:
        monkeypatch.setenv("RIG_AWS_PROFILE", PROFILE)
    else:
        monkeypatch.delenv("RIG_AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("RIG_AWS_REGION", REGION)


@pytest.fixture
def name():
    return f"rig-e2e-{uuid.uuid4().hex[:8]}"


def test_state_bucket_round_trip(name, tmp_path):
    storage = AwsStorageManager(region=REGION)
    bucket = f"{name}-state"
    try:
        assert storage.create_bucket(bucket) is True
        assert bucket in storage.list_buckets()
        src = tmp_path / "record.yml"
        src.write_text("name: dev-1\n")
        assert storage.upload_file(bucket, str(src), "remote-dev/environments/by-owner/me/dev-1.yml") is True
        assert storage.list_objects(bucket, "remote-dev/environments/by-owner/")
        dest = tmp_path / "out.yml"
        assert storage.download_file(bucket, "remote-dev/environments/by-owner/me/dev-1.yml", str(dest)) is True
        assert dest.read_text() == "name: dev-1\n"
    finally:
        s3 = boto3.Session(profile_name=PROFILE, region_name=REGION).client("s3")
        try:
            for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
                for obj in page.get("Contents", []):
                    s3.delete_object(Bucket=bucket, Key=obj["Key"])
            s3.delete_bucket(Bucket=bucket)
        except Exception:
            pass
    assert bucket not in AwsStorageManager(region=REGION).list_buckets()


def test_instance_lifecycle_with_root_ssh(name, tmp_path):
    """key pair + security group + instance, root SSH with the key, firewall refresh, full cleanup."""
    from cli.remote_dev import detect_client_public_ip

    client_ip = detect_client_public_ip()
    if not client_ip:
        pytest.skip("cannot detect this machine's public IP for the security group")

    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    public_key = (tmp_path / "key.pub").read_text().strip()

    mgr = AwsRemoteDevManager(region=REGION)
    ec2 = mgr.ec2
    key_id = fw_id = vm_id = None
    try:
        key_id = mgr.create_ssh_key(f"{name}-key", public_key)["ssh_key"]["id"]
        assert mgr.get_ssh_key_by_name(f"{name}-key")

        fw_id = mgr.create_firewall(f"{name}-fw", [f"{client_ip}/32"])["firewall"]["id"]
        rules = mgr.get_firewall(fw_id)["firewall"]["rules"]
        ssh = next(r for r in rules if r["protocol"] == "tcp" and r["port"] == "22")
        assert ssh["source_ips"] == [f"{client_ip}/32"]

        vm_id = mgr.create_vm(name, INSTANCE_TYPE, REGION, "ubuntu-24.04", ssh_key_id=key_id, firewall_id=fw_id)[
            "server"
        ]["id"]
        assert mgr.wait_for_vm_active(vm_id, timeout=300), "instance never reached running"
        ip = mgr.get_vm_ip(vm_id)
        assert ip, "instance has no public IP"
        assert mgr.get_vm_by_name(name)["id"] == vm_id

        # rig connects as root before authorize.yml; cloud-init must allow that.
        assert mgr.wait_for_ssh(ip, timeout=300, identity_file=str(key), username="root"), "root SSH did not work"

        # The firewall refresh path: replace the rules, read them back.
        mgr.set_firewall_rules(fw_id, [f"{client_ip}/32", "203.0.113.7/32"], ports=[8080])
        by_port = {r.get("port"): r["source_ips"] for r in mgr.get_firewall(fw_id)["firewall"]["rules"]}
        assert sorted(by_port["22"]) == sorted([f"{client_ip}/32", "203.0.113.7/32"])
        assert "8080" in by_port
    finally:
        if vm_id:
            mgr.delete_vm(vm_id)
        if fw_id:
            assert mgr.delete_firewall(fw_id), "security group could not be deleted"
        if key_id:
            assert mgr.delete_ssh_key(key_id)

    live = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": [name]},
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]},
        ]
    )
    assert not [i for r in live["Reservations"] for i in r["Instances"]]
    assert not ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": [f"{name}-fw"]}])[
        "SecurityGroups"
    ]
    assert not ec2.describe_key_pairs(Filters=[{"Name": "key-name", "Values": [f"{name}-key"]}])["KeyPairs"]


@pytest.mark.skipif(
    not os.getenv("RIG_AWS_TEST_SNAPSHOT"), reason="AMI snapshot test is slow; set RIG_AWS_TEST_SNAPSHOT=1"
)
def test_snapshot_becomes_an_ami_and_is_deleted(name):
    mgr = AwsRemoteDevManager(region=REGION)
    vm_id = None
    ami = None
    try:
        vm_id = mgr.create_vm(name, INSTANCE_TYPE, REGION, "ubuntu-24.04")["server"]["id"]
        assert mgr.wait_for_vm_active(vm_id, timeout=300)
        image = mgr.create_snapshot(vm_id, f"rig-e2e-{name}", labels={"rig-version": "0"})
        assert image and image["status"] == "available"
        ami = image["id"]
        assert mgr.find_snapshot_by_description(f"rig-e2e-{name}")["id"] == ami
        assert mgr.get_server_type_architecture(INSTANCE_TYPE) == "arm"
    finally:
        if vm_id:
            mgr.delete_vm(vm_id)
        if ami:
            assert mgr.delete_image(ami)
    assert mgr.find_snapshot_by_description(f"rig-e2e-{name}") is None
