"""Where a machine caches an Environment's Local key (ADR 0008).

The authoritative copy is encrypted in the State bucket; this is the
decrypted cache that ssh and Ansible read.
"""

from __future__ import annotations

import os

from cli.local_state import UNSCOPED, ensure_private_dir, safe_segment, scope_dir


def key_dir(scope: str | None) -> str:
    return scope_dir(scope or UNSCOPED, "keys")


def ssh_key_path(scope: str | None, key_name: str) -> str:
    """Cache path of the Local key *key_name* for State bucket *scope*."""
    return os.path.join(key_dir(scope), safe_segment(key_name))


def new_ssh_key_path(scope: str | None, key_name: str) -> str:
    """Cache path for a key about to be written; creates the private directory."""
    ensure_private_dir(key_dir(scope))
    return ssh_key_path(scope, key_name)
