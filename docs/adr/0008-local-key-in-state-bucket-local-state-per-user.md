# Local keys live in the State bucket; local state is per-user and per-bucket

An Environment's Local key is encrypted with the Workspace's shared data key and stored in the State bucket next to the Environment's record (`remote-dev/keys/<env>.enc`, keyed by name alone like Outputs). Machines cache a decrypted copy under `~/.local/state/rig/<bucket>/keys/<env>-key` (`RIG_STATE_DIR` / `XDG_STATE_HOME` relocate it). The last Environment, Dev targets and Agent session ids move to the same per-bucket directory. A bare command outside a Workspace remembers and resolves nothing. Hetzner SSH key and firewall names for new Environments carry the bucket name.

## Why

The key lived in `/tmp/<env>-key`. A reboot or tmp cleaner deleted it and left a live Environment nobody could attach to. Environment names are only unique within one State bucket, so two Workspaces on one machine could both own `api` and overwrite each other's key and caches. And a key on one laptop made an Environment unusable from any other computer.

## Considered Options

- **Move the key to a per-user directory only**: rejected. Fixes reboots, not a second computer or a lost disk.
- **Globally unique Environment names**: rejected. Names are user-chosen, and the State bucket already scopes them.
- **A new Workspace id in `rig.yml`**: rejected. The State bucket name is already stable and unique per Workspace and Profile.
- **Passphrase-protect the OpenSSH key**: rejected. Every ssh and Ansible call would prompt or need an agent.
- **Re-inject a new key through the Hetzner API when one is lost**: rejected. It restarts or rebuilds a live server.

## Consequences

- Anyone holding the shared data key can attach to any Environment in the bucket. `by-owner/` is a label, not access control, and listings must show each Environment's owner. Owner-only access would need the per-identity data key.
- Rotating the shared data key makes stored Local keys unreadable until they are re-encrypted.
- A locked machine with no cached key prompts for the master key (the `rig vars` unlock flow).
- `create` uploads the key before creating the server and aborts if the upload fails. `delete` removes the bucket object and the local cache.
- No fallback to `/tmp/<env>-key` or `~/.local/state/rig/keys/<env>-key` (the layout v1.11.3 briefly used). Environments whose key was never uploaded must be re-created; the release notes say so. Existing Environments keep their Hetzner key and firewall names, since delete finds them by name.
- Vault data keys stay in `/tmp/.rig`, deliberately tmpfs-only.
