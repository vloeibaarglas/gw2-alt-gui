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


# --- readiness gate: the worker waits for login resolution ---

import threading
import time

from gw2_alt_gui.queue import (
    _launch_queue_worker,
    begin_maintenance,
    end_maintenance,
    enqueue_launches,
    is_maintenance_active,
    maintenance_account_snapshot,
    update_worker,
)
from gw2_alt_gui.safety import (
    BaseLock,
    update_marker_present,
    write_update_marker,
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
    queue_mod._SPAWNING.clear()
    queue_mod._CONFIGURING.clear()
    queue_mod._MAINTENANCE_ACTIVE = False
    queue_mod._LAUNCH_WORKER_ALIVE = False
    queue_mod._GATE_TIMEOUTS["read-only"] = (
        queue_mod.LOGIN_GATE_TIMEOUT_SECS)
    queue_mod._GATE_TIMEOUTS["refresh"] = (
        queue_mod.REFRESH_LOGIN_GATE_TIMEOUT_SECS)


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


# --- stop-the-world update_worker -------------------------------------

class _FakeUpdateLauncher:
    """Stand-in for GW2Launcher for update_worker. Records the
    stop-the-world order; close/cleanup mutate the running/mounted
    sets the way real supervisors/overlays would."""

    def __init__(self, runtime_dir, accounts=("a", "b"), running=(),
                 mounted=(), stubborn=(), cleanup_failures=(),
                 image_fails=False, drop_results=None):
        self.runtime_dir = runtime_dir
        self.accounts = list(accounts)
        self.running = set(running)
        self.mounted = set(mounted)
        self.stubborn = set(stubborn)
        self.cleanup_failures = list(cleanup_failures)
        self.image_fails = image_fails
        self.drop_results = drop_results or {}
        self.order = []
        self.image_calls = 0
        self.dropped = []
        self.marker_during_image = None

    def running_accounts(self):
        return sorted(self.running)

    def mounted_accounts(self):
        return sorted(self.mounted)

    def running_or_mounted_accounts(self):
        return sorted(self.running | self.mounted)

    def close_account(self, name):
        self.order.append(f"close:{name}")
        if name not in self.stubborn:
            self.running.discard(name)

    def cleanup_all_overlays(self):
        self.order.append("cleanup-all")
        if self.cleanup_failures:
            return list(self.cleanup_failures)
        self.mounted.clear()
        return []

    def run_update_image_locked(self):
        self.order.append("image")
        self.image_calls += 1
        self.marker_during_image = update_marker_present(
            self.runtime_dir)
        if self.image_fails:
            raise RuntimeError("updater failed")

    def list_accounts(self):
        return list(self.accounts)

    def drop_shadowed_game_files(self, name):
        self.order.append(f"drop:{name}")
        self.dropped.append(name)
        return self.drop_results.get(name, ["Gw2.dat"])


def test_update_worker_single_run_stop_the_world_order(
        tmp_path, monkeypatch):
    # Two accounts exist and both are running/mounted, a launch is
    # queued: exactly ONE -image run, after queue stop, client
    # close, and overlay cleanup; marker present during the run
    # and cleared after shadow-drop.
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(
        tmp_path, running=("a", "b"), mounted=("a", "b"))
    queue_mod._LAUNCH_QUEUE.append("queued-acct")
    assert update_worker(launcher, close_timeout_secs=2,
                         poll_secs=0.01) is True
    assert launcher.image_calls == 1
    assert launcher.marker_during_image is True
    assert not update_marker_present(tmp_path)
    assert queue_mod._LAUNCH_QUEUE == []
    order = launcher.order
    assert order.index("close:a") < order.index("cleanup-all")
    assert order.index("cleanup-all") < order.index("image")
    assert order.index("image") < order.index("drop:a")
    assert launcher.dropped == ["a", "b"]
    assert not is_maintenance_active()
    assert any("Update completed" in e for e in events)


def test_update_worker_failure_leaves_marker_then_rerun_clears(
        tmp_path, monkeypatch):
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(tmp_path, image_fails=True)
    assert update_worker(launcher) is False
    assert launcher.image_calls == 1
    assert launcher.dropped == []  # no drop after a failed image
    assert update_marker_present(tmp_path)
    assert any("Update failed" in e and "Update didn't finish" in e
               for e in events)
    assert not is_maintenance_active()
    # Re-running Update is allowed with the marker present and
    # clears it on success.
    launcher.image_fails = False
    assert update_worker(launcher) is True
    assert launcher.image_calls == 2
    assert not update_marker_present(tmp_path)


def test_update_worker_abort_when_client_will_not_close(
        tmp_path, monkeypatch):
    # Graceful close fails: abort before marker/-image, nothing
    # force-killed, maintenance released so launches work again.
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(
        tmp_path, running=("a",), mounted=("a",), stubborn=("a",))
    assert update_worker(launcher, close_timeout_secs=0.05,
                         poll_secs=0.01) is False
    assert launcher.image_calls == 0
    assert "cleanup-all" not in launcher.order
    assert not update_marker_present(tmp_path)
    assert not is_maintenance_active()
    assert any("still running" in e and "No update was started" in e
               for e in events)


def test_update_worker_abort_when_overlay_cleanup_fails(
        tmp_path, monkeypatch):
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(
        tmp_path, mounted=("a",),
        cleanup_failures=[("a", "could not unmount")])
    assert update_worker(launcher) is False
    assert launcher.image_calls == 0
    assert not update_marker_present(tmp_path)
    assert any("could not unmount every overlay" in e for e in events)


def test_update_worker_abort_when_exclusive_lock_unavailable(
        tmp_path, monkeypatch):
    # An orphaned game / external holder keeps the shared lock:
    # exclusive fails, abort with no marker and no -image.
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(tmp_path)
    with BaseLock(tmp_path, mode="shared", account="orphan"):
        assert update_worker(launcher) is False
    assert launcher.image_calls == 0
    assert not update_marker_present(tmp_path)
    assert any("Update aborted" in e for e in events)


def test_update_worker_abort_while_configuring(tmp_path, monkeypatch):
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(tmp_path)
    mark_configuring("a")
    try:
        assert update_worker(launcher) is False
    finally:
        unmark_configuring("a")
    assert launcher.image_calls == 0
    assert not update_marker_present(tmp_path)
    assert any("Configure is running for a" in e for e in events)


def test_update_worker_shadow_drop_failure_leaves_marker(
        tmp_path, monkeypatch):
    # Marker clears only after image AND shadow-drop succeed.
    _reset_queue_state()
    monkeypatch.setattr(queue_mod, "log_event", lambda e: None)
    launcher = _FakeUpdateLauncher(
        tmp_path, drop_results={"b": None})
    assert update_worker(launcher) is False
    assert launcher.image_calls == 1
    assert update_marker_present(tmp_path)


def test_enqueue_refused_during_maintenance_and_marker(
        tmp_path, monkeypatch):
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    procs = _enqueue_with_fake_popen(monkeypatch)
    assert begin_maintenance()
    try:
        enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30)
        assert queue_mod._LAUNCH_QUEUE == []
        assert procs == []
        assert any("maintenance is in progress" in e for e in events)
    finally:
        end_maintenance()
    write_update_marker(tmp_path)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30)
    assert queue_mod._LAUNCH_QUEUE == []
    assert procs == []
    assert any("Update didn't finish" in e for e in events)
    _reset_queue_state()


def test_worker_refuses_queued_launches_when_maintenance_claimed(
        tmp_path, monkeypatch):
    # A launch queued before maintenance was claimed is refused by
    # the worker, not spawned into the maintenance window.
    _reset_queue_state()
    procs = []
    events = []

    def _fake_popen(cmd, **kwargs):
        proc = _GateProc()
        procs.append(proc)
        return proc

    monkeypatch.setattr(queue_mod, "popen_cmd", _fake_popen)
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    queue_mod._LAUNCH_QUEUE.extend(["alt1"])
    assert begin_maintenance()
    thread = threading.Thread(
        target=_launch_queue_worker,
        args=(0.05, 4, tmp_path, 30), daemon=True)
    thread.start()
    try:
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert procs == []
        assert queue_mod._LAUNCH_QUEUE == []
        assert any("cancelled queued" in e for e in events)
    finally:
        end_maintenance()
        _reset_queue_state()


def test_maintenance_account_snapshot(tmp_path):
    _reset_queue_state()
    launcher = _FakeUpdateLauncher(
        tmp_path, running=("b",), mounted=("a", "b"))
    queue_mod._LAUNCH_QUEUE.append("queued-acct")
    mark_configuring("cfg")
    try:
        snapshot = maintenance_account_snapshot(launcher)
    finally:
        unmark_configuring("cfg")
        _reset_queue_state()
    assert snapshot["queued"] == ["queued-acct"]
    assert snapshot["running"] == ["b"]
    assert snapshot["mounted"] == ["a", "b"]
    assert snapshot["configuring"] == ["cfg"]


# --- writable (refresh) launches: flag reaches the supervisor ---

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


def test_enqueue_multiple_writable_launches_all_flagged(
        tmp_path, monkeypatch):
    # Several accounts may refresh in one batch: each is queued
    # writable and spawned with --normal-launch, one at a time under
    # the login gate. The tripwire, not a launch-count limit, is the
    # disk protection.
    from gw2_alt_gui.login_status import write_login_status
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    enqueue_launches(["alt1", "alt2", "alt3"], 0.05, 4, tmp_path, 30,
                     normal=True)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        time.sleep(0.4)
        assert len(procs) == 1  # gated on alt1's login phase
        write_login_status(tmp_path, "alt1", "launched")
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
        write_login_status(tmp_path, "alt2", "launched")
        assert _wait_until(lambda: len(procs) == 3, timeout=5)
        assert [p.cmd[-3:] for p in procs] == [
            ["--supervisor", "alt1", "--normal-launch"],
            ["--supervisor", "alt2", "--normal-launch"],
            ["--supervisor", "alt3", "--normal-launch"]]
    finally:
        _drain_worker(procs)


def test_second_writable_launch_allowed_while_one_runs(
        tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30, normal=True)
    try:
        assert _wait_until(lambda: len(procs) == 1)
        from gw2_alt_gui.login_status import write_login_status
        write_login_status(tmp_path, "alt1", "launched")
        enqueue_launches(["alt2"], 0.05, 4, tmp_path, 30, normal=True)
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
        assert procs[1].cmd[-1] == "--normal-launch"
    finally:
        _drain_worker(procs)
        _reset_queue_state()


# --- step 3: base-behind halt ------------------------------------------

def test_enqueue_refused_for_every_mode_while_base_behind(
        tmp_path, monkeypatch):
    # The tripwire proved the archive stale: a read-only client would
    # crash on startup, a writable one would copy the archive. Both
    # are refused with the classification until Update succeeds.
    from gw2_alt_gui.safety import write_base_behind
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    write_base_behind(tmp_path, "alt9", "Gw2.dat grew by 1 bytes")
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30, normal=True)
    enqueue_launches(["alt2"], 0.05, 4, tmp_path, 30)
    time.sleep(0.3)
    assert procs == []
    assert queue_mod._LAUNCH_QUEUE == []
    refusals = [e for e in events if "Launch refused" in e
                and "Base install is behind" in e]
    assert len(refusals) == 2
    _reset_queue_state()


def test_worker_cancels_every_queued_launch_when_halt_appears(
        tmp_path, monkeypatch):
    # The tripwire killed a refresh client while others were still
    # queued behind the slot limit. Everything queued is cancelled —
    # read-only launches included, they would crash against the
    # stale archive. The already-running client is left alone.
    from gw2_alt_gui.safety import write_base_behind
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    # max_clients=1: alt1 runs, alt2 (writable) + alt3 queue behind.
    enqueue_launches(["alt1"], 0.05, 1, tmp_path, 30)
    assert _wait_until(lambda: len(procs) == 1)
    from gw2_alt_gui.login_status import write_login_status
    write_login_status(tmp_path, "alt1", "launched")
    enqueue_launches(["alt2"], 0.05, 1, tmp_path, 30, normal=True)
    enqueue_launches(["alt3"], 0.05, 1, tmp_path, 30)
    write_base_behind(tmp_path, "alt9", "Gw2.dat grew by 1 bytes")
    try:
        assert _wait_until(
            lambda: any("Launches halted" in e for e in events),
            timeout=5)
        assert queue_mod._LAUNCH_QUEUE == []
        assert len(procs) == 1  # alt2 and alt3 never spawned
        assert procs[0].poll() is None  # alt1 untouched
    finally:
        _drain_worker(procs)


def test_update_success_clears_base_behind_halt(tmp_path, monkeypatch):
    from gw2_alt_gui.safety import (
        base_behind_present,
        write_base_behind,
    )
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    write_base_behind(tmp_path, "alt9", "Gw2.dat grew by 1 bytes")
    launcher = _FakeUpdateLauncher(tmp_path)
    assert update_worker(launcher) is True
    assert not base_behind_present(tmp_path)
    assert any("base-behind halt cleared" in e for e in events)


def test_update_failure_keeps_base_behind_halt(tmp_path, monkeypatch):
    from gw2_alt_gui.safety import (
        base_behind_present,
        write_base_behind,
    )
    _reset_queue_state()
    monkeypatch.setattr(queue_mod, "log_event", lambda e: None)
    write_base_behind(tmp_path, "alt9", "Gw2.dat grew by 1 bytes")
    launcher = _FakeUpdateLauncher(tmp_path, image_fails=True)
    assert update_worker(launcher) is False
    assert base_behind_present(tmp_path)


# --- step 4: per-mode gate, enqueue plan, update completion ----------

def test_gate_timeout_for_mode_defaults_and_custom():
    from gw2_alt_gui.queue import gate_timeout_for_mode
    assert gate_timeout_for_mode(False) == 90
    assert gate_timeout_for_mode(True) == 600
    assert gate_timeout_for_mode(False, 45, 900) == 45
    assert gate_timeout_for_mode(True, 45, 900) == 900


def test_worker_refresh_launch_gates_longer_than_readonly(
        tmp_path, monkeypatch):
    # A writable refresh launch holds the gate past the read-only
    # timeout; the next launch starts only on login resolution.
    _reset_queue_state()
    procs = []
    events = []

    def _fake_popen(cmd, **kwargs):
        proc = _GateProc()
        proc.cmd = cmd
        procs.append(proc)
        return proc

    monkeypatch.setattr(queue_mod, "popen_cmd", _fake_popen)
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    queue_mod._LAUNCH_QUEUE.extend(["alt1", "alt2"])
    queue_mod._NORMAL_QUEUED.add("alt1")
    thread = threading.Thread(
        target=_launch_queue_worker,
        args=(0.05, 4, tmp_path, 0.2, 30),
        daemon=True)
    thread.start()
    try:
        assert _wait_until(lambda: len(procs) == 1)
        assert "--normal-launch" in procs[0].cmd
        time.sleep(0.7)
        assert len(procs) == 1, (
            "refresh gate released on the read-only timeout")
        (tmp_path / "alt1.login-status").write_text("launched\n")
        assert _wait_until(lambda: len(procs) == 2)
    finally:
        _stop_worker(thread, procs)


def test_worker_readonly_gate_timeout_log_names_mode(
        tmp_path, monkeypatch):
    _reset_queue_state()
    thread, procs, events = _start_worker(
        monkeypatch, tmp_path, ["alt1", "alt2"],
        gate_timeout_secs=0.2)
    try:
        assert _wait_until(lambda: len(procs) == 2, timeout=5)
        assert any("read-only login gate timed out" in e
                   for e in events)
    finally:
        _stop_worker(thread, procs)


class _FakePlanLauncher:
    """Launcher stand-in for enqueue fingerprint/plan logging."""

    def __init__(self, runtime_dir):
        self.runtime_dir = runtime_dir
        self.fingerprint = {
            "archive_name": "Gw2.dat", "archive_size": 100,
            "archive_mtime_ns": 1, "exe_name": "Gw2-64.exe",
            "exe_size": 10, "exe_mtime_ns": 2}

    def check_base_fingerprint(self):
        from gw2_alt_gui.base_state import check_fingerprint
        return check_fingerprint(self.runtime_dir, self.fingerprint)

    def launch_plan(self, name, state=None):
        from gw2_alt_gui.base_state import launch_plan
        return launch_plan(
            backup_verified=True, stamp=None,
            epoch=state.epoch if state is not None else 1,
            upper_archive_present=False,
            update_in_progress=(
                state.update_in_progress
                if state is not None else False),
            base_behind=(
                state.base_behind if state is not None else False))

    def update_block_message(self):
        from gw2_alt_gui.base_state import (
            base_state_corrupt_detail,
            corrupt_base_state_message,
        )
        detail = base_state_corrupt_detail(self.runtime_dir)
        return (corrupt_base_state_message(detail)
                if detail is not None else None)


def test_enqueue_checks_fingerprint_and_logs_plan(
        tmp_path, monkeypatch):
    # External change between enqueues bumps the epoch at the queue
    # check; the plan logs needs-refresh with its why, and the
    # pressed read-only button mode is unchanged (mismatch logged).
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakePlanLauncher(tmp_path)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30,
                     refresh_gate_timeout_secs=60,
                     launcher=launcher)
    assert _wait_until(lambda: len(procs) == 1)
    assert any("initialized base-state.json at epoch 1" in e
               for e in events)
    assert any("Launch plan for alt1: needs-refresh" in e
               and "stamp is unknown" in e
               for e in events)
    _drain_worker(procs)
    launcher.fingerprint = dict(
        launcher.fingerprint, archive_size=101)
    enqueue_launches(["alt2"], 0.05, 4, tmp_path, 30,
                     refresh_gate_timeout_secs=60,
                     launcher=launcher)
    try:
        assert _wait_until(lambda: len(procs) == 2)
        assert any("base fingerprint changed" in e
                   and "epoch 1 -> 2" in e for e in events)
        assert any("Launch plan for alt2: needs-refresh" in e
                   for e in events)
    finally:
        _drain_worker(procs)


def test_enqueue_refused_on_corrupt_base_state(tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    (tmp_path / "base-state.json").write_text("corrupt!")
    launcher = _FakePlanLauncher(tmp_path)
    enqueue_launches(["alt1"], 0.05, 4, tmp_path, 30,
                     launcher=launcher)
    time.sleep(0.3)
    assert procs == []
    assert queue_mod._LAUNCH_QUEUE == []
    assert any("Base state is corrupt" in e for e in events)
    _reset_queue_state()


def test_update_completion_records_epoch_bump_and_noop(
        tmp_path, monkeypatch):
    # Successful Update records the final fingerprint: changed
    # fingerprint bumps epoch; a second no-op update does not.
    from gw2_alt_gui.base_state import load_base_state
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _FakeUpdateLauncher(tmp_path)
    fingerprint = {
        "archive_name": "Gw2.dat", "archive_size": 100,
        "archive_mtime_ns": 1, "exe_name": "Gw2-64.exe",
        "exe_size": 10, "exe_mtime_ns": 2}
    from gw2_alt_gui.base_state import (
        check_fingerprint,
        complete_successful_update,
    )
    check_fingerprint(tmp_path, fingerprint)
    launcher.complete_base_update = lambda: (
        complete_successful_update(
            tmp_path,
            fingerprint=dict(fingerprint, archive_size=101)))
    assert update_worker(launcher) is True
    assert load_base_state(tmp_path).epoch == 2
    assert any("epoch 1 -> 2" in e for e in events)
    launcher.complete_base_update = lambda: (
        complete_successful_update(
            tmp_path,
            fingerprint=dict(fingerprint, archive_size=101)))
    assert update_worker(launcher) is True
    assert load_base_state(tmp_path).epoch == 2
    assert any("fingerprint unchanged; epoch 2" in e for e in events)


def test_update_replaces_corrupt_base_state(tmp_path, monkeypatch):
    from gw2_alt_gui.base_state import load_base_state
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    (tmp_path / "base-state.json").write_text("corrupt!")
    launcher = _FakeUpdateLauncher(tmp_path)
    assert update_worker(launcher) is True
    assert launcher.marker_during_image is True
    state = load_base_state(tmp_path)
    assert state.update_in_progress is False
    assert any("replaced corrupt base-state.json" in e
               for e in events)
    assert list(tmp_path.glob("base-state.json.corrupt-*"))
