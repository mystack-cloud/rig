"""Where a workspace's local SSH private key lives.

Keys used to sit in ``/tmp/<env>-key``, which a reboot or tmp cleaner wipes,
leaving a live VM nobody can attach to. They now live in a per-user state
directory. A key still in the legacy ``/tmp`` location keeps working.
"""

from __future__ import annotations

import os

LEGACY_KEY_DIR = "/tmp"


def key_dir() -> str:
    """Per-user directory for workspace SSH keys (``RIG_STATE_DIR`` overrides)."""
    base = os.environ.get("RIG_STATE_DIR")
    if not base:
        state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
        base = os.path.join(state, "rig")
    return os.path.join(base, "keys")


def ssh_key_path(key_name: str) -> str:
    """Path of the private key *key_name*; falls back to a surviving legacy /tmp key."""
    path = os.path.join(key_dir(), key_name)
    legacy = os.path.join(LEGACY_KEY_DIR, key_name)
    if not os.path.exists(path) and os.path.exists(legacy):
        return legacy
    return path


def new_ssh_key_path(key_name: str) -> str:
    """Path for a key about to be generated; creates the private directory."""
    directory = key_dir()
    os.makedirs(directory, mode=0o700, exist_ok=True)
    return os.path.join(directory, key_name)
