"""Tasks tagged ``rig_message`` reach the user without ``-v``."""

import os
import shutil
import subprocess

import pytest

from cli import log as rig_log
from cli.remote_dev import RIG_MESSAGE_MARKER, AnsibleManager, ProjectConfig, rig_callback_plugins_path


def test_rig_callback_plugins_path_ships_rig_message_first():
    own = rig_callback_plugins_path()
    assert os.path.isfile(os.path.join(own, "rig_message.py"))
    assert rig_callback_plugins_path("/other") == own + os.pathsep + "/other"


_PLAYBOOK = (
    "- hosts: all\n"
    "  connection: local\n"
    "  gather_facts: false\n"
    "  vars: {code: ABCD}\n"
    "  tasks:\n"
    "    - name: Enter {{ code }}\\n  at the site\n"
    "      ping:\n"
    "      tags: [rig_message]\n"
    "    - name: Quiet task\n"
    "      ping:\n"
    "    - name: Tagged but skipped\n"
    "      ping:\n"
    "      when: false\n"
    "      tags: [rig_message]\n"
)


def _run_playbook(tmp_path, *extra):
    (tmp_path / "pb.yml").write_text(_PLAYBOOK.replace("\\n", " "))
    env = dict(
        os.environ,
        ANSIBLE_CALLBACK_PLUGINS=rig_callback_plugins_path(),
        ANSIBLE_CALLBACKS_ENABLED="rig_message",
        ANSIBLE_NOCOLOR="1",
    )
    return subprocess.run(
        ["ansible-playbook", "-i", "host1,host2,", str(tmp_path / "pb.yml"), *extra],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
    )


def test_tagged_task_name_is_printed_once_across_hosts(tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    result = _run_playbook(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith(RIG_MESSAGE_MARKER)]
    assert lines == [f"{RIG_MESSAGE_MARKER}Enter ABCD at the site"]


def test_playbook_with_the_tag_runs_under_plain_ansible(tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    (tmp_path / "pb.yml").write_text(_PLAYBOOK)
    result = subprocess.run(
        ["ansible-playbook", "-i", "host1,", str(tmp_path / "pb.yml")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=dict(os.environ, ANSIBLE_NOCOLOR="1"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert RIG_MESSAGE_MARKER not in result.stdout


class _Proc:
    def __init__(self, lines):
        self.stdout = iter(lines)

    def wait(self, timeout=None):
        return 0


def test_stream_shows_tagged_messages_without_verbose_and_redacts_secrets(tmp_path, monkeypatch, capsys):
    rig_log.configure_logging()
    cfg = ProjectConfig(str(tmp_path))
    cfg.init(name="msg", agent_type="opencode")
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
                f"{RIG_MESSAGE_MARKER}Visit the page, token secret-token-value\n",
            ]
        )

    monkeypatch.setattr("cli.remote_dev.subprocess.Popen", popen)
    capsys.readouterr()
    assert manager._run_one_playbook(str(playbook), stream=True) is True
    shown = capsys.readouterr()
    assert "Visit the page, token ***" in shown.err
    assert RIG_MESSAGE_MARKER not in shown.err + shown.out
    assert "secret-token-value" not in shown.err + shown.out
    assert "ok: [remote_vm]" not in shown.err + shown.out
    env = captured["env"]
    assert os.path.isfile(os.path.join(env["ANSIBLE_CALLBACK_PLUGINS"].split(os.pathsep)[0], "rig_message.py"))
    assert "rig_message" in env["ANSIBLE_CALLBACKS_ENABLED"].split(",")


class _Task:
    def __init__(self, uuid, tags, name="Do it"):
        self._uuid = uuid
        self.tags = tags
        self._name = name

    def get_name(self):
        return self._name


class _Result:
    def __init__(self, task, task_name=None):
        self._task = task
        if task_name is not None:
            self.task_name = task_name


def test_callback_prints_tagged_tasks_once_and_ignores_the_rest():
    from cli.ansible_callbacks.rig_message import CallbackModule

    shown = []
    callback = CallbackModule()
    callback._display.display = lambda text, *a, **k: shown.append(text)

    callback.v2_runner_on_ok(_Result(_Task("a", ["rig_message"]), task_name="Open  the\n page"))
    callback.v2_runner_on_ok(_Result(_Task("a", ["rig_message"]), task_name="Open the page"))
    callback.v2_runner_on_ok(_Result(_Task("b", ["other"])))
    callback.v2_runner_on_ok(_Result(_Task("c", None)))
    callback.v2_runner_on_ok(_Result(_Task("d", ["rig_message"], name="Fallback name")))

    assert shown == [f"{RIG_MESSAGE_MARKER}Open the page", f"{RIG_MESSAGE_MARKER}Fallback name"]


class _PauseTask(_Task):
    def __init__(self, uuid, action="ansible.builtin.pause", prompt="Press enter", tags=None, name="Wait"):
        super().__init__(uuid, tags, name)
        self.action = action
        self.args = {"prompt": prompt} if prompt is not None else {"seconds": 5}


def test_callback_shows_pause_prompt_before_the_task_blocks():
    from cli.ansible_callbacks.rig_message import CallbackModule

    shown = []
    callback = CallbackModule()
    callback._display.display = lambda text, *a, **k: shown.append(text)

    callback.v2_playbook_on_task_start(_PauseTask("p", prompt="Log in at\n https://x.test,  then press Enter"), False)
    callback.v2_playbook_on_task_start(_PauseTask("p", prompt="Log in at https://x.test, then press Enter"), False)
    callback.v2_playbook_on_task_start(_PauseTask("q", action="pause", prompt="Second"), False)
    callback.v2_playbook_on_task_start(_PauseTask("r", prompt=None), False)  # timed pause: nothing to answer
    callback.v2_playbook_on_task_start(_PauseTask("s", action="ping", prompt="x"), False)

    assert shown == [
        f"{RIG_MESSAGE_MARKER}Log in at https://x.test, then press Enter",
        f"{RIG_MESSAGE_MARKER}Second",
    ]
    # A tagged pause is not printed a second time when it finishes.
    callback.v2_runner_on_ok(_Result(_PauseTask("p", tags=["rig_message"])))
    assert len(shown) == 2


def test_pause_prompt_reaches_the_user_in_a_real_playbook(tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    (tmp_path / "pb.yml").write_text(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
        "    - pause:\n        prompt: Open the page then press Enter\n"
    )
    env = dict(
        os.environ,
        ANSIBLE_CALLBACK_PLUGINS=rig_callback_plugins_path(),
        ANSIBLE_CALLBACKS_ENABLED="rig_message",
        ANSIBLE_NOCOLOR="1",
    )
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(tmp_path / "pb.yml")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        input="\n",
    )
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith(RIG_MESSAGE_MARKER)]
    assert lines == [f"{RIG_MESSAGE_MARKER}Open the page then press Enter"], result.stdout + result.stderr
