# AWS provider answers in the Hetzner manager's shapes

`aws` is a second cloud next to Hetzner. `AwsRemoteDevManager` (`src/cli/aws_provider.py`) subclasses `RemoteDevManager` and implements the same calls on EC2, returning the dicts the Hetzner API returns (`{"server": ...}`, `{"firewall": ...}`, snapshot images with `labels`/`description`/`status`). `RemoteDevEnvironment` picks the manager from `host.provider` and is otherwise unchanged, so Environment records, snapshot caching and the playbooks work on both clouds.

State for an AWS Workspace lives in S3 in the same account (`AwsStorageManager`), reached with the Profile's `aws_profile`, instead of Hetzner Object Storage or R2.

## Considered Options

- **A provider interface with one class per cloud, and `RemoteDevEnvironment` rewritten to its vocabulary**: cleaner, but `remote_dev.py` and its tests read Hetzner-shaped dicts in many places; rewriting them is a larger change with no new behaviour.
- **Keep Hetzner Object Storage for state when running on AWS**: rejected, since an AWS-only team would still need Hetzner credentials.
- **Stock Ubuntu `ubuntu` user for the first SSH**: rejected, since every stage before `authorize.yml` connects as `root` (ADR 0006); cloud-init `disable_root: false` makes root accept the Environment's key instead.

## Consequences

- Adding a third cloud means another subclass that speaks the same shapes. If the shapes start to leak (AWS ids are strings, Hetzner's are numbers), introduce a real interface then.
- `RemoteDevEnvironment.resolve_resources` still asks the manager for `GET /servers`, `/firewalls` and `/ssh_keys`; the AWS manager answers those three paths and refuses any other.
- Commands that act on an existing Environment build it without a config and learn the cloud from the Workspace's `rig.yml` (`host.provider: aws`). Outside a Workspace they assume Hetzner.
- An EC2 key pair id is its name, a security group id is `sg-…`, an instance id is `i-…`. Snapshots are AMIs and are tagged `rig=true`; deleting one also deletes its backing EBS snapshots.
- Rig only creates resources in the region's default VPC. Accounts without one are not supported yet.
- The Workspace's `host.provider` decides the cloud; a Profile only supplies matching credentials.
- Teammates sharing an AWS Workspace must resolve their AWS profile to the same account (the ADR 0001 caveat about matching Profiles, applied to accounts). Rig does not check this.
- Servers and security groups are looked up by Environment name, with no per-Workspace tag. Two Workspaces in one AWS account rely on Environment names being unique (the generated `dev-xxxxxxxx` ids); reusing a name across them can match the wrong resources.
- rig never uses an ambient `AWS_PROFILE`: it creates billed resources and that variable usually points at an unrelated account. The AWS profile must be named by the Profile's `aws_profile` or `RIG_AWS_PROFILE`; without one, only keys in the environment (CI) are accepted and a set `AWS_PROFILE` is refused.
