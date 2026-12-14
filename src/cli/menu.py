"""Arrow-key menus for rig's selection dialogs.

Up/Down (or j/k) move, Space picks (single choice) or toggles (multiple
choice), Enter confirms, Ctrl-C aborts. Built on ``questionary``
(prompt_toolkit), which draws on the terminal only: no network, no subprocess.

Menus need a real terminal. ``interactive()`` says whether one is attached;
callers keep their text prompt as the fallback for pipes, CI and tests.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Any

# (value, label): the value is returned, the label is shown.
Option = tuple[Any, str]


def interactive() -> bool:
    """True when stdin and stdout are a terminal that can draw a menu."""
    if os.environ.get("TERM", "") == "dumb":
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _choices(options: Sequence[Option], checked: Sequence[Any] = ()):
    import questionary

    return [questionary.Choice(title=label, value=value, checked=value in checked) for value, label in options]


def select_one(message: str, options: Sequence[Option], default: Any = None) -> Any:
    """Single choice. Returns the chosen value; raises KeyboardInterrupt on Ctrl-C."""
    import questionary
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.key_binding.key_processor import KeyPress
    from prompt_toolkit.keys import Keys

    choices = _choices(options)
    pointed = next((c for c in choices if c.value == default), None)
    question = questionary.select(
        message,
        choices=choices,
        default=pointed,
        use_arrow_keys=True,
        use_jk_keys=True,
        use_search_filter=False,
        instruction="(Up/Down to move, Space or Enter to choose)",
    )
    extra = KeyBindings()

    @extra.add(" ", eager=True)
    def _space_picks(event):
        # Space does what Enter does.
        event.app.key_processor.feed(KeyPress(Keys.ControlM, "\r"), first=True)

    from prompt_toolkit.key_binding import merge_key_bindings

    existing = question.application.key_bindings
    question.application.key_bindings = merge_key_bindings([existing, extra] if existing else [extra])
    return question.unsafe_ask()


def select_many(message: str, options: Sequence[Option], defaults: Sequence[Any] = ()) -> list[Any]:
    """Multiple choice, at least one. Returns the chosen values in list order."""
    import questionary

    chosen = questionary.checkbox(
        message,
        choices=_choices(options, defaults),
        instruction="(Up/Down to move, Space to toggle, Enter to confirm)",
        validate=lambda picked: bool(picked) or "Pick at least one (Space toggles)",
    ).unsafe_ask()
    return list(chosen)
