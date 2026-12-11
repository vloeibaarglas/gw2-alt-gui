"""account_status (queue.py): one account's list status.

account_status(launcher, name) needs only launcher.runtime_dir; the
branches are driven by the Configure marker set, the module-level
launch queue, pid-file liveness (pid_file_is_live, which removes a
dead pid file), and whether the account dir is a mountpoint.
"""
import os
import types

import pytest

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


# --- readiness gate: the worker waits for login resolution ---

import threading
import time

from gw2_alt_gui.queue import (
    _launch_queue_worker,
    enqueue_launches,
    update_batch_worker,
)


class _GateProc:
    """Stand-in for a supervisor process: alive until told to exit."""

    def __init__(self):
        self.alive = True

    def poll(self):
        return None if self.alive else 0


def _reset_queue_state():
    queue_mod._LAUNCH_QUEUE.clear()
    queue_mod._LAUNCH_RUNNING.clear()
    queue_mod._NORMAL_QUEUED.clear()
    queue_mod._NORMAL_RUNNING.clear()
    queue_mod._LAUNCH_WORKER_ALIVE = False


def _wait_until(predicate, timeout=5.0, interval=0.05):
    """True when `predicate` becomes true within `timeout`."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _stop_worker(thread, procs):
    """Kill the fake supervisors, clear the queue, and wait for the
    worker thread to drain (it exits when the queue is empty and no
    supervisors are running)."""
    for proc in procs:
        proc.alive = False
    queue_mod._LAUNCH_QUEUE.clear()
    thread.join(timeout=5)
    assert not thread.is_alive()
    _reset_queue_state()


def _start_worker(monkeypatch, tmp_path, names, delay=0.05, max_clients=4,
                  gate_timeout_secs=30):
    """Run the worker in a thread with a fake popen_cmd; return
    (thread, procs, events). `names` are queued BEFORE the thread
    starts, or the worker's first iteration sees an empty queue and
    exits. The caller owns teardown via _stop_worker."""
    procs = []
    events = []

    def _fake_popen(cmd, **kwargs):
        proc = _GateProc()
        procs.append(proc)
        return proc

    monkeypatch.setattr(queue_mod, "popen_cmd", _fake_popen)
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    queue_mod._LAUNCH_QUEUE.extend(names)
    thread = threading.Thread(
        target=_launch_queue_worker,
        args=(delay, max_clients, tmp_path, gate_timeout_secs),
        daemon=True)
    thread.start()
    return thread, procs, events


def test_worker_waits_for_login_status_before_next_launch(
        tmp_path, monkeypatch):
    # alt1 starts; alt2 must NOT start until alt1's supervisor writes
    # its login status — even though a client slot is free.
    _reset_queue_state()
    thread, procs, events = _start_worker(monkeypatch, tmp_path, ["alt1", "alt2"])
    try:
        assert _wait_until(lambda: len(procs) == 1)
        time.sleep(0.6)
        assert len(procs) == 1, "alt2 started before alt1 resolved"
        (tmp_path / "alt1.login-status").write_text("clicked\n")
        assert _wait_until(lambda: len(procs) == 2)
        assert any("login phase resolved (clicked)" in e for e in events)
    finally:
        _stop_worker(thread, procs)


def test_worker_gate_timeout_releases(tmp_path, monkeypatch):
    # No status file ever appears and the supervisor stays alive:
    # the gate releases on timeout and the next launch proceeds.
    _reset_queue_state()
    thread, procs, events = _start_worker(
        monkeypatch, tmp_path, ["alt1", "alt2"], gate_timeout_secs=1.0)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
        assert any("login gate timed out" in e for e in events)
    finally:
        _stop_worker(thread, procs)


def test_worker_gate_released_on_supervisor_exit(
        tmp_path, monkeypatch):
    # The supervisor exits before its login resolves: the gate
    # releases on the exit, without waiting for a status file or
    # the timeout.
    _reset_queue_state()
    thread, procs, events = _start_worker(
        monkeypatch, tmp_path, ["alt1", "alt2"], gate_timeout_secs=30)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        threading.Timer(0.3, lambda: setattr(procs[0], "alive", False)
                        ).start()
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
        assert any("supervisor exited before login resolved" in e
                   for e in events)
    finally:
        _stop_worker(thread, procs)


def test_worker_clears_stale_status_file(tmp_path, monkeypatch):
    # A status file left over from an earlier run must not satisfy
    # this run's gate: the worker clears it before spawning, and
    # alt2 waits for a FRESH status.
    _reset_queue_state()
    (tmp_path / "alt1.login-status").write_text("clicked\n")
    thread, procs, events = _start_worker(monkeypatch, tmp_path, ["alt1", "alt2"])
    try:
        assert _wait_until(lambda: len(procs) == 1)
        assert not (tmp_path / "alt1.login-status").exists()
        time.sleep(0.6)
        assert len(procs) == 1, "stale status file satisfied the gate"
        (tmp_path / "alt1.login-status").write_text("gave-up\n")
        assert _wait_until(lambda: len(procs) == 2)
        assert any("login phase resolved (gave-up)" in e for e in events)
    finally:
        _stop_worker(thread, procs)


def test_worker_without_runtime_dir_has_no_gate(tmp_path, monkeypatch):
    # runtime_dir=None (the old call shape): the gate is disabled
    # and the next launch starts on slot availability, as before.
    _reset_queue_state()
    procs = []
    events = []

    def _fake_popen(cmd, **kwargs):
        proc = _GateProc()
        procs.append(proc)
        return proc

    monkeypatch.setattr(queue_mod, "popen_cmd", _fake_popen)
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    queue_mod._LAUNCH_QUEUE.extend(["alt1", "alt2"])
    thread = threading.Thread(
        target=_launch_queue_worker, args=(0.05, 4, None, 30),
        daemon=True)
    thread.start()
    try:
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
    finally:
        _stop_worker(thread, procs)


def test_enqueue_launches_passes_runtime_dir(tmp_path, monkeypatch):
    # The public entry point wires the runtime dir through, so a
    # normal Run from the GUI gets the gate.
    _reset_queue_state()
    procs = []
    events = []

    def _fake_popen(cmd, **kwargs):
        proc = _GateProc()
        procs.append(proc)
        return proc

    monkeypatch.setattr(queue_mod, "popen_cmd", _fake_popen)
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    enqueue_launches(["alt1", "alt2"], 0.05, 4, tmp_path)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        time.sleep(0.6)
        assert len(procs) == 1
        (tmp_path / "alt1.login-status").write_text("clicked\n")
        assert _wait_until(lambda: len(procs) == 2)
    finally:
        # The worker was started by enqueue_launches; stop it the
        # same way (the thread is not returned, so find it by the
        # alive flag and the drained state).
        for proc in procs:
            proc.alive = False
        queue_mod._LAUNCH_QUEUE.clear()
        assert _wait_until(
            lambda: not queue_mod._LAUNCH_WORKER_ALIVE, timeout=5)
        _reset_queue_state()


# --- update_batch_worker: failure summary + shadowed-file drop ---

class _FakeUpdateLauncher:
    """Stand-in for GW2Launcher for update_batch_worker: run_exclusive
    records and optionally raises; the drop records and returns a
    canned result per account."""

    def __init__(self, accounts, fail=(), drop_results=None):
        self.accounts = list(accounts)
        self.fail = set(fail)
        self.drop_results = drop_results or {}
        self.updated = []
        self.dropped = []

    def run_exclusive(self, name, args):
        assert args == ["-image"]
        self.updated.append(name)
        if name in self.fail:
            raise RuntimeError(f"updater failed for {name}")

    def list_accounts(self):
        return list(self.accounts)

    def drop_shadowed_game_files(self, name):
        self.dropped.append(name)
        return self.drop_results.get(name, ["Gw2.dat"])


def test_update_batch_worker_reports_failures_and_drops_shadows(monkeypatch):
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(["a", "b"], fail={"b"})
    failed = update_batch_worker(launcher, ["a", "b"])
    assert failed == ["b"]
    assert launcher.updated == ["a", "b"]
    assert any("Update failed for b" in e for e in events)
    assert any("Batch update completed with failures: b" in e for e in events)
    assert not any(e == "Batch update completed." for e in events)
    # At least one update succeeded, so shadows are dropped for every
    # account — including the failed one (its files are the base's).
    assert launcher.dropped == ["a", "b"]


def test_update_batch_worker_all_failures_no_drop(monkeypatch):
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(["a", "b"], fail={"a", "b"})
    failed = update_batch_worker(launcher, ["a", "b"])
    assert failed == ["a", "b"]
    assert any("Batch update completed with failures: a, b" in e
               for e in events)
    # No success: the base may be partial, so the shadowed copies
    # stay — they are the safer consistent files.
    assert launcher.dropped == []


def test_update_batch_worker_all_success_plain_summary(monkeypatch):
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(["a", "b"])
    assert update_batch_worker(launcher, ["a", "b"]) == []
    assert any(e == "Batch update completed." for e in events)
    assert launcher.dropped == ["a", "b"]


def test_update_batch_worker_logs_skipped_drop(monkeypatch):
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(
        ["a", "b"], drop_results={"b": None})
    assert update_batch_worker(launcher, ["a", "b"]) == []
    assert any("Shadowed-file drop skipped for b" in e for e in events)
    assert any("Dropped shadowed game files for a" in e for e in events)


# --- normal launches: single at a time, flag reaches the supervisor ---

def _enqueue_with_fake_popen(monkeypatch):
    """Fake popen_cmd capturing supervisor commands; returns procs
    (each records its cmd and stays alive until told to exit)."""
    procs = []

    def _fake_popen(cmd, **kwargs):
        proc = _GateProc()
        proc.cmd = cmd
        procs.append(proc)
        return proc

    monkeypatch.setattr(queue_mod, "popen_cmd", _fake_popen)
    return procs


def _drain_worker(procs):
    """Stop fake supervisors and wait for the enqueue-started worker
    to drain (it exits when the queue is empty and nothing runs)."""
    for proc in procs:
        proc.alive = False
    queue_mod._LAUNCH_QUEUE.clear()
    assert _wait_until(
        lambda: not queue_mod._LAUNCH_WORKER_ALIVE, timeout=5)
    _reset_queue_state()


def test_enqueue_normal_launch_passes_flag(tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30, normal=True)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        assert procs[0].cmd[-3:] == ["--supervisor", "alt1",
                                     "--normal-launch"]
    finally:
        _drain_worker(procs)


def test_enqueue_regular_launch_has_no_normal_flag(tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        assert "--normal-launch" not in procs[0].cmd
    finally:
        _drain_worker(procs)


def test_enqueue_normal_launch_rejects_multiple_names(tmp_path, monkeypatch):
    _reset_queue_state()
    with pytest.raises(ValueError, match="exactly one account"):
        enqueue_launches(["a", "b"], 0.05, 4, tmp_path, 30, normal=True)


def test_enqueue_normal_launch_refused_while_one_runs(
        tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30, normal=True)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        # A second normal launch — a different account — is refused
        # while the first is running.
        enqueue_launches(["alt2"], 0.05, 4, tmp_path, 30, normal=True)
        time.sleep(0.6)
        assert len(procs) == 1
        assert any("already queued/running" in e for e in events)
        # Once the first normal launch exits, a new one is allowed.
        _drain_worker(procs)
        enqueue_launches(["alt2"], 0.05, 4, tmp_path, 30, normal=True)
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
        assert procs[1].cmd[-1] == "--normal-launch"
    finally:
        _drain_worker(procs)
        _reset_queue_state()
