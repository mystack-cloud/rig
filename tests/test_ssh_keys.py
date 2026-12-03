import os

from cli import ssh_keys


def test_key_path_is_per_user_not_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path))
    path = ssh_keys.ssh_key_path("dev-aaa-key")
    assert path == str(tmp_path / "keys" / "dev-aaa-key")
    assert os.path.basename(os.path.dirname(path)) == "keys"


def test_new_key_path_creates_private_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path))
    path = ssh_keys.new_ssh_key_path("dev-aaa-key")
    assert os.path.isdir(os.path.dirname(path))
    assert (os.stat(os.path.dirname(path)).st_mode & 0o777) == 0o700


def test_legacy_tmp_key_still_found(tmp_path, monkeypatch):
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path / "state"))
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "dev-old-key").write_text("k")
    monkeypatch.setattr(ssh_keys, "LEGACY_KEY_DIR", str(legacy_dir))
    assert ssh_keys.ssh_key_path("dev-old-key") == str(legacy_dir / "dev-old-key")
    new = tmp_path / "state" / "keys"
    new.mkdir(parents=True)
    (new / "dev-old-key").write_text("k")
    assert ssh_keys.ssh_key_path("dev-old-key") == str(new / "dev-old-key")


def test_xdg_state_home_used(tmp_path, monkeypatch):
    monkeypatch.delenv("RIG_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert ssh_keys.key_dir() == str(tmp_path / "rig" / "keys")
