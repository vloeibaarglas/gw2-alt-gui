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

# Normal launches (no -shareArchive, writable): at most one at a
# time. The sets mirror the queue/running lists above so the enqueue
# refusal has a single place to check; the worker moves a name from
# _NORMAL_QUEUED to _NORMAL_RUNNING when it spawns, and the prune
# drops it when the supervisor exits.
_NORMAL_QUEUED = set()

_NORMAL_RUNNING = set()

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
        _NORMAL_RUNNING.discard(n)
        log_event(f"{n}: game/supervisor exited (slot freed)")

def is_queued(name):
    with _LAUNCH_LOCK:
        return name in _LAUNCH_QUEUE

def stop_launch_queue():
    """Clear pending launches; running games are left alone."""
    with _LAUNCH_LOCK:
        n = len(_LAUNCH_QUEUE)
        _LAUNCH_QUEUE.clear()
        # Pending normal launches are pending launches: a name left
        # in _NORMAL_QUEUED would refuse every later normal launch
        # for it while nothing is queued.
        _NORMAL_QUEUED.clear()
    if n:
        log_event(f"Queue stopped: cancelled {n} pending launch(es)")
    return n

def enqueue_launches(names, delay, max_clients, runtime_dir=None,
                     gate_timeout_secs=None, normal=False):
    """Append names to the launch queue and start the worker if needed.
    `runtime_dir` is where the supervisors write their login-status
    files; the worker needs it for the readiness gate (None disables
    the gate and the worker falls back to slot-availability starts).
    `gate_timeout_secs` is the configured GW2_LOGIN_GATE_TIMEOUT_SECS
    (None takes LOGIN_GATE_TIMEOUT_SECS).

    With normal=True the launch runs WITHOUT -shareArchive (the
    client can patch its own files). A normal launch is
    single-account — more than one name raises — and at most one
    normal launch may be queued or running at a time: a further
    request is refused (logged, nothing enqueued), because two
    writable clients sharing the archive would fight over the same
    files. The refusal is the single enforcement point: the worker
    never has to decide, since a normal name only reaches the queue
    through here.
    """
    global _LAUNCH_WORKER_ALIVE
    if normal:
        if len(names) != 1:
            raise ValueError(
                "Normal launch takes exactly one account.")
        if _NORMAL_QUEUED or _NORMAL_RUNNING:
            log_event("A normal launch is already queued/running; "
                      "skipped")
            return
    added = []
    skipped = []
    with _LAUNCH_LOCK:
        for name in names:
            validate_account_name(name)
            if name in _LAUNCH_QUEUE or name in _LAUNCH_RUNNING:
                skipped.append(name)
            else:
                _LAUNCH_QUEUE.append(name)
                if normal:
                    _NORMAL_QUEUED.add(name)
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
                    # Captured here, under the lock: the normal flag
                    # is attached to this start, so a Stop Queue
                    # between selection and spawn cannot strip it.
                    start_normal = name in _NORMAL_QUEUED
                    _NORMAL_QUEUED.discard(name)
                else:
                    name = None
                    start = False
                    start_normal = False
            if start:
                # A stale status file from an earlier run must not
                # satisfy this run's gate: clear it before spawning.
                if runtime_dir is not None:
                    clear_login_status(runtime_dir, name)
                try:
                    cmd = [sys.executable, "-m", "gw2_alt_gui",
                           "--supervisor", name]
                    if start_normal:
                        cmd.append("--normal-launch")
                    proc = popen_cmd(cmd, start_new_session=True)
                except Exception as e:
                    log_event(f"{name}: failed to start supervisor: {e}")
                    time.sleep(delay)
                    continue
                with _LAUNCH_LOCK:
                    _LAUNCH_RUNNING[name] = proc
                    if start_normal:
                        _NORMAL_RUNNING.add(name)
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
    """Run -image for each account, then drop shadowed game files so
    the accounts see the new base files. Returns the list of accounts
    whose update failed (empty when all succeeded).

    A failed update is no longer silent: the final summary names the
    failures instead of a blanket "Batch update completed." — before
    this, run_exclusive returned normally even when both -image runs
    exited nonzero, so the GUI could not tell a completed update
    from a failed one. The shadowed-file drop runs only when at
    least one -image run succeeded: with no success the base files
    may be partial, and the accounts' shadowed copies are the safer
    consistent files. Mounted/running accounts are skipped by the
    drop (logged); they keep their shadows until their next update.
    """
    failed = []
    succeeded = False
    for name in names:
        try:
            launcher.run_exclusive(name, ["-image"])
            succeeded = True
        except Exception as e:
            failed.append(name)
            print(f"Error updating {name}: {e}")
            log_event(f"Update failed for {name}: {e}")
    if succeeded:
        # The base files changed: an account whose overlay upper
        # holds a copy of a game file would keep seeing its old copy
        # forever (upper shadows lower). Drop those copies — game
        # files only, never Local.dat / GFX — from every account.
        for account in launcher.list_accounts():
            try:
                removed = launcher.drop_shadowed_game_files(account)
            except Exception as e:
                log_event(f"Shadowed-file drop failed for {account}: {e}")
                continue
            if removed is None:
                log_event(f"Shadowed-file drop skipped for {account}: "
                          "running or mounted")
            elif removed:
                log_event(f"Dropped shadowed game files for {account}: "
                          f"{', '.join(removed)}")
    if failed:
        summary = ("Batch update completed with failures: "
                   + ", ".join(failed))
    else:
        summary = "Batch update completed."
    print(summary)
    log_event(summary)
    return failed
