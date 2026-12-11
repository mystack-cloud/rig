"""``debug`` (verbosity 0) and ``pause`` messages reach the user without ``-v``."""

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
    "    - debug:\n"
    "        msg: |\n"
    "          Enter {{ code }}\n"
    "          at the site\n"
    "        verbosity: 0\n"
    "    - debug:\n"
    "        msg: Quiet, verbosity not written out\n"
    "    - debug:\n"
    "        msg: Skipped\n"
    "        verbosity: 0\n"
    "      when: false\n"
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


def test_debug_message_is_printed_once_across_hosts(tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    result = _run_playbook(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith(RIG_MESSAGE_MARKER)]
    assert lines == [f"{RIG_MESSAGE_MARKER}Enter ABCD", f"{RIG_MESSAGE_MARKER}at the site"]


def test_playbook_runs_under_plain_ansible(tmp_path):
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


def test_stream_shows_messages_without_verbose_and_redacts_secrets(tmp_path, monkeypatch, capsys):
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
    def __init__(self, uuid, action="debug", args=None):
        self._uuid = uuid
        self.action = action
        self.args = args or {}


class _Result:
    def __init__(self, task, msg=None):
        self._task = task
        self._result = {"msg": msg} if msg is not None else {}


def _callback():
    from cli.ansible_callbacks.rig_message import CallbackModule

    shown = []
    callback = CallbackModule()
    callback._display.display = lambda text, *a, **k: shown.append(text)
    return callback, shown


def test_callback_shows_debug_only_with_explicit_verbosity_zero_and_once():
    callback, shown = _callback()
    zero = {"verbosity": 0}

    callback.v2_runner_on_ok(_Result(_Task("a", args=zero), "Open  the\n page"))
    callback.v2_runner_on_ok(_Result(_Task("a", args=zero), "Open the page"))  # second host
    callback.v2_runner_on_ok(_Result(_Task("b", "ansible.builtin.debug", {"verbosity": "0"}), ["one", "two"]))
    callback.v2_runner_on_ok(_Result(_Task("c", args={}), "hidden: verbosity not written out"))
    callback.v2_runner_on_ok(_Result(_Task("d", args={"verbosity": 1}), "hidden: needs -v"))
    callback.v2_runner_on_ok(_Result(_Task("e", args={"verbosity": "x"}), "hidden: not a number"))
    callback.v2_runner_on_ok(_Result(_Task("f", "ping", zero), "hidden: not debug"))
    callback.v2_runner_on_ok(_Result(_Task("g", args=zero)))  # debug with var=, no msg
    callback.v2_runner_on_ok(_Result(_Task("h", args=zero), "  \n "))

    assert shown == [f"{RIG_MESSAGE_MARKER}{t}" for t in ("Open the", "page", "one", "two")]


def test_callback_shows_pause_prompt_before_the_task_blocks():
    callback, shown = _callback()

    callback.v2_playbook_on_task_start(
        _Task("p", "ansible.builtin.pause", {"prompt": "Log in at\n https://x.test"}), False
    )
    callback.v2_playbook_on_task_start(
        _Task("p", "ansible.builtin.pause", {"prompt": "Log in at https://x.test"}), False
    )
    callback.v2_playbook_on_task_start(_Task("q", "pause", {"prompt": "Second"}), False)
    callback.v2_playbook_on_task_start(_Task("r", "pause", {"seconds": 5}), False)  # timed: nothing to answer
    callback.v2_playbook_on_task_start(_Task("r2", "pause", {"minutes": 1}), False)
    callback.v2_playbook_on_task_start(_Task("s", "ping", {"prompt": "x"}), False)
    callback.v2_playbook_on_task_start(
        _Task("t", "debug", {"msg": "m", "verbosity": 0}), False
    )  # shown on ok, not start

    assert shown == [
        f"{RIG_MESSAGE_MARKER}Log in at",
        f"{RIG_MESSAGE_MARKER}https://x.test",
        f"{RIG_MESSAGE_MARKER}Second",
    ]


def test_bare_pause_shows_its_task_name_or_a_default():
    callback, shown = _callback()
    named = _Task("n", "pause", {})
    named.name = "Check the page, then continue"
    callback.v2_playbook_on_task_start(named, False)
    callback.v2_playbook_on_task_start(_Task("u", "ansible.builtin.pause", {}), False)

    assert shown == [
        f"{RIG_MESSAGE_MARKER}Check the page, then continue",
        f"{RIG_MESSAGE_MARKER}Press Enter to continue",
    ]


def test_bare_pause_name_is_templated_in_a_real_playbook(tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    (tmp_path / "pb.yml").write_text(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n  vars: {code: ABCD}\n  tasks:\n"
        "    - name: Enter {{ code }} then continue\n      pause:\n"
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
    assert lines == [f"{RIG_MESSAGE_MARKER}Enter ABCD then continue"], result.stdout + result.stderr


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
