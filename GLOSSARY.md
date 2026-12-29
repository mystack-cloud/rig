# Rig

Rig provisions and tracks remote development environments on Hetzner Cloud or AWS for a team.

## Language

**Profile**:
A named set of credentials for one Hetzner Cloud project or one AWS account, stored in the developer's personal rig config. For AWS it names an AWS profile rather than holding keys.
_Avoid_: Installation, account

**AWS profile**:
A profile in the AWS CLI's own config (`~/.aws/config`) that a Profile points at to reach an AWS account. Not the same thing as a Profile.
_Avoid_: Profile (that is rig's), AWS account

**State bucket**:
The storage bucket holding environment state for one Profile within one workspace, shared by everyone working in that workspace.
_Avoid_: Production bucket, installation bucket

**Workspace**:
A folder containing `rig.yml` and a `.rig/` directory, which groups zero or more Repos and owns its own State buckets. It need not itself be a git repository.
_Avoid_: Project (ambiguous with a Hetzner Cloud project)

**Repo**:
A git repository included in a Workspace and cloned onto its Environments. `rig repo` adds and removes them.
_Avoid_: Project

**Environment**:
A remote development machine provisioned by rig, owned by one identity and tracked in a State bucket.
_Avoid_: Instance, VM, server

**Local key**:
The private SSH key for one Environment. The State bucket keeps it encrypted with the Workspace's shared data key; a machine caches a decrypted copy to connect. Created with the Environment, deleted with it.
_Avoid_: SSH key (ambiguous with the public key registered on Hetzner Cloud), identity file

**Outputs**:
The named values that an Environment's playbooks publish for the user (URLs, ports, credentials), kept alongside the Environment and shown by `rig describe`.
_Avoid_: Facts, results

**Test bucket**:
A throwaway state bucket used only by automated test runs.
_Avoid_: Dev bucket

**Agent**:
A coding CLI that rig installs on an Environment: OpenCode, Claude Code or Cursor CLI.
_Avoid_: Coding agent type, CLI, assistant

**Agent session**:
An Agent's saved conversation, which can be resumed by its id.
_Avoid_: Chat, thread

**Live agent**:
An Agent's running process on an Environment, kept alive when no terminal is connected. Attaching joins it; ending the Agent ends it.
_Avoid_: Background agent, daemon, detached session

**Stage**:
One of the playbook steps rig runs in order when creating an Environment: provision, configure, authorize, materialize, finalize. Only provision and configure are cached in a snapshot.
_Avoid_: Phase, step

**Workspace user**:
The one non-root account on an Environment that you SSH in as and that agents, the editor and Dev Containers run as (`dev` by default, `host.user` in `rig.yml`). Ansible still connects as root.
_Avoid_: Login user, coder

**MCP server**:
A tool server declared once in the Workspace and installed into every Agent on its Environments.
_Avoid_: Plugin, tool, integration

**MCP variable**:
A named value an MCP server needs at runtime, resolved from the vaulted variable whose name matches it ignoring case.
_Avoid_: MCP secret, MCP env

**Dev Container**:
One `devcontainer.json` definition found in a Repo, describing the container its code is developed in.
_Avoid_: Project, devbox

**Dev target**:
The Repo and Dev Container pair that `rig dev` opens on an Environment.
_Avoid_: Project, selection

**Bundled role**:
An Ansible role that ships inside rig and is called by the playbooks rig generates, so those playbooks stay short. A Workspace's own roles take precedence over a bundled role of the same name.
_Avoid_: Built-in role, rig module, Galaxy role (that is one installed from Ansible Galaxy)

**Message**:
Text a playbook shows the person running rig, at the default verbosity. A Message that also waits for the person to press Enter is a prompt.
_Avoid_: Notice, banner, output
