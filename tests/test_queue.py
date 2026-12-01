"""account_status (queue.py): one account's list status.

account_status(launcher, name) needs only launcher.runtime_dir; the
branches are driven by the Configure marker set, the module-level
launch queue, pid-file liveness (pid_file_is_live, which removes a
dead pid file), and whether the account dir is a mountpoint.
"""
import os
import types

import gw2_alt_gui.queue as queue_mod
from gw2_alt_gui.queue import (
    account_status,
    mark_configuring,
    unmark_configuring,
)


def _launcher(tmp_path):
    return types.SimpleNamespace(runtime_dir=tmp_path)


def test_account_status_dead_pid_is_stopped_and_pid_file_removed(tmp_path):
    launcher = _launcher(tmp_path)
    (tmp_path / "acct.pid").write_text("999999")
    assert account_status(launcher, "acct") == "Stopped"
    assert not (tmp_path / "acct.pid").exists()


def test_account_status_live_pid_is_running(tmp_path):
    launcher = _launcher(tmp_path)
    (tmp_path / "acct.pid").write_text(str(os.getpid()))
    assert account_status(launcher, "acct") == "Running"
    # A live pid file is left in place.
    assert (tmp_path / "acct.pid").exists()


def test_account_status_no_pid_file_is_stopped(tmp_path):
    launcher = _launcher(tmp_path)
    assert account_status(launcher, "acct") == "Stopped"


def test_account_status_queued(tmp_path):
    # is_queued reads the module-level _LAUNCH_QUEUE list (no marker
    # files involved); append directly and clean up afterwards.
    launcher = _launcher(tmp_path)
    queue_mod._LAUNCH_QUEUE.append("acct")
    try:
        assert account_status(launcher, "acct") == "Queued"
    finally:
        queue_mod._LAUNCH_QUEUE.remove("acct")


def test_account_status_configuring(tmp_path):
    launcher = _launcher(tmp_path)
    mark_configuring("acct")
    try:
        assert account_status(launcher, "acct") == "Running (Configure)"
    finally:
        unmark_configuring("acct")
    assert account_status(launcher, "acct") == "Stopped"


def test_account_status_mounted_idle(tmp_path, monkeypatch):
    # is_mounted is os.path.ismount in reality; stub it in the queue
    # module namespace to exercise the "Mounted (Idle)" branch.
    launcher = _launcher(tmp_path)
    monkeypatch.setattr(queue_mod, "is_mounted", lambda path: True)
    assert account_status(launcher, "acct") == "Mounted (Idle)"
