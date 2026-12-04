"""Remember the last handled Environment name per State bucket (ADR 0008)."""

from __future__ import annotations

import os
from typing import Optional


def default_last_env_path() -> str | None:
    """last-env file of the current State bucket, or None outside a Workspace."""
    from cli.local_state import current_scope, scope_dir

    scope = current_scope()
    return scope_dir(scope, "last-env") if scope else None


def remember_last_env(name: str, path: str | None = None) -> None:
    """Persist *name* so later commands can omit it."""
    path = path or default_last_env_path()
    if not name or not path:
        return
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"{name.strip()}\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_last_env(path: str | None = None) -> str | None:
    """Return the last remembered environment name, or None."""
    path = path or default_last_env_path()
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            name = handle.read().strip()
    except OSError:
        return None
    return name or None


def clear_last_env(
    name: str | None = None,
    path: str | None = None,
) -> None:
    """
    Remove the remembered name.

    If *name* is given, only clear when it matches the stored value
    (so destroying another env does not forget the current one).
    """
    path = path or default_last_env_path()
    if not path:
        return
    if name is not None:
        current = read_last_env(path=path)
        if current is None or current != name:
            return
    try:
        os.remove(path)
    except OSError:
        pass


def resolve_env_name(
    *candidates: str | None,
    path: str | None = None,
) -> str | None:
    """First non-empty candidate, else the remembered last env."""
    for value in candidates:
        if value and str(value).strip():
            return str(value).strip()
    return read_last_env(path=path)
