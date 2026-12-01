"""Safety helpers (safety.py): unmount verification and the exclusive
lockfile. These exercise module globals that only exist at runtime."""
import subprocess
import sys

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


def test_exclusive_lock_reclaims_live_unrelated_pid(tmp_path):
    # A live pid that is clearly NOT this launcher (pid reuse after a
    # crash) must not block acquisition forever: the cmdline check in
    # acquire() reclaims it. The pytest process itself is not a safe
    # "unrelated" pid — its cmdline may name the repo — so spawn a
    # child whose cmdline contains no gw2_alt_gui / gw2-alt-gui.
    # NOTE: sys.executable is NOT usable here either: under `uv run`
    # it is <repo>/.venv/bin/python, and the repo dir itself is named
    # gw2-alt-gui-fork, so its cmdline contains "gw2-alt-gui" and the
    # child would (correctly, per the substring check) look like the
    # launcher. /usr/bin/python3 has no such path component.
    child = subprocess.Popen(
        ["/usr/bin/python3", "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "using_base_install.lock").write_text(str(child.pid))
        with ExclusiveLock(tmp_path):
            pass
    finally:
        child.terminate()
        child.wait(timeout=10)


def test_exclusive_lock_blocks_live_launcher_pid(tmp_path):
    # A live pid whose cmdline names the launcher IS a running
    # instance: acquisition must refuse. argv[0] is "gw2-alt-gui"
    # (via executable=), so /proc/<pid>/cmdline contains it.
    child = subprocess.Popen(
        ["gw2-alt-gui", "-c", "import time; time.sleep(30)"],
        executable=sys.executable)
    try:
        (tmp_path / "using_base_install.lock").write_text(str(child.pid))
        try:
            ExclusiveLock(tmp_path).acquire()
        except Exception as exc:
            assert "already running" in str(exc)
        else:
            raise AssertionError(
                "acquire should have refused a live launcher pid")
    finally:
        child.terminate()
        child.wait(timeout=10)


def test_settings_round_trip(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(config_mod, "SETTINGS_FILE", settings_file)
    assert load_settings() == {"window_placements": {}}
    save_settings({"window_placements": {"a": {"x": 1, "y": 2, "width": 3, "height": 4}}})
    assert load_settings()["window_placements"]["a"]["width"] == 3
