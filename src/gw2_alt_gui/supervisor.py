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

from .config import load_settings
from .constants import DEBUG
from .launcher import GW2Launcher
from .login_click import (
    ACTIVATION_RETRY_MIN_SECS,
    LOGIN_CLICK_MIN_INTERVAL_SECS,
    LOGIN_CLICK_SPACING_SECS,
    LOGIN_CLICK_TIMEOUT_SECS,
    LoginClickState,
    auto_click_config,
    dismiss_2fa_prompt,
    maybe_click_login,
)
from .login_status import (
    clear_login_status,
    write_login_status,
)
from .placement import (
    PlacementDriftWatcher,
    apply_stored_placement,
    get_window_placement,
)
from .proc import check_output_cmd, popen_cmd, run_cmd
from .safety import validate_account_name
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
    every GW2_HUNT_POLL_SECS until the click is done or given up — so a retry needs
    to find the RENAMED window again. The old exact pattern
    "^Guild Wars 2$" never matched after the rename, which silently
    killed every retry: the click state said "retrying (click 1 of
    3)" but the loop never re-found the window, so maybe_click_login
    was never called again and the account sat at login forever.
    The optional group matches only this account's renamed window —
    another account's "Guild Wars 2 - <other>" does not match — and
    the ancestry check still disambiguates ownership, so including
    the renamed name cannot steal another account's window.
    """
    return f"^Guild Wars 2( - {re.escape(name)})?$"


def _prepare_window(launcher, name, win_id, sup_log):
    """Launch-behind preparation, done only when a click attempt is
    actually due (or the feature is off): rename the window to
    "Guild Wars 2 - <name>", confirm the rename and record the
    launch, and apply the stored placement. Returns True when a
    placement was applied, so the caller can start drift correction.

    Renaming/placing on first sighting used to yank the window while
    the user was busy and while other accounts were still launching;
    the window is now only touched when the supervisor is about to
    click it. The hunt itself still starts at launch — finding the
    window early is fine; touching it early is what changed.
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

    return apply_stored_placement(name, win_id)


def _maybe_dismiss_2fa(launcher, win_id, name, state, log):
    """One 2FA signup-prompt dismiss after a verified LOG IN click.
    Runs at most once per launch attempt (the caller guards it) and
    never holds the queue gate — the caller writes the "clicked"
    status before calling this.

    Gating, in order: the feature must be on (GW2_DISMISS_2FA_PROMPT)
    and the button offset must be configured
    (GW2_2FA_BUTTON_OFFSET_FRAC); an unconfigured offset logs once
    and nothing is clicked — a guessed position could land on a
    character slot. Then wait GW2_2FA_DISMISS_DELAY_SECS for the
    prompt to appear (a fixed wait: without vision there is nothing
    to poll for), and take the one dismiss click.
    """
    if not getattr(launcher, "dismiss_2fa_prompt", False):
        return
    offset = getattr(launcher, "two_fa_button_offset_frac", None)
    if offset is None:
        log("2FA dismiss disabled: button offset not configured.")
        return
    try:
        delay = float(getattr(launcher, "two_fa_dismiss_delay_secs", 5))
    except (TypeError, ValueError):
        delay = 5
    if delay > 0:
        time.sleep(delay)
    dismiss_2fa_prompt(win_id, offset, name, state, log=log)


def supervisor_main(name, config_data):
    """
    This function runs in a separate process detached from the GUI.
    It handles the lifecycle of a single game instance:
    1. Setup/Mount
    2. Run Wine
    3. Monitor PID / Rename Window
    4. Cleanup on exit (guaranteed: signal handlers + try/finally + atexit)
    """
    validate_account_name(name)
    launcher = GW2Launcher(config_data)
    pid_file = launcher.runtime_dir / f"{name}.pid"
    proc = None
    cleaned_up = False

    def cleanup():
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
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
        try:
            launcher.cleanup_account(name)
        except Exception as e:
            print(f"Supervisor cleanup warning for {name}: {e}")
        try:
            if pid_file.exists():
                pid_file.unlink()
        except Exception:
            pass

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
        nonlocal _status_written
        if _status_written:
            return
        _status_written = True
        write_login_status(launcher.runtime_dir, name, outcome, reason)

    clear_login_status(launcher.runtime_dir, name)

    try:
        launcher.check_reqs()
        launcher.setup_dirs()
        launcher.setup_account(name)

        env = launcher.game_env(launcher.runtime_dir / name)

        cmd = [launcher.wine_cmd,
               str(launcher.runtime_dir / name / f"drive_c/Program Files/Guild Wars 2/{launcher.game_exe}"),
               "-shareArchive"] + launcher.flags
        if launcher.memory_limit_cmd:
            cmd = launcher.memory_limit_cmd + ["--"] + cmd

        log_file = launcher.runtime_dir / f"{name}.log"

        def sup_log(message):
            """Supervisor message: print to the terminal AND append to
            the per-account log file. The Wine log is truncated once
            per attempt below, so callers must only log after the game
            process has started. Never raises: a failed append must
            not take down the supervisor."""
            print(message)
            try:
                with open(log_file, "a") as f:
                    f.write(message + "\n")
            except Exception:
                pass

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
                proc = popen_cmd(cmd, env=env, stdout=log, stderr=log, start_new_session=True)

            # Always write the pid file once the game process exists, even
            # if its window never appears.
            pid_file.write_text(str(proc.pid))

            # PID and Window Hunting Loop
            # No time cap: hunt for as long as the game process is
            # alive. Once the window is found and rename + placement
            # are done AND the click is done or given up, the loop
            # just idles (sleep + proc check) until the game exits.
            target_pid = str(proc.pid)

            sleep_secs = getattr(launcher, "hunt_poll_secs", HUNT_POLL_SECS)
            window_prepared = False
            window_seen = False
            work_done = False
            dismiss_done = False
            drift_watcher = None
            logged_skip_patcher = False
            logged_skip_ancestry = False
            login_click_state = None
            while True:
                if proc.poll() is not None:
                    break
                if work_done:
                    time.sleep(sleep_secs)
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
                            # First sighting this attempt: log it, and
                            # start the click clock. A window found
                            # late still gets its full 120 s — the
                            # deadline is not set at hunt start, and
                            # is re-anchored when the window first
                            # becomes active (activation refused while
                            # the user is busy does not burn it).
                            window_seen = True
                            sup_log(f"Found game window {win_id} for {name}.")
                            if auto_click_ok:
                                login_click_state = LoginClickState(
                                    now + LOGIN_CLICK_TIMEOUT_SECS,
                                    retry_interval_secs=getattr(
                                        launcher, "login_click_retry_secs",
                                        LOGIN_CLICK_MIN_INTERVAL_SECS),
                                    activation_retry_secs=getattr(
                                        launcher, "activation_retry_secs",
                                        ACTIVATION_RETRY_MIN_SECS))
                            else:
                                # Feature off: nothing to wait for —
                                # prepare the window now, as before,
                                # and the login phase is resolved.
                                _prepare_window(launcher, name, win_id,
                                                sup_log)
                                window_prepared = True
                                write_status("disabled")
                                work_done = True
                        pid_file.write_text(game_pid)

                        if not work_done and login_click_state is not None:
                            # Launch-behind: the window is only touched
                            # when a click attempt is actually due —
                            # not on first sighting. Renaming/placing
                            # on sighting yanked the window while the
                            # user was busy and while other accounts
                            # were still launching.
                            if login_click_state.should_attempt(now):
                                if not window_prepared:
                                    placed = _prepare_window(
                                        launcher, name, win_id, sup_log)
                                    window_prepared = True
                                    if placed:
                                        # Drift correction for the
                                        # placement just applied (see
                                        # PlacementDriftWatcher): the
                                        # target is the stored
                                        # placement just applied.
                                        settings_geom = get_window_placement(
                                            load_settings(), name)
                                        if settings_geom is not None:
                                            drift_watcher = PlacementDriftWatcher(
                                                win_id, settings_geom)
                                # Auto-click LOG IN, once per launch attempt:
                                # only after the rename + placement (placement
                                # moves/resizes the window, so coordinates come
                                # from geometry read after that), and only when
                                # the window is the 1120x976 login window —
                                # the click is window origin + a measured
                                # fixed offset, no screenshot or template.
                                # A miss just leaves the login screen as-is.
                                # sup_log: supervisor lines go to the terminal
                                # AND the per-account log file (the GUI Log
                                # window only sees GUI-process events, so it
                                # cannot show these — that is expected).
                                maybe_click_login(
                                    login_click_state, win_id, name, now,
                                    log=sup_log,
                                    spacing_dir=launcher.runtime_dir,
                                    spacing_secs=getattr(
                                        launcher,
                                        "login_click_spacing_secs",
                                        LOGIN_CLICK_SPACING_SECS))
                            if drift_watcher is not None:
                                outcome = drift_watcher.poll()
                                if outcome == "aborted":
                                    sup_log(
                                        f"Window placement drift correction "
                                        f"stopped for {name}: the window "
                                        "moved unexpectedly (user drag?).")
                                    drift_watcher = None
                                elif outcome in ("done", "expired"):
                                    drift_watcher = None
                            if login_click_state.done:
                                # The login phase resolved: release the
                                # queue gate so the next account can
                                # start. "clicked" when the click was
                                # verified, "gave-up" when the budget
                                # was spent or the deadline expired —
                                # with the reason, so the GUI log can
                                # say why instead of just "gave-up".
                                if login_click_state.gave_up:
                                    write_status(
                                        "gave-up",
                                        login_click_state.give_up_reason)
                                else:
                                    # Gate first, dismiss second: the
                                    # 2FA dismiss (a delay + one click)
                                    # must not hold the next launch,
                                    # and it runs at most once per
                                    # launch attempt.
                                    write_status("clicked")
                                    if not dismiss_done:
                                        dismiss_done = True
                                        _maybe_dismiss_2fa(
                                            launcher, win_id, name,
                                            login_click_state, sup_log)
                                work_done = True

                except _SupervisorShutdown:
                    raise
                except Exception:
                    pass

                time.sleep(sleep_secs)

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
                f.write(f"Game exited with code {last_rc} on both "
                        "launch attempts.\n")
            return last_rc
    except _SupervisorShutdown as e:
        print(f"Supervisor for {name} shutting down: {e}")
        write_status("exited", "supervisor shut down")
        return 0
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
