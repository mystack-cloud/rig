"""``rig_message`` tag: show a task's name to the person running rig.

Task output is hidden unless ``-v``, which also prints every ``debug`` result.
Tag any task with ``rig_message`` and this callback prints its name as one
marked line when the task finishes; rig recognises the marker in the playbook
output and shows the text at the default verbosity. The tag is ordinary
Ansible, so the playbook still runs unchanged under plain ``ansible-playbook``.

    - name: Open {{ verification_url }} and enter {{ user_code }}
      some.module: ...
      tags: [rig_message]

A ``pause`` task with a ``prompt`` waits for the person to press Enter, so its
prompt is printed as soon as the task starts (not when it finishes) and rig
shows it the same way. No tag is needed: a prompt nobody can see would just hang.
"""

from __future__ import annotations

from ansible.plugins.callback import CallbackBase

# rig's playbook runner (``cli.remote_dev``) looks for this prefix.
MARKER = "@@rig-message@@ "
TAG = "rig_message"

DOCUMENTATION = """
    name: rig_message
    type: notification
    short_description: show the name of tasks tagged rig_message
    description:
      - Prints one marked line per tagged task, once, when the task succeeds on a host.
      - Prints the prompt of a C(pause) task as soon as it starts, since it then waits for input.
"""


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
        self._shown.add(task._uuid)
        self._display.display(f"{MARKER}{' '.join(str(text).split())}")

    def v2_playbook_on_task_start(self, task, is_conditional):
        # ``pause`` blocks on stdin right away, so its prompt cannot wait for the task to finish.
        if str(getattr(task, "action", "")).rsplit(".", 1)[-1] != "pause":
            return
        prompt = (getattr(task, "args", None) or {}).get("prompt")
        if prompt:
            self._show(task, prompt)

    def v2_runner_on_ok(self, result):
        task = result._task
        if TAG in (task.tags or []):
            self._show(task, getattr(result, "task_name", None) or task.get_name())
