"""``rig_say``: a playbook task's message reaches the user without ``-v``."""

import os
import shutil
import subprocess

import pytest

from cli import log as rig_log
from cli.remote_dev import RIG_SAY_MARKER, AnsibleManager, ProjectConfig, rig_action_plugins_path


def test_rig_action_plugins_path_ships_rig_say_first():
    own = rig_action_plugins_path()
    assert os.path.isfile(os.path.join(own, "rig_say.py"))
    assert rig_action_plugins_path("/other") == own + os.pathsep + "/other"


def test_rig_say_prints_one_marked_line_with_the_default_callback(tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    (tmp_path / "pb.yml").write_text(
        "- hosts: localhost\n"
        "  connection: local\n"
        "  gather_facts: false\n"
        "  vars: {code: ABCD}\n"
        "  tasks:\n"
        "    - name: Show the code\n"
        "      rig_say:\n"
        '        msg: "Enter {{ code }}\\n  at the site"\n'
        "    - name: Missing message\n"
        "      rig_say: {}\n"
        "      ignore_errors: true\n"
    )
    env = dict(os.environ, ANSIBLE_ACTION_PLUGINS=rig_action_plugins_path(), ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(tmp_path / "pb.yml")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith(RIG_SAY_MARKER)]
    assert lines == [f"{RIG_SAY_MARKER}Enter ABCD at the site"]
    assert "rig_say needs a msg" in result.stdout


class _Proc:
    def __init__(self, lines):
        self.stdout = iter(lines)

    def wait(self, timeout=None):
        return 0


def test_stream_shows_rig_say_without_verbose_and_redacts_secrets(tmp_path, monkeypatch, capsys):
    rig_log.configure_logging()
    cfg = ProjectConfig(str(tmp_path))
    cfg.init(name="say", agent_type="opencode")
    manager = AnsibleManager(cfg)
    manager.configure(str(tmp_path))
    manager.setup_inventory("1.2.3.4", "/key")
    manager.extra_vars = {"github_pat": "secret-token-value"}
    playbook = tmp_path / "provision.yml"
    playbook.write_text("- hosts: all\n")
    monkeypatch.setattr("cli.vault_keys.unlock_data_keys", lambda *a, **k: None)
    captured = {}

    def popen(cmd, **kwargs):
        captured["env"] = kwargs.get("env") or {}
        return _Proc(
            [
                "TASK [Install git]\n",
                "ok: [remote_vm]\n",
                f"{RIG_SAY_MARKER}Visit the page, token secret-token-value\n",
            ]
        )

    monkeypatch.setattr("cli.remote_dev.subprocess.Popen", popen)
    capsys.readouterr()
    assert manager._run_one_playbook(str(playbook), stream=True) is True
    shown = capsys.readouterr()
    assert "Visit the page, token ***" in shown.err
    assert RIG_SAY_MARKER not in shown.err + shown.out
    assert "secret-token-value" not in shown.err + shown.out
    assert "ok: [remote_vm]" not in shown.err + shown.out
    assert os.path.isfile(os.path.join(captured["env"]["ANSIBLE_ACTION_PLUGINS"].split(os.pathsep)[0], "rig_say.py"))
