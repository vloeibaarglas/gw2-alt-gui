"""Supervisor process: one per running game instance. Mounts the
overlay, launches Wine, hunts/renames the game window, records a
confirmed launch, and guarantees cleanup (signal handlers +
try/finally + atexit). Never imports Qt."""
import atexit
import os
import re
import signal
import subprocess
import time

from . import base_state as _base_state
from .config import load_settings
from .constants import DEBUG
from .launcher import GW2Launcher, IdentityRefusalError
from .login_click import (
    AUTOPLAY_WAIT_SECS,
    FINAL_WAIT_SECS,
    LOGIN_CLICK_SPACING_SECS,
    POST_LOGIN_DELAY_SECS,
    LoginSequence,
    auto_click_config,
)
from .login_status import (
    clear_login_status,
    write_login_status,
)
from .placement import (
    PlacementDriftWatcher,
    apply_stored_placement,
    find_placement_collisions,
    get_window_placement,
    window_geometry,
)
from .proc import check_output_cmd, popen_cmd, run_cmd
from .safety import (
    BaseBehindError,
    BaseLock,
    BaseLockUnavailable,
    UpdateInProgressError,
    base_behind_message,
    base_behind_present,
    update_in_progress_message,
    update_marker_present,
    validate_account_name,
    write_base_behind,
)
from .tripwire import (
    TRIPWIRE_POLL_SECS,
    CopyUpTripwire,
    InsufficientDiskError,
    check_writable_free_space,
)
from .trace import TraceWriter
from .tracking import record_last_launched

# Seconds between hunt-loop iterations. A module constant (not a
# local) so tests can drive the loop without waiting per pass.
# Default for GW2_HUNT_POLL_SECS (config.sh / Settings): the
# supervisor reads the configured value off the launcher and falls
# back to this. Relaxed from 5 s: a window that pops up is noticed
# up to 3 s sooner, and the poll is one cheap xdotool search.
HUNT_POLL_SECS = 2


class _SupervisorShutdown(Exception):
    """Raised by the supervisor's signal handler to unwind to cleanup."""
    pass

def _cmdline_exe_names(raw):
    """Basenames of the .exe files named in raw /proc/<pid>/cmdline
    bytes, in order. cmdline is NUL-separated argv; Wine runs the
    Windows exe as an argument, so every field is scanned, not just
    argv[0]. Backslashes are Windows separators, so both kinds are
    split. No .exe named -> []."""
    names = []
    if not raw:
        return names
    for field in raw.split(b"\0"):
        if not field:
            continue
        text = field.decode(errors="replace").replace("\\", "/")
        base = text.rsplit("/", 1)[-1]
        if base.lower().endswith(".exe"):
            names.append(base)
    return names


def _window_process_exes(pid):
    """.exe basenames in /proc/<pid>/cmdline, or None when the cmdline
    cannot be read at all."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
    except Exception:
        return None
    return _cmdline_exe_names(raw)


def _is_game_window(wpid, game_exe):
    """Game-vs-patcher check via the owning process's cmdline.

    The patcher/launcher is a different wine process (Gw2.exe) from
    the game (Gw2-64.exe), so the window PID's own cmdline
    discriminates them. Size hints cannot: the login window itself
    is fixed-size (min == max), so the old min==max heuristic
    rejected the real game window every time. Only the window PID's
    own cmdline is checked — patcher and game are siblings under
    the same Proton/umu tree, so ancestor cmdlines are shared and
    do not discriminate. Unreadable cmdline, or one naming no .exe,
    never skips the window: skipping a real game window is the
    failure; accepting a patcher only risks a cosmetic rename plus
    a refused click (the patcher window is not the 1120x976 login
    window), which is logged and harmless.
    """
    exes = _window_process_exes(wpid)
    if not exes:
        return True
    wanted = game_exe.lower()
    return any(name.lower() == wanted for name in exes)

def _window_search_pattern(name):
    """xdotool --name regex for the hunt: the login window before AND
    after this supervisor renames it.

    The hunt loop renames the window it finds to
    "Guild Wars 2 - <name>" on first sighting, then keeps hunting
    every GW2_HUNT_POLL_SECS until the login sequence resolves — so
    a step needs to find the RENAMED window again. The old exact
    pattern "^Guild Wars 2$" never matched after the rename, which
    silently killed every retry: the click state said "retrying
    (click 1 of 3)" but the loop never re-found the window, so
    maybe_click_login was never called again and the account sat at
    login forever.
    The optional group matches only this account's renamed window —
    another account's "Guild Wars 2 - <other>" does not match — and
    the ancestry check still disambiguates ownership, so including
    the renamed name cannot steal another account's window.
    """
    return f"^Guild Wars 2( - {re.escape(name)})?$"


def _prepare_window(launcher, name, win_id, sup_log, trace=None):
    """Launch-behind preparation, done only when the LOG IN click is
    due (or the feature is off): rename the window to
    "Guild Wars 2 - <name>", confirm the rename and record the
    launch, and apply the stored placement. Returns True when a
    placement was applied, so the caller can start drift correction.

    Renaming/placing on first sighting used to yank the window while
    the user was busy and while other accounts were still launching;
    the window is now only touched when the supervisor is about to
    click it. The hunt itself still starts at launch — finding the
    window early is fine; touching it early is what changed.

    When a tracer is passed, the rename and the placement are
    traced (the placement event carries the stored target and the
    geometry read right after — the move is asynchronous, so the
    window may still be in transit).
    """
    run_cmd(["xdotool", "set_window", "--name", f"Guild Wars 2 - {name}", win_id])

    # "Launched" is confirmed only now: the renamed window must be
    # found alive via xdotool search. A bare "Guild Wars 2"
    # login-screen window, a spawned-but-windowless process, or a
    # launch whose window never appears does NOT count.
    try:
        renamed = check_output_cmd(
            ["xdotool", "search", "--name",
             f"^Guild Wars 2 - {re.escape(name)}$"],
            text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        renamed = ""
    if win_id in renamed.splitlines():
        record_last_launched(launcher.runtime_dir, name)
        if trace is not None:
            trace.emit("renamed", wid=win_id)

    placed = apply_stored_placement(name, win_id)
    if placed and trace is not None:
        target = get_window_placement(load_settings(), name)
        trace.emit("placement_applied", target=target,
                   actual_after=window_geometry(win_id))
    return placed




def supervisor_main(name, config_data, normal_launch=False):
    """
    This function runs in a separate process detached from the GUI.
    It handles the lifecycle of a single game instance:
    1. Setup/Mount
    2. Run Wine
    3. Monitor PID / Rename Window
    4. Cleanup on exit (guaranteed: signal handlers + try/finally + atexit)

    With normal_launch=True the game runs WITHOUT -shareArchive:
    the client is writable, so it can patch its own files (Local.dat
    included) — the step a -shareArchive launch can never do. That is
    the launch to use after an update, when a shared launch fails
    with "Download failed!". Normal launches are single-account by
    construction: the queue refuses to start a second one while one
    is queued or running (kept until the copy-up tripwire is
    live-proven). A writable launch is tripwired (tripwire.py):
    archive growth in the overlay kills the client, classifies the
    base as behind, and halts later writable launches until a
    successful Update.
    """
    validate_account_name(name)
    launcher = GW2Launcher(config_data)
    # Per-account JSONL trace (see trace.py): every click decision,
    # window sighting, placement, and status, with millisecond
    # timestamps. The writer opens lazily on the first emit and
    # never raises, so creating it here — before the runtime dir
    # exists — is safe.
    tracer = TraceWriter(launcher.runtime_dir / f"{name}.trace.jsonl")
    pid_file = launcher.runtime_dir / f"{name}.pid"
    log_file = launcher.runtime_dir / f"{name}.log"
    proc = None
    cleaned_up = False
    # The login outcome write_status recorded (first write wins,
    # like the status file itself). Cleanup reads it for the
    # snapshot condition: only a launch whose login resolved
    # `launched` may snapshot its Local.dat back to the backup.
    login_outcome = None
    # Whether a game process was ever started, and the exit code
    # its final wait() returned. Tracked separately from `proc`:
    # the retry loop nulls `proc` after a nonzero exit, so cleanup
    # cannot read the final state off it.
    game_started = False
    final_game_rc = None
    # Shared base-install lock, held for the supervisor's whole
    # life once acquired (see safety.BaseLock). None until then;
    # a refusal before acquisition must not run overlay cleanup —
    # this supervisor never mounted anything, and cleanup_account
    # would delete residue that stop-the-world maintenance owns.
    base_lock = None
    refused_before_setup = False
    # Copy-up tripwire (writable launches only; see tripwire.py).
    # Created after setup with its baseline measurement; trip_info
    # records the classification once it fires, and cleanup reads
    # it to force the snapshot skip — a terminated client whose
    # wait() happens to return 0 must never snapshot a mid-patch
    # Local.dat.
    tripwire = None
    trip_info = None
    # Base epoch/stamp captured at launch start.  A writable
    # snapshot stamps the epoch the refresh actually ran against,
    # not a later epoch created by an external base change during
    # the session.  last_classification rides the .err file.
    launch_epoch = None
    launch_stamp = None
    launch_plan = None
    last_classification = None

    def append_log(message):
        """Supervisor message: print to the terminal AND append to
        the per-account log file. The Wine log is truncated once
        per attempt, so launch-time callers must only log after the
        game process has started; teardown/refusal lines append
        after the last truncation and survive. Never raises: a
        failed append must not take down the supervisor."""
        print(message)
        try:
            with open(log_file, "a") as f:
                f.write(message + "\n")
        except Exception:
            pass

    def cleanup():
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        if refused_before_setup:
            # Refused before any setup: nothing was mounted by this
            # supervisor, so there is no overlay to clean.  Release
            # the shared base lock if the refusal happened after
            # acquiring it (corrupt state found by the fingerprint
            # check).
            if base_lock is not None:
                base_lock.release()
            return
        # Clean teardown, precisely: the game process exited ON ITS
        # OWN with code 0 (its final wait() returned 0) before
        # cleanup ran. Anything else — still running (cleanup
        # terminates it below), killed by the user (signal exit
        # code), crashed (nonzero exit), never started — is not
        # clean, and no snapshot is taken: the overlay Local.dat
        # may be torn or credential-less, and snapshotting it could
        # clobber the good saved login.
        game_exited_clean = final_game_rc == 0
        # Terminate the game process if it is still alive.
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
        except Exception:
            pass
        # wineserver -k first so the overlay is not busy, then unmount;
        # upper/work dirs are deleted only after a verified unmount.
        try:
            env = os.environ.copy()
            env["WINEPREFIX"] = str(launcher.runtime_dir / name)
            run_cmd(["wineserver", "-k"], env=env, check=False)
        except Exception:
            pass
        if game_started:
            # Snapshot + telemetry, after wineserver -k (nothing
            # writes the upper now) and before cleanup_account
            # deletes it. Each is guarded: neither may break cleanup
            # or delay the upper's deletion past its own attempt.
            _snapshot_at_teardown(game_exited_clean)
            _telemetry_at_teardown()
        try:
            launcher.cleanup_account(name)
        except Exception as e:
            print(f"Supervisor cleanup warning for {name}: {e}")
        try:
            if pid_file.exists():
                pid_file.unlink()
        except Exception:
            pass
        # Release the shared base lock last: maintenance may only
        # take the exclusive lock once the overlay is unmounted
        # and deleted, never while cleanup is still touching it.
        if base_lock is not None:
            base_lock.release()

    def _snapshot_at_teardown(game_exited_clean):
        """Snapshot the overlay identity files back to the account
        backup — only when ALL of: writable launch (a read-only
        client's Local.dat is never saved back), login resolved
        `launched` (a launch that never logged in may hold a
        credential-less Local.dat), and clean teardown (see
        cleanup). Every skip is traced with its reason; a failure
        is logged distinctly and never breaks cleanup."""
        if trip_info is not None:
            reason = "copy-up tripwire (base behind)"
        elif not normal_launch:
            reason = "read-only launch"
        elif login_outcome != "launched":
            reason = f"login outcome {login_outcome!r}"
        elif not game_exited_clean:
            reason = ("game did not exit cleanly on its own "
                      f"(exit code {final_game_rc!r})")
        else:
            reason = None
        if reason is not None:
            tracer.emit("snapshot", taken=False, reason=reason)
            return
        try:
            try:
                result = launcher.snapshot_account_state(
                    name, epoch=launch_epoch)
            except TypeError:
                # Test doubles / older launcher shape.
                result = launcher.snapshot_account_state(name)
        except Exception as e:
            append_log(f"Snapshot failed for {name}: {e} "
                       "(the previous saved login is kept).")
            tracer.emit("snapshot", taken=False, reason=f"failed: {e}")
            return
        if result.get("gfx_error"):
            gfx_note = (" (GFX settings were NOT saved: "
                        f"{result['gfx_error']}; the previous settings "
                        "backup is kept)")
        elif result["gfx_bytes"] is not None:
            gfx_note = f" and GFX settings ({result['gfx_bytes']} bytes)"
        else:
            gfx_note = " (no GFX settings in overlay to snapshot)"
        epoch_note = ""
        if result.get("epoch_stamped"):
            epoch_note = (f" Saved-login stamp is now epoch "
                          f"{result.get('epoch')}.")
        elif "epoch_stamped" in result:
            epoch_note = (" Saved-login stamp was not advanced; "
                          "the next plan will refresh again.")
        append_log(f"Snapshot saved for {name}: Local.dat "
                   f"({result['dat_bytes']} bytes){gfx_note} "
                   f"backed up.{epoch_note}")
        trace_fields = {"dat_bytes": result["dat_bytes"],
                        "gfx_bytes": result["gfx_bytes"]}
        if "epoch" in result:
            trace_fields["epoch"] = result.get("epoch")
            trace_fields["epoch_stamped"] = result.get(
                "epoch_stamped")
        tracer.emit("snapshot", taken=True, **trace_fields)

    def _telemetry_at_teardown():
        """Record the upper's game-file subtree size before it is
        deleted: the running answer to whether writable launches
        write the archive (copy-up). Never raises."""
        try:
            telemetry = launcher.upper_game_telemetry(name)
        except Exception:
            return
        if telemetry["gw2_dat_present"]:
            dat_note = (f"Gw2.dat present in upper "
                        f"({telemetry['gw2_dat_bytes']} bytes)")
        else:
            dat_note = "Gw2.dat absent from upper"
        peak_note = ""
        if tripwire is not None:
            # Peak evidence from polling: a clean writable launch
            # still records how large the upper game subtree got.
            for key, value in tripwire.peak.items():
                telemetry[f"peak_{key}"] = value
            peak_note = (f" Peak archive bytes during launch: "
                         f"{tripwire.peak['archive_bytes']}.")
        append_log(f"Upper telemetry for {name}: game dir "
                   f"{telemetry['game_dir_bytes']} bytes in upper, "
                   f"{dat_note}.{peak_note}")
        tracer.emit("upper_telemetry", **telemetry)

    def _shutdown(signum, frame):
        raise _SupervisorShutdown(f"supervisor received signal {signum}")

    old_handlers = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            old_handlers[sig] = signal.signal(sig, _shutdown)
        except Exception:
            pass
    atexit.register(cleanup)

    # Login-gate status (see login_status.py): the queue waits for
    # <name>.login-status before starting the next account. Written
    # exactly once per supervisor run — on click resolution, on game
    # exit before resolution, or on setup failure — so the gate can
    # never wedge the queue. A stale file from an earlier run is
    # cleared here (the queue clears it before spawning too), so it
    # cannot satisfy the gate early. The queue's process-exit watch
    # and gate timeout are the backstops if this write ever fails.
    _status_written = False

    def write_status(outcome, reason=None):
        nonlocal _status_written, login_outcome, last_classification
        if _status_written:
            return
        _status_written = True
        login_outcome = outcome
        # Failure classification (step 4): the status reason and a
        # mirrored log line name the likely cause and the user's
        # options ([Update] / [Refresh login]).  Nothing
        # auto-escalates — a network/2FA failure must not cause a
        # second login by itself.  The original reason is kept in
        # the log line; the status reason leads with the
        # classification so the queue/GUI log shows the remedy
        # within the status file's reason cap.
        if outcome in ("failed", "window-never-found", "exited",
                       "disabled", "base-behind", "gave-up"):
            classification = _base_state.classify_failure(
                outcome, writable=normal_launch,
                stamp=launch_stamp, epoch=launch_epoch,
                tripwire=trip_info is not None)
            last_classification = classification
            if outcome != "base-behind":
                detail = f" ({reason})" if reason else ""
                append_log(
                    f"Login classification for {name}: "
                    f"{classification.message}.{detail}")
            tracer.emit("classification",
                        classification=classification.classification,
                        message=classification.message,
                        action=classification.action,
                        auto_escalate=False)
            reason = classification.message
        write_login_status(launcher.runtime_dir, name, outcome, reason)
        # The status file write IS the gate release: the queue
        # reads the file to start the next account.
        tracer.emit("status", outcome=outcome, reason=reason)
        tracer.emit("gate_released", outcome=outcome)

    clear_login_status(launcher.runtime_dir, name)

    try:
        # Fail closed before setup: corrupt base state, an
        # interrupted update, or maintenance holding the exclusive
        # lock means the base may be partial or is being changed
        # under any overlay we would mount.  Flags are checked
        # first so their message wins; the shared lock then closes
        # the race with maintenance starting after the check (the
        # flag is written under the exclusive lock).  The
        # fingerprint check runs only after the shared lock is
        # held, so it cannot record a transient mid-Configure
        # fingerprint; it captures epoch/stamp for classification
        # and snapshot stamping.  Test doubles without the launcher
        # methods fall back to the flag files and unknown
        # stamp/epoch.
        base_state = None
        corrupt_detail = _base_state.base_state_corrupt_detail(
            launcher.runtime_dir)
        if corrupt_detail is not None:
            refused_before_setup = True
            raise UpdateInProgressError(
                _base_state.corrupt_base_state_message(
                    corrupt_detail))
        if update_marker_present(launcher.runtime_dir):
            refused_before_setup = True
            block = None
            block_message = getattr(
                launcher, "update_block_message", None)
            if block_message is not None:
                block = block_message()
            raise UpdateInProgressError(
                block or update_in_progress_message())
        if normal_launch and base_behind_present(
                launcher.runtime_dir):
            # A previous writable launch tripped the copy-up
            # tripwire: the base is behind, and another writable
            # launch would patch the archive in its overlay again.
            # Refuse until a successful Update clears the state.
            # Read-only launches are unaffected (they cannot grow
            # the archive; login may fail, which classifies itself).
            refused_before_setup = True
            raise BaseBehindError(base_behind_message())
        if normal_launch:
            # Free-space floor backstop (see tripwire.py): refuse
            # to start a writable launch into a nearly-full disk.
            try:
                check_writable_free_space(launcher.runtime_dir)
            except InsufficientDiskError:
                refused_before_setup = True
                raise
        try:
            base_lock = BaseLock(launcher.runtime_dir, mode="shared",
                                 operation="supervisor", account=name)
            base_lock.acquire()
        except BaseLockUnavailable:
            refused_before_setup = True
            raise
        check_base = getattr(launcher, "check_base_fingerprint",
                             None)
        if check_base is not None:
            try:
                check = check_base()
            except _base_state.CorruptBaseStateError as e:
                refused_before_setup = True
                raise UpdateInProgressError(
                    _base_state.corrupt_base_state_message(str(e)))
            base_state = check.state
            launch_epoch = base_state.epoch
            for line in _base_state.format_fingerprint_check(
                    check, context=f"Supervisor check for {name}"):
                print(line)
                tracer.emit("base_state", message=line,
                            epoch=launch_epoch,
                            bumped=check.bumped)
            # Maintenance cannot start while the shared lock is
            # held, but a flag written before the lock race closed
            # must still refuse.
            if base_state.update_in_progress:
                refused_before_setup = True
                raise UpdateInProgressError(
                    update_in_progress_message())
            if normal_launch and base_state.base_behind:
                refused_before_setup = True
                raise BaseBehindError(base_behind_message())
        stamp_of = getattr(launcher, "account_epoch_stamp", None)
        if stamp_of is not None:
            try:
                launch_stamp = stamp_of(name)
            except Exception:
                launch_stamp = None
        launcher.check_reqs()
        launcher.setup_dirs()
        seeded_stamp = launcher.setup_account(name)
        if seeded_stamp is not None:
            # Seeding inherits the backup stamp.
            launch_stamp = seeded_stamp
        if normal_launch:
            # Baseline before the game starts: growth is measured
            # against this, so template-upper/crash-residue game
            # files do not false-trip. A pre-existing upper
            # Gw2.dat is the "holds own game copy" state —
            # classified in the log/trace after the first popen
            # (the log is truncated per attempt), never silently
            # deleted; growth beyond the baseline still trips.
            tripwire = CopyUpTripwire(
                launcher.runtime_dir / f"upper-{name}",
                launcher.runtime_dir / f"work-{name}")
            tracer.emit("tripwire", phase="baseline",
                        **tripwire.baseline)
        # Launch plan from post-setup disk state (upper archive
        # presence now includes template/crash residue).  Logged
        # after the first popen, when the per-account log survives;
        # step 4 does not change the selected launch mode.
        plan_of = getattr(launcher, "launch_plan", None)
        if plan_of is not None:
            try:
                launch_plan = plan_of(name, state=base_state)
            except TypeError:
                try:
                    launch_plan = plan_of(name)
                except Exception:
                    launch_plan = None
            except Exception:
                launch_plan = None
            if launch_plan is not None:
                tracer.emit("launch_plan", state=launch_plan.state,
                            mode=launch_plan.mode,
                            why=launch_plan.why,
                            action=launch_plan.action,
                            stamp=launch_plan.stamp,
                            epoch=launch_plan.epoch)

        env = launcher.game_env(launcher.runtime_dir / name)

        # -shareArchive is the game's own read-only mode (the client
        # cannot write Gw2.dat or save settings while shared); a
        # normal launch omits it so the client can patch its own
        # files. Everything else — exe path, flags, memory-limit
        # wrapper — is identical either way.
        game_cmd = [launcher.wine_cmd,
                    str(launcher.runtime_dir / name / f"drive_c/Program Files/Guild Wars 2/{launcher.game_exe}")]
        if not normal_launch:
            game_cmd.append("-shareArchive")
        cmd = game_cmd + launcher.flags
        if launcher.memory_limit_cmd:
            cmd = launcher.memory_limit_cmd + ["--"] + cmd

        def sup_log(message):
            # Launch-time supervisor lines go through append_log;
            # callers must only log after the game process has
            # started (the log is truncated per attempt).
            append_log(message)

        def handle_trip(info):
            """Copy-up tripwire fired: classify base-behind, halt
            later writable launches, and kill this client through
            the normal teardown (cleanup unmounts and deletes the
            upper, partial copy included). The snapshot is forced
            off via trip_info even if the terminated game's wait()
            returns 0. One classification line — the Update prompt
            — mirrored to the GUI event log by its prefix."""
            nonlocal trip_info, final_game_rc
            trip_info = info
            try:
                write_base_behind(launcher.runtime_dir, name,
                                  info["reason"])
            except Exception as e:
                append_log(
                    f"Base behind for {name}: could not record "
                    f"the halt state ({e}); writable launches "
                    "may not stay halted.")
            append_log(
                f"Base behind for {name}: {info['reason']}. "
                "The writable launch was stopped to bound disk "
                "use. Run Update game files and let it succeed, "
                "then launch again; writable launches are halted "
                "until then.")
            tracer.emit("tripwire", phase="tripped", **info)
            try:
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        final_game_rc = proc.wait(timeout=10)
                    except Exception:
                        proc.kill()
                        try:
                            final_game_rc = proc.wait(timeout=10)
                        except Exception:
                            pass
            except Exception:
                pass

        def check_tripwire():
            """Poll the tripwire once (writable launches only).
            True when it tripped and the client was stopped."""
            if tripwire is None or trip_info is not None:
                return False
            info = tripwire.check()
            if info is None:
                return False
            handle_trip(info)
            return True

        def sleep_sliced(seconds):
            """Sleep, polling the tripwire every
            TRIPWIRE_POLL_SECS on a writable launch so archive
            growth is caught within one poll interval even while
            the hunt loop idles. Read-only launches sleep whole:
            they never poll. Returns True when the tripwire
            tripped during the sleep."""
            if tripwire is None:
                time.sleep(seconds)
                return False
            remaining = seconds
            while remaining > 0:
                step = min(TRIPWIRE_POLL_SECS, remaining)
                time.sleep(step)
                remaining -= step
                if check_tripwire():
                    return True
            return False

        saw_any_window = False
        auto_click_ok, _ = auto_click_config(launcher)
        # A no-relaunch marker from an earlier user kill must not
        # suppress this run's crash relaunch: a new supervisor run
        # starts clean (kill_account recreates the marker when the
        # user kills the game).
        try:
            (launcher.runtime_dir / f"{name}.no-relaunch").unlink()
        except FileNotFoundError:
            pass
        except Exception:
            pass
        last_rc = 0
        for attempt in range(2):  # retry once on a nonzero game exit
            with open(log_file, "a" if attempt else "w") as log:
                # Start Wine
                if DEBUG: print(f"DEBUG: Executing {cmd} with WINEPREFIX={env.get('WINEPREFIX', '')}")
                # pass_fds: the game child inherits the shared
                # base-lock fd, so an orphaned game (supervisor
                # dead, game alive) keeps blocking Update. Best
                # effort through the umu/Proton tree — see
                # safety.BaseLock.
                proc = popen_cmd(cmd, env=env, stdout=log, stderr=log,
                                 start_new_session=True,
                                 pass_fds=(base_lock.fd,))
                game_started = True

            tracer.emit("launch", pid=proc.pid, normal=normal_launch)
            if attempt == 0 and launch_plan is not None:
                selected = "writable" if normal_launch else "read-only"
                sup_log(launch_plan.log_line(name)
                        + f" Selected mode: {selected}.")
            if attempt == 0 and normal_launch:
                # Logged after the first popen: the log file was just
                # truncated for this attempt, so a line written
                # earlier would not survive. This is the record the
                # GUI event log shows for the launch mode.
                sup_log(f"Normal launch for {name} (no -shareArchive — "
                        "writable, the client can patch its own files).")
                if tripwire is not None and \
                        tripwire.baseline_archive_present:
                    sup_log(
                        f"Base behind check for {name}: the overlay "
                        "already holds its own Gw2.dat copy "
                        f"({tripwire.baseline['archive_bytes']} bytes, "
                        "template or crash residue). It is kept, not "
                        "deleted; growth beyond it trips the copy-up "
                        "tripwire. Update game files or Clean "
                        "account clears it.")

            # Always write the pid file once the game process exists, even
            # if its window never appears.
            pid_file.write_text(str(proc.pid))

            # PID and Window Hunting Loop
            # No time cap: hunt for as long as the game process is
            # alive. Once the window is found and rename + placement
            # are done AND the login sequence has resolved, the loop
            # just idles (sleep + proc check) until the game exits.
            target_pid = str(proc.pid)

            sleep_secs = getattr(launcher, "hunt_poll_secs", HUNT_POLL_SECS)
            window_prepared = False
            window_seen = False
            work_done = False
            drift_watcher = None
            logged_skip_patcher = False
            logged_skip_ancestry = False
            login_sequence = None

            def prepare_once(wid):
                """Launch-behind preparation, once per attempt: rename
                + placement + drift watcher. Called by the login
                sequence immediately before the LOG IN click — not on
                first sighting. Renaming/placing on sighting yanked
                the window while the user was busy and while other
                accounts were still launching."""
                nonlocal window_prepared, drift_watcher
                if window_prepared:
                    return
                placed = _prepare_window(launcher, name, wid, sup_log,
                                         trace=tracer)
                window_prepared = True
                if placed:
                    # Drift correction for the placement just
                    # applied (see PlacementDriftWatcher): the
                    # target is the stored placement just applied.
                    settings = load_settings()
                    settings_geom = get_window_placement(
                        settings, name)
                    if settings_geom is not None:
                        drift_watcher = PlacementDriftWatcher(
                            wid, settings_geom)
                        # Placements are captured one account at a
                        # time from the live window position: two
                        # accounts at the same spot were captured
                        # while the windows were stacked, and every
                        # later launch then puts both windows on
                        # the same slot (the 2026-12-04 cascade).
                        # Say so in the log, naming the other
                        # account, instead of failing silently.
                        for other in find_placement_collisions(
                                settings, name, settings_geom):
                            sup_log(
                                f"Warning: stored placement for "
                                f"{name} collides with {other}'s "
                                f"stored placement (both near "
                                f"+{settings_geom['x']}"
                                f"+{settings_geom['y']}).")
            while True:
                if trip_info is not None:
                    # Tripwire already stopped the client; never
                    # hunt/click again even if it ignores SIGTERM
                    # (cleanup escalates to kill).
                    break
                if proc.poll() is not None:
                    break
                if check_tripwire():
                    break
                if work_done:
                    sleep_sliced(sleep_secs)
                    continue

                game_pid = None
                win_id = None

                try:
                    # Reverse Search: Find Windows -> Check Session
                    # 1. Find all visible GW2 windows
                    try:
                        out = check_output_cmd(["xdotool", "search", "--onlyvisible", "--name", _window_search_pattern(name)], text=True, stderr=subprocess.DEVNULL)
                        window_ids = out.strip().splitlines()
                    except subprocess.CalledProcessError:
                        window_ids = []

                    if window_ids:
                        saw_any_window = True

                    for wid in window_ids:
                        try:
                            # 2. Get PID of window
                            wpid = check_output_cmd(["xdotool", "getwindowpid", wid], text=True, stderr=subprocess.DEVNULL).strip()

                            # 3. Game vs patcher: the window PID's own
                            # cmdline must name the game exe. The
                            # patcher is a different wine process
                            # (Gw2.exe); size hints cannot tell them
                            # apart — the login window is fixed-size
                            # too — so the cmdline decides.
                            if not _is_game_window(wpid, launcher.game_exe):
                                if not logged_skip_patcher:
                                    logged_skip_patcher = True
                                    exes = _window_process_exes(wpid)
                                    seen = (", ".join(exes) if exes
                                            else "cmdline unreadable")
                                    sup_log(
                                        f"Skipped non-game window {wid} for {name}: "
                                        f"process runs {seen} (not {launcher.game_exe}).")
                                continue

                            # 4. Check ancestry (walk up the tree)
                            curr = wpid
                            found = False
                            for _ in range(5): # Check up to 5 levels deep
                                if curr == target_pid:
                                    found = True
                                    break
                                if curr in ('0', '1', ''):
                                    break
                                try:
                                    with open(f"/proc/{curr}/stat", 'r') as f:
                                        # Format: pid (comm) state ppid ...
                                        # Use rfind(')') to handle process names containing ')'
                                        data = f.read()
                                        ppid = data[data.rfind(')') + 1:].split()[1]
                                        curr = ppid
                                except (FileNotFoundError, IndexError):
                                    break

                            if found:
                                win_id = wid
                                game_pid = wpid
                                break
                            if not logged_skip_ancestry:
                                logged_skip_ancestry = True
                                sup_log(
                                    f"Skipped window {wid} for {name}: pid {wpid} "
                                    f"ancestry does not reach game pid {target_pid}.")
                        except Exception:
                            continue

                    if win_id and game_pid:
                        now = time.monotonic()
                        if not window_seen:
                            # First sighting this attempt: log it and
                            # start the login sequence. The sequence
                            # itself decides what the window is (login
                            # window, or already the main window) on
                            # its first step.
                            window_seen = True
                            sup_log(f"Found game window {win_id} for {name}.")
                            tracer.emit("window_found", wid=win_id,
                                        geom=window_geometry(win_id))
                            if auto_click_ok:
                                login_sequence = LoginSequence(
                                    name,
                                    post_login_delay_secs=getattr(
                                        launcher,
                                        "two_fa_dismiss_delay_secs",
                                        POST_LOGIN_DELAY_SECS),
                                    autoplay_wait_secs=getattr(
                                        launcher,
                                        "two_fa_autoplay_wait_secs",
                                        AUTOPLAY_WAIT_SECS),
                                    final_wait_secs=getattr(
                                        launcher, "login_final_wait_secs",
                                        FINAL_WAIT_SECS),
                                    dismiss_2fa=getattr(
                                        launcher, "dismiss_2fa_prompt",
                                        True),
                                    two_fa_offset_frac=getattr(
                                        launcher,
                                        "two_fa_button_offset_frac",
                                        None),
                                    spacing_dir=launcher.runtime_dir,
                                    spacing_secs=getattr(
                                        launcher,
                                        "login_click_spacing_secs",
                                        LOGIN_CLICK_SPACING_SECS),
                                    log=sup_log, trace=tracer)
                            else:
                                # Feature off: nothing to wait for —
                                # prepare the window now, as before,
                                # and the login phase is resolved.
                                _prepare_window(launcher, name, win_id,
                                                sup_log, trace=tracer)
                                window_prepared = True
                                write_status("disabled")
                                work_done = True
                        pid_file.write_text(game_pid)

                        if not work_done and login_sequence is not None:
                            # One sequence step per hunt iteration.
                            # sup_log: supervisor lines go to the
                            # terminal AND the per-account log file
                            # (the GUI Log window only sees
                            # GUI-process events, so it cannot show
                            # these — that is expected).
                            outcome, reason = login_sequence.step(
                                win_id, now, prepare=prepare_once)
                            if drift_watcher is not None:
                                drift_outcome = drift_watcher.poll()
                                if drift_outcome == "aborted":
                                    sup_log(
                                        f"Window placement drift correction "
                                        f"stopped for {name}: the window "
                                        "moved unexpectedly (user drag?).")
                                    drift_watcher = None
                                elif drift_outcome in ("done", "expired"):
                                    drift_watcher = None
                            if outcome is not None:
                                # The login phase resolved: release the
                                # queue gate so the next account can
                                # start. "launched" when the main
                                # window appeared, "failed" when the
                                # sequence ran out with no main window
                                # — with the reason, so the GUI log can
                                # say why instead of just "failed".
                                if not window_prepared:
                                    # Already past login when first
                                    # seen: the sequence never prepared
                                    # the window (no click was due).
                                    # Rename + place it now.
                                    prepare_once(win_id)
                                write_status(outcome, reason)
                                work_done = True

                except _SupervisorShutdown:
                    raise
                except Exception:
                    pass

                sleep_sliced(sleep_secs)

            if trip_info is not None:
                # Tripwire stopped the client: classify in the
                # login status (exactly-once — if login already
                # resolved `launched`, that record stands and the
                # classification rides the log/trace/halt state),
                # and never retry into the same patch.
                write_status(
                    "base-behind",
                    f"base behind: {trip_info['reason']}; "
                    "run Update game files")
                last_rc = 1
                break

            # The game exited before the login phase resolved: release
            # the queue gate (the queue also watches for the exit, so
            # this is belt and braces). write_status is exactly-once,
            # so a resolution written earlier in the loop is kept.
            # The exit code goes in as the reason, so the GUI log can
            # tell a crash from a clean exit.
            _rc = proc.poll()
            if not window_seen:
                write_status(
                    "window-never-found",
                    f"no window seen; game exited (rc={_rc})"
                    if _rc is not None else "no window seen")
            else:
                write_status(
                    "exited",
                    f"game exited (rc={_rc})"
                    if _rc is not None else "game exited")

            # Wait for Wine to finish
            rc = proc.wait()
            final_game_rc = rc
            if rc == 0:
                last_rc = 0
                break
            last_rc = rc
            marker = launcher.runtime_dir / f"{name}.no-relaunch"
            if marker.exists():
                # Killed by the user (Force quit): do not relaunch.
                try:
                    marker.unlink()
                except Exception:
                    pass
                print(f"Game for {name} exited with code {rc}; killed by "
                      "the user, not relaunching.")
                break
            print(f"Game for {name} exited with code {rc}; retrying once...")
            proc = None

        if not saw_any_window:
            sup_log(
                f"Warning: xdotool never saw a Guild Wars 2 window for {name}. "
                "If Wine is using its Wayland driver, xdotool is blind: window "
                "rename and grid layout will silently do nothing. Try an X11 "
                "session at login, or force Wine onto its X11 driver. Decisive "
                "check: run `xdotool search --onlyvisible --name \"^Guild Wars 2( - .*)?$\"` "
                "while the game is running; a window id back means it works."
            )

        if last_rc != 0:
            with open(launcher.runtime_dir / f"{name}.err", "w") as f:
                if trip_info is not None:
                    f.write(f"{base_behind_message()} "
                            f"({trip_info['reason']})\n")
                elif last_classification is not None:
                    f.write(f"Game exited with code {last_rc} on "
                            "both launch attempts. Classification: "
                            f"{last_classification.message}.\n")
                else:
                    f.write(f"Game exited with code {last_rc} on "
                            "both launch attempts.\n")
            return last_rc
    except _SupervisorShutdown as e:
        print(f"Supervisor for {name} shutting down: {e}")
        write_status("exited", "supervisor shut down")
        return 0
    except (IdentityRefusalError, BaseLockUnavailable,
            UpdateInProgressError, BaseBehindError,
            InsufficientDiskError) as e:
        # Refused before the game started: no verified saved login,
        # maintenance holding the base lock, an interrupted
        # update flag, or corrupt base state. The "Launch refused"
        # line is mirrored into
        # the GUI event log (supervisor_log prefixes), and the
        # status reason carries the same message to the queue's
        # log — the user sees why and what to do without opening
        # files. cleanup() is a no-op for flag/lock refusals
        # (nothing was mounted); for an identity refusal it removes
        # the residue setup left, as before.
        try:
            cleanup()
        except Exception:
            pass
        append_log(f"Launch refused for {name}: {e}")
        write_status("error", str(e))
        with open(launcher.runtime_dir / f"{name}.err", "w") as f:
            f.write(str(e))
        return 1
    except Exception as e:
        # A setup failure after a successful mount must unmount before
        # writing .err, so cleanup runs first.
        try:
            cleanup()
        except Exception:
            pass
        write_status("error", str(e))
        with open(launcher.runtime_dir / f"{name}.err", "w") as f:
            f.write(str(e))
        return 1
    finally:
        cleanup()
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except Exception:
                pass
    return 0
