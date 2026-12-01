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

from .constants import DEBUG
from .launcher import GW2Launcher
from .placement import apply_stored_placement
from .proc import check_output_cmd, popen_cmd, run_cmd
from .safety import validate_account_name
from .tracking import record_last_launched


class _SupervisorShutdown(Exception):
    """Raised by the supervisor's signal handler to unwind to cleanup."""
    pass

def _is_game_window(handle):
    """Launcher-vs-game check via WM_NORMAL_HINTS (upstream waitrun).

    The patcher/launcher window is fixed-size (min == max); the game client
    is resizable (no max, or min != max). Returns True for the game window.
    """
    try:
        hints = check_output_cmd(["xprop", "-id", handle, "WM_NORMAL_HINTS"],
                                 text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return True  # xprop missing/unreadable: do not block on the check
    min_size = max_size = None
    for line in hints.splitlines():
        if "minimum size" in line:
            m = re.search(r"(\d+) by (\d+)", line)
            if m:
                min_size = (int(m.group(1)), int(m.group(2)))
        elif "maximum size" in line:
            m = re.search(r"(\d+) by (\d+)", line)
            if m:
                max_size = (int(m.group(1)), int(m.group(2)))
    if min_size is not None and max_size is not None and min_size == max_size:
        return False
    return True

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

    try:
        launcher.check_reqs()
        launcher.setup_dirs()
        launcher.setup_account(name)

        env = os.environ.copy()
        env["WINEPREFIX"] = str(launcher.runtime_dir / name)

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
        for attempt in range(2):  # retry once on a nonzero game exit
            with open(log_file, "a" if attempt else "w") as log:
                # Start Wine
                if DEBUG: print(f"DEBUG: Executing {cmd} with WINEPREFIX={env.get('WINEPREFIX', '')}")
                proc = popen_cmd(cmd, env=env, stdout=log, stderr=log, start_new_session=True)

            # Always write the pid file once the game process exists, even
            # if its window never appears.
            pid_file.write_text(str(proc.pid))

            # PID and Window Hunting Loop
            target_pid = str(proc.pid)

            # Wait for window to appear (wait sleep_secs seconds between checks for at most 3 minutes)
            sleep_secs = 5
            attempts = 180 // sleep_secs
            placement_applied = False
            for _ in range(attempts):
                if proc.poll() is not None:
                    break

                game_pid = None
                win_id = None

                try:
                    # Reverse Search: Find Windows -> Check Session
                    # 1. Find all visible GW2 windows
                    try:
                        out = check_output_cmd(["xdotool", "search", "--onlyvisible", "--name", "^Guild Wars 2$"], text=True, stderr=subprocess.DEVNULL)
                        window_ids = out.strip().splitlines()
                    except subprocess.CalledProcessError:
                        window_ids = []

                    if window_ids:
                        saw_any_window = True

                    for wid in window_ids:
                        try:
                            # Skip the fixed-size launcher/patcher window.
                            if not _is_game_window(wid):
                                continue
                            # 2. Get PID of window
                            wpid = check_output_cmd(["xdotool", "getwindowpid", wid], text=True, stderr=subprocess.DEVNULL).strip()

                            # 3. Check ancestry (walk up the tree)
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
                        except Exception:
                            continue

                    if win_id and game_pid:
                        pid_file.write_text(game_pid)

                        # Rename Window
                        run_cmd(["xdotool", "set_window", "--name", f"Guild Wars 2 - {name}", win_id])

                        # "Launched" is confirmed only now: the renamed
                        # window must be found alive via xdotool search.
                        # A bare "Guild Wars 2" login-screen window, a
                        # spawned-but-windowless process, or a launch
                        # whose window never appears does NOT count.
                        try:
                            renamed = check_output_cmd(
                                ["xdotool", "search", "--name",
                                 f"Guild Wars 2 - {re.escape(name)}"],
                                text=True, stderr=subprocess.DEVNULL).strip()
                        except subprocess.CalledProcessError:
                            renamed = ""
                        except Exception:
                            renamed = ""
                        if win_id in renamed.splitlines():
                            record_last_launched(launcher.runtime_dir, name)

                        # Per-account placement, once per launch attempt:
                        # move/resize to the stored geometry. Windowed mode
                        # only — a fullscreen game ignores the move. Grid
                        # Layout later overrides this until the next launch,
                        # so the two never fight (no re-apply in this loop).
                        if not placement_applied:
                            placement_applied = True
                            apply_stored_placement(name, win_id)

                except _SupervisorShutdown:
                    raise
                except Exception:
                    pass

                time.sleep(sleep_secs)

            # Wait for Wine to finish
            rc = proc.wait()
            if rc == 0:
                break
            print(f"Game for {name} exited with code {rc}; retrying once...")
            proc = None

        if not saw_any_window:
            print(
                f"Warning: xdotool never saw a Guild Wars 2 window for {name}. "
                "If Wine is using its Wayland driver, xdotool is blind: window "
                "rename and grid layout will silently do nothing. Try an X11 "
                "session at login, or force Wine onto its X11 driver. Decisive "
                "check: run `xdotool search --onlyvisible --name \"^Guild Wars 2$\"` "
                "while the game is running; a window id back means it works."
            )

    except _SupervisorShutdown as e:
        print(f"Supervisor for {name} shutting down: {e}")
    except Exception as e:
        # A setup failure after a successful mount must unmount before
        # writing .err, so cleanup runs first.
        try:
            cleanup()
        except Exception:
            pass
        with open(launcher.runtime_dir / f"{name}.err", "w") as f:
            f.write(str(e))
    finally:
        cleanup()
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except Exception:
                pass
