"""Tests for rig_* Ansible variables injected into playbooks."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from cli.remote_dev import (
    AnsibleManager,
    ProjectConfig,
    RemoteDevEnvironment,
    build_rig_ansible_vars,
)
from cli.ssh_keys import new_ssh_key_path  # noqa: E402


def test_build_rig_ansible_vars_includes_core_fields(tmp_path):
    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="estasify", agent_type="opencode")
    cfg.set("host.server_type", "cax21")
    cfg.set("host.availability_zone", "hel1")
    cfg.save(write_vars=False)
    cfg.load()

    env = RemoteDevEnvironment(
        name="dev-abc123",
        config=cfg.config,
    )
    env.vm_ip = "203.0.113.10"
    env.vm_id = 42
    env.boot_source = "provision"

    vars_out = build_rig_ansible_vars(env, cfg, action="create")
    assert vars_out["rig_env_name"] == "dev-abc123"
    assert vars_out["rig_workspace_name"] == "estasify"
    assert vars_out["rig_cloud_provider"] == "hetzner"
    assert vars_out["rig_vm_type"] == "cax21"
    assert vars_out["rig_availability_zone"] == "hel1"
    assert vars_out["rig_vm_ip"] == "203.0.113.10"
    assert vars_out["rig_vm_id"] == "42"
    assert vars_out["rig_agent_type"] == "opencode"
    assert vars_out["rig_workspace_root"] == "/workspace"
    assert os.path.isfile(os.path.join(vars_out["rig_assets_dir"], "tmux.conf"))  # live-agent assets for authorize
    assert vars_out["rig_action"] == "create"
    assert vars_out["rig_boot_source"] == "provision"
    assert vars_out["rig_project_dir"] == str(tmp_path)
    assert all(key.startswith("rig_") for key in vars_out)


def test_run_one_playbook_injects_rig_vars_as_json(tmp_path):
    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="ws", agent_type="opencode")
    (tmp_path / "inventory.yml").write_text("all: {}\n")

    manager = AnsibleManager(cfg)
    manager.configure(str(tmp_path))
    manager.inventory_path = str(tmp_path / "inventory.yml")
    manager.rig_vars = {
        "rig_env_name": "dev-x",
        "rig_workspace_name": "ws",
        "rig_repos": [{"name": "app", "url": "https://example.com/app.git"}],
    }

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return MagicMock(returncode=0, stdout="PLAY RECAP", stderr="")

    with patch("cli.remote_dev.subprocess.run", side_effect=fake_run):
        assert manager._run_one_playbook(
            str(tmp_path / ".rig" / "materialize.yml"),
            stream=False,
        )

    assert "cmd" in captured
    # Find the JSON -e payload after @vars.yml
    e_payloads = []
    cmd = captured["cmd"]
    for index, part in enumerate(cmd):
        if part == "-e" and index + 1 < len(cmd):
            e_payloads.append(cmd[index + 1])
    json_payloads = [p for p in e_payloads if p.startswith("{")]
    assert json_payloads
    loaded = json.loads(json_payloads[-1])
    assert loaded["rig_env_name"] == "dev-x"
    assert loaded["rig_workspace_name"] == "ws"
    assert loaded["rig_repos"][0]["name"] == "app"

    with patch("cli.remote_dev.subprocess.run", side_effect=fake_run):
        assert manager._run_one_playbook(
            str(tmp_path / ".rig" / "materialize.yml"),
            stream=False,
            ansible_args=["--tags", "git,deps"],
        )
    assert captured["cmd"][captured["cmd"].index("--tags") + 1] == "git,deps"


def test_apply_playbooks_sets_rig_vars(tmp_path):
    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="ws", agent_type="opencode")

    env = RemoteDevEnvironment(name="dev-apply")
    env.vm_ip = "203.0.113.20"
    env.ssh_key_name = "dev-apply-key"
    with open(new_ssh_key_path(env._key_scope(), "dev-apply-key"), "w", encoding="utf-8") as handle:
        handle.write("key\n")

    seen = {}

    def fake_run(self, playbook_path, extra_vars=None, vault_password=None, stream=False):
        seen["rig_vars"] = dict(self.rig_vars or {})
        return True

    try:
        with (
            patch.object(AnsibleManager, "setup_bootstrap", return_value=True),
            patch.object(AnsibleManager, "_run_one_playbook", fake_run),
        ):
            assert env.apply_playbooks(
                project_dir=str(tmp_path),
                playbooks=("materialize",),
                action="apply",
                stream=False,
            )
    finally:
        try:
            os.remove(new_ssh_key_path(env._key_scope(), "dev-apply-key"))
        except OSError:
            pass

    assert seen["rig_vars"]["rig_env_name"] == "dev-apply"
    assert seen["rig_vars"]["rig_action"] == "apply"
    assert seen["rig_vars"]["rig_workspace_name"] == "ws"


def _run_and_capture_env(tmp_path, monkeypatch, **env):
    for key in ("ANSIBLE_TIMEOUT", "ANSIBLE_SSH_RETRIES"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="ws", agent_type="opencode")
    (tmp_path / "inventory.yml").write_text("all: {}\n")
    manager = AnsibleManager(cfg)
    manager.configure(str(tmp_path))
    manager.inventory_path = str(tmp_path / "inventory.yml")
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["env"] = kwargs.get("env") or {}
        return MagicMock(returncode=0, stdout="PLAY RECAP", stderr="")

    with patch("cli.remote_dev.subprocess.run", side_effect=fake_run):
        assert manager._run_one_playbook(str(tmp_path / ".rig" / "authorize.yml"), stream=False)
    return seen["env"]


def test_playbooks_tolerate_a_slow_ssh_banner_on_a_fresh_vm(tmp_path, monkeypatch):
    env = _run_and_capture_env(tmp_path, monkeypatch)
    assert env["ANSIBLE_TIMEOUT"] == "60"  # connect/banner timeout, default is 10
    assert env["ANSIBLE_SSH_RETRIES"] == "3"


def test_user_set_ansible_ssh_settings_are_not_overridden(tmp_path, monkeypatch):
    env = _run_and_capture_env(tmp_path, monkeypatch, ANSIBLE_TIMEOUT="15", ANSIBLE_SSH_RETRIES="0")
    assert env["ANSIBLE_TIMEOUT"] == "15"
    assert env["ANSIBLE_SSH_RETRIES"] == "0"
