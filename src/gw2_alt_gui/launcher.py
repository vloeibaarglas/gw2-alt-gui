"""GW2Launcher: overlay setup/cleanup, exclusive (base-prefix)
runs, and account lifecycle (list/rename/delete/close/kill)."""
import os
import shutil
import signal
import subprocess
from pathlib import Path

from .constants import DEBUG
from .config import _parse_offset_frac, load_settings, save_settings
from .placement import (
    clear_window_placement,
    get_window_placement,
    set_window_placement,
)
from .proc import check_call_cmd, check_output_cmd, run_cmd
from .safety import (
    ExclusiveLock,
    backup_existing,
    build_memory_limit_cmd,
    current_username,
    is_mounted,
    is_valid_account_name,
    pid_file_is_live,
    safe_unmount,
    validate_account_name,
)


def get_drive(path):
    """Replicates df -P | awk ... to check filesystem boundaries."""
    try:
        res = check_output_cmd(['df', '-P', str(path)], text=True)
        return res.strip().splitlines()[-1].split()[0]
    except Exception:
        return "unknown"

def get_game_exe(wine_prefix):
    """Finds the GW2 exe in the prefix. Prefers an exact Gw2-64.exe
    match: the glob below returns whichever *-64.exe the filesystem
    lists first, which is arbitrary when several match."""
    base = Path(wine_prefix) / "drive_c/Program Files/Guild Wars 2"
    try:
        if (base / "Gw2-64.exe").exists():
            return "Gw2-64.exe"
        exes = list(base.glob("*-64.exe"))
        if exes:
            return exes[0].name
    except Exception:
        pass
    return "Gw2-64.exe"


def _read_pid_file(pid_file):
    """Pid from a pid file, or None when it is missing/unparsable."""
    try:
        return int(Path(pid_file).read_text().strip())
    except Exception:
        return None


def _pid_is_game_or_supervisor(pid, game_exe):
    """True when /proc/<pid>/cmdline names the game exe or a supervisor
    of this launcher. An unreadable cmdline (dead pid) is False: the
    caller treats it as stale and never signals it."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
    except Exception:
        return False
    text = raw.decode(errors="replace").replace("\\", "/").lower()
    if game_exe.lower() in text:
        return True
    return "--supervisor" in text and "gw2_alt_gui" in text

class GW2Launcher:
    def __init__(self, config):
        self.config = config
        self.wine_prefix = Path(config['GW2_BASE_WINEPREFIX'])
        self.runtime_dir = Path(config['GW2_ALT_RUNTIME_DIR'])
        self.data_dir = Path(config['GW2_ALT_DATA_DIR'])
        self.wine_cmd = config['WINE']
        self.flags = config['GW2_FLAGS']
        try:
            self.max_clients = max(1, int(config.get('GW2_MAX_CLIENTS', 4)))
        except (TypeError, ValueError):
            self.max_clients = 4
        try:
            self.launch_delay = max(0.0, float(config.get('GW2_LAUNCH_DELAY', 5.0)))
        except (TypeError, ValueError):
            self.launch_delay = 5.0
        self.disable_wayland_warning = bool(config.get('GW2_DISABLE_WAYLAND_WARNING', False))
        try:
            self.grid_screen = max(0, int(config.get('GW2_GRID_SCREEN', 0)))
        except (TypeError, ValueError):
            self.grid_screen = 0
        self.grid_ar = str(config.get('GW2_GRID_AR') or "16:9")
        self.auto_click_login = bool(config.get('GW2_AUTO_CLICK_LOGIN', False))
        try:
            secs = float(config.get('GW2_HUNT_POLL_SECS', 2))
            self.hunt_poll_secs = secs if secs >= 0.5 else 2
        except (TypeError, ValueError):
            self.hunt_poll_secs = 2
        try:
            secs = float(config.get('GW2_LOGIN_GATE_TIMEOUT_SECS', 90))
            self.login_gate_timeout_secs = secs if secs >= 1 else 90
        except (TypeError, ValueError):
            self.login_gate_timeout_secs = 90
        try:
            secs = float(config.get('GW2_LOGIN_CLICK_SPACING_SECS', 3.0))
            self.login_click_spacing_secs = secs if secs >= 0 else 3.0
        except (TypeError, ValueError):
            self.login_click_spacing_secs = 3.0
        try:
            secs = float(config.get('GW2_2FA_DISMISS_DELAY_SECS', 3))
            # Range 0-5 s: the login transition takes instant to 5 s,
            # so the first 2FA click can land during it — the second
            # click is the safety net for that.
            self.two_fa_dismiss_delay_secs = secs if 0 <= secs <= 5 else 3
        except (TypeError, ValueError):
            self.two_fa_dismiss_delay_secs = 3
        try:
            secs = float(config.get('GW2_2FA_AUTOPLAY_WAIT_SECS', 5))
            # Range 0-60 s: wait after the first 2FA click for the
            # main window (the READY screen's auto-play timer is
            # ~5 s); if the window is still there, the 2FA button
            # is clicked again.
            self.two_fa_autoplay_wait_secs = secs if 0 <= secs <= 60 else 5
        except (TypeError, ValueError):
            self.two_fa_autoplay_wait_secs = 5
        try:
            secs = float(config.get('GW2_LOGIN_FINAL_WAIT_SECS', 10))
            # Range 0-60 s: wait after the second 2FA click for the
            # main window before logging a failure.
            self.login_final_wait_secs = secs if 0 <= secs <= 60 else 10
        except (TypeError, ValueError):
            self.login_final_wait_secs = 10
        # 2FA dismiss: the flag alone does not enable it — the button
        # offset must also be configured (None = unmeasured, disabled).
        # The value may arrive as a raw "x,y" string or as the tuple
        # load_config already parsed; both go through the same check.
        # The flag likewise arrives as a bool from load_config or as
        # a "0"/"1" string from a hand-built config — "0" must not
        # read as True the way bool("0") does.
        dismiss_raw = config.get('GW2_DISMISS_2FA_PROMPT', True)
        if isinstance(dismiss_raw, bool):
            self.dismiss_2fa_prompt = dismiss_raw
        elif isinstance(dismiss_raw, str):
            self.dismiss_2fa_prompt = (
                dismiss_raw.strip().lower() in ("1", "true"))
        else:
            self.dismiss_2fa_prompt = bool(dismiss_raw)
        self.two_fa_button_offset_frac = _parse_offset_frac(
            config.get('GW2_2FA_BUTTON_OFFSET_FRAC', (0.212, 0.591)))
        self.game_exe = get_game_exe(self.wine_prefix)
        self.gfx_file = f"GFXSettings.{self.game_exe}.xml"
        self.memory_limit_cmd = build_memory_limit_cmd(config)
        # Wine-environment options from config.sh (WINE_ENV_NAMES):
        # only the ones actually set — an unset option injects
        # nothing into the game's environment.
        self.wine_env = {k: v for k, v in
                         (config.get('WINE_ENV') or {}).items() if v}

    def game_env(self, prefix):
        """Environment for a Wine child process: the ambient
        environment plus the configured Wine options, with
        WINEPREFIX set to `prefix` (it always wins).

        TMP/TEMP are pointed at the Temp folder inside this
        account's prefix — the overlay makes it per-account — so
        two clients never share temp/cache files (the
        CoherentUI-copy race analogue: Gw2Launcher sets TMP to a
        per-account dir for the same reason). The ambient TMP
        (typically /tmp, shared by every client) would otherwise
        leak into the game's Windows TEMP. Wine defaults to the
        in-prefix Temp dir when TMP is unset; this makes it
        explicit and immune to the launcher's ambient env."""
        env = os.environ.copy()
        env.update(self.wine_env)
        env["WINEPREFIX"] = str(prefix)
        temp = f"C:\\users\\{current_username()}\\Temp"
        env["TMP"] = temp
        env["TEMP"] = temp
        return env

    def check_reqs(self):
        if not shutil.which("fuse-overlayfs"):
            raise Exception("fuse-overlayfs is missing. Install it (e.g. sudo pacman -S fuse-overlayfs) and restart the launcher.")
        if not shutil.which("xdotool"):
            raise Exception("xdotool is missing. Install it (e.g. sudo pacman -S xdotool) and restart the launcher.")
        if not shutil.which(self.wine_cmd):
            raise Exception(f"Wine command {self.wine_cmd!r} not found. Check WINE in config.sh.")
        if not self.wine_prefix.exists():
            raise Exception(f"Wine prefix not found at {self.wine_prefix}")

    def list_accounts(self):
        if not self.data_dir.exists():
            return []
        # Skip any on-disk name that fails validation: it must never be
        # passed into path or xdotool operations.
        return sorted([f.stem for f in self.data_dir.glob("*.dat")
                       if is_valid_account_name(f.stem)])

    def rename_account(self, old_name, new_name):
        validate_account_name(old_name)
        validate_account_name(new_name)
        if not new_name: return
        if pid_file_is_live(self.runtime_dir / f"{old_name}.pid") or (self.runtime_dir / old_name).exists():
            raise Exception("Account is currently running or mounted.")
            
        old_dat = self.data_dir / f"{old_name}.dat"
        new_dat = self.data_dir / f"{new_name}.dat"
        if new_dat.exists():
            raise Exception("New name already exists.")
            
        if old_dat.exists():
            shutil.move(old_dat, new_dat)
            
        old_gfx = self.data_dir / f"{old_name}.xml"
        new_gfx = self.data_dir / f"{new_name}.xml"
        if old_gfx.exists():
            shutil.move(old_gfx, new_gfx)

        old_launched = self.runtime_dir / f"{old_name}.launched"
        new_launched = self.runtime_dir / f"{new_name}.launched"
        if old_launched.exists():
            shutil.move(old_launched, new_launched)

        # The stored window placement belongs to the account, not the
        # name: move it, or the renamed account loses its tiling.
        settings = load_settings()
        geom = get_window_placement(settings, old_name)
        if geom is not None:
            set_window_placement(settings, new_name, geom)
            clear_window_placement(settings, old_name)
            save_settings(settings)

    def delete_account(self, name):
        validate_account_name(name)
        if pid_file_is_live(self.runtime_dir / f"{name}.pid") or (self.runtime_dir / name).exists():
            raise Exception(f"Account {name} is running or mounted.")
            
        dat = self.data_dir / f"{name}.dat"
        if dat.exists(): dat.unlink()

        gfx = self.data_dir / f"{name}.xml"
        if gfx.exists(): gfx.unlink()

        launched = self.runtime_dir / f"{name}.launched"
        if launched.exists(): launched.unlink()

        # Placement, logs and errors are the account's residue too.
        settings = load_settings()
        if clear_window_placement(settings, name):
            save_settings(settings)
        for suffix in (".log", ".update.log", ".err"):
            f = self.runtime_dir / f"{name}{suffix}"
            if f.exists():
                f.unlink()

    def setup_dirs(self):
        if not self.runtime_dir.exists():
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
        if not self.data_dir.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            # Initial Copy logic from shell script
            src_gfx = self.wine_prefix / f"drive_c/users/{current_username()}/AppData/Roaming/Guild Wars 2/{self.gfx_file}"
            if src_gfx.exists():
                shutil.copy(src_gfx, self.data_dir)

        # A missing prefix makes `df` fail ("unknown" device) and the
        # drive check below would report the wrong problem.
        if not self.wine_prefix.exists():
            raise Exception(f"Wine prefix not found at {self.wine_prefix}")

        # Drive check
        if get_drive(self.wine_prefix) != get_drive(self.runtime_dir):
            raise Exception("Runtime dir and Wine prefix are on different devices. This causes slow copies. Update config.sh.")

    def setup_account(self, name):
        """Prepares the overlay mount for an account."""
        validate_account_name(name)
        acc_runtime = self.runtime_dir / name
        upper = self.runtime_dir / f"upper-{name}"
        work = self.runtime_dir / f"work-{name}"

        if acc_runtime.exists() and not is_mounted(acc_runtime):
            # Stale mountpoint dir left by a crash: never copy files into a
            # plain directory and launch against it. Move it aside instead.
            stale = backup_existing(acc_runtime)
            print(f"Moved stale mountpoint dir {acc_runtime} aside to {stale}")

        if not acc_runtime.exists():
            acc_runtime.mkdir(parents=True, exist_ok=True)
            work.mkdir(parents=True, exist_ok=True)

            try:
                # Handle template upper dir
                template_upper = self.data_dir / "upper"
                if template_upper.exists():
                    if upper.is_symlink() or upper.is_file():
                        upper.unlink()
                    elif upper.exists():
                        shutil.rmtree(upper)
                    shutil.copytree(template_upper, upper)
                else:
                    upper.mkdir(parents=True, exist_ok=True)

                cmd = [
                    "fuse-overlayfs",
                    "-o", f"lowerdir={self.wine_prefix}",
                    "-o", f"upperdir={upper}",
                    "-o", f"workdir={work}",
                    str(acc_runtime)
                ]
                check_call_cmd(cmd)
                if not is_mounted(acc_runtime):
                    raise Exception(
                        f"fuse-overlayfs returned success but {acc_runtime} is not "
                        "mounted. Check that fuse-overlayfs works on this system."
                    )
            except Exception:
                # Staging failed midway: never leave a half-built
                # upper/work/mountpoint behind for the next launch
                # to mistake for a real overlay. The overlay holds
                # nothing valuable yet (staging happens after the
                # mount), so removing it is safe.
                for d in (upper, work, acc_runtime):
                    try:
                        if d.is_symlink() or d.is_file():
                            d.unlink()
                        elif d.exists():
                            shutil.rmtree(d)
                    except Exception:
                        pass
                raise

        # Copy GFX and Local.dat
        dest_conf_dir = acc_runtime / f"drive_c/users/{current_username()}/AppData/Roaming/Guild Wars 2"
        dest_conf_dir.mkdir(parents=True, exist_ok=True)

        # The game's Windows TEMP (see game_env) lives inside this
        # account's prefix: make sure the dir exists, so temp-file
        # creation cannot fail on a missing directory.
        temp_dir = acc_runtime / f"drive_c/users/{current_username()}/Temp"
        temp_dir.mkdir(parents=True, exist_ok=True)

        account_gfx = self.data_dir / f"{name}.xml"
        template_gfx = self.data_dir / self.gfx_file
        if account_gfx.exists():
            shutil.copy(account_gfx, dest_conf_dir / self.gfx_file)
        elif template_gfx.exists():
            shutil.copy(template_gfx, dest_conf_dir)
        else:
            raise Exception(
                f"Template graphics file {template_gfx} is missing. Run "
                "'Configure (first login)' once on the base prefix (or copy a "
                f"{self.gfx_file} into {self.data_dir}) before launching."
            )

        dat_file = self.data_dir / f"{name}.dat"
        # A 0-byte .dat is an unconfigured marker, not a saved login:
        # staging it as Local.dat makes the game fail with
        # "unable to open archive file". Skip it so the game starts fresh.
        if dat_file.exists() and dat_file.stat().st_size > 0:
            shutil.copy(dat_file, dest_conf_dir / "Local.dat")

        # Addon override files, if any (upstream _addons support).
        # Symlinks are preserved, not dereferenced: an addon that is
        # a link to shared data must stay a link.
        addons_src = self.data_dir / "_addons"
        if addons_src.is_dir():
            addons_dest = acc_runtime / "drive_c/Program Files/Guild Wars 2/addons"
            addons_dest.mkdir(parents=True, exist_ok=True)
            shutil.copytree(addons_src, addons_dest, dirs_exist_ok=True,
                            symlinks=True)

    def _remove_pid_file(self, name):
        """Drop a stale pid file (best-effort, never raises)."""
        try:
            (self.runtime_dir / f"{name}.pid").unlink()
        except FileNotFoundError:
            pass
        except Exception:
            pass

    def cleanup_account(self, name):
        validate_account_name(name)
        acc_runtime = self.runtime_dir / name
        upper = self.runtime_dir / f"upper-{name}"
        work = self.runtime_dir / f"work-{name}"
        if not acc_runtime.exists() and not upper.exists() and not work.exists():
            self._remove_pid_file(name)
            return
        # Kill this overlay's wineserver first so the mount is not busy.
        env = os.environ.copy()
        env["WINEPREFIX"] = str(acc_runtime)
        try:
            run_cmd(["wineserver", "-k"], env=env, check=False)
        except Exception:
            pass
        if acc_runtime.exists():
            if not safe_unmount(acc_runtime):
                raise Exception(
                    f"Could not unmount {acc_runtime}; upper/work dirs left in "
                    "place. Kill the hanging game processes and retry Cleanup."
                )
            # Only delete the upper/work dirs after the unmount is verified.
            try:
                if upper.exists():
                    shutil.rmtree(upper)
                if work.exists():
                    shutil.rmtree(work)
                acc_runtime.rmdir()
            except Exception as e:
                print(f"Cleanup warning: {e}")
        else:
            # No mountpoint: remove orphaned upper/work dirs.
            try:
                if upper.exists():
                    shutil.rmtree(upper)
                if work.exists():
                    shutil.rmtree(work)
            except Exception as e:
                print(f"Cleanup warning: {e}")
        # The overlay is gone: the pid file is stale. Remove it so the
        # account does not stay "Running" after cleanup.
        self._remove_pid_file(name)

    def drop_shadowed_game_files(self, name):
        """Remove shadowed game files from one account's overlay upper
        dir, so the next launch sees the base prefix's updated files.

        An in-overlay patch copies the game files up into
        upper-<name>, where they shadow the base prefix forever — a
        later base -image update is then invisible to that account.
        Only game files are removed (Gw2.dat, Gw2-64.exe, and the
        bin/ and bin64/ dirs — all derived from the base install, and
        the base prefix's -image run is their source of truth). The
        overlay's Local.dat and GFX xml are per-account state and are
        never touched; they live in a different subtree of the upper
        dir (drive_c/users/.../AppData) anyway. The upper dir is
        edited while UNMOUNTED only: deleting through the mountpoint
        would whiteout the lower file instead of revealing it. A
        mounted/running account is skipped (returns None); returns
        the list of removed relative paths otherwise (empty when
        nothing was shadowed)."""
        validate_account_name(name)
        if (pid_file_is_live(self.runtime_dir / f"{name}.pid")
                or is_mounted(self.runtime_dir / name)):
            print(f"Skipped shadowed-file drop for {name}: account is "
                  "running or mounted.")
            return None
        game_dir = (self.runtime_dir / f"upper-{name}"
                    / "drive_c/Program Files/Guild Wars 2")
        if not game_dir.is_dir():
            return []
        removed = []
        for fname in ("Gw2.dat", "Gw2-64.exe"):
            target = game_dir / fname
            try:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                    removed.append(fname)
            except FileNotFoundError:
                pass
            except Exception as e:
                print(f"Warning: could not drop shadowed {fname} for "
                      f"{name} ({e}); leaving it in place.")
        for sub in ("bin", "bin64"):
            target = game_dir / sub
            try:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                    removed.append(sub)
                elif target.is_dir():
                    shutil.rmtree(target)
                    removed.append(sub)
            except FileNotFoundError:
                pass
            except Exception as e:
                print(f"Warning: could not drop shadowed {sub}/ for "
                      f"{name} ({e}); leaving it in place.")
        return removed

    def close_account(self, name):
        validate_account_name(name)
        pid_file = self.runtime_dir / f"{name}.pid"
        if pid_file.exists():
            pid = _read_pid_file(pid_file)
            if pid is None or not _pid_is_game_or_supervisor(pid, self.game_exe):
                # Stale pid file: the pid is dead, or it was reused by
                # an unrelated process — never ask that window to close.
                print(f"Warning: stale pid file for {name}; removing it "
                      "instead of closing a window that is not the game.")
                self._remove_pid_file(name)
                return
            try:
                # Find the visible window for the given PID
                result = check_output_cmd(
                    ["xdotool", "search", "--onlyvisible", "--pid", str(pid)],
                    text=True,
                    stderr=subprocess.DEVNULL
                ).strip()

                if result:
                    window_id = result.splitlines()[0]
                    run_cmd(["xdotool", "windowquit", window_id], check=False)
            except subprocess.CalledProcessError:
                # No window found, probably already closed.
                pass
            except Exception as e:
                print(f"Error closing {name}: {e}")

    def kill_account(self, name):
        validate_account_name(name)
        pid_file = self.runtime_dir / f"{name}.pid"
        pid = _read_pid_file(pid_file) if pid_file.exists() else None
        if pid is not None and not _pid_is_game_or_supervisor(pid, self.game_exe):
            # Stale pid file: the pid is dead, or it was reused by an
            # unrelated process — never SIGTERM it. Drop the file.
            print(f"Warning: stale pid file for {name} (pid {pid} is not "
                  "the game); removing it instead of killing.")
            self._remove_pid_file(name)
            pid = None
        if pid is not None:
            # No-relaunch marker FIRST: the supervisor must see it
            # before the game exits, or it treats the kill as a crash
            # and relaunches once.
            try:
                (self.runtime_dir / f"{name}.no-relaunch").write_text("")
            except Exception:
                pass
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
            except Exception as e:
                print(f"Error killing {name}: {e}")
        # A hung wineserver keeps the overlay busy; kill it too.
        env = os.environ.copy()
        env["WINEPREFIX"] = str(self.runtime_dir / name)
        try:
            run_cmd(["wineserver", "-k"], env=env, check=False)
        except Exception as e:
            print(f"Error killing wineserver for {name}: {e}")

    def run_exclusive(self, name, args):
        """Runs game with base prefix for updates or config."""
        validate_account_name(name)
        # Refuse while the account is running in an overlay, and refuse a
        # second concurrent exclusive operation (lockfile).
        if (self.runtime_dir / f"{name}.pid").exists() or is_mounted(self.runtime_dir / name):
            raise Exception(f"Account {name} is currently running; finish or kill it first.")
        with ExclusiveLock(self.runtime_dir):
            self._run_exclusive_locked(name, args)

    def _run_exclusive_locked(self, name, args):
        # An -image run never logs in: whatever the updater does to
        # the staged Local.dat / GFX (rewrite without credentials, or
        # delete) must never be saved back over the account files —
        # saving it would wipe the stored login. A Configure run is
        # the opposite: the fresh login/settings ARE the save.
        preserve_account_files = "-image" in args
        env = self.game_env(self.wine_prefix)

        user = current_username()
        gw2_appdata = self.wine_prefix / f"drive_c/users/{user}/AppData/Roaming/Guild Wars 2"
        local_dat = gw2_appdata / "Local.dat"
        dat_bak = gw2_appdata / "Local.dat.bak"
        account_dat = self.data_dir / f"{name}.dat"

        # GFX Settings paths
        gfx_xml = gw2_appdata / self.gfx_file
        gfx_bak = gw2_appdata / (self.gfx_file + ".bak")
        account_gfx = self.data_dir / f"{name}.xml"

        # Never overwrite a stranded .bak: move it to a timestamped backup.
        if dat_bak.exists():
            stale = backup_existing(dat_bak)
            print(f"Found stranded Local.dat.bak; moved it aside to {stale}")
        if gfx_bak.exists():
            stale = backup_existing(gfx_bak)
            print(f"Found stranded {self.gfx_file}.bak; moved it aside to {stale}")

        # Backup Local.dat
        if local_dat.exists():
            shutil.move(local_dat, dat_bak)

        # Backup GFX
        if gfx_xml.exists():
            shutil.move(gfx_xml, gfx_bak)

        # Stage Account Local.dat (skip a 0-byte marker: the game cannot
        # open a 0-byte archive, so a fresh account must start with no
        # Local.dat and create one on login).
        if account_dat.exists() and account_dat.stat().st_size > 0:
            shutil.copy(account_dat, local_dat)

        # Stage Account GFX
        if account_gfx.exists():
            shutil.copy(account_gfx, gfx_xml)
        elif (self.data_dir / self.gfx_file).exists():
            shutil.copy(self.data_dir / self.gfx_file, gfx_xml)
        elif gfx_bak.exists():
            shutil.copy(gfx_bak, gfx_xml)

        # The supervisor truncates <name>.log on every launch, so an
        # updater's record written there would be destroyed by the
        # next launch — -image runs get their own file, which no
        # launch touches. A Configure run keeps <name>.log.
        log_file = self.runtime_dir / (
            f"{name}.update.log" if "-image" in args else f"{name}.log")

        print(f"Running exclusive command for {name}...")
        cmd = [self.wine_cmd, str(self.wine_prefix / f"drive_c/Program Files/Guild Wars 2/{self.game_exe}")] + args
        if DEBUG: print(f"DEBUG: Executing {cmd} with WINEPREFIX={env.get('WINEPREFIX', '')}")

        last_rc = 0
        try:
            with open(log_file, "w") as log:
                result = run_cmd(cmd, env=env, stdout=log, stderr=log)
            last_rc = result.returncode
            if last_rc != 0:
                # Retry once on a nonzero exit (upstream behaviour).
                print(f"Exclusive run for {name} exited with code {last_rc}; retrying once...")
                with open(log_file, "a") as log:
                    result = run_cmd(cmd, env=env, stdout=log, stderr=log)
                last_rc = result.returncode
        finally:
            # Restore the real files no matter how the run ended.
            self._restore_exclusive_files(local_dat, dat_bak, account_dat,
                                          gfx_xml, gfx_bak, account_gfx,
                                          preserve=preserve_account_files)

        # A failed update used to return normally, so the batch
        # printed "Batch update completed." for a failed update and
        # the GUI could not tell. Raise instead (after the restore
        # above, so the files are already back) — but only for
        # -image: a Configure run's nonzero exit is the user closing
        # the game, not an update failure, and keeps the old
        # return-normally behaviour.
        if "-image" in args and last_rc != 0:
            raise Exception(
                f"Updater (-image) for {name} failed with exit code "
                f"{last_rc} on both attempts; the game files may be "
                "incomplete.")

        # Sync to runtime if exists
        acc_runtime_dat = self.runtime_dir / f"{name}/drive_c/users/{user}/AppData/Roaming/Guild Wars 2/Local.dat"
        acc_runtime_gfx = self.runtime_dir / f"{name}/drive_c/users/{user}/AppData/Roaming/Guild Wars 2/{self.gfx_file}"

        if (self.runtime_dir / name).exists():
             # Note: simple copy might fail if file in use, but run_exclusive assumes game closed
             if account_dat.exists(): shutil.copy(account_dat, acc_runtime_dat)
             if account_gfx.exists(): shutil.copy(account_gfx, acc_runtime_gfx)

    def _restore_exclusive_files(self, local_dat, dat_bak, account_dat,
                                 gfx_xml, gfx_bak, account_gfx,
                                 preserve=False):
        """Save the account files, then move the real files back (never copy).

        With preserve=True (an -image update run) the staged files are
        discarded and the account files are left untouched: the updater
        never logs in, so nothing it did to Local.dat / GFX is worth
        saving — and saving it would overwrite the stored login."""
        self._save_exclusive_file(local_dat, dat_bak, account_dat, "Local.dat",
                                  preserve=preserve)
        self._save_exclusive_file(gfx_xml, gfx_bak, account_gfx, "GFX settings",
                                  preserve=preserve)

    @staticmethod
    def _save_exclusive_file(current, backup, account_file, label,
                             preserve=False):
        """Move `current` (the fresh login/settings) into the account
        file, then move the backup back. If the save move fails, the
        fresh file is left in place and the backup is NOT restored
        over it — restoring would destroy the fresh login.

        With preserve=True the account file is never touched:
        `current` is discarded (whatever the run did to it is not a
        login) and the backup is moved back, so the base prefix ends
        up exactly as it was before the run."""
        if preserve:
            try:
                if current.exists():
                    current.unlink()
            except Exception as e:
                print(f"WARNING: could not discard the staged {label} "
                      "after an update run "
                      f"({e}); leaving it in place and NOT restoring "
                      "the backup over it.")
                return
            if backup.exists():
                shutil.move(backup, current)
            return
        saved = not current.exists()
        try:
            if current.exists():
                shutil.move(current, account_file)
                saved = True
        except Exception as e:
            print(f"WARNING: could not save {label} for account ({e}); "
                  "leaving the fresh file in place and NOT restoring "
                  "the backup.")
        if backup.exists() and saved:
            shutil.move(backup, current)
