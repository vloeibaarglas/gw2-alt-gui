"""Queued multi-launch: a shared queue served by a single worker
thread, plus the Configure-running markers and account status helpers
used by the GUI list."""
import sys
import threading
import time

from .events import log_event
from .proc import popen_cmd
from .safety import is_mounted, validate_account_name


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
    if (launcher.runtime_dir / f"{name}.pid").exists():
        return "Running"
    if is_mounted(launcher.runtime_dir / name):
        return "Mounted (Idle)"
    return "Stopped"

def status_summary(launcher):
    """One-line summary for the status bar, e.g.
    "20 accounts · 2 running · 1 queued"."""
    accounts = launcher.list_accounts()
    running = queued = 0
    for name in accounts:
        s = account_status(launcher, name)
        if s.startswith("Running"):
            running += 1
        elif s == "Queued":
            queued += 1
    parts = [f"{len(accounts)} account{'s' if len(accounts) != 1 else ''}"]
    if running:
        parts.append(f"{running} running")
    if queued:
        parts.append(f"{queued} queued")
    return " · ".join(parts)

def _launch_prune_locked():
    """Drop finished supervisors from _LAUNCH_RUNNING (call with lock held)."""
    done = [n for n, p in _LAUNCH_RUNNING.items() if p.poll() is not None]
    for n in done:
        del _LAUNCH_RUNNING[n]
        log_event(f"{n}: game/supervisor exited (slot freed)")

def get_queued_names():
    with _LAUNCH_LOCK:
        return list(_LAUNCH_QUEUE)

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

def enqueue_launches(names, delay, max_clients):
    """Append names to the launch queue and start the worker if needed."""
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
        threading.Thread(target=_launch_queue_worker, args=(delay, max_clients), daemon=True).start()

def _launch_queue_worker(delay, max_clients):
    global _LAUNCH_WORKER_ALIVE
    try:
        while True:
            with _LAUNCH_LOCK:
                _launch_prune_locked()
                if not _LAUNCH_QUEUE and not _LAUNCH_RUNNING:
                    _LAUNCH_WORKER_ALIVE = False
                    log_event("Launch queue drained")
                    return
                if _LAUNCH_QUEUE and len(_LAUNCH_RUNNING) < max_clients:
                    name = _LAUNCH_QUEUE.pop(0)
                    start = True
                else:
                    name = None
                    start = False
            if start:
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
