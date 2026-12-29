"""Local key kept encrypted in the State bucket and cached per State bucket (ADR 0008)."""

import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from test_outputs_storage import MemStorage  # noqa: E402

from cli import vault_keys  # noqa: E402
from cli.last_env import read_last_env, remember_last_env, resolve_env_name  # noqa: E402
from cli.last_session import read_last_session, remember_last_session  # noqa: E402
from cli.main import main  # noqa: E402
from cli.remote_dev import RemoteDevEnvironment, RemoteDevManager  # noqa: E402

PRIVATE = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\n"
SHARED = "shared-data-key"


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    monkeypatch.setenv("RIG_IDENTITY", "alice")
    storage = MemStorage()
    e = RemoteDevEnvironment(name="api", storage_manager=storage)
    e.manager = RemoteDevManager("tok", storage, workspace_dir=str(tmp_path), profile="default")
    monkeypatch.setattr(e, "_shared_data_key", lambda project_dir=None: SHARED)
    return e, storage


def test_key_is_stored_encrypted_and_roundtrips(env):
    e, storage = env
    assert e.manager.save_local_key("api", PRIVATE, SHARED)
    blob = storage.objects["remote-dev/keys/api.enc"].decode()
    assert "OPENSSH" not in blob and blob.startswith("rig1$")
    assert e.manager.load_local_key("api", SHARED) == PRIVATE


def test_wrong_shared_key_cannot_open_it(env):
    e, _ = env
    e.manager.save_local_key("api", PRIVATE, SHARED)
    with pytest.raises(ValueError):
        e.manager.load_local_key("api", "another-key")


def test_load_is_none_when_nothing_stored(env):
    e, _ = env
    assert e.manager.load_local_key("api", SHARED) is None
    assert not e.manager.has_local_key("api")


def test_save_without_storage_fails():
    m = RemoteDevManager("tok", None)
    assert m.save_local_key("api", PRIVATE, SHARED) is False


def test_ensure_fetches_into_private_cache_then_reuses_it(env):
    e, _ = env
    e.manager.save_local_key("api", PRIVATE, SHARED)
    path = e.ensure_local_key()
    assert path == e.local_key_path
    assert "rig-aaaa1111" in path
    assert open(path).read() == PRIVATE
    assert os.stat(path).st_mode & 0o777 == 0o600
    e.manager.has_local_key = MagicMock(side_effect=AssertionError("should use the cache"))
    assert e.ensure_local_key() == path


def test_ensure_appends_newline_so_ssh_accepts_the_key(env):
    e, _ = env
    e.manager.save_local_key("api", "no-newline", SHARED)
    assert open(e.ensure_local_key()).read() == "no-newline\n"


def test_ensure_reports_a_key_stored_nowhere_without_unlocking(env, caplog, monkeypatch):
    e, _ = env
    monkeypatch.setattr(e, "_shared_data_key", MagicMock(side_effect=AssertionError("must not prompt")))
    assert e.ensure_local_key() is None


def test_ensure_reports_an_undecryptable_key(env):
    e, _ = env
    e.manager.save_local_key("api", PRIVATE, "someone-elses-key")
    assert e.ensure_local_key() is None
    assert not os.path.exists(e.local_key_path)


def test_ensure_without_a_state_bucket_returns_none(monkeypatch, tmp_path):
    from cli.state_bucket import StateBucketNotConfigured

    e = RemoteDevEnvironment(name="api")
    e.manager = MagicMock()
    e.manager.has_local_key.side_effect = StateBucketNotConfigured("none")
    monkeypatch.setattr(e, "_shared_data_key", lambda project_dir=None: SHARED)
    assert e.ensure_local_key() is None


def test_two_workspaces_with_the_same_environment_name_do_not_share_a_key(monkeypatch, tmp_path):
    paths = []
    for bucket in ("rig-aaaa1111", "rig-bbbb2222"):
        monkeypatch.setenv("STATE_BUCKET", bucket)
        e = RemoteDevEnvironment(name="api")
        e.manager = RemoteDevManager("tok", None)
        paths.append(e.local_key_path)
    assert paths[0] != paths[1]


def test_publish_stores_the_generated_key(env):
    e, storage = env
    e.ssh_private_key = PRIVATE
    assert e.publish_local_key()
    assert "remote-dev/keys/api.enc" in storage.objects


def test_publish_fails_without_a_key_or_shared_data_key(env, monkeypatch):
    e, storage = env
    assert e.publish_local_key() is False
    e.ssh_private_key = PRIVATE
    monkeypatch.setattr(e, "_shared_data_key", MagicMock(side_effect=ValueError("no wraps")))
    assert e.publish_local_key() is False
    assert not storage.objects


def test_delete_state_removes_the_stored_key(env):
    e, storage = env
    e.manager.save_local_key("api", PRIVATE, SHARED)
    e.manager._delete_state("api")
    assert "remote-dev/keys/api.enc" not in storage.objects


def test_shared_data_key_comes_from_the_unlocked_vault(monkeypatch, tmp_path):
    e = RemoteDevEnvironment(name="api")
    e.manager = RemoteDevManager("tok", None, workspace_dir=str(tmp_path), profile="default")
    shared = tmp_path / "shared"
    shared.write_text("the-key\n")
    monkeypatch.setattr(vault_keys, "SHARED_DATA_KEY_PATH", str(shared))
    unlock = MagicMock()
    monkeypatch.setattr(vault_keys, "unlock_data_keys", unlock)
    assert e._shared_data_key() == "the-key"
    unlock.assert_called_once_with(str(tmp_path), require_wraps=True)
    shared.write_text("")
    with pytest.raises(ValueError):
        e._shared_data_key()


# -- create ordering and Hetzner names ------------------------------------


def _setup_env(monkeypatch, tmp_path, publish_ok):
    from cli.remote_dev import ProjectConfig

    cfg = ProjectConfig(str(tmp_path))
    assert cfg.init(name="proj", agent_type="opencode")
    cfg.set("firewall.mode", "open")
    cfg.save(write_vars=False)
    e = RemoteDevEnvironment(name="dev-setup", storage_manager=None)
    e.manager = MagicMock()
    e.manager.state_bucket = "rig-aaaa1111"
    e.manager.create_ssh_key.return_value = {"ssh_key": {"id": "sk"}}
    e.manager.create_firewall.return_value = {"firewall": {"id": "fw"}}
    e.manager.create_vm.return_value = {"server": {"id": 42}}
    e.manager.wait_for_vm_active.return_value = True
    e.manager.get_vm_ip.return_value = "10.0.0.5"
    e.manager.wait_for_ssh.return_value = True
    e.manager._save_state.return_value = True
    e.manager.conflicting_owner.return_value = None
    monkeypatch.setattr(RemoteDevEnvironment, "resolve_boot_image", lambda self, **k: {})
    monkeypatch.setattr(RemoteDevEnvironment, "generate_ssh_keys", lambda self: True)
    monkeypatch.setattr(RemoteDevEnvironment, "publish_local_key", lambda self, project_dir=None: publish_ok)
    e.ssh_public_key = "ssh-ed25519 AAA"
    return e


def test_create_aborts_before_any_server_when_the_key_cannot_be_stored(monkeypatch, tmp_path):
    e = _setup_env(monkeypatch, tmp_path, publish_ok=False)
    assert e.setup(project_dir=str(tmp_path)) is False
    e.manager.create_ssh_key.assert_not_called()
    e.manager.create_vm.assert_not_called()


def test_first_create_caches_the_key_where_ssh_will_look_for_it(monkeypatch, tmp_path):
    """No State bucket exists until the key is published, so the key is generated unscoped.

    The new server must still be reachable: the SSH wait reads the scoped path.
    """
    from unittest.mock import PropertyMock

    from cli.state_bucket import StateBucketNotConfigured

    real_generate = RemoteDevEnvironment.generate_ssh_keys
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("STATE_BUCKET", raising=False)
    e = _setup_env(monkeypatch, tmp_path, publish_ok=True)
    monkeypatch.setattr(RemoteDevEnvironment, "generate_ssh_keys", real_generate)
    bucket: dict[str, str] = {}

    def state_bucket():
        if "name" not in bucket:
            raise StateBucketNotConfigured("none yet")
        return bucket["name"]

    type(e.manager).state_bucket = PropertyMock(side_effect=state_bucket)

    def publish(self, project_dir=None):
        bucket["name"] = "rig-aaaa1111"  # saving the key creates the bucket
        return True

    monkeypatch.setattr(RemoteDevEnvironment, "publish_local_key", publish)
    e.manager.wait_for_ssh.side_effect = lambda ip, timeout=0, identity_file=None, **kw: bool(
        identity_file and os.path.exists(identity_file)
    )

    assert e.setup(project_dir=str(tmp_path)) is True
    assert e.local_key_path.endswith(os.path.join("rig-aaaa1111", "keys", "dev-setup-key"))
    assert os.path.exists(e.local_key_path)
    assert oct(os.stat(e.local_key_path).st_mode & 0o777) == oct(0o600)
    assert os.path.exists(f"{e.local_key_path}.pub")
    unscoped = os.path.join(str(tmp_path / "state"), "unscoped", "keys", "dev-setup-key")
    assert not os.path.exists(unscoped), "decrypted private key left in the unscoped cache"


def test_adopting_a_key_is_a_no_op_when_it_is_already_scoped(env, monkeypatch, tmp_path):
    e, _ = env
    monkeypatch.setenv("RIG_STATE_DIR", str(tmp_path / "state"))
    e.adopt_generated_key()  # nothing generated
    assert e.generate_ssh_keys()
    path = e._generated_key_path
    assert path == e.local_key_path
    e.adopt_generated_key()  # already where it belongs
    assert os.path.exists(path) and os.path.exists(f"{path}.pub")


def test_new_environments_name_hetzner_resources_after_the_state_bucket(monkeypatch, tmp_path):
    e = _setup_env(monkeypatch, tmp_path, publish_ok=True)
    assert e.setup(project_dir=str(tmp_path)) is True
    assert e.manager.create_ssh_key.call_args[0][0] == "dev-setup-rig-aaaa1111-key"
    assert e.firewall_name == "dev-setup-rig-aaaa1111-fw"


def test_resolve_finds_legacy_and_scoped_hetzner_names(monkeypatch):
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    e = RemoteDevEnvironment(name="api")
    e.manager = MagicMock()
    e.manager.state_bucket = "rig-aaaa1111"
    e.manager._load_state.return_value = {"environments": []}
    e.manager._request.return_value = {
        "servers": [],
        "firewalls": [{"name": "api-fw", "id": 7}],
        "ssh_keys": [{"name": "api-rig-aaaa1111-key", "id": 9}],
    }
    assert e.resolve_resources()
    assert (e.firewall_id, e.ssh_key_id) == (7, 9)


# -- caches are scoped per State bucket -------------------------------------


def test_last_env_is_per_state_bucket(monkeypatch):
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    remember_last_env("dev-one")
    monkeypatch.setenv("STATE_BUCKET", "rig-bbbb2222")
    assert read_last_env() is None
    assert resolve_env_name() is None
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    assert resolve_env_name() == "dev-one"


def test_caches_do_nothing_outside_a_workspace(monkeypatch, tmp_path):
    monkeypatch.delenv("STATE_BUCKET", raising=False)
    monkeypatch.chdir(tmp_path)
    remember_last_env("dev-one")
    remember_last_session("dev-one", "ses_abcdef")
    assert read_last_env() is None
    assert read_last_session("dev-one") is None


def test_sessions_are_per_state_bucket(monkeypatch):
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    remember_last_session("api", "ses_aaaaaa", agent_type="opencode")
    monkeypatch.setenv("STATE_BUCKET", "rig-bbbb2222")
    assert read_last_session("api") is None
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    assert read_last_session("api") == ("ses_aaaaaa", "opencode")


# -- listing shows who owns each Environment -------------------------------


def test_list_always_shows_the_owner(monkeypatch, capsys):
    from unittest.mock import patch

    with (
        patch("cli.main._load_credentials"),
        patch("cli.main.StorageManager"),
        patch("cli.main.RemoteDevEnvironment") as cls,
    ):
        cls.return_value.list_environments.return_value = [{"name": "dev-1", "status": "running", "owner": "bob"}]
        monkeypatch.setenv("HETZNER_CLOUD_API_TOKEN", "tok")
        assert main(["list"]) == 0
    assert "dev-1 (running) [bob]" in capsys.readouterr().err


def test_targets_are_per_state_bucket_and_inert_outside_a_workspace(monkeypatch, tmp_path):
    from cli.devcontainers import DevTarget
    from cli.last_target import read_target, remember_target

    target = DevTarget(repo="app", config=".devcontainer/devcontainer.json")
    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    remember_target("api", target)
    assert read_target("api") == target
    monkeypatch.setenv("STATE_BUCKET", "rig-bbbb2222")
    assert read_target("api") is None
    monkeypatch.delenv("STATE_BUCKET")
    monkeypatch.chdir(tmp_path)
    remember_target("api", target)
    assert read_target("api") is None


def test_clear_last_session_and_last_env_use_the_current_bucket(monkeypatch, tmp_path):
    from cli.last_env import clear_last_env
    from cli.last_session import clear_last_session

    monkeypatch.setenv("STATE_BUCKET", "rig-aaaa1111")
    remember_last_session("api", "ses_aaaaaa")
    remember_last_session("web", "ses_bbbbbb")
    clear_last_session("api")
    assert read_last_session("api") is None and read_last_session("web")
    clear_last_session()
    assert read_last_session("web") is None
    remember_last_env("api")
    clear_last_env("other")
    assert read_last_env() == "api"
    clear_last_env("api")
    assert read_last_env() is None
    monkeypatch.delenv("STATE_BUCKET")
    monkeypatch.chdir(tmp_path)
    clear_last_env()
    clear_last_session()


def test_save_reports_failures_without_raising(env, monkeypatch):
    e, storage = env
    monkeypatch.setattr(storage, "upload_file", MagicMock(side_effect=RuntimeError("boom")))
    assert e.manager.save_local_key("api", PRIVATE, SHARED) is False
    monkeypatch.setattr(e.manager, "_ensure_state_bucket", lambda: False)
    assert e.manager.save_local_key("api", PRIVATE, SHARED) is False


def test_save_lets_a_missing_state_bucket_config_through(env, monkeypatch):
    from cli.state_bucket import StateBucketError

    e, _ = env
    monkeypatch.setattr(e.manager, "_ensure_state_bucket", MagicMock(side_effect=StateBucketError("x")))
    with pytest.raises(StateBucketError):
        e.manager.save_local_key("api", PRIVATE, SHARED)


def test_load_is_none_when_the_download_fails(env, monkeypatch):
    e, storage = env
    e.manager.save_local_key("api", PRIVATE, SHARED)
    monkeypatch.setattr(storage, "download_file", lambda *a, **k: False)
    assert e.manager.load_local_key("api", SHARED) is None


def test_current_scope_is_none_when_vars_cannot_be_read(monkeypatch):
    from cli import local_state, state_bucket

    monkeypatch.delenv("STATE_BUCKET", raising=False)
    monkeypatch.setattr(state_bucket, "read_state_bucket", MagicMock(side_effect=OSError("denied")))
    assert local_state.current_scope() is None


def test_temp_file_cleanup_failure_is_ignored(env, monkeypatch):
    e, _ = env
    real_unlink = os.unlink

    def flaky(path):
        real_unlink(path)
        raise OSError("already gone")

    monkeypatch.setattr("cli.remote_dev.os.unlink", flaky)
    assert e.manager.save_local_key("api", PRIVATE, SHARED)
    assert e.manager.load_local_key("api", SHARED) == PRIVATE
