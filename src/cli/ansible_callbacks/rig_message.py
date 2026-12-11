"""Messages: text a playbook shows the person running rig.

Task output is hidden unless ``-v``, which also prints every ``debug`` result.
Two kinds of task are shown at the default verbosity, as marked lines that rig
recognises in the playbook output:

    - debug:                  # shown when it runs; ``verbosity: 0`` must be explicit
        msg: Open {{ verification_url }} and enter {{ user_code }}
        verbosity: 0

    - pause:                  # shown as soon as it starts, then waits for Enter
        prompt: Approve the device in your browser, then press Enter

A ``pause`` with neither ``prompt`` nor ``seconds``/``minutes`` also waits for
Enter, so its task name is shown instead. Timed pauses release on their own and
stay quiet. Both are ordinary Ansible, so the playbook runs unchanged under plain
``ansible-playbook``. Requiring ``verbosity: 0`` keeps existing ``debug`` tasks,
which may dump values, hidden.
"""

from __future__ import annotations

from ansible.plugins.callback import CallbackBase

# rig's playbook runner (``cli.remote_dev``) looks for this prefix.
MARKER = "@@rig-message@@ "

DOCUMENTATION = """
    name: rig_message
    type: notification
    short_description: show debug and pause messages to the person running rig
    description:
      - Prints the msg of a C(debug) task that sets C(verbosity) to 0, once, when it succeeds.
      - Prints the prompt of a C(pause) task as soon as it starts, since it then waits for input.
      - A C(pause) with no prompt and no seconds or minutes prints its task name, or a default line.
"""


def _action(task) -> str:
    return str(getattr(task, "action", "")).rsplit(".", 1)[-1]


def _explicit_verbosity_zero(task) -> bool:
    value = (getattr(task, "args", None) or {}).get("verbosity")
    try:
        return value is not None and int(value) == 0
    except (TypeError, ValueError):
        return False


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "notification"
    CALLBACK_NAME = "rig_message"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._shown: set[str] = set()

    def _show(self, task, text):
        if task._uuid in self._shown:
            return
        if isinstance(text, (list, tuple)):
            text = "\n".join(str(item) for item in text)
        lines = [" ".join(line.split()) for line in str(text).splitlines()]
        lines = [line for line in lines if line]
        if not lines:
            return
        self._shown.add(task._uuid)
        for line in lines:
            self._display.display(f"{MARKER}{line}")

    def v2_playbook_on_task_start(self, task, is_conditional):
        # ``pause`` blocks on stdin right away, so its prompt cannot wait for the task to finish.
        if _action(task) != "pause":
            return
        args = getattr(task, "args", None) or {}
        if args.get("prompt"):
            self._show(task, args["prompt"])
        elif not (args.get("seconds") or args.get("minutes")):
            # A bare pause waits for Enter with nothing on screen; the task name says why.
            self._show(task, getattr(task, "name", None) or "Press Enter to continue")

    def v2_runner_on_ok(self, result):
        task = result._task
        if _action(task) == "debug" and _explicit_verbosity_zero(task):
            msg = (getattr(result, "_result", None) or {}).get("msg")
            if msg:
                self._show(task, msg)
