"""Queued multi-launch: a shared queue served by a single worker
thread, the Configure-running markers, the stop-the-world update
worker, and account status helpers used by the GUI list."""
import sys
import threading
import time

from . import base_state as _base_state
from .events import log_event
from .launch_batch import (
    LaunchBatch,
    format_plan_lines,
    resolve_launch_batch,
)
from .login_status import (
    clear_login_status,
    read_login_status_detail,
)
from .proc import popen_cmd
from .safety import (
    BaseLock,
    BaseLockUnavailable,
    base_behind_message,
    base_behind_present,
    describe_base_lock_holders,
    is_mounted,
    pid_file_is_live,
    update_in_progress_message,
    update_marker_present,
    validate_account_name,
    write_update_marker,
)


# Readiness gate (see login_status.py): after starting a supervisor,
# the worker waits for that account's login phase to resolve before
# starting the next launch — Gw2Launcher's strictly sequential
# discipline, ported. A login that never resolves must not wedge the
# queue: the gate is released after this long, and a supervisor
# process exiting releases it immediately.
LOGIN_GATE_TIMEOUT_SECS = 90

# Writable refresh launches get a longer gate: the client may patch
# Local.dat before the login window/login sequence can resolve, and
# the patch download size/time is unknown. 90 s can expire mid-patch,
# letting the next start overlap the refresh's patch/click phase.
# 600 s is a bounded compromise — the gate only serializes starts,
# while the copy-up tripwire and GW2_MAX_CLIENTS bound actual
# concurrency/disk risk if it expires.
REFRESH_LOGIN_GATE_TIMEOUT_SECS = 600

# Current gate timeouts, updated on every enqueue so a worker that
# is already running picks up the latest configured values for the
# next spawn.  A pending gate keeps the deadline it was created
# with.
_GATE_TIMEOUTS = {
    "read-only": LOGIN_GATE_TIMEOUT_SECS,
    "refresh": REFRESH_LOGIN_GATE_TIMEOUT_SECS,
}


def gate_timeout_for_mode(normal, gate_timeout_secs=None,
                          refresh_gate_timeout_secs=None):
    """Gate timeout for one launch mode: writable refresh launches
    use the refresh timeout, read-only launches the login timeout."""
    if normal:
        return (REFRESH_LOGIN_GATE_TIMEOUT_SECS
                if refresh_gate_timeout_secs is None
                else refresh_gate_timeout_secs)
    return (LOGIN_GATE_TIMEOUT_SECS
            if gate_timeout_secs is None else gate_timeout_secs)


_LAUNCH_QUEUE = []

_LAUNCH_RUNNING = {}

# Writable refresh launches (no -shareArchive). Any number may be
# queued or running: each account has its own overlay, starts are
# serialised by the login gate (at most one account is in its
# login/patch phase at a time), and the copy-up tripwire kills any
# client that starts copying the game archive into its overlay —
# which also halts every other launch until the base is updated.
# The sets record which queued/running names are writable; the
# worker moves a name from _NORMAL_QUEUED to _NORMAL_RUNNING when it
# spawns, and the prune drops it when the supervisor exits.
_NORMAL_QUEUED = set()

_NORMAL_RUNNING = set()

_LAUNCH_LOCK = threading.Lock()

_LAUNCH_WORKER_ALIVE = False

_CONFIGURING = set()

_CONFIGURING_LOCK = threading.Lock()

# Stop-the-world maintenance (Update): while active, launches are
# refused at enqueue time — never queued into the maintenance
# window — and the worker spawns nothing. _SPAWNING tracks names
# the worker has selected but not yet registered in _LAUNCH_RUNNING,
# so maintenance can wait out the select-to-spawn race instead of
# closing clients while a supervisor is mid-spawn.
_MAINTENANCE_ACTIVE = False

_SPAWNING = set()


def begin_maintenance():
    """Claim the maintenance slot. True when claimed; False when a
    maintenance run is already active. The GUI claims it
    synchronously on confirm, before starting the update thread,
    so a launch clicked in between is refused, not queued."""
    global _MAINTENANCE_ACTIVE
    with _LAUNCH_LOCK:
        if _MAINTENANCE_ACTIVE:
            return False
        _MAINTENANCE_ACTIVE = True
        return True


def end_maintenance():
    global _MAINTENANCE_ACTIVE
    with _LAUNCH_LOCK:
        _MAINTENANCE_ACTIVE = False


def is_maintenance_active():
    with _LAUNCH_LOCK:
        return _MAINTENANCE_ACTIVE


def maintenance_account_snapshot(launcher):
    """Who maintenance would affect, for the update confirm:
    queued launches (cancelled), running accounts (closed), and
    mounted overlays (unmounted). Running/mounted come from the
    launcher's pid/mount scan, so external supervisors count too,
    not only this GUI's queue."""
    with _LAUNCH_LOCK:
        queued = list(_LAUNCH_QUEUE)
        queue_running = list(_LAUNCH_RUNNING)
    with _CONFIGURING_LOCK:
        configuring = sorted(_CONFIGURING)
    running = sorted(set(launcher.running_accounts())
                     | set(queue_running))
    mounted = launcher.mounted_accounts()
    return {"queued": queued, "running": running,
            "mounted": mounted, "configuring": configuring}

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
        # A name left in _NORMAL_QUEUED with nothing queued would
        # make its next (read-only) launch spawn writable.
        _NORMAL_QUEUED.clear()
    if n:
        log_event(f"Queue stopped: cancelled {n} pending launch(es)")
    return n

def enqueue_launches(names, delay, max_clients, runtime_dir=None,
                     gate_timeout_secs=None, normal=False,
                     refresh_gate_timeout_secs=None, launcher=None):
    """Append names to the launch queue and start the worker if needed.
    `runtime_dir` is where the supervisors write their login-status
    files; the worker needs it for the readiness gate (None disables
    the gate and the worker falls back to slot-availability starts).
    `gate_timeout_secs` is the configured read-only
    GW2_LOGIN_GATE_TIMEOUT_SECS and `refresh_gate_timeout_secs` the
    writable GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS (None takes the
    module defaults).  The worker selects per launch mode at spawn.

    When `launcher` is supplied, the base fingerprint is checked
    before queueing — external changes bump the epoch — and each
    account's launch plan is logged with its "why".

    With normal=True the launch runs WITHOUT -shareArchive (the
    client can patch its own Local.dat). Any number of names may be
    writable at once: protection against the client copying the
    ~94 GB archive into an overlay is the copy-up tripwire plus the
    serialised login gate, not a launch-count limit. While the
    tripwire's base-behind halt is present, every launch is refused
    (see below): the archive is known stale, so even read-only
    clients would crash on startup.
    """
    global _LAUNCH_WORKER_ALIVE
    if gate_timeout_secs is None:
        gate_timeout_secs = LOGIN_GATE_TIMEOUT_SECS
    if refresh_gate_timeout_secs is None:
        refresh_gate_timeout_secs = REFRESH_LOGIN_GATE_TIMEOUT_SECS
    with _LAUNCH_LOCK:
        _GATE_TIMEOUTS["read-only"] = gate_timeout_secs
        _GATE_TIMEOUTS["refresh"] = refresh_gate_timeout_secs
    if launcher is not None:
        try:
            check = launcher.check_base_fingerprint()
        except Exception as e:
            # Corrupt/unwritable base state fails closed: epoch and
            # safety flags cannot be trusted, so nothing queues.
            # Update is the remedy for corrupt state.
            detail = _base_state.base_state_corrupt_detail(
                launcher.runtime_dir)
            message = (_base_state.corrupt_base_state_message(detail)
                       if detail is not None else
                       f"Base state could not be checked ({e}); "
                       "refusing to queue launches fail-closed. "
                       "Run Update game files.")
            log_event(f"Launch refused: {message} "
                      f"Not queueing {', '.join(names)}.")
            return
        for line in _base_state.format_fingerprint_check(
                check, context="Queue check"):
            log_event(line)
        for name in names:
            try:
                plan = launcher.launch_plan(name, state=check.state)
            except Exception as e:
                log_event(f"Launch plan for {name}: unavailable "
                          f"({e}).")
                continue
            log_event(plan.log_line(name))
    # Maintenance gate, checked atomically with the append (same
    # lock begin_maintenance takes): launches during stop-the-world
    # Update, or while an interrupted-update flag is present, are
    # refused outright, never queued into the maintenance window.
    # The supervisor's own flag/lock checks are the backstop for
    # launches that bypass this queue.
    refusal = None
    added = []
    skipped = []
    with _LAUNCH_LOCK:
        if _MAINTENANCE_ACTIVE:
            refusal = ("Launch refused: game-file update "
                       "maintenance is in progress; not queueing "
                       + ", ".join(names))
        elif (runtime_dir is not None
              and update_marker_present(runtime_dir)):
            block = None
            if launcher is not None:
                block = launcher.update_block_message()
            refusal = (f"Launch refused: "
                       f"{block or update_in_progress_message()} "
                       f"Not queueing {', '.join(names)}.")
        elif (runtime_dir is not None
              and base_behind_present(runtime_dir)):
            # The copy-up tripwire classified the base archive as
            # behind: a client wanted to patch it. Every launch
            # waits for a successful Update — a read-only client
            # against a stale archive crashes on startup.
            refusal = (f"Launch refused: {base_behind_message()} "
                       f"Not queueing {', '.join(names)}.")
        else:
            for name in names:
                validate_account_name(name)
                if name in _LAUNCH_QUEUE or name in _LAUNCH_RUNNING:
                    skipped.append(name)
                else:
                    _LAUNCH_QUEUE.append(name)
                    if normal:
                        _NORMAL_QUEUED.add(name)
                    added.append(name)
    if refusal is not None:
        log_event(refusal)
        return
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
        threading.Thread(target=_launch_queue_worker,
                         args=(delay, max_clients, runtime_dir,
                               gate_timeout_secs,
                               refresh_gate_timeout_secs),
                         daemon=True).start()

def prepare_launch_batch(launcher, names, force_refresh=False,
                         record=True):
    """Resolve `names` into a LaunchBatch (see launch_batch.py): the
    single Launch action's per-account decision.

    record=True is a real launch attempt: the base fingerprint is
    checked first (an external base change bumps the epoch, which is
    what makes stale accounts read as needing a refresh) and the
    plans are written to the event log. A corrupt or unreadable base
    state fails closed as an update request, never a launch.
    record=False is for labelling the button: it only reads state and
    writes nothing."""
    state = None
    if record:
        try:
            check = launcher.check_base_fingerprint()
        except Exception as e:
            detail = _base_state.base_state_corrupt_detail(
                launcher.runtime_dir)
            message = (_base_state.corrupt_base_state_message(detail)
                       if detail is not None else
                       f"Base state could not be checked ({e}); "
                       "launches are blocked fail-closed.")
            log_event(f"Launch blocked: {message}")
            batch = LaunchBatch()
            batch.needs_update = message
            return batch
        state = check.state
        for line in _base_state.format_fingerprint_check(
                check, context="Launch check"):
            log_event(line)
    else:
        try:
            state = launcher.load_base_state()
        except Exception:
            state = None  # plans as "blocked" via launch_plan
    active = [n for n in names
              if account_status(launcher, n) in _ACTIVE_STATUSES]
    batch = resolve_launch_batch(launcher, names, active=active,
                                 state=state,
                                 force_refresh=force_refresh)
    if record:
        for line in format_plan_lines(batch):
            log_event(line)
    return batch


_ACTIVE_STATUSES = ("Running", "Queued", "Running (Configure)")


def enqueue_batch(batch, delay, max_clients, runtime_dir,
                  gate_timeout_secs=None,
                  refresh_gate_timeout_secs=None):
    """Queue a resolved batch: refresh launches first (so a stale
    base is discovered before any read-only client starts against
    it), then read-only launches. A batch that still needs an update
    queues nothing — the caller updates the base first."""
    if batch.needs_update is not None:
        return False
    if batch.refresh:
        enqueue_launches(
            batch.refresh, delay, max_clients, runtime_dir,
            gate_timeout_secs, normal=True,
            refresh_gate_timeout_secs=refresh_gate_timeout_secs)
    if batch.read_only:
        enqueue_launches(
            batch.read_only, delay, max_clients, runtime_dir,
            gate_timeout_secs, normal=False,
            refresh_gate_timeout_secs=refresh_gate_timeout_secs)
    return True


def queued_count():
    """Pending (not yet started) launches, for the Stop queue control."""
    with _LAUNCH_LOCK:
        return len(_LAUNCH_QUEUE)


def _launch_queue_worker(
        delay, max_clients, runtime_dir=None,
        gate_timeout_secs=LOGIN_GATE_TIMEOUT_SECS,
        refresh_gate_timeout_secs=REFRESH_LOGIN_GATE_TIMEOUT_SECS):
    global _LAUNCH_WORKER_ALIVE
    with _LAUNCH_LOCK:
        _GATE_TIMEOUTS["read-only"] = gate_timeout_secs
        _GATE_TIMEOUTS["refresh"] = refresh_gate_timeout_secs
    # The most recently started supervisor, whose login phase gates
    # the next start: (name, proc, deadline_mono, timeout_secs,
    # normal). None when no start is gated (first launch, or the
    # gate already resolved).  The timeout is chosen by the started
    # launch's mode: writable refresh launches gate longer.
    pending_gate = None
    try:
        while True:
            with _LAUNCH_LOCK:
                _launch_prune_locked()
                if _LAUNCH_QUEUE and (_MAINTENANCE_ACTIVE or (
                        runtime_dir is not None
                        and update_marker_present(runtime_dir))):
                    # Maintenance claimed the base (or an
                    # interrupted-update marker appeared) with
                    # launches still queued: refuse them rather
                    # than spawning supervisors into maintenance.
                    refused = list(_LAUNCH_QUEUE)
                    _LAUNCH_QUEUE.clear()
                    _NORMAL_QUEUED.clear()
                    log_event(
                        "Launch refused: update maintenance in "
                        "progress; cancelled queued launch(es): "
                        + ", ".join(refused))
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
                    (gate_name, gate_proc, gate_deadline,
                     gate_timeout, gate_normal) = pending_gate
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
                        mode = "refresh" if gate_normal else "read-only"
                        log_event(f"{gate_name}: {mode} login gate "
                                  f"timed out after {gate_timeout}s; "
                                  "proceeding")
                        pending_gate = None
                if (_LAUNCH_QUEUE and runtime_dir is not None
                        and base_behind_present(runtime_dir)):
                    # The tripwire fired after these were queued: the
                    # base archive is stale, so every queued launch
                    # (writable or read-only) would fail or try to
                    # copy the archive. Cancel them all; the GUI
                    # offers the Update and resumes the batch.
                    halted = list(_LAUNCH_QUEUE)
                    _LAUNCH_QUEUE.clear()
                    _NORMAL_QUEUED.clear()
                    log_event(
                        "Launches halted: "
                        + base_behind_message()
                        + " Cancelled queued launch(es): "
                        + ", ".join(halted))
                if pending_gate is None and _LAUNCH_QUEUE and len(_LAUNCH_RUNNING) < max_clients:
                    name = _LAUNCH_QUEUE.pop(0)
                    start = True
                    # Captured here, under the lock: the normal flag
                    # is attached to this start, so a Stop Queue
                    # between selection and spawn cannot strip it.
                    start_normal = name in _NORMAL_QUEUED
                    _NORMAL_QUEUED.discard(name)
                    _SPAWNING.add(name)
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
                    with _LAUNCH_LOCK:
                        _SPAWNING.discard(name)
                    log_event(f"{name}: failed to start supervisor: {e}")
                    time.sleep(delay)
                    continue
                with _LAUNCH_LOCK:
                    _SPAWNING.discard(name)
                    _LAUNCH_RUNNING[name] = proc
                    if start_normal:
                        _NORMAL_RUNNING.add(name)
                    running = len(_LAUNCH_RUNNING)
                log_event(f"Starting {name} ({running}/{max_clients} running)")
                if runtime_dir is not None:
                    with _LAUNCH_LOCK:
                        timeout = gate_timeout_for_mode(
                            start_normal,
                            _GATE_TIMEOUTS["read-only"],
                            _GATE_TIMEOUTS["refresh"])
                    pending_gate = (name, proc,
                                    time.monotonic() + timeout,
                                    timeout, start_normal)
                time.sleep(delay)
            else:
                time.sleep(0.5)
    finally:
        with _LAUNCH_LOCK:
            _LAUNCH_WORKER_ALIVE = False

def _wait_for_clients_to_close(launcher, timeout_secs, poll_secs):
    """Wait until no supervisor is spawning/running and no account
    pid is live. Mounted-but-idle overlays do not block here — the
    cleanup phase unmounts them. Returns the names still running
    at timeout (empty on success). Close is re-asked periodically:
    a client whose window had not appeared at the first ask gets
    another chance to exit cleanly (which is also what lets its
    supervisor snapshot; forced termination would skip that)."""
    deadline = time.monotonic() + timeout_secs
    last_close = 0.0
    while True:
        with _LAUNCH_LOCK:
            _launch_prune_locked()
            spawning = set(_SPAWNING)
            queue_running = set(_LAUNCH_RUNNING)
        running = sorted(set(launcher.running_accounts())
                         | queue_running | spawning)
        if not running:
            return []
        now = time.monotonic()
        if now >= deadline:
            return running
        if now - last_close >= 2.0:
            last_close = now
            for name in running:
                try:
                    launcher.close_account(name)
                except Exception as e:
                    log_event(f"Update: closing {name} failed: {e}")
        time.sleep(min(poll_secs, max(0.0, deadline - now)))


def update_worker(launcher, maintenance_begun=False,
                  close_timeout_secs=30.0, poll_secs=0.25):
    """Stop-the-world game-file update. Returns True on success.

    Sequence, in order, with the failure semantics the design
    requires:
      1. Claim maintenance (the GUI claims it synchronously on
         confirm and passes maintenance_begun=True, so launches
         are refused from the confirm click, not from thread
         start). Stop the launch queue.
      2. Close running clients via the graceful close path and
         wait for supervisors to exit — graceful exit is what
         lets a writable launch snapshot; nothing is force-killed
         here. Still running at timeout: abort, no marker written,
         `-image` never runs.
      3. Unmount/delete every overlay. Any failure: abort the
         same way (changing the lower layer under a mounted
         overlay is unsupported).
      4. Take the exclusive base lock. Unavailable (orphaned game
         holding the inherited shared fd, external maintenance):
         abort, still no marker.
      5. Set update_in_progress in base-state.json (atomic +
         fsynced), run ONE account-independent `-image`, drop
         shadowed game files for every account, then record the
         final fingerprint/epoch and clear both safety flags in
         one base-state transaction. Any failure from here leaves
         the flag set: launches and Configure stay blocked with
         "Update didn't finish" until a successful Update clears
         it. A pre-existing flag (interrupted earlier update) or
         corrupt base state is likewise only cleared/replaced by
         success — an abort in steps 2-4 leaves it exactly as
         found.

    Selection no longer drives the update: one run patches the
    shared base for every account, and no account file is staged
    on the base (see launcher.run_update_image_locked)."""
    if not maintenance_begun and not begin_maintenance():
        log_event("Update refused: maintenance is already in "
                  "progress.")
        return False
    try:
        return _update_worker_locked(launcher, close_timeout_secs,
                                     poll_secs)
    except Exception as e:
        # Unexpected orchestration failure. If it happened after
        # the flag was written, the flag stays and launches remain
        # blocked — the safe state. Either way the GUI log names
        # it instead of the thread dying silently.
        print(f"Error updating game files: {e}")
        classification = _base_state.classify_failure(
            "error", update_failed=True)
        log_event(f"Update failed unexpectedly: {e} "
                  f"Classification: {classification.message}.")
        return False
    finally:
        end_maintenance()


def _update_worker_locked(launcher, close_timeout_secs, poll_secs):
    marker_preexisting = update_marker_present(launcher.runtime_dir)
    corrupt_detail = _base_state.base_state_corrupt_detail(
        launcher.runtime_dir)
    if corrupt_detail is not None:
        log_event("Update: base-state.json is corrupt; a successful "
                  "update is the remedy and will replace it. "
                  f"({corrupt_detail})")
    elif marker_preexisting:
        log_event("Update: a previous update didn't finish; "
                  "re-running to completion is the remedy.")
    cancelled = stop_launch_queue()
    if cancelled:
        log_event(f"Update: cancelled {cancelled} queued "
                  "launch(es).")
    snapshot = maintenance_account_snapshot(launcher)
    if snapshot["configuring"]:
        # A Configure holds (or is about to take) the exclusive
        # lock and is using the base writable. Closing it like a
        # client is not ours to do; abort before touching anything.
        log_event("Update aborted: Configure is running for "
                  + ", ".join(snapshot["configuring"])
                  + "; let it finish first.")
        return False
    if snapshot["running"]:
        log_event("Update: closing running account(s): "
                  + ", ".join(snapshot["running"]))
    still_running = _wait_for_clients_to_close(
        launcher, close_timeout_secs, poll_secs)
    if still_running:
        log_event("Update aborted: account(s) still running after "
                  f"{close_timeout_secs:g}s: "
                  + ", ".join(still_running)
                  + ". No update was started; close them and retry.")
        return False
    failures = launcher.cleanup_all_overlays()
    if failures:
        detail = "; ".join(f"{name}: {error}"
                           for name, error in failures)
        log_event("Update aborted: could not unmount every "
                  f"overlay ({detail}). No update was started.")
        return False
    try:
        lock = BaseLock(launcher.runtime_dir, mode="exclusive",
                        operation="Update")
        lock.acquire()
    except BaseLockUnavailable as e:
        active = launcher.running_or_mounted_accounts()
        holders = describe_base_lock_holders(launcher.runtime_dir)
        if active:
            detail = f" Running/mounted: {', '.join(active)}."
        else:
            detail = (" An orphaned game or external maintenance "
                      "holds it.")
        if holders:
            detail += f" {holders} Close or kill them, then retry."
        log_event(f"Update aborted: {e}{detail} "
                  "No update was started.")
        return False
    try:
        # Maintenance actually begins here: the flag is written
        # only once clients are closed, overlays are gone, and the
        # exclusive lock is held — an abort above leaves no new
        # flag behind.  Corrupt state gets the legacy marker file
        # as fallback; both block launches until success.
        try:
            write_update_marker(launcher.runtime_dir)
        except Exception as e:
            log_event(f"Update aborted: could not write the "
                      f"interrupted-update flag ({e}). "
                      "No update was started.")
            return False
        log_event("Update started: running the updater (-image) "
                  "once on the base install. Launches are blocked "
                  "until it finishes.")
        launcher.run_update_image_locked()
        drop_failures = []
        for account in launcher.list_accounts():
            try:
                removed = launcher.drop_shadowed_game_files(account)
            except Exception as e:
                drop_failures.append(f"{account}: {e}")
                continue
            if removed is None:
                drop_failures.append(
                    f"{account}: still running or mounted")
            elif removed:
                log_event("Dropped shadowed game files for "
                          f"{account}: {', '.join(removed)}")
        if drop_failures:
            raise Exception(
                "shadowed-file drop incomplete ("
                + "; ".join(drop_failures) + ")")
        # Only now — `-image` and shadow-drop both succeeded — may
        # base state advance: record the final fingerprint (epoch
        # bump iff it changed; a no-op update with an unchanged
        # fingerprint does not force refreshes), clear both flags,
        # and replace corrupt state if that was the remedy path.
        complete = getattr(launcher, "complete_base_update", None)
        if complete is not None:
            completion = complete()
        else:
            completion = _base_state.complete_successful_update(
                launcher.runtime_dir)
        if completion.replaced_corrupt:
            log_event("Update: replaced corrupt base-state.json at "
                      f"epoch {completion.state.epoch}; existing "
                      "saved logins plan as needs-refresh until "
                      "refreshed.")
        elif completion.bumped:
            log_event("Update: base fingerprint changed "
                      f"({'; '.join(completion.changed_fields)}); "
                      f"epoch {completion.previous_epoch} -> "
                      f"{completion.state.epoch}. Accounts stamped "
                      f"before {completion.state.epoch} now plan "
                      "as needs-refresh.")
        elif completion.recorded_fingerprint:
            log_event("Update: recorded base fingerprint at epoch "
                      f"{completion.state.epoch} (no epoch bump).")
        else:
            log_event("Update: base fingerprint unchanged; epoch "
                      f"{completion.state.epoch} (no refresh "
                      "forced by this update).")
        if completion.cleared_base_behind:
            log_event("Update: base-behind halt cleared; writable "
                      "launches are re-enabled.")
    except Exception as e:
        # Flag stays set (written above, or pre-existing/corrupt):
        # the base may be partial, and launches/Configure remain
        # blocked until a successful Update clears it.
        print(f"Error updating game files: {e}")
        classification = _base_state.classify_failure(
            "error", update_failed=True)
        block = None
        block_message = getattr(launcher, "update_block_message",
                                None)
        if block_message is not None:
            try:
                block = block_message()
            except Exception:
                block = None
        log_event(f"Update failed: {e} "
                  + (block or update_in_progress_message())
                  + f" Classification: {classification.message}.")
        return False
    finally:
        lock.release()
    log_event("Update completed: game files are current for every "
              "account.")
    return True
