"""Queued multi-launch: a shared queue served by a single worker
thread, plus the Configure-running markers and account status helpers
used by the GUI list."""
import sys
import threading
import time

from .events import log_event
from .login_status import (
    clear_login_status,
    read_login_status_detail,
)
from .proc import popen_cmd
from .safety import is_mounted, pid_file_is_live, validate_account_name


# Readiness gate (see login_status.py): after starting a supervisor,
# the worker waits for that account's login phase to resolve before
# starting the next launch — Gw2Launcher's strictly sequential
# discipline, ported. A login that never resolves must not wedge the
# queue: the gate is released after this long, and a supervisor
# process exiting releases it immediately.
LOGIN_GATE_TIMEOUT_SECS = 90


_LAUNCH_QUEUE = []

_LAUNCH_RUNNING = {}

_LAUNCH_LOCK = threading.Lock()

_LAUNCH_WORKER_ALIVE = False

_CONFIGURING = set()

_CONFIGURING_LOCK = threading.Lock()

def mark_configuring(name):
    """Note that a Configure run started for `name` (idempotent)."""
    with _CONFIGURING_LOCK:
        _CONFIGURING.add(name)

def unmark_configuring(name):
    """Note that a Configure run ended for `name` (idempotent)."""
    with _CONFIGURING_LOCK:
        _CONFIGURING.discard(name)

def is_configuring(name):
    with _CONFIGURING_LOCK:
        return name in _CONFIGURING

def account_status(launcher, name):
    """One account's list status. A Configure run shows
    "Running (Configure)": Configure runs in a thread with no supervisor
    .pid file, so without this it would read as "Stopped" while the game
    is open. Run launches keep "Running"; queued launches keep "Queued"."""
    if is_configuring(name):
        return "Running (Configure)"
    if is_queued(name):
        return "Queued"
    # A pid file whose pid is dead is stale (crashed supervisor): it
    # is removed here and the account reads as not running, instead
    # of staying "Running" and blocking rename/delete forever.
    if pid_file_is_live(launcher.runtime_dir / f"{name}.pid"):
        return "Running"
    if is_mounted(launcher.runtime_dir / name):
        return "Mounted (Idle)"
    return "Stopped"

def _launch_prune_locked():
    """Drop finished supervisors from _LAUNCH_RUNNING (call with lock held)."""
    done = [n for n, p in _LAUNCH_RUNNING.items() if p.poll() is not None]
    for n in done:
        del _LAUNCH_RUNNING[n]
        log_event(f"{n}: game/supervisor exited (slot freed)")

def is_queued(name):
    with _LAUNCH_LOCK:
        return name in _LAUNCH_QUEUE

def stop_launch_queue():
    """Clear pending launches; running games are left alone."""
    with _LAUNCH_LOCK:
        n = len(_LAUNCH_QUEUE)
        _LAUNCH_QUEUE.clear()
    if n:
        log_event(f"Queue stopped: cancelled {n} pending launch(es)")
    return n

def enqueue_launches(names, delay, max_clients, runtime_dir=None,
                     gate_timeout_secs=None):
    """Append names to the launch queue and start the worker if needed.
    `runtime_dir` is where the supervisors write their login-status
    files; the worker needs it for the readiness gate (None disables
    the gate and the worker falls back to slot-availability starts).
    `gate_timeout_secs` is the configured GW2_LOGIN_GATE_TIMEOUT_SECS
    (None takes LOGIN_GATE_TIMEOUT_SECS).
    """
    global _LAUNCH_WORKER_ALIVE
    added = []
    skipped = []
    with _LAUNCH_LOCK:
        for name in names:
            validate_account_name(name)
            if name in _LAUNCH_QUEUE or name in _LAUNCH_RUNNING:
                skipped.append(name)
            else:
                _LAUNCH_QUEUE.append(name)
                added.append(name)
    if added:
        log_event(f"Queued {len(added)} launch(es) (max {max_clients} clients): {', '.join(added)}")
    if skipped:
        log_event(f"Already queued/running, skipped: {', '.join(skipped)}")
    start_worker = False
    with _LAUNCH_LOCK:
        if added and not _LAUNCH_WORKER_ALIVE:
            _LAUNCH_WORKER_ALIVE = True
            start_worker = True
    if start_worker:
        if gate_timeout_secs is None:
            gate_timeout_secs = LOGIN_GATE_TIMEOUT_SECS
        threading.Thread(target=_launch_queue_worker,
                         args=(delay, max_clients, runtime_dir,
                               gate_timeout_secs),
                         daemon=True).start()

def _launch_queue_worker(delay, max_clients, runtime_dir=None,
                         gate_timeout_secs=LOGIN_GATE_TIMEOUT_SECS):
    global _LAUNCH_WORKER_ALIVE
    # The most recently started supervisor, whose login phase gates
    # the next start: (name, proc, deadline_mono). None when no start
    # is gated (first launch, or the gate already resolved).
    pending_gate = None
    try:
        while True:
            with _LAUNCH_LOCK:
                _launch_prune_locked()
                if not _LAUNCH_QUEUE and not _LAUNCH_RUNNING:
                    _LAUNCH_WORKER_ALIVE = False
                    log_event("Launch queue drained")
                    return
                # Resolve the pending login gate before starting
                # anything new. The gate releases when the
                # supervisor writes its login status, when the
                # supervisor process exits, or on timeout — never by
                # waiting forever (Gw2Launcher's indefinite waits
                # are the bug, not the feature).
                if pending_gate is not None and runtime_dir is not None:
                    gate_name, gate_proc, gate_deadline = pending_gate
                    status, reason = read_login_status_detail(
                        runtime_dir, gate_name)
                    if status is not None:
                        # The reason is why it resolved — a give-up
                        # names its cause, an exit names its code —
                        # so the GUI log says more than the outcome.
                        detail = (f"{status}: {reason}"
                                  if reason else status)
                        log_event(f"{gate_name}: login phase resolved "
                                  f"({detail}); starting next launch")
                        pending_gate = None
                    elif gate_proc.poll() is not None:
                        rc = gate_proc.poll()
                        log_event(f"{gate_name}: supervisor exited "
                                  "before login resolved "
                                  f"(rc={rc}); releasing gate")
                        pending_gate = None
                    elif time.monotonic() >= gate_deadline:
                        log_event(f"{gate_name}: login gate timed out "
                                  f"after {gate_timeout_secs}s; proceeding")
                        pending_gate = None
                if pending_gate is None and _LAUNCH_QUEUE and len(_LAUNCH_RUNNING) < max_clients:
                    name = _LAUNCH_QUEUE.pop(0)
                    start = True
                else:
                    name = None
                    start = False
            if start:
                # A stale status file from an earlier run must not
                # satisfy this run's gate: clear it before spawning.
                if runtime_dir is not None:
                    clear_login_status(runtime_dir, name)
                try:
                    cmd = [sys.executable, "-m", "gw2_alt_gui",
                           "--supervisor", name]
                    proc = popen_cmd(cmd, start_new_session=True)
                except Exception as e:
                    log_event(f"{name}: failed to start supervisor: {e}")
                    time.sleep(delay)
                    continue
                with _LAUNCH_LOCK:
                    _LAUNCH_RUNNING[name] = proc
                    running = len(_LAUNCH_RUNNING)
                log_event(f"Starting {name} ({running}/{max_clients} running)")
                if runtime_dir is not None:
                    pending_gate = (name, proc,
                                    time.monotonic() + gate_timeout_secs)
                time.sleep(delay)
            else:
                time.sleep(0.5)
    finally:
        with _LAUNCH_LOCK:
            _LAUNCH_WORKER_ALIVE = False

def update_batch_worker(launcher, names):
    for name in names:
        try:
            launcher.run_exclusive(name, ["-image"])
        except Exception as e:
            print(f"Error updating {name}: {e}")
            log_event(f"Update failed for {name}: {e}")
    print("Batch update completed.")
    log_event("Batch update completed.")
