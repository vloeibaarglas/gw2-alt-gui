"""Safety helpers (safety.py): unmount verification and the exclusive
lockfile. These exercise module globals that only exist at runtime."""
import gw2_alt_gui.config as config_mod
from gw2_alt_gui.config import load_settings, save_settings
from gw2_alt_gui.safety import ExclusiveLock, safe_unmount


def test_safe_unmount_not_mounted_returns_true(tmp_path):
    # A path that is not a mountpoint needs no unmounting.
    assert safe_unmount(tmp_path / "not-a-mount") is True


def test_exclusive_lock_acquire_release(tmp_path):
    lock = ExclusiveLock(tmp_path)
    with lock:
        assert lock.path.exists()
        assert lock.path.read_text().strip().isdigit()
        second = ExclusiveLock(tmp_path)
        try:
            second.acquire()
        except Exception as exc:
            assert "already running" in str(exc)
        else:
            raise AssertionError("second acquire should have refused")
    assert not lock.path.exists()


def test_exclusive_lock_reclaims_dead_pid(tmp_path):
    stale = tmp_path / "using_base_install.lock"
    stale.write_text("999999")  # no such pid
    with ExclusiveLock(tmp_path):
        pass
    assert not stale.exists()


def test_settings_round_trip(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(config_mod, "SETTINGS_FILE", settings_file)
    assert load_settings() == {"window_placements": {}}
    save_settings({"window_placements": {"a": {"x": 1, "y": 2, "width": 3, "height": 4}}})
    assert load_settings()["window_placements"]["a"]["width"] == 3
