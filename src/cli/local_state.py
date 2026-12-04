"""Per-user local state, scoped by State bucket (ADR 0008).

Everything rig remembers on a developer's machine lives under one directory
per State bucket, so Workspaces (and Profiles) that happen to reuse an
Environment name never share files::

    ~/.local/state/rig/<bucket>/keys/<env>-key
    ~/.local/state/rig/<bucket>/last-env
    ~/.local/state/rig/<bucket>/targets/<env>
    ~/.local/state/rig/<bucket>/sessions/<env>
"""

from __future__ import annotations

import os
import re

UNSCOPED = "unscoped"


def state_root() -> str:
    """Per-user state directory (``RIG_STATE_DIR`` overrides)."""
    base = os.environ.get("RIG_STATE_DIR")
    if base:
        return base
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(state, "rig")


def safe_segment(value: str) -> str:
    """A single path segment derived from *value* (never empty, never ``..``)."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (value or "").strip()).strip("-._")
    return cleaned or "env"


def current_scope(workspace_dir: str | None = None, profile: str | None = None) -> str | None:
    """State bucket of the current Workspace and Profile, or None when unconfigured."""
    bucket = os.environ.get("STATE_BUCKET")
    if bucket:
        return bucket
    from cli.config import DEFAULT_PROFILE, RigConfig
    from cli.state_bucket import find_workspace_dir, read_state_bucket

    try:
        return read_state_bucket(
            workspace_dir or find_workspace_dir(),
            profile or RigConfig().profile or DEFAULT_PROFILE,
        )
    except Exception:
        return None


def scope_dir(scope: str, *parts: str, root: str | None = None) -> str:
    """Directory (or file path) inside *scope*'s state."""
    return os.path.join(root or state_root(), safe_segment(scope), *parts)


def ensure_private_dir(path: str) -> str:
    """Create *path* (and parents) readable by the owner only."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path
