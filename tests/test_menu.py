"""Arrow-key menus: terminal detection, fallbacks to the text prompts, and the Environment picker."""

import os
import pty
import select
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

from cli import menu
from cli.agents import prompt_coding_agent, prompt_coding_agents, prompt_default_agent
from cli.devcontainers import DevTarget, choose_target
from cli.main import _env_name_or_pick
from cli.remote_dev import prompt_default_editor, prompt_editor, prompt_editors


class TestInteractive:
    def test_false_without_a_terminal(self):
        assert menu.interactive() is False  # pytest captures stdio

    def test_false_for_a_dumb_terminal(self, monkeypatch):
        monkeypatch.setenv("TERM", "dumb")
        assert menu.interactive() is False

    def test_true_when_both_ends_are_a_terminal(self, monkeypatch):
        monkeypatch.setenv("TERM", "xterm")
        for stream in ("stdin", "stdout"):
            fake = type("T", (), {"isatty": lambda self: True})()
            monkeypatch.setattr(sys, stream, fake)
        assert menu.interactive() is True

    def test_false_when_a_stream_is_closed(self, monkeypatch):
        class Closed:
            def isatty(self):
                raise ValueError("I/O operation on closed file")

        monkeypatch.setattr(sys, "stdin", Closed())
        assert menu.interactive() is False


@pytest.fixture
def on_terminal():
    with patch("cli.menu.interactive", return_value=True):
        yield


class TestDialogsUseTheMenuOnATerminal:
    def test_coding_agent_single(self, on_terminal):
        with patch("cli.menu.select_one", return_value="claude") as pick:
            assert prompt_coding_agent(default="opencode") == "claude"
        assert pick.call_args.kwargs["default"] == "opencode"
        assert [value for value, _ in pick.call_args.args[1]] == ["opencode", "claude", "cursor"]

    def test_coding_agents_multi(self, on_terminal):
        with patch("cli.menu.select_many", return_value=["claude", "cursor"]) as pick:
            assert prompt_coding_agents(default="claude") == ["claude", "cursor"]
        assert pick.call_args.kwargs["defaults"] == ["claude"]

    def test_default_agent_lists_only_the_selected_ones(self, on_terminal):
        with patch("cli.menu.select_one", return_value="cursor") as pick:
            assert prompt_default_agent(["claude", "cursor"], default="claude") == "cursor"
        assert [value for value, _ in pick.call_args.args[1]] == ["claude", "cursor"]

    def test_default_agent_with_one_selected_asks_nothing(self, on_terminal):
        with patch("cli.menu.select_one") as pick:
            assert prompt_default_agent(["claude"]) == "claude"
        pick.assert_not_called()

    def test_editors(self, on_terminal):
        with patch("cli.menu.select_one", return_value="cursor"):
            assert prompt_editor() == "cursor"
        with patch("cli.menu.select_many", return_value=["code", "cursor"]):
            assert prompt_editors() == ["code", "cursor"]
        with patch("cli.menu.select_one", return_value="cursor") as pick:
            assert prompt_default_editor(["code", "cursor"], default="code") == "cursor"
        assert pick.call_args.kwargs["default"] == "code"

    def test_dev_container_target(self, on_terminal):
        a, b = DevTarget("api", "a.json"), DevTarget("web", "b.json")
        with patch("cli.menu.select_one", return_value=b) as pick:
            assert choose_target([a, b], a, None, False, True) is b
        assert pick.call_args.kwargs["default"] == a  # the remembered target is pre-selected


class TestTextPromptsStayWhenNoTerminalOrInjectedInput:
    def test_injected_input_never_opens_a_menu(self, on_terminal):
        with patch("cli.menu.select_one") as one, patch("cli.menu.select_many") as many:
            assert prompt_coding_agent(input_fn=lambda _: "cursor") == "cursor"
            assert prompt_coding_agents(input_fn=lambda _: "claude") == ["claude"]
            assert prompt_editor(input_fn=lambda _: "code") == "code"
            a, b = DevTarget("api", "a.json"), DevTarget("web", "b.json")
            assert choose_target([a, b], None, None, False, True, input_fn=lambda _: "2") is b
        one.assert_not_called()
        many.assert_not_called()

    def test_no_terminal_means_text_prompt(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _="": "claude")
        assert prompt_coding_agent() == "claude"


class TestEnvironmentPicker:
    def _setup(self, monkeypatch, *, last, interactive=True, choices=()):
        monkeypatch.setattr("cli.main.resolve_env_name", lambda *c: next((x for x in c if x), last))
        monkeypatch.setattr("cli.main.menu.interactive", lambda: interactive)
        monkeypatch.setattr("cli.main._environment_choices", lambda: list(choices))

    def test_an_explicit_name_wins_without_listing(self, monkeypatch):
        self._setup(monkeypatch, last="old")
        monkeypatch.setattr("cli.main._environment_choices", lambda: pytest.fail("must not list"))
        assert _env_name_or_pick("given") == "given"

    def test_several_environments_open_the_menu_with_the_last_one_selected(self, monkeypatch):
        self._setup(monkeypatch, last="b", choices=[("a", "running"), ("b", "off")])
        with patch("cli.menu.select_one", return_value="a") as pick:
            assert _env_name_or_pick(None, None) == "a"
        assert pick.call_args.kwargs["default"] == "b"
        assert pick.call_args.args[1] == [("a", "a (running)"), ("b", "b (off)")]

    def test_a_forgotten_last_environment_selects_nothing(self, monkeypatch):
        self._setup(monkeypatch, last="gone", choices=[("a", ""), ("b", "")])
        with patch("cli.menu.select_one", return_value="b") as pick:
            _env_name_or_pick()
        assert pick.call_args.kwargs["default"] is None
        assert pick.call_args.args[1] == [("a", "a"), ("b", "b")]

    def test_one_environment_is_used_without_asking(self, monkeypatch):
        self._setup(monkeypatch, last=None, choices=[("only", "running")])
        with patch("cli.menu.select_one") as pick:
            assert _env_name_or_pick() == "only"
        pick.assert_not_called()

    def test_no_environments_or_listing_failure_falls_back_to_last(self, monkeypatch):
        self._setup(monkeypatch, last="old", choices=[])
        assert _env_name_or_pick() == "old"

    def test_no_terminal_uses_last_and_never_lists(self, monkeypatch):
        self._setup(monkeypatch, last="old", interactive=False)
        monkeypatch.setattr("cli.main._environment_choices", lambda: pytest.fail("must not list"))
        assert _env_name_or_pick() == "old"


def test_environment_choices_lists_names_and_survives_errors(monkeypatch):
    from cli import main

    class Env:
        def __init__(self, storage_manager=None):
            pass

        def list_environments(self):
            return [{"name": "a", "status": "running"}, {"status": "x"}, {"name": "b"}]

    monkeypatch.setattr(main, "RemoteDevEnvironment", Env)
    monkeypatch.setattr(main, "StorageManager", lambda: (_ for _ in ()).throw(ValueError("no storage")))
    assert main._environment_choices() == [("a", "running"), ("b", "")]

    class Broken(Env):
        def list_environments(self):
            raise RuntimeError("api down")

    monkeypatch.setattr(main, "RemoteDevEnvironment", Broken)
    assert main._environment_choices() == []


def test_delete_without_a_name_deletes_the_picked_environment(monkeypatch):
    from unittest.mock import MagicMock

    from cli.main import main

    monkeypatch.setenv("HETZNER_CLOUD_API_TOKEN", "tok")
    monkeypatch.setattr("cli.main.menu.interactive", lambda: True)
    monkeypatch.setattr("cli.main._environment_choices", lambda: [("one", "running"), ("two", "running")])
    with (
        patch("cli.main._load_credentials"),
        patch("cli.main.StorageManager", side_effect=ValueError("no storage")),
        patch("cli.menu.select_one", return_value="two") as pick,
        patch("cli.main.RemoteDevEnvironment") as env_cls,
        patch("cli.main.clear_last_env"),
        patch("cli.main.clear_last_session"),
    ):
        inst = MagicMock()
        env_cls.return_value = inst
        assert main(["delete"]) == 0
    assert pick.call_args.args[0] == "Which Environment to delete?"
    assert env_cls.call_args.kwargs["name"] == "two"
    inst.cleanup.assert_called_once()


def _drive(mode, *chunks):
    """Run a real menu in a pseudo-terminal, send key chunks, return the RESULT line."""
    code = (
        "from cli import menu\n"
        "o=[('a','Alpha'),('b','Beta'),('c','Gamma')]\n"
        f"r = menu.select_one('Pick', o, default='a') if '{mode}'=='one' else menu.select_many('Pick', o, defaults=['a'])\n"
        "print('RESULT', r)\n"
    )
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["TERM"] = "xterm"
        os.execvp(sys.executable, [sys.executable, "-c", code])
    time.sleep(2)
    for chunk in chunks:
        os.write(fd, chunk)
        time.sleep(0.4)
    out = b""
    deadline = time.time() + 5
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.5)
        if ready:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            out += data
    os.waitpid(pid, 0)
    return [ln for ln in out.decode(errors="ignore").splitlines() if "RESULT" in ln]


DOWN, UP, SPACE, ENTER = b"\x1b[B", b"\x1b[A", b" ", b"\r"


@pytest.mark.skipif(os.name != "posix", reason="needs a pty")
class TestRealTerminal:
    def test_arrows_move_and_space_picks(self):
        assert _drive("one", DOWN, DOWN, SPACE)[-1].endswith("RESULT c")

    def test_enter_picks_too_and_default_is_preselected(self):
        assert _drive("one", ENTER)[-1].endswith("RESULT a")

    def test_space_toggles_in_a_multi_menu(self):
        assert _drive("many", DOWN, SPACE, DOWN, SPACE, ENTER)[-1].endswith("RESULT ['a', 'b', 'c']")
        assert _drive("many", SPACE, DOWN, SPACE, ENTER)[-1].endswith("RESULT ['b']")


class TestKeysInProcess:
    """The same keystrokes through prompt_toolkit's pipe input, so coverage sees the menu code."""

    OPTIONS = [("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")]

    def _run(self, keys, fn, *args, **kwargs):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            pipe.send_text(keys)
            return fn(*args, **kwargs)

    def test_single_space_picks_the_pointed_option(self):
        assert self._run("\x1b[B ", menu.select_one, "Pick", self.OPTIONS, default="a") == "b"

    def test_single_enter_keeps_the_default(self):
        assert self._run("\r", menu.select_one, "Pick", self.OPTIONS, default="c") == "c"

    def test_multi_space_toggles_and_enter_confirms(self):
        assert self._run("\x1b[B \r", menu.select_many, "Pick", self.OPTIONS, defaults=["a"]) == ["a", "b"]

    def test_multi_refuses_an_empty_choice_until_one_is_picked(self):
        # Enter with nothing ticked is rejected; Space then Enter succeeds.
        assert self._run("\r \r", menu.select_many, "Pick", self.OPTIONS) == ["a"]

    def test_ctrl_c_aborts(self):
        with pytest.raises(KeyboardInterrupt):
            self._run("\x03", menu.select_one, "Pick", self.OPTIONS)


class TestProjectSelection:
    PROJECTS = [
        {"name": "api", "path": "/w/api", "url": "https://x/api.git"},
        {"name": "web", "path": "/w/web", "url": ""},
    ]

    def test_menu_preselects_the_current_project(self, on_terminal):
        from cli.remote_dev import _select_projects

        with patch("cli.menu.select_many", return_value=[1]) as pick:
            assert _select_projects(self.PROJECTS, "/w/web") == [self.PROJECTS[1]]
        assert pick.call_args.kwargs["defaults"] == [1]
        assert pick.call_args.args[1] == [(0, "api — https://x/api.git"), (1, "web (current)")]

    def test_menu_preselects_everything_without_a_current_project(self, on_terminal):
        from cli.remote_dev import _select_projects

        with patch("cli.menu.select_many", return_value=[0, 1]) as pick:
            assert _select_projects(self.PROJECTS, None) == self.PROJECTS
        assert pick.call_args.kwargs["defaults"] == [0, 1]

    def test_text_prompt_when_input_is_injected(self, on_terminal, capsys):
        from cli.remote_dev import _select_projects

        with patch("cli.menu.select_many") as pick:
            assert _select_projects(self.PROJECTS, None, input_fn=lambda _: "2") == [self.PROJECTS[1]]
        pick.assert_not_called()
        assert "1. api" in capsys.readouterr().out
