"""Provider tokens stay out of repo URLs; the VM gets a git author."""

import os
import stat
import subprocess
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

sys.path.insert(0, os.path.dirname(__file__))

from _roles import authorize_play, role_tasks, role_text  # noqa: E402

from cli.git_author import derive_git_author, resolve_git_author
from cli.remote_dev import (
    MATERIALIZE_PLAYBOOK,
    PROVIDER_TOKENS_ENV_FILE,
    ProjectConfig,
    RemoteDevEnvironment,
    build_rig_ansible_vars,
)

# --- git author resolution ------------------------------------------------------


def test_author_is_derived_from_the_identity():
    assert derive_git_author("mlewk") == {"name": "mlewk", "email": "mlewk@rig.local"}
    assert resolve_git_author("mlewk") == {"name": "mlewk", "email": "mlewk@rig.local"}


def test_derived_email_is_not_a_github_noreply_address():
    # users.noreply.github.com links commits to whoever owns that handle.
    assert "github" not in resolve_git_author("mlewk")["email"]


def test_vars_override_each_field_separately():
    both = {"git_author_name": "Ada  Lovelace", "git_author_email": "ada@example.org"}.get
    assert resolve_git_author("mlewk", both) == {
        "name": "Ada Lovelace",
        "email": "ada@example.org",
    }
    only_name = {"git_author_name": "Ada"}.get
    assert resolve_git_author("mlewk", only_name) == {
        "name": "Ada",
        "email": "mlewk@rig.local",
    }


def test_unusable_vars_fall_back_to_the_identity():
    assert resolve_git_author("mlewk", lambda key: 42) == derive_git_author("mlewk")
    assert resolve_git_author("mlewk", lambda key: None) == derive_git_author("mlewk")

    def boom(key):
        raise RuntimeError("vars unreadable")

    assert resolve_git_author("mlewk", boom) == derive_git_author("mlewk")


def test_runtime_vars_carry_the_author(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_IDENTITY", "mlewk")
    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="demo", agent_type="opencode")
    cfg.load()
    env = RemoteDevEnvironment(name="dev-abc123", config=cfg.config)

    out = build_rig_ansible_vars(env, cfg, action="create")
    assert out["rig_identity"] == "mlewk"
    assert out["rig_git_author_name"] == "mlewk"
    assert out["rig_git_author_email"] == "mlewk@rig.local"


def test_runtime_vars_honour_the_vars_override(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_IDENTITY", "mlewk")
    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="demo", agent_type="opencode")
    cfg.load()
    monkeypatch.setattr(
        cfg,
        "get_vars",
        lambda key, _real=cfg.get_vars: {
            "git_author_name": "Ada Lovelace",
            "git_author_email": "ada@example.org",
        }.get(key, _real(key)),
    )
    env = RemoteDevEnvironment(name="dev-abc123", config=cfg.config)

    out = build_rig_ansible_vars(env, cfg, action="create")
    assert out["rig_git_author_name"] == "Ada Lovelace"
    assert out["rig_git_author_email"] == "ada@example.org"


# --- materialize: no token in the clone URL -------------------------------------


def _clone_task():
    tasks = role_tasks("rig_workspace_repos", "materialize")
    return next(t for t in tasks if t["name"] == "Clone configured git repositories")


def test_materialize_clone_uses_the_plain_repo_url():
    text = MATERIALIZE_PLAYBOOK + role_text(stage="materialize")
    assert "replace('https://'" not in text
    assert "x-access-token@" not in text
    clone = _clone_task()
    assert clone["git"]["repo"] == "{{ item.repo }}"
    assert clone["environment"]["GIT_TERMINAL_PROMPT"] == "0"


def test_materialize_clone_keeps_per_repo_tokens():
    clone = _clone_task()
    pat = clone["vars"]["_pat"]
    assert "lookup('vars', _pat_var" in pat  # password_var still wins
    assert "github_pat" in clone["vars"]["_provider_pat"]
    assert "gitlab_pat" in clone["vars"]["_provider_pat"]
    env = clone["environment"]
    assert env["RIG_GIT_PASSWORD"] == "{{ _pat }}"
    assert env["RIG_GIT_USERNAME"] == "{{ _auth_user }}"
    # no helper is wired when there is no token at all
    assert "_pat | length > 0" in env["GIT_CONFIG_COUNT"]


def test_materialize_inline_helper_answers_from_the_environment():
    env = _clone_task()["environment"]
    helper = env["GIT_CONFIG_VALUE_1"]
    assert env["GIT_CONFIG_KEY_0"] == env["GIT_CONFIG_KEY_1"] == "credential.helper"
    assert env["GIT_CONFIG_VALUE_0"] == ""  # reset inherited helpers first

    run_env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "RIG_GIT_USERNAME": "x-access-token",
        "RIG_GIT_PASSWORD": "ghp_pertoken",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": helper,
    }
    out = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
        env=run_env,
        check=True,
    ).stdout
    assert "username=x-access-token" in out
    assert "password=ghp_pertoken" in out


# --- authorize: token file, helper, author --------------------------------------


def _authorize_tasks():
    return authorize_play()["tasks"]


def _provider_block():
    task = next(t for t in _authorize_tasks() if t["name"] == "Provider tokens for git, gh and glab")
    return task["block"]


def test_authorize_sets_the_git_author():
    task = next(t for t in _authorize_tasks() if t["name"] == "Set the git author for commits made on the VM")
    assert task["command"]["argv"][:3] == ["git", "config", "--file"]
    keys = [item["key"] for item in task["loop"]]
    assert keys == ["user.name", "user.email"]
    rendered = yaml.safe_dump(task["loop"])
    assert "rig_git_author_name" in rendered and "rig_git_author_email" in rendered


def test_authorize_writes_tokens_to_an_owner_only_file():
    block = _provider_block()
    env_file = next(t for t in block if t["name"].startswith("Write the provider token file"))
    assert env_file["copy"]["dest"] == "/home/{{ rig_user }}/.config/rig/git-provider.env"
    assert env_file["copy"]["mode"] == "0600"
    assert env_file["no_log"] is True
    assert "GH_TOKEN=" in env_file["copy"]["content"]
    assert "GITLAB_TOKEN=" in env_file["copy"]["content"]

    directory = next(t for t in block if t["name"].startswith("Ensure the rig config directory"))
    assert directory["file"]["mode"] == "0700"


def test_authorize_exports_tokens_for_login_shells():
    block = _provider_block()
    profile = next(t for t in block if "login shells" in t["name"])
    assert profile["copy"]["dest"] == "/etc/profile.d/rig-git-provider.sh"
    # World-readable script, but it only sources the root-only file.
    assert "git-provider.env" in profile["copy"]["content"]
    assert "GH_TOKEN" not in profile["copy"]["content"]


def test_authorize_registers_the_helper_system_wide():
    block = _provider_block()
    cfg = next(t for t in block if t["name"].startswith("Use the helper"))
    assert cfg["command"]["argv"] == [
        "git",
        "config",
        "--system",
        "credential.helper",
        "/usr/local/bin/rig-git-credential",
    ]


def _helper_script(tmp_path):
    block = _provider_block()
    helper = next(t for t in block if "credential helper" in t["name"])
    assert helper["copy"]["mode"] == "0755"
    token_file = tmp_path / "git-provider.env"
    script = tmp_path / "rig-git-credential"
    content = helper["copy"]["content"].replace("/home/{{ rig_user }}/.config/rig/git-provider.env", str(token_file))
    script.write_text(content.replace("/home/{{ rig_user }}/.config/rig/git-hosts", str(tmp_path / "git-hosts")))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, token_file


def _ask(script, op, host, path=None):
    extra = f"path={path}\n" if path is not None else ""
    return subprocess.run(
        [str(script), op],
        input=f"protocol=https\nhost={host}\n{extra}\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_helper_serves_credentials_per_host(tmp_path):
    script, token_file = _helper_script(tmp_path)
    token_file.write_text("GH_TOKEN=ghp_abc\nGITLAB_TOKEN=glpat-xyz\n")

    assert _ask(script, "get", "github.com") == "username=x-access-token\npassword=ghp_abc\n"
    assert _ask(script, "get", "gitlab.com") == "username=oauth2\npassword=glpat-xyz\n"


def test_helper_stays_silent_when_it_has_nothing_to_say(tmp_path):
    script, token_file = _helper_script(tmp_path)

    assert _ask(script, "get", "github.com") == ""  # no token file yet
    token_file.write_text("GH_TOKEN=ghp_abc\n")
    assert _ask(script, "get", "example.com") == ""  # unknown host
    assert _ask(script, "get", "gitlab.com") == ""  # no GitLab token
    assert _ask(script, "store", "github.com") == ""  # only answers `get`
    assert _ask(script, "erase", "github.com") == ""


def test_helper_serves_a_per_repo_token_for_its_host(tmp_path):
    """A PAT stored per Repo (password_var) answers git pull, even on a host rig can't classify."""
    script, token_file = _helper_script(tmp_path)
    (tmp_path / "git-hosts").write_text("git.corp.example - oauth2 glpat-repo\ngitlab.com - oauth2 glpat-own\n")
    token_file.write_text("GITLAB_TOKEN=glpat-default\n")

    assert _ask(script, "get", "git.corp.example") == "username=oauth2\npassword=glpat-repo\n"
    assert _ask(script, "get", "gitlab.com") == "username=oauth2\npassword=glpat-own\n"  # per-repo wins
    assert _ask(script, "get", "other.example") == ""


def test_helper_without_provider_file_still_serves_per_repo_token(tmp_path):
    script, _token_file = _helper_script(tmp_path)
    (tmp_path / "git-hosts").write_text("gitlab.com - oauth2 glpat-own\n")

    assert _ask(script, "get", "gitlab.com") == "username=oauth2\npassword=glpat-own\n"


def test_authorize_writes_per_repo_tokens_from_their_vars():
    import jinja2

    block = _provider_block()
    task = next(t for t in block if t["name"].startswith("Write the per-repo token file"))
    assert task["copy"]["mode"] == "0600" and task["no_log"] is True
    secrets = {"p_git_pat": "glpat-1", "unset": ""}
    template = jinja2.Environment().from_string(task["copy"]["content"])
    rendered = template.render(
        lookup=lambda _kind, name, default="": secrets.get(name, default),
        rig_git_repo_tokens=[
            {"host": "gitlab.com", "path": "g/p", "user": "oauth2", "var": "p_git_pat"},
            {"host": "x.example", "path": "g/q", "user": "oauth2", "var": "unset"},
        ],
    )
    assert [ln for ln in rendered.splitlines() if ln.strip()][1:] == ["gitlab.com g/p oauth2 glpat-1"]
    assert next(t for t in _authorize_tasks() if t["name"] == "Provider tokens for git, gh and glab")["when"].count(
        "rig_git_repo_tokens"
    )


def test_token_files_are_never_empty_when_no_token_is_set():
    # ansible-core 2.21 rejects `copy` with empty content; per-Repo PATs alone
    # (no github_pat / gitlab_pat) used to render the provider env file empty.
    import jinja2

    block = _provider_block()
    for prefix in ("Write the provider token file", "Write the per-repo token file"):
        task = next(t for t in block if t["name"].startswith(prefix))
        template = jinja2.Environment().from_string(task["copy"]["content"])
        rendered = template.render(
            lookup=lambda _kind, _name, default="": default,
            _rig_gh_token="",
            _rig_gl_token="",
            rig_git_repo_tokens=[{"host": "gitlab.com", "path": "g/p", "user": "oauth2", "var": "p_git_pat"}],
        )
        assert rendered.strip() == "# managed by rig"


def test_git_repo_token_vars_lists_https_repos_with_their_own_password_var():
    from cli.remote_dev import git_repo_token_vars

    class Project:
        def get_vars(self, key):
            assert key == "git"
            return {
                "clone_repos": [
                    {"repo": "https://gitlab.com/o/a.git", "password_var": "a_git_pat"},
                    {"repo": "https://gitlab.com/o/a2.git", "password_var": "a_git_pat"},
                    {"repo": "https://github.com/o/b.git", "password_var": "b_git_pat"},
                    {"repo": "https://git.corp.example/o/c.git", "password_var": "c_git_pat"},
                    {"repo": "git@gitlab.com:o/d.git", "password_var": "d_git_pat"},
                    {"repo": "https://gitlab.com/o/e.git"},
                    "junk",
                ]
            }

    assert git_repo_token_vars(Project()) == [
        {"host": "gitlab.com", "path": "o/a", "user": "oauth2", "var": "a_git_pat"},
        {"host": "gitlab.com", "path": "o/a2", "user": "oauth2", "var": "a_git_pat"},
        {"host": "github.com", "path": "o/b", "user": "x-access-token", "var": "b_git_pat"},
        {"host": "git.corp.example", "path": "o/c", "user": "oauth2", "var": "c_git_pat"},
    ]
    assert git_repo_token_vars(None) == []


def test_helper_serves_a_different_token_per_repo_on_one_host(tmp_path):
    """Three Repos on one GitLab host, one token each; the provider token covers the rest."""
    script, token_file = _helper_script(tmp_path)
    (tmp_path / "git-hosts").write_text(
        "gitlab.boxine.de grp/one oauth2 tok-1055\n"
        "gitlab.boxine.de grp/two oauth2 tok-2000\n"
        "gitlab.boxine.de grp/three oauth2 tok-3000\n"
    )
    token_file.write_text("GITLAB_TOKEN=tok-1127\n")
    host = "gitlab.boxine.de"

    assert _ask(script, "get", host, "grp/one.git") == "username=oauth2\npassword=tok-1055\n"
    assert _ask(script, "get", host, "grp/two.git") == "username=oauth2\npassword=tok-2000\n"
    assert _ask(script, "get", host, "Grp/Three") == "username=oauth2\npassword=tok-3000\n"
    # No entry for this Repo: the provider token, not the first match on the host.
    assert _ask(script, "get", host, "grp/review-agent.git") == "username=oauth2\npassword=tok-1127\n"
    # git without useHttpPath sends no path: same fallback.
    assert _ask(script, "get", host) == "username=oauth2\npassword=tok-1127\n"


def test_helper_prefers_the_repo_token_over_a_host_wide_one(tmp_path):
    script, token_file = _helper_script(tmp_path)
    (tmp_path / "git-hosts").write_text("h.example - oauth2 tok-host\nh.example g/p oauth2 tok-repo\n")
    token_file.write_text("GITLAB_TOKEN=tok-provider\n")

    assert _ask(script, "get", "h.example", "g/p.git") == "username=oauth2\npassword=tok-repo\n"
    assert _ask(script, "get", "h.example", "g/other.git") == "username=oauth2\npassword=tok-host\n"


def test_authorize_sends_the_repo_path_to_the_helper():
    block = _provider_block()
    task = next(t for t in block if t["name"].startswith("Send the repo path"))
    assert task["command"]["argv"] == ["git", "config", "--system", "credential.useHttpPath", "true"]


def test_git_repo_path_normalises_clone_urls():
    from cli.encrypt import git_repo_path

    assert git_repo_path("https://gitlab.com/Grp/Proj.git") == "grp/proj"
    assert git_repo_path("https://user@gitlab.com/grp/sub/proj/") == "grp/sub/proj"
    assert git_repo_path("git@gitlab.com:grp/proj.git") == ""
    assert git_repo_path("") == ""


def test_helper_works_through_real_git(tmp_path):
    script, token_file = _helper_script(tmp_path)
    token_file.write_text("GH_TOKEN=ghp_abc\n")
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": str(script),
    }
    out = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
        env=env,
        check=True,
    ).stdout
    assert "username=x-access-token" in out
    assert "password=ghp_abc" in out


def test_real_git_picks_the_token_for_each_repo_url(tmp_path):
    """With credential.useHttpPath, git passes the repo path and each URL gets its own token."""
    script, token_file = _helper_script(tmp_path)
    (tmp_path / "git-hosts").write_text(
        "gitlab.example grp/one oauth2 tok-one\ngitlab.example grp/two oauth2 tok-two\n"
    )
    token_file.write_text("GITLAB_TOKEN=tok-provider\n")
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": str(script),
        "GIT_CONFIG_KEY_1": "credential.useHttpPath",
        "GIT_CONFIG_VALUE_1": "true",
    }

    def fill(url):
        return subprocess.run(
            ["git", "credential", "fill"],
            input=f"url={url}\n\n",
            capture_output=True,
            text=True,
            env=env,
            check=True,
        ).stdout

    assert "password=tok-one" in fill("https://gitlab.example/grp/one.git")
    assert "password=tok-two" in fill("https://gitlab.example/grp/two.git")
    assert "password=tok-provider" in fill("https://gitlab.example/grp/other.git")


# --- the agent's non-login shell must get the tokens too ------------------------


def test_agent_launch_sources_the_provider_tokens():
    """`rig attach` runs `ssh host '<cmd>'` (non-login): /etc/profile.d is never
    read, so the launch command itself must export GH_TOKEN / GITLAB_TOKEN or
    `gh` inside the agent says it is not authenticated."""
    assert PROVIDER_TOKENS_ENV_FILE == "/home/dev/.config/rig/git-provider.env"
    for agent in ("claude", "cursor", "opencode"):
        cmd = RemoteDevEnvironment.agent_remote_command(agent)
        source = f"[ -f {PROVIDER_TOKENS_ENV_FILE} ] && . {PROVIDER_TOKENS_ENV_FILE}"
        assert source in cmd
        # sourced between `set -a` and `set +a` so the variables are exported
        assert cmd.index("set -a") < cmd.index(source) < cmd.index("set +a")
        # and before the agent is exec'd
        assert cmd.index(source) < cmd.index("exec ")


def test_agent_launch_exports_the_token_to_the_agent_process(tmp_path):
    env_file = tmp_path / "git-provider.env"
    env_file.write_text("GH_TOKEN=ghp_agent\n")
    cmd = RemoteDevEnvironment.agent_remote_command("claude")
    cmd = cmd.replace(PROVIDER_TOKENS_ENV_FILE, str(env_file))
    cmd = cmd.replace("mkdir -p /workspace && cd /workspace && exec claude", 'printf "%s" "$GH_TOKEN"')
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=True).stdout
    assert out == "ghp_agent"


def test_detect_local_git_author_reads_the_global_git_config(tmp_path, monkeypatch):
    from cli import git_author

    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = Ada  Lovelace\n\temail = ada@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    real = git_author.detect_local_git_author.__wrapped__
    assert real() == {"name": "Ada Lovelace", "email": "ada@example.com"}


def test_detect_local_git_author_is_empty_without_git_config(tmp_path, monkeypatch):
    from cli import git_author

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "missing"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    assert git_author.detect_local_git_author.__wrapped__() == {"name": "", "email": ""}


def test_detect_local_git_author_survives_a_missing_git_binary(monkeypatch):
    from cli import git_author

    def boom(*_a, **_k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(git_author.subprocess, "run", boom)
    assert git_author.detect_local_git_author.__wrapped__() == {"name": "", "email": ""}
