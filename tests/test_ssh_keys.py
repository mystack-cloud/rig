import os

from cli import local_state, ssh_keys


def test_key_cache_is_per_user_and_per_bucket(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path))
    a = ssh_keys.ssh_key_path("rig-aaaa1111", "api-key")
    b = ssh_keys.ssh_key_path("rig-bbbb2222", "api-key")
    assert a == str(tmp_path / "rig-aaaa1111" / "keys" / "api-key")
    assert a != b


def test_unconfigured_scope_gets_own_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path))
    assert ssh_keys.ssh_key_path(None, "k") == str(tmp_path / "unscoped" / "keys" / "k")


def test_new_key_path_creates_private_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path))
    path = ssh_keys.new_ssh_key_path("rig-aaaa1111", "k")
    assert (os.stat(os.path.dirname(path)).st_mode & 0o777) == 0o700


def test_hostile_names_cannot_escape_the_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path))
    path = ssh_keys.ssh_key_path("../../etc", "../passwd")
    assert path.startswith(str(tmp_path))
    assert ".." not in os.path.relpath(path, tmp_path).split(os.sep)


def test_xdg_state_home_used(tmp_path, monkeypatch):
    monkeypatch.delenv("RIG_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert local_state.state_root() == str(tmp_path / "rig")


def test_current_scope_reads_state_bucket_env(monkeypatch):
    monkeypatch.setenv("STATE_BUCKET", "rig-envvar00")
    assert local_state.current_scope() == "rig-envvar00"


def test_current_scope_reads_vars_yml(tmp_path, monkeypatch):
    monkeypatch.delenv("STATE_BUCKET", raising=False)
    (tmp_path / ".rig").mkdir()
    (tmp_path / ".rig" / "vars.yml").write_text("rig_state_buckets:\n  default: rig-fromyml0\n")
    assert local_state.current_scope(str(tmp_path), "default") == "rig-fromyml0"


def test_current_scope_none_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.delenv("STATE_BUCKET", raising=False)
    assert local_state.current_scope(str(tmp_path), "default") is None
