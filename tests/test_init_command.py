"""CLI coverage for interactive environment initialization."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from cli.main import main

sys.path.insert(0, os.path.dirname(__file__))
from _roles import role_text  # noqa: E402

from cli.remote_dev import (
    ProjectConfig,
    Workspace,
    _VarsLoader,
    derive_config_vars,
    discover_git_projects,
    interactive_env_init,
    resolve_init_context,
)

_MASTER = "test-master-key"


@pytest.fixture(autouse=True)
def _hetzner_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HETZNER_CLOUD_API_TOKEN", "test-token")
    monkeypatch.setenv("HETZNER_S3_ACCESS_KEY", "test-access")
    monkeypatch.setenv("HETZNER_S3_SECRET_KEY", "test-secret")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://fsn1.your-objectstorage.com")
    monkeypatch.delenv("RIG_GITHUB_PAT", raising=False)
    monkeypatch.delenv("RIG_CODING_AGENT_API_KEY", raising=False)
    monkeypatch.delenv("RIG_OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("RIG_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("RIG_CURSOR_API_KEY", raising=False)
    monkeypatch.delenv("RIG_IDENTITY", raising=False)
    # Isolate ~/.rig/config identity writes (tmp data keys: tests/conftest.py).
    monkeypatch.setenv("RIG_CONFIG", str(tmp_path / "home-rig-config"))


def _answers(*items):
    """Input answers with leading identity prompt (Enter = OS default)."""
    return iter(("", *items))


def _personal_vars_text(project: Path) -> str:
    matches = sorted((project / ".rig").glob("vars.*.yml"))
    assert matches, f"no identity vars under {project / '.rig'}"
    return matches[0].read_text()


def _secrets(*items):
    """Secret answers: master key + confirm, then optional PAT/agent secrets."""
    it = iter((_MASTER, _MASTER, *items))
    return lambda _prompt: next(it, "")


def _derived(project_dir) -> dict:
    """Vars the project exposes after load (rig.yml-derived keys included)."""
    project = ProjectConfig(str(project_dir))
    assert project.load()
    return project.vars_config


def _git_init(path, remote=None):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    (path / "README.md").write_text("test\n")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    if remote:
        subprocess.run(
            ["git", "remote", "add", "origin", remote],
            cwd=path,
            check=True,
            capture_output=True,
        )


def test_resolve_context_from_git_repo_offers_siblings(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    web = root / "web"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(web, "https://github.com/org/web.git")

    context = resolve_init_context(str(api))
    assert context["root"] == str(api)
    assert context["in_git_repo"] is True
    assert context["current"] == str(api)
    names = {project["name"] for project in context["projects"]}
    assert names == {"api", "web"}


def test_resolve_context_from_git_subfolder_keeps_cwd_as_root(tmp_path):
    monorepo = tmp_path / "monorepo"
    apps_web = monorepo / "apps" / "web"
    apps_web.mkdir(parents=True)
    _git_init(monorepo, "https://github.com/org/monorepo.git")

    context = resolve_init_context(str(apps_web))
    assert context["root"] == str(apps_web)
    assert context["in_git_repo"] is True
    assert context["current"] == str(monorepo)
    assert {project["name"] for project in context["projects"]} == {"monorepo"}


def test_interactive_init_in_git_subfolder_writes_locally(tmp_path):
    monorepo = tmp_path / "monorepo"
    apps_web = monorepo / "apps" / "web"
    apps_web.mkdir(parents=True)
    _git_init(monorepo, "https://github.com/org/monorepo.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("", "web", "", "")  # current repo, name, agent, editor
    assert interactive_env_init(
        str(apps_web),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    assert (apps_web / "rig.yml").is_file()
    assert (apps_web / ".rig" / "materialize.yml").is_file()
    assert not (monorepo / "rig.yml").exists()
    assert not (monorepo / ".rig").exists()
    manifest = yaml.safe_load((apps_web / "rig.yml").read_text())
    assert manifest["name"] == "web"
    assert [repo["name"] for repo in manifest["repos"]] == ["monorepo"]
    assert manifest["repos"][0]["path"] == "../.."


def test_discover_projects_in_parent_folder(tmp_path):
    root = tmp_path / "materialize"
    _git_init(root / "alpha", "https://github.com/org/alpha.git")
    _git_init(root / "beta")
    (root / "notes.txt").write_text("ignore me\n")

    projects = discover_git_projects(str(root))
    assert [project["name"] for project in projects] == ["alpha", "beta"]
    assert projects[0]["url"] == "https://github.com/org/alpha.git"
    assert "url" not in projects[1]


def test_interactive_init_selects_projects(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    rig = root / "rig"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "rig", "", "")  # agent, editor defaults
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),  # skip PAT
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    # Config belongs in the current git project so it can be committed.
    assert not (root / "rig.yml").exists()
    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["kind"] == "workspace"
    assert manifest["name"] == "rig"
    assert manifest["host"]["provider"] == "hetzner"
    assert manifest["host"]["type"] == "vm"
    assert manifest["host"]["server_type"] == "cax11"
    assert manifest["host"]["availability_zone"] == "hel1"
    assert "vm" not in manifest
    assert {repo["name"] for repo in manifest["repos"]} == {"api", "rig"}
    api_entry = next(repo for repo in manifest["repos"] if repo["name"] == "api")
    assert api_entry["path"] == "../api"
    assert api_entry["url"] == "https://github.com/org/api.git"

    # rig.yml is the single source of truth; vars.yml does not repeat it.
    vars_text = (rig / ".rig" / "vars.yml").read_text()
    for key in ("git:", "git_providers:", "coding_agent_type", "clone_repos"):
        assert key not in vars_text
    assert "https://github.com/org/api.git" not in vars_text
    assert "git_pat:" not in vars_text

    project = ProjectConfig(str(rig))
    assert project.load()
    derived = project.get_vars("git")["clone_repos"]
    assert {item["repo"] for item in derived} == {
        "https://github.com/org/api.git",
        "https://github.com/mystack-cloud/rig.git",
    }
    assert {item["dest"] for item in derived} == {"/workspace/api", "/workspace/rig"}
    assert project.get_vars("git_providers") == ["github"]
    assert project.get_vars("coding_agent_type") == "opencode"


def test_workspace_init_reduces_repos_on_reinit(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    app = root / "app"
    rig = root / "rig"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(app, "https://github.com/org/app.git")
    _git_init(rig, "https://github.com/org/rig.git")

    ws = Workspace(str(rig))
    both = [
        {"name": "api", "url": "https://github.com/org/api.git", "path": str(api)},
        {"name": "app", "url": "https://github.com/org/app.git", "path": str(app)},
    ]
    assert ws.init(name="rig", repos=both)
    assert ws.init(name="rig", repos=[both[0]])

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert {repo["name"] for repo in manifest["repos"]} == {"api"}

    project = ProjectConfig(str(rig))
    project.load()
    clone_repos = project.get_vars("git.clone_repos") or []
    assert {item["repo"] for item in clone_repos} == {"https://github.com/org/api.git"}


def test_workspace_init_prunes_git_list_for_path_only_selection(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    notes = root / "notes"
    rig = root / "rig"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    notes.mkdir(parents=True)

    ws = Workspace(str(rig))
    both = [
        {"name": "api", "url": "https://github.com/org/api.git", "path": str(api)},
        {"name": "notes", "path": str(notes)},
    ]
    assert ws.init(name="rig", repos=both)

    project = ProjectConfig(str(rig))
    project.load()
    git_cfg = dict(project.get_vars("git") or {})
    git_cfg["clone_repos"] = list(git_cfg.get("clone_repos") or []) + [
        "legacy-non-dict-entry",
        {"repo": "https://github.com/org/ghost.git", "dest": "/workspace/ghost"},
    ]
    project.set_vars("git", git_cfg)

    assert ws.init(name="rig", repos=[{"name": "notes", "path": str(notes)}])

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert {repo["name"] for repo in manifest["repos"]} == {"notes"}

    project.load()
    clone_repos = project.get_vars("git.clone_repos") or []
    assert all(isinstance(item, dict) for item in clone_repos)
    assert not any(item.get("repo") == "https://github.com/org/api.git" for item in clone_repos)
    assert not any(item.get("repo") == "https://github.com/org/ghost.git" for item in clone_repos)


def test_interactive_init_defaults_to_current_repo(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    rig = root / "rig"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("", "", "", "")  # current repo, name, agent, editor
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["name"] == "rig"
    assert manifest["editor"]["default"] == "code"
    assert [repo["name"] for repo in manifest["repos"]] == ["rig"]


def test_cli_init_uses_interactive_flow(tmp_path, monkeypatch):
    repo = tmp_path / "solo"
    _git_init(repo, "https://github.com/org/solo.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")
    answers = _answers("all", "solo", "", "")  # agent, editor defaults
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        "cli.main.interactive_env_init",
        lambda: interactive_env_init(
            str(repo),
            input_fn=lambda _prompt: next(answers),
            secret_fn=_secrets(),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        ),
    )

    assert main(["init"]) == 0
    assert (repo / "rig.yml").is_file()
    assert not (repo / ".rig" / "rig.yml").exists()
    assert (repo / ".rig" / "provision.yml").is_file()
    assert (repo / ".rig" / "materialize.yml").is_file()
    assert (repo / ".rig" / "finalize.yml").is_file()
    assert not (tmp_path / "rig.yml").exists()


def test_interactive_init_stores_encrypted_git_pat(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    # Decline default → repo-specific {project}_git_pat
    answers = _answers("all", "rig", "", "", "n", "", "")  # … decline default PAT; personal PAT; personal agent
    secrets = iter([_MASTER, _MASTER, "ghp_test_pat_value", "agent-key-value"])

    from unittest.mock import patch

    def _fake_encrypt(plaintext, name, vault_password_file, vault_id=None):
        return f"{name}: !vault |\n          $ANSIBLE_VAULT;1.1;AES256\n          {plaintext}\n"

    with patch("cli.encrypt.encrypt_named_value", side_effect=_fake_encrypt) as enc:
        assert interactive_env_init(
            str(rig),
            input_fn=lambda _prompt: next(answers),
            secret_fn=lambda _prompt: next(secrets),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        )

    assert enc.call_count == 3  # git pat + agent key + vscode_browser_password
    shared_text = (rig / ".rig" / "vars.yml").read_text()
    personal_text = _personal_vars_text(rig)
    assert "rig_git_pat: !vault |" in personal_text
    assert "github_pat:" not in personal_text
    assert "coding_agent_api_key: !vault |" in personal_text
    assert "vscode_browser_password: !vault |" in shared_text
    clone_repos = _derived(rig)["git"]["clone_repos"]
    assert clone_repos[0]["password_var"] == "rig_git_pat"
    assert (rig / ".rig" / "provision.yml").is_file()
    assert (rig / ".rig" / "materialize.yml").is_file()
    assert not (rig / ".rig" / "setup.yml").exists()
    assert not (rig / ".rig" / "init.yml").exists()
    assert not (rig / ".rig" / "rig.yml").exists()
    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["playbooks"]["provision"] == ".rig/provision.yml"
    assert manifest["playbooks"]["materialize"] == ".rig/materialize.yml"
    assert manifest["playbooks"]["authorize"] == ".rig/authorize.yml"
    assert manifest["playbooks"]["finalize"] == ".rig/finalize.yml"
    assert (rig / ".rig" / "authorize.yml").is_file()
    assert (rig / ".rig" / "finalize.yml").is_file()
    assert manifest["agent"]["credentials_var"] == "coding_agent_api_key"


def test_interactive_init_scaffolds_opencode_agent_files(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "rig", "opencode", "cursor")
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["agent"]["default"] == "opencode"
    assert manifest["editor"]["default"] == "cursor"
    assert (rig / ".rig" / "AGENTS.md").is_file()
    assert (rig / ".rig" / ".opencode" / "opencode.json").is_file()
    assert not (rig / ".rig" / ".opencode" / "mcp.json").exists()
    config = json.loads((rig / ".rig" / ".opencode" / "opencode.json").read_text())
    assert config["model"].startswith("opencode/")
    assert "free" in config["model"] or config["model"] == "opencode/big-pickle"
    assert "CODING_AGENT_API_KEY" not in json.dumps(config)
    system = (rig / ".rig" / "provision.yml").read_text() + role_text()
    assert "Install OpenCode CLI" in system
    assert 'test -s "$bin"' in system
    assert "creates:" not in system.split("Install OpenCode CLI", 1)[1].split("Symlink OpenCode", 1)[0]
    assert "Install Claude Code CLI" in system


def test_interactive_init_scaffolds_claude_agent_files(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "rig", "claude", "")  # editor default
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["agent"]["default"] == "claude"
    assert manifest["editor"]["default"] == "code"
    vars_data = yaml.load((rig / ".rig" / "vars.yml").read_text(), Loader=_VarsLoader)
    assert _derived(rig)["coding_agent_type"] == "claude"
    assert (rig / ".rig" / "AGENTS.md").is_file()
    assert (rig / ".rig" / ".claude" / "settings.json").is_file()
    assert not (rig / ".rig" / ".claude" / "mcp.json").exists()
    system = (rig / ".rig" / "provision.yml").read_text() + role_text()
    assert "Deploy AGENTS.md as Claude global rules" in system


def test_interactive_init_scaffolds_cursor_agent_files(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "rig", "cursor", "code")
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["agent"]["default"] == "cursor"
    assert manifest["editor"]["default"] == "code"
    vars_data = yaml.load((rig / ".rig" / "vars.yml").read_text(), Loader=_VarsLoader)
    assert _derived(rig)["coding_agent_type"] == "cursor"
    assert (rig / ".rig" / ".cursor" / "cli-config.json").is_file()
    assert not (rig / ".rig" / ".cursor" / "mcp.json").exists()
    system = (rig / ".rig" / "provision.yml").read_text() + role_text()
    assert "Install Cursor CLI" in system
    assert "cursor: rig_cursor_cli" in system
    authnz = (rig / ".rig" / "authorize.yml").read_text() + role_text(stage="authorize")
    assert "CURSOR_API_KEY" in authnz
    assert "CURSOR_API_KEY" not in system


def test_interactive_init_selects_multiple_agents(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    # projects, name, agents, default attach agent, editor
    answers = _answers("all", "rig", "opencode,claude", "claude", "code")
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["agent"]["default"] == "claude"
    assert manifest["agent"]["enabled"] == ["opencode", "claude"]
    assert manifest["agent"]["credentials_var"] == "claude_api_key"
    assert manifest["agent"]["credentials"] == {
        "opencode": "opencode_api_key",
        "claude": "claude_api_key",
    }
    assert manifest["editor"]["default"] == "code"
    assert manifest["editor"]["enabled"] == ["code"]
    vars_data = yaml.load((rig / ".rig" / "vars.yml").read_text(), Loader=_VarsLoader)
    assert _derived(rig)["coding_agent_type"] == "claude"
    assert _derived(rig)["coding_agent_types"] == ["opencode", "claude"]
    assert (rig / ".rig" / ".opencode" / "opencode.json").is_file()
    assert (rig / ".rig" / ".claude" / "settings.json").is_file()
    system = (rig / ".rig" / "provision.yml").read_text() + role_text()
    assert "opencode: rig_opencode" in system
    assert "claude: rig_claude_code" in system
    authnz = (rig / ".rig" / "authorize.yml").read_text() + role_text(stage="authorize")
    assert "opencode_api_key" in authnz
    assert "claude_api_key" in authnz


def test_interactive_init_selects_multiple_editors(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    # projects, name, agent default, editors, default editor
    answers = _answers("all", "rig", "", "1,3", "cursor")
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    manifest = yaml.safe_load((rig / "rig.yml").read_text())
    assert manifest["editor"]["default"] == "cursor"
    assert manifest["editor"]["enabled"] == ["code", "cursor"]
    assert manifest["agent"]["default"] == "opencode"


def test_interactive_init_stores_distinct_agent_api_keys(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    # projects, name, agents 1+3, default (Enter), editor, personal storage
    answers = _answers("all", "rig", "1,3", "", "code", "y")
    secrets = iter([_MASTER, _MASTER, "", "oc-key", "cursor-key"])

    from unittest.mock import patch

    def _fake_encrypt(plaintext, name, vault_password_file, vault_id=None):
        return f"{name}: !vault |\n          $ANSIBLE_VAULT;1.1;AES256\n          {plaintext}\n"

    with patch("cli.encrypt.encrypt_named_value", side_effect=_fake_encrypt):
        assert interactive_env_init(
            str(rig),
            input_fn=lambda _prompt: next(answers),
            secret_fn=lambda _prompt: next(secrets),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        )

    personal = _personal_vars_text(rig)
    assert "opencode_api_key: !vault |" in personal
    assert "cursor_api_key: !vault |" in personal
    assert "oc-key" in personal
    assert "cursor-key" in personal
    assert "coding_agent_api_key:" not in personal


def test_interactive_init_converts_ssh_remote_to_https_and_stores_pat(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    _git_init(api, "git@github.com:org/api.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "api", "", "", "y", "", "")  # … accept default PAT; personal PAT; personal agent
    secrets = iter([_MASTER, _MASTER, "ghp_from_ssh", "agent-key"])

    from unittest.mock import patch

    def _fake_encrypt(plaintext, name, vault_password_file, vault_id=None):
        return f"{name}: !vault |\n          $ANSIBLE_VAULT;1.1;AES256\n          {plaintext}\n"

    with patch("cli.encrypt.encrypt_named_value", side_effect=_fake_encrypt):
        assert interactive_env_init(
            str(api),
            input_fn=lambda _prompt: next(answers),
            secret_fn=lambda _prompt: next(secrets),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        )

    manifest = yaml.safe_load((api / "rig.yml").read_text())
    assert manifest["repos"][0]["url"] == "https://github.com/org/api.git"
    shared_text = (api / ".rig" / "vars.yml").read_text()
    personal_text = _personal_vars_text(api)
    assert "github_pat: !vault |" in personal_text
    clone_repos = _derived(api)["git"]["clone_repos"]
    assert clone_repos[0]["repo"] == "https://github.com/org/api.git"
    assert clone_repos[0]["password_var"] == "github_pat"


def test_interactive_init_stores_default_provider_pat_when_requested(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    # Accept default (Enter / Y) → github_pat even for a single repo
    answers = _answers("all", "rig", "", "", "", "", "")  # … accept default PAT; personal PAT; personal agent
    secrets = iter([_MASTER, _MASTER, "ghp_default_pat", "agent-key-value"])

    from unittest.mock import patch

    def _fake_encrypt(plaintext, name, vault_password_file, vault_id=None):
        return f"{name}: !vault |\n          $ANSIBLE_VAULT;1.1;AES256\n          {plaintext}\n"

    with patch("cli.encrypt.encrypt_named_value", side_effect=_fake_encrypt) as enc:
        assert interactive_env_init(
            str(rig),
            input_fn=lambda _prompt: next(answers),
            secret_fn=lambda _prompt: next(secrets),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        )

    assert enc.call_count == 3  # github_pat + agent key + vscode_browser_password
    shared_text = (rig / ".rig" / "vars.yml").read_text()
    personal_text = _personal_vars_text(rig)
    assert "github_pat: !vault |" in personal_text
    assert "rig_git_pat:" not in personal_text
    assert "vscode_browser_password: !vault |" in shared_text
    clone_repos = _derived(rig)["git"]["clone_repos"]
    assert clone_repos[0]["password_var"] == "github_pat"


def test_init_records_git_providers_for_system_playbook(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    web = root / "web"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(web, "https://gitlab.com/org/web.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "mystack", "", "")  # agent, editor
    assert interactive_env_init(
        str(root),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    vars_data = yaml.load((root / ".rig" / "vars.yml").read_text(), Loader=_VarsLoader)
    assert _derived(root)["git_providers"] == ["github", "gitlab"]
    manifest = yaml.safe_load((root / "rig.yml").read_text())
    assert manifest["git_providers"] == ["github", "gitlab"]
    system = (root / ".rig" / "provision.yml").read_text() + role_text()
    assert "Install GitHub CLI (gh)" in system
    assert "Install GitLab CLI (glab)" in system
    assert "'github' in (git_providers | default([]))" in system
    assert "'gitlab' in (git_providers | default([]))" in system


def test_interactive_init_reuses_provider_pat_across_repos(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    web = root / "web"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(web, "https://github.com/org/web.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = _answers("all", "mystack", "", "", "y", "", "")  # default PAT; personal PAT; personal agent
    # First repo PAT, accept default, second Enter to reuse, then coding agent key.
    secrets = iter([_MASTER, _MASTER, "ghp_shared_pat", "", "agent-key"])

    from unittest.mock import patch

    def _fake_encrypt(plaintext, name, vault_password_file, vault_id=None):
        return f"{name}: !vault |\n          $ANSIBLE_VAULT;1.1;AES256\n          {plaintext}\n"

    with patch("cli.encrypt.encrypt_named_value", side_effect=_fake_encrypt) as enc:
        assert interactive_env_init(
            str(root),
            input_fn=lambda _prompt: next(answers),
            secret_fn=lambda _prompt: next(secrets),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        )

    # Shared github PAT + coding agent key + vscode_browser_password
    assert enc.call_count == 3
    shared_text = (root / ".rig" / "vars.yml").read_text()
    personal_text = _personal_vars_text(root)
    assert "github_pat: !vault |" in personal_text
    assert "api_git_pat:" not in personal_text
    assert "web_git_pat:" not in personal_text
    assert "vscode_browser_password: !vault |" in shared_text
    clone_repos = _derived(root)["git"]["clone_repos"]
    assert {item["password_var"] for item in clone_repos} == {"github_pat"}


def test_interactive_init_stores_repo_specific_pats_when_different(tmp_path):
    root = tmp_path / "mystack"
    api = root / "api"
    web = root / "web"
    _git_init(api, "https://github.com/org/api.git")
    _git_init(web, "https://gitlab.com/org/web.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    # Decline default for both providers → {project}_git_pat each
    answers = _answers("all", "mystack", "", "", "n", "n", "", "")  # decline defaults; personal PAT; personal agent
    secrets = iter([_MASTER, _MASTER, "ghp_api_only", "glpat_web_only", "agent-key"])

    from unittest.mock import patch

    def _fake_encrypt(plaintext, name, vault_password_file, vault_id=None):
        return f"{name}: !vault |\n          $ANSIBLE_VAULT;1.1;AES256\n          {plaintext}\n"

    with patch("cli.encrypt.encrypt_named_value", side_effect=_fake_encrypt) as enc:
        assert interactive_env_init(
            str(root),
            input_fn=lambda _prompt: next(answers),
            secret_fn=lambda _prompt: next(secrets),
            config_path=str(tmp_path / "rig-config"),
            data_key_path=str(data_key),
        )

    assert enc.call_count == 4  # 2 repo pats + agent key + vscode_browser_password
    shared_text = (root / ".rig" / "vars.yml").read_text()
    personal_text = _personal_vars_text(root)
    assert "api_git_pat: !vault |" in personal_text
    assert "web_git_pat: !vault |" in personal_text
    assert "vscode_browser_password: !vault |" in shared_text
    assert "github_pat:" not in personal_text
    assert "gitlab_pat:" not in personal_text
    by_dest = {item["dest"]: item["password_var"] for item in _derived(root)["git"]["clone_repos"]}
    assert by_dest["/workspace/api"] == "api_git_pat"
    assert by_dest["/workspace/web"] == "web_git_pat"


def test_interactive_init_prompts_for_missing_credentials(tmp_path, monkeypatch):
    for key in (
        "HETZNER_CLOUD_API_TOKEN",
        "HZ_TOKEN",
        "HETZNER_S3_ACCESS_KEY",
        "HETZNER_S3_SECRET_KEY",
        "S3_ENDPOINT_URL",
        "RIG_GITHUB_PAT",
    ):
        monkeypatch.delenv(key, raising=False)

    root = tmp_path / "mystack"
    repo = root / "rig"
    _git_init(repo, "https://github.com/mystack-cloud/rig.git")
    config_path = tmp_path / "home-rig-config"
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")
    answers = iter(
        [
            "cloud-token",
            "s3-access",
            "s3-secret",
            "",  # endpoint
            "",  # identity
            _MASTER,
            _MASTER,
            "all",
            "rig",
            "",  # coding agent default (opencode)
            "",  # editor default (code)
            "",  # skip PAT
            "",  # skip coding agent API key
        ]
    )
    assert interactive_env_init(
        str(repo),
        input_fn=lambda _prompt: next(answers),
        secret_fn=lambda _prompt: next(answers),
        config_path=str(config_path),
        data_key_path=str(data_key),
    )
    saved = (config_path).read_text()
    assert "[default]" in saved
    assert "cloud-token" in saved
    assert (repo / "rig.yml").is_file()
    assert not (root / "rig.yml").exists()


def test_reinit_adds_missing_files_only(tmp_path):
    root = tmp_path / "mystack"
    rig = root / "rig"
    _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")

    answers = iter(
        [
            "",
            "all",
            "rig",
            "",
            "",  # identity + first init
            "all",
            "rig",
            "",
            "",  # reinit (keys already materialized)
        ]
    )
    secrets = _secrets()
    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=secrets,
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    custom_workspace = "# custom workspace playbook\n"
    (rig / ".rig" / "materialize.yml").write_text(custom_workspace)
    (rig / ".rig" / "provision.yml").unlink()
    # Leave a legacy nested file that reinit should remove
    (rig / ".rig" / "setup.yml").write_text("bootstrap: {}\n")

    assert interactive_env_init(
        str(rig),
        input_fn=lambda _prompt: next(answers),
        secret_fn=secrets,
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )

    assert (rig / ".rig" / "provision.yml").is_file()
    assert (rig / ".rig" / "materialize.yml").read_text() == custom_workspace
    assert not (rig / ".rig" / "setup.yml").exists()
    assert not (rig / ".rig" / "rig.yml").exists()


def test_help_lists_top_level_commands_and_hides_internals(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["--help"])
    assert caught.value.code == 0
    output = capsys.readouterr().out
    assert "{init,create,apply,attach,exec,ssh,dev,list,inspect,describe,cache,delete,vars,mcp,repo}" in output
    assert "vpn" not in output
    assert "storage" not in output


@pytest.mark.parametrize("command", ["env", "vpn", "storage"])
def test_hidden_commands_are_rejected(command):
    with pytest.raises(SystemExit) as caught:
        main([command])
    assert caught.value.code != 0


def test_resolve_init_context_non_git_finds_sibling_repos(tmp_path):
    work = tmp_path / "work"
    plain = work / "plain"
    plain.mkdir(parents=True)
    for name in ("api", "web"):
        (work / name / ".git").mkdir(parents=True)

    context = resolve_init_context(str(plain))

    assert context["in_git_repo"] is False
    assert context["root"] == str(plain)
    assert [p["name"] for p in context["projects"]] == ["api", "web"]


def test_resolve_init_context_non_git_finds_grandparent_siblings(tmp_path):
    plain = tmp_path / "work" / "team" / "plain"
    plain.mkdir(parents=True)
    (tmp_path / "work" / "api" / ".git").mkdir(parents=True)

    context = resolve_init_context(str(plain))

    assert [p["name"] for p in context["projects"]] == ["api"]


def test_resolve_init_context_non_git_stops_at_filesystem_root(monkeypatch):
    import cli.remote_dev as remote_dev

    monkeypatch.setattr(remote_dev, "_git_root", lambda _start: None)
    monkeypatch.setattr(remote_dev, "discover_git_projects", lambda _path: [])

    context = resolve_init_context("/")

    assert context["projects"] == []
    assert context["in_git_repo"] is False


def test_save_keeps_personal_vars_out_of_shared_vars_yml(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_IDENTITY", "tester")
    rig = tmp_path / ".rig"
    rig.mkdir()
    (tmp_path / "rig.yml").write_text("name: z\n", encoding="utf-8")
    (rig / "vars.yml").write_text("x: 1\nshadowed: shared\n", encoding="utf-8")
    (rig / "vars.tester.yml").write_text("gitlab_pat: personal-secret\nshadowed: mine\n", encoding="utf-8")

    cfg = ProjectConfig(str(tmp_path))
    assert cfg.load()
    assert cfg.vars_config["gitlab_pat"] == "personal-secret"
    assert cfg.vars_config["shadowed"] == "mine"

    cfg.set_vars("coding_agent_type", "opencode")
    assert cfg.save()

    shared = yaml.safe_load((rig / "vars.yml").read_text(encoding="utf-8"))
    assert "gitlab_pat" not in shared
    assert shared["x"] == 1
    assert shared["shadowed"] == "shared"
    assert shared["coding_agent_type"] == "opencode"


def test_derive_config_vars_from_manifest():
    derived = derive_config_vars(
        {
            "repos": [
                {"name": "api", "url": "https://gitlab.mystack.cloud/o/api.git", "password_var": "gitlab_pat"},
                {"name": "web", "url": "git@github.com:o/web.git"},
            ],
            "agent": {"default": "claude", "enabled": ["opencode", "claude"]},
        }
    )
    assert derived["git_providers"] == ["gitlab", "github"]
    assert derived["coding_agent_type"] == "claude"
    assert derived["coding_agent_types"] == ["opencode", "claude"]
    assert derived["git"]["clone_repos"] == [
        {
            "repo": "https://gitlab.mystack.cloud/o/api.git",
            "dest": "/workspace/api",
            "accept_hostkey": True,
            "password_var": "gitlab_pat",
        }
    ]
    assert [r["repo"] for r in derived["git"]["ssh_repos"]] == ["git@github.com:o/web.git"]


def test_derive_config_vars_only_returns_declared_sources():
    assert derive_config_vars({}) == {}
    assert derive_config_vars({"name": "x"}) == {}


def test_legacy_vars_yml_is_adopted_then_cleaned_on_save(tmp_path):
    rig = tmp_path / ".rig"
    rig.mkdir()
    (tmp_path / "rig.yml").write_text(
        "name: z\nrepos:\n- name: api\n  url: https://github.com/o/api.git\n", encoding="utf-8"
    )
    (rig / "vars.yml").write_text(
        "x: 1\ngit_providers: [github]\ngit:\n  clone_repos:\n"
        "  - repo: https://github.com/o/api.git\n    dest: /workspace/api\n    password_var: api_git_pat\n",
        encoding="utf-8",
    )

    project = ProjectConfig(str(tmp_path))
    assert project.load()
    assert project.config["repos"][0]["password_var"] == "api_git_pat"
    assert project.get_vars("git")["clone_repos"][0]["password_var"] == "api_git_pat"

    assert project.save()
    shared = yaml.safe_load((rig / "vars.yml").read_text(encoding="utf-8"))
    assert shared == {"x": 1}
    manifest = yaml.safe_load((tmp_path / "rig.yml").read_text(encoding="utf-8"))
    assert manifest["repos"][0]["password_var"] == "api_git_pat"


def test_save_with_unreadable_shared_vars_still_omits_personal_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_IDENTITY", "tester")
    rig = tmp_path / ".rig"
    rig.mkdir()
    (tmp_path / "rig.yml").write_text("name: z\n", encoding="utf-8")
    (rig / "vars.yml").write_text("x: 1\n", encoding="utf-8")
    (rig / "vars.tester.yml").write_text("gitlab_pat: personal-secret\nshadowed: mine\n", encoding="utf-8")

    cfg = ProjectConfig(str(tmp_path))
    assert cfg.load()

    # Shared file became unparseable between load and save: fall back, never leak.
    (rig / "vars.yml").write_text("{unclosed: [\n", encoding="utf-8")
    assert cfg.save()

    shared = yaml.safe_load((rig / "vars.yml").read_text(encoding="utf-8"))
    assert "gitlab_pat" not in shared
    assert "shadowed" not in shared
    assert shared["x"] == 1


def test_save_creates_shared_vars_when_missing_without_personal_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_IDENTITY", "tester")
    rig = tmp_path / ".rig"
    rig.mkdir()
    (tmp_path / "rig.yml").write_text("name: z\n", encoding="utf-8")
    (rig / "vars.tester.yml").write_text("gitlab_pat: personal-secret\n", encoding="utf-8")

    cfg = ProjectConfig(str(tmp_path))
    assert cfg.load()
    assert not (rig / "vars.yml").exists()
    assert cfg.save()

    shared = yaml.safe_load((rig / "vars.yml").read_text(encoding="utf-8"))
    assert "gitlab_pat" not in (shared or {})


def _init_with_devcontainer(tmp_path, *extra_answers, existing_flag=None):
    root = tmp_path / "ws"
    api = root / "api"
    _git_init(api, "https://github.com/org/api.git")
    dc = api / ".devcontainer"
    dc.mkdir()
    (dc / "devcontainer.json").write_text("{}\n")
    if existing_flag is not None:
        (api / "rig.yml").write_text(yaml.safe_dump({"kind": "workspace", "editor": {"devcontainers": existing_flag}}))
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")
    asked = []
    answers = _answers("", "api", "", "", *extra_answers)  # repo, name, agent, editor, ...

    def ask(prompt):
        asked.append(prompt)
        return next(answers, "")

    assert interactive_env_init(
        str(api),
        input_fn=ask,
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )
    return yaml.safe_load((api / "rig.yml").read_text()), asked


def test_init_enables_dev_containers_by_default_when_found(tmp_path):
    manifest, asked = _init_with_devcontainer(tmp_path, "")
    assert manifest["editor"]["devcontainers"] is True
    assert any("Dev Container" in prompt for prompt in asked)


def test_init_records_a_no_answer(tmp_path):
    manifest, _ = _init_with_devcontainer(tmp_path, "n")
    assert manifest["editor"]["devcontainers"] is False


def test_init_keeps_an_earlier_decision_without_asking(tmp_path):
    manifest, asked = _init_with_devcontainer(tmp_path, existing_flag=False)
    assert manifest["editor"]["devcontainers"] is False
    assert not any("Dev Container" in prompt for prompt in asked)


def test_init_without_dev_containers_asks_nothing_and_leaves_the_flag_unset(tmp_path):
    root = tmp_path / "ws"
    api = root / "api"
    _git_init(api, "https://github.com/org/api.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")
    answers = _answers("", "api", "", "")
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return next(answers, "")

    assert interactive_env_init(
        str(api),
        input_fn=ask,
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )
    manifest = yaml.safe_load((api / "rig.yml").read_text())
    assert "devcontainers" not in manifest["editor"]
    assert not any("Dev Container" in prompt for prompt in asked)


def _init_with_author(tmp_path, monkeypatch, local, *prompts):
    """Run init in a fresh repo; ``prompts`` answer the git author questions."""
    rig = tmp_path / "mystack" / "rig"
    if not rig.exists():
        _git_init(rig, "https://github.com/mystack-cloud/rig.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")
    monkeypatch.setattr("cli.git_author.detect_local_git_author", lambda: local)
    asked: list[str] = []
    rerun = bool(list((rig / ".rig").glob("vars.*.yml")))  # identity already bootstrapped: no identity prompt
    answers = iter(("all", "rig", "", "", *prompts)) if rerun else _answers("all", "rig", "", "", *prompts)

    def ask(prompt):
        asked.append(prompt)
        return next(answers, "")

    assert interactive_env_init(
        str(rig),
        input_fn=ask,
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )
    return rig, asked


def test_init_suggests_the_local_git_author_and_stores_it(tmp_path, monkeypatch):
    local = {"name": "Ada Lovelace", "email": "ada@example.com"}
    rig, asked = _init_with_author(tmp_path, monkeypatch, local, "", "")  # accept both

    assert any("Git author name [Ada Lovelace]" in a for a in asked)
    assert any("Git author email [ada@example.com]" in a for a in asked)
    stored = yaml.safe_load(_personal_vars_text(rig))
    assert stored["git_author_name"] == "Ada Lovelace"
    assert stored["git_author_email"] == "ada@example.com"
    assert "git_author" not in (rig / ".rig" / "vars.yml").read_text()


def test_init_lets_the_developer_override_the_suggested_author(tmp_path, monkeypatch):
    local = {"name": "Ada Lovelace", "email": "ada@home.example"}
    rig, _ = _init_with_author(tmp_path, monkeypatch, local, "Ada L", "ada@work.example")

    stored = yaml.safe_load(_personal_vars_text(rig))
    assert stored["git_author_name"] == "Ada L"
    assert stored["git_author_email"] == "ada@work.example"


def test_init_keeps_the_author_already_stored_for_the_identity(tmp_path, monkeypatch):
    first, _ = _init_with_author(tmp_path, monkeypatch, {"name": "Ada", "email": "ada@old.example"}, "", "")
    again, asked = _init_with_author(
        tmp_path, monkeypatch, {"name": "Someone Else", "email": "else@new.example"}, "", ""
    )

    assert again == first
    assert any("Git author name [Ada]" in a for a in asked)
    assert yaml.load(_personal_vars_text(again), Loader=_VarsLoader)["git_author_email"] == "ada@old.example"


def test_init_skips_the_author_prompt_when_git_has_none(tmp_path, monkeypatch):
    rig, asked = _init_with_author(tmp_path, monkeypatch, {"name": "", "email": ""})

    assert not any("Git author" in a for a in asked)
    assert "git_author" not in _personal_vars_text(rig)


def test_init_stores_only_the_field_git_knows(tmp_path, monkeypatch):
    rig, _ = _init_with_author(tmp_path, monkeypatch, {"name": "Ada", "email": ""}, "", "")

    stored = yaml.safe_load(_personal_vars_text(rig))
    assert stored["git_author_name"] == "Ada"
    assert "git_author_email" not in stored


def test_init_takes_the_suggested_author_without_asking_when_not_interactive(tmp_path, monkeypatch):
    from cli.remote_dev import _prompt_git_author, _store_git_author

    monkeypatch.setattr("cli.git_author.detect_local_git_author", lambda: {"name": "Ada", "email": "ada@example.com"})
    monkeypatch.setattr("sys.stdin", type("NoTty", (), {"isatty": lambda self: False})())
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("must not prompt"))

    author = _prompt_git_author(str(tmp_path), "mlewk", None)
    assert author == {"name": "Ada", "email": "ada@example.com"}
    _store_git_author(str(tmp_path), "mlewk", author)
    stored = yaml.safe_load((tmp_path / ".rig" / "vars.mlewk.yml").read_text())
    assert stored == {"git_author_name": "Ada", "git_author_email": "ada@example.com"}


# -- init --provider ---------------------------------------------------------


@pytest.fixture
def aws_env(monkeypatch):
    """Private copy of os.environ: saving AWS settings exports RIG_AWS_* into it."""
    import os

    monkeypatch.setattr(os, "environ", os.environ.copy())
    for var in ("RIG_AWS_PROFILE", "RIG_AWS_REGION", "AWS_PROFILE"):
        monkeypatch.delenv(var, raising=False)


def _aws_project(tmp_path):
    repo = tmp_path / "solo"
    _git_init(repo, "https://github.com/org/solo.git")
    data_key = tmp_path / "data-key"
    data_key.write_text("vault-pass\n")
    return repo, data_key


def test_init_provider_aws_writes_aws_defaults_and_saves_the_aws_profile(tmp_path, aws_env):
    from cli.config import RigConfig

    repo, data_key = _aws_project(tmp_path)
    answers = iter(("my-aws-profile", "eu-west-1", "", "", "", "", ""))  # AWS profile, region, then as usual
    assert interactive_env_init(
        str(repo),
        input_fn=lambda _prompt: next(answers),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
        provider="aws",
    )
    host = yaml.safe_load((repo / "rig.yml").read_text())["host"]
    assert host["provider"] == "aws"
    assert host["server_type"] == "t4g.medium"
    assert host["availability_zone"] == "eu-west-1"
    assert host["image"] == "ubuntu-24.04"
    stored = RigConfig(path=str(tmp_path / "rig-config")).get_profile()
    assert stored["aws_profile"] == "my-aws-profile"
    assert stored["aws_region"] == "eu-west-1"
    assert "hetzner_cloud_api_token" not in stored


def test_init_follows_the_cloud_already_in_rig_yml(tmp_path, aws_env, monkeypatch):
    repo, data_key = _aws_project(tmp_path)
    project = ProjectConfig(str(repo))
    assert project.init(name="solo", agent_type="opencode")
    project.config["host"] = {
        "provider": "aws",
        "type": "vm",
        "server_type": "m7g.large",
        "availability_zone": "eu-west-1",
    }
    project.save(write_vars=False)

    def hetzner_prompt(*a, **k):
        raise AssertionError("asked for Hetzner credentials in an AWS Workspace")

    monkeypatch.setattr("cli.config.ensure_credentials", hetzner_prompt)
    answers = iter(("my-aws-profile", "", "", "", "", "", ""))
    assert interactive_env_init(
        str(repo),
        input_fn=lambda _prompt: next(answers, ""),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
        provider="aws",  # same cloud: keep the file's own host settings
    )
    host = yaml.safe_load((repo / "rig.yml").read_text())["host"]
    assert (host["provider"], host["server_type"], host["availability_zone"]) == ("aws", "m7g.large", "eu-west-1")


def test_plain_init_in_an_aws_workspace_does_not_ask_for_hetzner_credentials(tmp_path, aws_env, monkeypatch):
    repo, data_key = _aws_project(tmp_path)
    project = ProjectConfig(str(repo))
    assert project.init(name="solo", agent_type="opencode")
    project.config["host"] = {
        "provider": "aws",
        "type": "vm",
        "server_type": "t4g.medium",
        "availability_zone": "eu-west-1",
    }
    project.save(write_vars=False)
    monkeypatch.setattr("cli.config.ensure_credentials", lambda *a, **k: pytest.fail("Hetzner prompt"))
    answers = iter(("p", "", "", "", "", "", ""))
    assert interactive_env_init(
        str(repo),
        input_fn=lambda _prompt: next(answers, ""),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
    )


def test_init_provider_switches_an_existing_hetzner_file_to_aws_defaults(tmp_path, aws_env):
    repo, data_key = _aws_project(tmp_path)
    assert ProjectConfig(str(repo)).init(name="solo", agent_type="opencode")  # writes the Hetzner block
    answers = iter(("p", "eu-central-1", "", "", "", "", ""))
    assert interactive_env_init(
        str(repo),
        input_fn=lambda _prompt: next(answers, ""),
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
        provider="aws",
    )
    host = yaml.safe_load((repo / "rig.yml").read_text())["host"]
    assert (host["provider"], host["server_type"], host["availability_zone"]) == ("aws", "t4g.medium", "eu-central-1")


def test_init_refuses_a_cloud_that_cannot_provision_yet(tmp_path, capsys):
    repo, data_key = _aws_project(tmp_path)
    assert not interactive_env_init(
        str(repo),
        input_fn=lambda _prompt: "",
        secret_fn=_secrets(),
        config_path=str(tmp_path / "rig-config"),
        data_key_path=str(data_key),
        provider="gcp",
    )
    assert "not available yet" in capsys.readouterr().out
    assert not (repo / "rig.yml").exists()


def test_cli_init_passes_the_provider_flag(monkeypatch):
    seen = []
    monkeypatch.setattr("cli.main.interactive_env_init", lambda provider=None: seen.append(provider) or True)
    assert main(["init", "--provider", "aws"]) == 0
    assert seen == ["aws"]
