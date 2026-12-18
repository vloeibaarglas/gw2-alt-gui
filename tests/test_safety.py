"""Safety helpers (safety.py): unmount verification, the shared/
exclusive base-install flock, and the interrupted-update flag in
base-state.json."""
import os
import subprocess
import sys

import pytest

import gw2_alt_gui.config as config_mod
from gw2_alt_gui.config import load_settings, save_settings
from gw2_alt_gui.safety import (
    BaseLock,
    BaseLockUnavailable,
    clear_update_marker,
    safe_unmount,
    update_marker_path,
    update_marker_present,
    write_update_marker,
)


def test_safe_unmount_not_mounted_returns_true(tmp_path):
    # A path that is not a mountpoint needs no unmounting.
    assert safe_unmount(tmp_path / "not-a-mount") is True


def test_base_lock_shared_holders_coexist_exclusive_refused(tmp_path):
    # Supervisors hold the lock shared: any number coexist, and an
    # exclusive maintenance attempt is refused while they do.
    first = BaseLock(tmp_path, mode="shared", account="alt1").acquire()
    second = BaseLock(tmp_path, mode="shared", account="alt2").acquire()
    try:
        assert first.held and second.held
        assert first.fd is not None and second.fd is not None
        with pytest.raises(BaseLockUnavailable,
                           match="exclusive base-install lock"):
            BaseLock(tmp_path, mode="exclusive",
                     operation="Update").acquire()
    finally:
        first.release()
        second.release()
    # Once every shared holder releases, exclusive succeeds. The
    # lock file itself persists (never unlinked: that would split
    # the lock across inodes).
    with BaseLock(tmp_path, mode="exclusive", operation="Update"):
        assert (tmp_path / "using_base_install.lock").exists()
    assert (tmp_path / "using_base_install.lock").exists()


def test_base_lock_exclusive_refuses_shared(tmp_path):
    # The supervisor side: maintenance holding exclusive means a
    # launch's shared attempt fails closed.
    with BaseLock(tmp_path, mode="exclusive", operation="Configure",
                  account="alt1"):
        with pytest.raises(BaseLockUnavailable,
                           match="shared base-install lock"):
            BaseLock(tmp_path, mode="shared",
                     account="alt2").acquire()


def test_base_lock_released_on_holder_death(tmp_path):
    # flock is kernel-held: a holder process that dies (here:
    # killed) releases it with no stale-lock reclaim logic.
    code = (
        "import os, sys, time\n"
        "sys.path.insert(0, os.environ['GW2_SRC'])\n"
        "from gw2_alt_gui.safety import BaseLock\n"
        "lock = BaseLock(os.environ['GW2_RUNTIME'], mode='shared')\n"
        "lock.acquire()\n"
        "print('held', flush=True)\n"
        "time.sleep(30)\n")
    env = dict(os.environ)
    env["GW2_RUNTIME"] = str(tmp_path)
    env["GW2_SRC"] = str(
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "src")
    child = subprocess.Popen(
        [sys.executable, "-c", code], env=env,
        stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "held"
        with pytest.raises(BaseLockUnavailable):
            BaseLock(tmp_path, mode="exclusive").acquire()
        child.kill()
        child.wait(timeout=10)
        # Death released it: exclusive now succeeds.
        with BaseLock(tmp_path, mode="exclusive"):
            pass
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


def test_base_lock_fd_inheritance_keeps_lock_after_parent_release(
        tmp_path):
    # The orphan backstop at the Python level: a child spawned with
    # pass_fds=(lock.fd,) shares the open file description, so the
    # shared lock stays held after the parent releases its fd, and
    # drops only when the child exits. (Whether umu/Proton preserve
    # the fd into the final game process is live-verification
    # territory; this pins the mechanism we control.)
    lock = BaseLock(tmp_path, mode="shared", account="alt1").acquire()
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        pass_fds=(lock.fd,))
    try:
        lock.release()
        with pytest.raises(BaseLockUnavailable):
            BaseLock(tmp_path, mode="exclusive").acquire()
        child.terminate()
        child.wait(timeout=10)
        with BaseLock(tmp_path, mode="exclusive"):
            pass
    finally:
        lock.release()
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


def test_update_marker_lifecycle(tmp_path):
    assert not update_marker_present(tmp_path)
    path = write_update_marker(tmp_path)
    # Step 4: the flag lives in base-state.json, not a marker file.
    assert path == tmp_path / "base-state.json"
    assert update_marker_present(tmp_path)
    assert '"update_in_progress": true' in path.read_text()
    assert not (tmp_path / "update_in_progress").exists()
    clear_update_marker(tmp_path)
    assert not update_marker_present(tmp_path)
    # Clearing an absent flag is a no-op, not an error.
    clear_update_marker(tmp_path)
    assert update_marker_path(tmp_path).name == "base-state.json"


def test_settings_round_trip(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(config_mod, "SETTINGS_FILE", settings_file)
    assert load_settings() == {"window_placements": {}}
    save_settings({"window_placements": {"a": {"x": 1, "y": 2, "width": 3, "height": 4}}})
    assert load_settings()["window_placements"]["a"]["width"] == 3
