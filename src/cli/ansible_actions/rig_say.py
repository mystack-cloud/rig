"""``rig_say``: show one message to the person running rig.

``debug`` prints every host result as JSON and only appears with ``-v``. This
action prints a single marked line instead; rig recognises the marker in the
playbook output and shows the text at the default verbosity.

    - rig_say:
        msg: "Open https://example.com/device and enter the code {{ code }}"
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

# rig's playbook runner (``cli.remote_dev``) looks for this prefix.
MARKER = "@@rig-say@@ "


class ActionModule(ActionBase):
    TRANSFERS_FILES = False
    _VALID_ARGS = frozenset(("msg",))

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        msg = self._task.args.get("msg")
        if msg is None:
            return {**result, "failed": True, "msg": "rig_say needs a msg"}
        text = " ".join(str(msg).split())
        self._display.display(f"{MARKER}{text}")
        return {**result, "changed": False}
