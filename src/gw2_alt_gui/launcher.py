"""GW2Launcher: overlay setup/cleanup, exclusive (base-prefix)
runs, and account lifecycle (list/rename/delete/close/kill)."""
import datetime
import hashlib
import json
import os
import shutil
import signal
import subprocess
from pathlib import Path

from . import base_state as _base_state
from .constants import DEBUG
from .config import _parse_offset_frac, load_settings, save_settings
from .placement import (
    clear_window_placement,
    get_window_placement,
    set_window_placement,
)
from .proc import check_call_cmd, check_output_cmd, run_cmd
from .safety import (
    BaseLock,
    BaseLockUnavailable,
    UpdateInProgressError,
    backup_existing,
    base_behind_present,
    build_memory_limit_cmd,
    current_username,
    is_mounted,
    is_valid_account_name,
    pid_file_is_live,
    safe_unmount,
    update_in_progress_message,
    update_marker_present,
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


class IdentityRefusalError(Exception):
    """A launch was refused because the account has no verified
    saved login. Distinct from a generic setup failure so the
    supervisor can log it as a refusal (GUI event log) rather than
    a crash: launching anyway would show the base install's main
    login through the overlay's lower layer, silently presenting
    the wrong account."""


def _sha256_file(path):
    """Hex sha256 of a file's contents, or None when unreadable."""
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except Exception:
        return None


def _fsync_dir(path):
    """Best-effort directory fsync so a rename survives a crash."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except Exception:
        pass


def _atomic_copy(src, dest):
    """Copy src onto dest atomically (temp file in dest's dir +
    fsync + rename), returning (size, sha256) of the copied bytes.
    A crash leaves either the old dest or the new one, never a torn
    file; the temp file is removed on failure."""
    dest = Path(dest)
    tmp = dest.with_name(f"{dest.name}.tmp-{os.getpid()}")
    digest = hashlib.sha256()
    size = 0
    try:
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            for chunk in iter(lambda: fin.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        os.rename(tmp, dest)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise
    _fsync_dir(dest.parent)
    return size, digest.hexdigest()


def _atomic_write_json(path, record):
    """Write a small JSON record atomically (temp + fsync + rename)."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w") as f:
            json.dump(record, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.rename(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise
    _fsync_dir(path.parent)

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
            secs = float(config.get(
                'GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS', 600))
            self.refresh_login_gate_timeout_secs = (
                secs if secs >= 1 else 600)
        except (TypeError, ValueError):
            self.refresh_login_gate_timeout_secs = 600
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
        # Epoch stamp inherited by the most recent seeding of each
        # account in this process (see setup_account).  The sidecar
        # beside the backup remains the durable source of truth.
        self._seeded_epoch_stamps = {}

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

    def update_in_progress(self):
        """True while an interrupted update is flagged in
        base-state.json (or the state is corrupt, which fails
        closed the same way).  On-disk state, so it survives a GUI
        restart and blocks launches/Configure until a successful
        Update clears/replaces it."""
        return update_marker_present(self.runtime_dir)

    def base_behind(self):
        """True while the copy-up tripwire's base-behind halt is
        flagged in base-state.json (or the state is corrupt):
        writable launches are refused until a successful Update
        clears it.  On-disk state, survives a GUI restart."""
        return base_behind_present(self.runtime_dir)

    def update_block_message(self):
        """Why launches/Configure are blocked by base state, or
        None.  Corrupt state gets its own remedy wording instead of
        the interrupted-update wording."""
        corrupt = _base_state.base_state_corrupt_detail(
            self.runtime_dir)
        if corrupt is not None:
            return _base_state.corrupt_base_state_message(corrupt)
        if self.update_in_progress():
            return update_in_progress_message()
        return None

    def base_game_dir(self):
        return (self.wine_prefix
                / "drive_c/Program Files/Guild Wars 2")

    def base_fingerprint(self):
        """Current base fingerprint: Gw2.dat size + mtime_ns and
        exe name + size + mtime_ns (see base_state.py)."""
        return _base_state.compute_fingerprint(
            self.base_game_dir(), self.game_exe)

    def _minimum_initial_epoch(self):
        """Epoch for a newly created base-state.json: one above the
        highest known account stamp, at least 1.  Creating state
        must never make an existing stamp look current by accident;
        legacy epoch-0/unknown stamps therefore need refresh."""
        highest = 0
        try:
            sidecars = list(self.data_dir.glob(
                "*.dat.snapshot.json"))
        except Exception:
            sidecars = []
        for sidecar in sidecars:
            try:
                record = json.loads(sidecar.read_text())
            except Exception:
                continue
            if isinstance(record, dict):
                epoch = record.get("epoch")
                if isinstance(epoch, int) \
                        and not isinstance(epoch, bool) \
                        and 1 <= epoch <= _base_state.MAX_EPOCH:
                    highest = max(highest, epoch)
        return highest + 1

    def check_base_fingerprint(self):
        """Check the base fingerprint against base-state.json,
        bumping the epoch when it changed.  This covers Update,
        Configure, and changes made outside the launcher (e.g.
        Lutris).  Raises CorruptBaseStateError fail-closed."""
        return _base_state.check_fingerprint(
            self.runtime_dir, self.base_fingerprint(),
            minimum_epoch=self._minimum_initial_epoch())

    def load_base_state(self):
        return _base_state.load_base_state(
            self.runtime_dir,
            minimum_epoch=self._minimum_initial_epoch())

    def complete_base_update(self):
        """Record a fully successful Update in base-state.json:
        final fingerprint/epoch bump, both safety flags cleared,
        corrupt state replaced.  The update worker calls this only
        after `-image` and shadow-drop succeed."""
        return _base_state.complete_successful_update(
            self.runtime_dir, fingerprint=self.base_fingerprint(),
            minimum_epoch=self._minimum_initial_epoch())

    def running_accounts(self):
        """Accounts with a live game/supervisor pid file."""
        return [name for name in self.list_accounts()
                if pid_file_is_live(self.runtime_dir / f"{name}.pid")]

    def overlay_account_names(self):
        """Account names with overlay residue in the runtime dir:
        a mountpoint dir, an upper dir, or a work dir. Includes
        names whose account file was deleted, so stop-the-world
        cleanup really unmounts every overlay, not only listed
        accounts'."""
        candidates = set()
        try:
            entries = list(self.runtime_dir.iterdir())
        except Exception:
            return []
        for entry in entries:
            if not entry.is_dir():
                continue
            name = entry.name
            for prefix in ("upper-", "work-"):
                if name.startswith(prefix):
                    name = name[len(prefix):]
                    break
            if is_valid_account_name(name):
                candidates.add(name)
        accounts = set(self.list_accounts())
        return sorted(
            name for name in candidates
            if name in accounts
            or (self.runtime_dir / f"upper-{name}").exists()
            or (self.runtime_dir / f"work-{name}").exists()
            or is_mounted(self.runtime_dir / name))

    def mounted_accounts(self):
        """Accounts whose overlay is currently mounted."""
        return [name for name in self.overlay_account_names()
                if is_mounted(self.runtime_dir / name)]

    def running_or_mounted_accounts(self):
        """Union of running and mounted accounts, for maintenance
        refusals and the stop-the-world confirm: either state means
        the base install is in use through an overlay."""
        return sorted(set(self.running_accounts())
                      | set(self.mounted_accounts()))

    def cleanup_all_overlays(self):
        """Unmount and delete every overlay in the runtime dir
        (stop-the-world Update, after clients are closed). Returns
        a list of (name, error) failures; empty means every overlay
        is gone. Residue handling is cleanup_account's: verified
        unmount before upper/work deletion, never delete under a
        live mount."""
        failures = []
        for name in self.overlay_account_names():
            if not ((self.runtime_dir / name).exists()
                    or (self.runtime_dir / f"upper-{name}").exists()
                    or (self.runtime_dir / f"work-{name}").exists()):
                continue
            try:
                self.cleanup_account(name)
            except Exception as e:
                failures.append((name, str(e)))
        return failures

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

        # The snapshot rotation + hash sidecar belong to the account
        # too: leaving them behind would strand a sidecar whose hash
        # no longer sits beside the backup it describes.
        for suffix in (".dat.bak", ".xml.bak", ".dat.snapshot.json"):
            old_file = self.data_dir / f"{old_name}{suffix}"
            if old_file.exists():
                shutil.move(old_file, self.data_dir / f"{new_name}{suffix}")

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

        # Snapshot rotation + hash sidecar: a recreated account with
        # the same name must not inherit a sidecar describing the
        # deleted account's backup (it would refuse every launch).
        for suffix in (".dat.bak", ".xml.bak", ".dat.snapshot.json"):
            f = self.data_dir / f"{name}{suffix}"
            if f.exists():
                f.unlink()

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

    # --- account identity: verified backup, seeding, snapshot -------
    #
    # Uppers are ephemeral (deleted at every supervisor exit), so the
    # account backup files in the data dir are the only per-account
    # state that survives a session — they are the truth, and the
    # overlay is seeded from them at launch and snapshotted back at
    # clean teardown. Presence is always checked in the upper dir
    # directly, never through the mount: through the mount, the base
    # prefix's own Local.dat (the main login) shows through the lower
    # layer, so a "missing" check would never fire and an
    # unconfigured account would silently present the main login.

    def _upper_dir(self, name):
        return self.runtime_dir / f"upper-{name}"

    def _upper_conf_dir(self, name):
        return (self._upper_dir(name)
                / f"drive_c/users/{current_username()}"
                / "AppData/Roaming/Guild Wars 2")

    def _snapshot_sidecar(self, name):
        return self.data_dir / f"{name}.dat.snapshot.json"

    def _read_snapshot_sidecar(self, name):
        """The snapshot sidecar record, or None when absent/unreadable.
        An unreadable sidecar is treated as absent (the backup is
        then verified by existence alone) rather than refusing every
        launch over a corrupt JSON file — the hash check is a
        tripwire for outside modification, not the identity itself."""
        try:
            record = json.loads(self._snapshot_sidecar(name).read_text())
            return record if isinstance(record, dict) else None
        except Exception:
            return None

    def account_epoch_stamp(self, name):
        """The epoch at which this account's saved login was last
        refreshed, from the snapshot sidecar beside its backup —
        the one source of truth for the stamp.  Missing sidecar,
        corrupt sidecar, epoch 0 (the pre-step-4 reserved value),
        and invalid values all read as None (unknown), which plans
        as needs-refresh: fail-safe, never assumed current."""
        validate_account_name(name)
        sidecar = self._read_snapshot_sidecar(name)
        if sidecar is None:
            return None
        epoch = sidecar.get("epoch")
        if isinstance(epoch, int) and not isinstance(epoch, bool) \
                and 1 <= epoch <= _base_state.MAX_EPOCH:
            return epoch
        return None

    def upper_archive_present(self, name):
        """True when the account's overlay upper already holds its
        own Gw2.dat (template-upper content or crash residue),
        checked in the upper dir directly, never through a mount."""
        validate_account_name(name)
        archive = (self._upper_dir(name)
                   / "drive_c/Program Files/Guild Wars 2/Gw2.dat")
        return archive.is_file() or archive.is_symlink()

    def launch_plan(self, name, state=None):
        """Pure launch plan for one account from on-disk state:
        verified backup?, sidecar stamp, base epoch, upper archive
        presence, interrupted-update flag, base-behind halt.
        Step 4 logs this plan; it does not change which button the
        user pressed."""
        validate_account_name(name)
        corrupt = None
        if state is None:
            try:
                state = self.load_base_state()
            except _base_state.CorruptBaseStateError as e:
                corrupt = str(e)
        try:
            self.verify_account_backup(name)
            backup_verified = True
        except IdentityRefusalError:
            backup_verified = False
        return _base_state.launch_plan(
            backup_verified=backup_verified,
            stamp=self.account_epoch_stamp(name),
            epoch=state.epoch if state is not None else None,
            upper_archive_present=self.upper_archive_present(name),
            update_in_progress=(
                state.update_in_progress
                if state is not None else False),
            base_behind=(
                state.base_behind if state is not None else False),
            state_corrupt=corrupt is not None)

    def classify_failure(self, name, outcome, writable=False,
                         stamp=None, epoch=None, tripwire=False,
                         update_failed=False):
        """Failure classification for one account, using its
        current stamp/epoch when the caller did not capture them
        at launch start."""
        if stamp is None:
            stamp = self.account_epoch_stamp(name)
        if epoch is None:
            try:
                epoch = self.load_base_state().epoch
            except Exception:
                epoch = None
        return _base_state.classify_failure(
            outcome, writable=writable, stamp=stamp, epoch=epoch,
            tripwire=tripwire, update_failed=update_failed)

    def verify_account_backup(self, name):
        """The account's verified saved-login backup path, or raise
        IdentityRefusalError. Verified means: `<name>.dat` exists,
        is non-empty (a 0-byte file is the unconfigured marker), and
        — when a snapshot sidecar exists — its hash matches the
        sidecar's current or previous hash. The previous hash is
        accepted so a crash mid-snapshot (sidecar written, backup
        rename not yet done, or vice versa) still verifies against
        whichever slot survived. A mismatch refuses (fail closed):
        the file changed outside the launcher, and launching with an
        unverified identity is the failure this guard exists for."""
        validate_account_name(name)
        dat_file = self.data_dir / f"{name}.dat"
        try:
            size = dat_file.stat().st_size
        except Exception:
            size = 0
        if size == 0:
            raise IdentityRefusalError(
                f"Account {name} has no saved login ({dat_file} is "
                "missing or empty). Run Configure (first login) to "
                "set up this account's login before launching — "
                "launching now would show the base install's main "
                "login instead of this account's.")
        sidecar = self._read_snapshot_sidecar(name)
        if sidecar is not None:
            accepted = {sidecar.get("sha256"),
                        sidecar.get("previous_sha256")} - {None}
            if accepted and _sha256_file(dat_file) not in accepted:
                raise IdentityRefusalError(
                    f"Account {name}'s saved login ({dat_file}) does "
                    "not match its snapshot hash — the file changed "
                    "outside the launcher, or a snapshot was "
                    "interrupted. Refusing to launch with an "
                    "unverified login. Run Configure to set up the "
                    f"login again, or restore {name}.dat.bak over "
                    f"{name}.dat in {self.data_dir}.")
        return dat_file

    def _gfx_seed_source(self, name):
        """Where this launch's GFX settings seed from: the account's
        own `<name>.xml`, else the template. Raises the long-standing
        template-missing error when neither exists."""
        account_gfx = self.data_dir / f"{name}.xml"
        if account_gfx.exists():
            return account_gfx
        template_gfx = self.data_dir / self.gfx_file
        if template_gfx.exists():
            return template_gfx
        raise Exception(
            f"Template graphics file {template_gfx} is missing. Run "
            "'Configure (first login)' once on the base prefix (or copy a "
            f"{self.gfx_file} into {self.data_dir}) before launching.")

    def _seed_identity_files(self, name, dest_conf_dir, backup, gfx_source):
        """Seed Local.dat + GFX into dest_conf_dir from the verified
        backup / GFX source. The account files always win: whatever
        the upper already holds at those paths (a template-upper
        Local.dat, crash residue) is replaced unless it is already
        byte-identical — a template or residue file must never
        silently become the account's identity. Presence is decided
        in the upper dir directly (see the section comment);
        dest_conf_dir is the upper conf dir before mounting, or the
        mount's conf dir when the overlay is already mounted (the
        write then lands in the upper through the mount, coherently).
        """
        upper_conf = self._upper_conf_dir(name)
        dest_conf_dir.mkdir(parents=True, exist_ok=True)
        for source, filename in ((backup, "Local.dat"),
                                 (gfx_source, self.gfx_file)):
            upper_file = upper_conf / filename
            if (upper_file.is_file()
                    and _sha256_file(upper_file) == _sha256_file(source)):
                continue  # already seeded with exactly these bytes
            shutil.copy(source, dest_conf_dir / filename)

    def snapshot_account_state(self, name, epoch=None):
        """Snapshot the overlay's Local.dat + GFX back to the account
        backup files, reading from the upper dir directly. The
        caller (supervisor cleanup) owns the conditions — writable
        launch, login resolved `launched`, clean teardown — this
        method owns the mechanics and raises on failure without
        touching the backup:

        * Local.dat: rotate `<name>.dat` to `<name>.dat.bak`, write
          the hash sidecar, then atomically replace `<name>.dat`
          (temp + fsync + rename). The sidecar records the new hash
          and the previous backup's hash, and is written before the
          backup rename, so a crash anywhere in the sequence leaves
          a backup that still verifies against one of the two.
        * Epoch stamp: the sidecar's `epoch` is the account stamp.
          It is written with the *previous* stamp before the backup
          rename and only advanced to the refresh epoch after the
          new backup is durable, so a crash mid-snapshot can never
          mark an old backup as refreshed.  `epoch` is the base
          epoch captured when the writable launch started; when not
          supplied, the current fingerprint is checked here and its
          epoch used.  The fingerprint is checked either way, so an
          external base change during the session bumps the epoch
          and this snapshot — refreshed against the older base —
          correctly plans as needs-refresh again.  If base state is
          corrupt/unreadable, the login is still preserved and the
          stamp is left unknown (next plan refreshes).
        * GFX: rotate `<name>.xml` to `<name>.xml.bak`, atomically
          replace. A missing upper GFX skips the GFX half (noted in
          the result) without failing the Local.dat snapshot.

        A missing/empty upper Local.dat raises and leaves the backup
        untouched: never overwrite a good saved login with nothing.
        Returns {"dat_bytes": n, "gfx_bytes": m or None,
        "epoch": stamp or None, "epoch_stamped": bool,
        "fingerprint_bumped": bool}."""
        validate_account_name(name)
        upper_conf = self._upper_conf_dir(name)
        upper_dat = upper_conf / "Local.dat"
        try:
            dat_size = upper_dat.stat().st_size
        except Exception:
            dat_size = 0
        if dat_size == 0:
            raise Exception(
                f"overlay Local.dat for {name} is missing or empty "
                f"({upper_dat}); keeping the existing saved login")
        previous_stamp = self.account_epoch_stamp(name)
        fingerprint_bumped = False
        stamp_epoch = epoch if (
            isinstance(epoch, int) and not isinstance(epoch, bool)
            and 1 <= epoch <= _base_state.MAX_EPOCH) else None
        try:
            check = self.check_base_fingerprint()
            fingerprint_bumped = check.bumped
            if stamp_epoch is None:
                stamp_epoch = check.state.epoch
        except Exception as e:
            print(f"WARNING: could not check base fingerprint "
                  f"before snapshot for {name} ({e}); the saved "
                  "login is preserved and its stamp is left "
                  "unknown if no launch epoch was captured.")
            if epoch is None:
                stamp_epoch = None
        backup = self.data_dir / f"{name}.dat"
        previous_hash = _sha256_file(backup) if backup.exists() else None
        if backup.exists():
            _atomic_copy(backup, self.data_dir / f"{name}.dat.bak")
        # Hash the upper file before writing the sidecar; the copy
        # below re-reads it (nothing writes it now: the game exited
        # and wineserver is down), and its returned hash is checked
        # against the sidecar's — a mismatch means the source moved
        # under us and the sidecar must be corrected, not trusted.
        # The pre-rename sidecar carries the previous stamp: only
        # the post-rename rewrite may advance it.
        new_hash = _sha256_file(upper_dat)
        taken_at = (datetime.datetime.now().astimezone()
                    .isoformat(timespec="seconds"))
        _atomic_write_json(self._snapshot_sidecar(name), {
            "sha256": new_hash,
            "previous_sha256": previous_hash,
            "epoch": previous_stamp,
            "size": dat_size,
            "taken_at": taken_at,
        })
        copied_size, copied_hash = _atomic_copy(upper_dat, backup)
        epoch_stamped = False
        try:
            _atomic_write_json(self._snapshot_sidecar(name), {
                "sha256": copied_hash,
                "previous_sha256": previous_hash,
                "epoch": stamp_epoch,
                "size": copied_size,
                "taken_at": taken_at,
            })
            epoch_stamped = stamp_epoch is not None
        except Exception as e:
            # The backup itself is durable and verifies against the
            # pre-rename sidecar's hash; only the stamp advance
            # failed, so the next plan refreshes again (fail-safe).
            print(f"WARNING: snapshot for {name} saved the login "
                  f"but could not advance its epoch stamp ({e}); "
                  "the next plan will refresh again.")
        result = {"dat_bytes": copied_size, "gfx_bytes": None,
                  "epoch": stamp_epoch if epoch_stamped else None,
                  "epoch_stamped": epoch_stamped,
                  "fingerprint_bumped": fingerprint_bumped}
        # The login is committed and stamped by here. The GFX half is
        # best-effort: its failure must be reported as exactly that,
        # not raised — a raise would make the caller claim the
        # snapshot failed and "the previous saved login is kept",
        # which is false once the backup has been replaced.
        try:
            upper_gfx = upper_conf / self.gfx_file
            if upper_gfx.is_file() and upper_gfx.stat().st_size > 0:
                account_gfx = self.data_dir / f"{name}.xml"
                if account_gfx.exists():
                    _atomic_copy(account_gfx,
                                 self.data_dir / f"{name}.xml.bak")
                gfx_size, _ = _atomic_copy(upper_gfx, account_gfx)
                result["gfx_bytes"] = gfx_size
        except Exception as e:
            result["gfx_error"] = str(e)
            print(f"WARNING: snapshot for {name} saved the login but "
                  f"could not save GFX settings ({e}); the previous "
                  "settings backup is kept.")
        return result

    def _refresh_snapshot_sidecar(self, name):
        """Re-record the sidecar after a Configure run saved a fresh
        login over `<name>.dat`: without this, the next launch's
        identity check would refuse the very login Configure just
        set up.  Configure runs writable on the base and may patch
        it, so the fingerprint is checked first (bumping the epoch
        if Configure changed the base) and the configured account is
        then stamped at the resulting current epoch; other accounts
        stay behind.  Best-effort — a failure warns instead of
        failing the Configure run, and the refusal message names
        the remedy.  If base state cannot be checked, the hash
        sidecar is still refreshed (identity must not refuse the
        fresh login) with an unknown stamp."""
        backup = self.data_dir / f"{name}.dat"
        try:
            if not backup.exists() or backup.stat().st_size == 0:
                # No saved login to describe; a stale sidecar would
                # only confuse the next verification.
                self._snapshot_sidecar(name).unlink(missing_ok=True)
                return
            try:
                stamp_epoch = self.check_base_fingerprint().state.epoch
            except Exception as e:
                print(f"WARNING: could not check base fingerprint "
                      f"after Configure for {name} ({e}); stamping "
                      "the saved login as unknown epoch.")
                stamp_epoch = None
            rotated = self.data_dir / f"{name}.dat.bak"
            _atomic_write_json(self._snapshot_sidecar(name), {
                "sha256": _sha256_file(backup),
                "previous_sha256": (_sha256_file(rotated)
                                    if rotated.exists() else None),
                "epoch": stamp_epoch,
                "size": backup.stat().st_size,
                "taken_at": datetime.datetime.now().astimezone()
                            .isoformat(timespec="seconds"),
            })
        except Exception as e:
            print(f"WARNING: could not refresh the snapshot sidecar "
                  f"for {name} ({e}); the next launch may refuse "
                  "until Configure is run again.")

    def upper_game_telemetry(self, name):
        """Size of the game-file subtree in the account's upper dir,
        measured directly (never through the mount). Recorded at
        teardown so the log/trace answer, over time, whether
        writable launches write the archive (copy-up). Cheap (stat
        only) and never raises: absent dirs measure as zero/absent.
        Apparent size and allocated blocks (st_blocks) are both
        recorded: if copy-up reflinks on btrfs, allocated stays far
        below apparent, and this telemetry is what settles that."""
        result = {"game_dir_present": False, "game_dir_bytes": 0,
                  "game_dir_allocated_bytes": 0,
                  "gw2_dat_present": False, "gw2_dat_bytes": 0,
                  "gw2_dat_allocated_bytes": 0}
        try:
            game_dir = (self._upper_dir(name)
                        / "drive_c/Program Files/Guild Wars 2")
            if not game_dir.is_dir():
                return result
            result["game_dir_present"] = True
            total = 0
            total_alloc = 0
            for root, _dirs, files in os.walk(game_dir):
                for fname in files:
                    try:
                        st = os.lstat(os.path.join(root, fname))
                    except Exception:
                        continue
                    total += st.st_size
                    total_alloc += getattr(st, "st_blocks", 0) * 512
            result["game_dir_bytes"] = total
            result["game_dir_allocated_bytes"] = total_alloc
            gw2_dat = game_dir / "Gw2.dat"
            if gw2_dat.is_file():
                result["gw2_dat_present"] = True
                st = gw2_dat.stat()
                result["gw2_dat_bytes"] = st.st_size
                result["gw2_dat_allocated_bytes"] = (
                    getattr(st, "st_blocks", 0) * 512)
        except Exception:
            pass
        return result

    def setup_account(self, name):
        """Prepares the overlay mount for an account.

        Identity first: the account's saved login must verify
        (verify_account_backup) before anything is mounted, so an
        unconfigured or unverified account is refused instead of
        silently presenting the base install's main login through
        the overlay's lower layer. Identity files are then seeded
        from the verified backup — into the upper dir directly
        before mounting (the normal path: uppers are fresh each
        launch), or through the mount when the overlay is already
        mounted (crash residue).  Returns the epoch stamp
        inherited from the backup (None when unknown)."""
        validate_account_name(name)
        backup = self.verify_account_backup(name)
        # Seeding inherits the backup's epoch stamp: the overlay
        # session starts exactly as current/behind as the saved
        # login it was seeded from, and seeding itself never
        # advances the stamp (only a snapshot/Configure does).
        seeded_stamp = self.account_epoch_stamp(name)
        self._seeded_epoch_stamps[name] = seeded_stamp
        gfx_source = self._gfx_seed_source(name)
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

                # Seed identity into the upper before mounting: the
                # account backup wins over any template Local.dat,
                # and writing pre-mount avoids upper-while-mounted
                # coherence questions entirely.
                self._seed_identity_files(
                    name, self._upper_conf_dir(name), backup, gfx_source)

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
                # nothing valuable yet (the identity seed comes from
                # the backup, which is untouched), so removing it
                # is safe.
                for d in (upper, work, acc_runtime):
                    try:
                        if d.is_symlink() or d.is_file():
                            d.unlink()
                        elif d.exists():
                            shutil.rmtree(d)
                    except Exception:
                        pass
                raise
        else:
            # Already mounted (crash residue: a previous supervisor
            # died before cleanup). Seed through the mount — the
            # write lands in the upper coherently — with the
            # presence/identity decision still made against the
            # upper dir directly.
            dest_conf_dir = acc_runtime / f"drive_c/users/{current_username()}/AppData/Roaming/Guild Wars 2"
            self._seed_identity_files(name, dest_conf_dir, backup,
                                      gfx_source)

        # The game's Windows TEMP (see game_env) lives inside this
        # account's prefix: make sure the dir exists, so temp-file
        # creation cannot fail on a missing directory.
        temp_dir = acc_runtime / f"drive_c/users/{current_username()}/Temp"
        temp_dir.mkdir(parents=True, exist_ok=True)

        # Addon override files, if any (upstream _addons support).
        # Symlinks are preserved, not dereferenced: an addon that is
        # a link to shared data must stay a link.
        addons_src = self.data_dir / "_addons"
        if addons_src.is_dir():
            addons_dest = acc_runtime / "drive_c/Program Files/Guild Wars 2/addons"
            addons_dest.mkdir(parents=True, exist_ok=True)
            shutil.copytree(addons_src, addons_dest, dirs_exist_ok=True,
                            symlinks=True)
        return seeded_stamp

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
        upper-<name>, where they shadow the base prefix for as long
        as that upper lives — normally one session (uppers are
        deleted at supervisor exit), longer for crash residue — so a
        base -image update is invisible to that account until the
        shadow is dropped or the upper dies.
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

    # --- base-prefix maintenance: Configure and Update --------------
    #
    # Both run the game writable on the shared base prefix, so both
    # take the exclusive base lock (supervisors hold it shared).
    # They differ in what may be staged on the base:
    #   * Configure stages ONE account's identity files, runs for a
    #     manual login, and saves the fresh files back.
    #   * Update stages NOTHING. `-image` runs once, account-
    #     independent; the base's own Local.dat/GFX (the main login)
    #     are moved aside first and restored after, so the updater's
    #     credential-less rewrite can never scrub them, and no
    #     account file is ever at risk on the base.
    # The old run_exclusive(name, args) inferred the kind from
    # "-image" in args; the kind is now the method called, so a
    # stray -image in GW2_FLAGS cannot flip Configure into preserve
    # mode (it is stripped from Configure's args instead).

    def _base_identity_paths(self):
        user = current_username()
        appdata = (self.wine_prefix
                   / f"drive_c/users/{user}/AppData/Roaming/Guild Wars 2")
        return {
            "local_dat": appdata / "Local.dat",
            "dat_bak": appdata / "Local.dat.bak",
            "gfx_xml": appdata / self.gfx_file,
            "gfx_bak": appdata / (self.gfx_file + ".bak"),
        }

    @staticmethod
    def _move_base_identity_aside(paths):
        """Move the base prefix's Local.dat/GFX to their .bak slots
        before a maintenance run.

        A `.bak` that already exists is a stranded original: this
        launcher is the only thing that creates it (by moving the
        base's real file there), and a normal run always moves it
        back. It survives only when an earlier run was killed
        mid-flight (power loss, SIGKILL) — exactly the situation the
        update marker tells the user to recover from by re-running
        Update. So the `.bak` is the authoritative ORIGINAL and
        whatever sits at the live path is the killed run's leftover
        (an updater's credential-less rewrite, or a staged account
        login). Recovery therefore restores the original first and
        keeps the leftover aside under a timestamped name — never
        deleted, since a half-typed Configure login can be valuable.
        Treating the `.bak` as the thing to shelve (the old
        behaviour) swapped the roles: the main login was demoted to
        a timestamped file and the leftover became the base's
        identity on the next restore.

        Recovery is idempotent: a failure after the leftover is
        shelved but before the original is back leaves a `.bak`
        with no live file, which the next attempt restores."""
        moved = []
        try:
            for current_key, bak_key in (("local_dat", "dat_bak"),
                                         ("gfx_xml", "gfx_bak")):
                current = paths[current_key]
                bak = paths[bak_key]
                if bak.exists():
                    if current.exists():
                        leftover = backup_existing(current)
                        print(f"Found a stranded {bak.name} from an "
                              f"interrupted maintenance run; kept the "
                              f"run's leftover {current.name} aside at "
                              f"{leftover}")
                    shutil.move(bak, current)
                    print(f"Restored the base {current.name} from the "
                          f"stranded {bak.name} before continuing.")
                if current.exists():
                    shutil.move(current, bak)
                    moved.append((current, bak))
        except Exception:
            # Roll back whatever already moved: a half-moved base
            # identity (Local.dat in .bak, GFX still live) must not
            # be stranded by a failed maintenance setup.
            for current, bak in reversed(moved):
                try:
                    if bak.exists() and not current.exists():
                        shutil.move(bak, current)
                except Exception:
                    pass
            raise

    @staticmethod
    def _discard_and_restore_base_identity(paths):
        """After an Update run: discard whatever `-image` left at
        the base Local.dat/GFX paths (a credential-less rewrite, or
        nothing) and move the originals back, so the base prefix —
        main login included — ends exactly as it was. Raises when
        the restore cannot complete; the .bak is then left in place
        for manual recovery and the update marker stays set."""
        errors = []
        for current_key, bak_key, label in (
                ("local_dat", "dat_bak", "Local.dat"),
                ("gfx_xml", "gfx_bak", "GFX settings")):
            current = paths[current_key]
            bak = paths[bak_key]
            try:
                if current.exists():
                    current.unlink()
            except Exception as e:
                errors.append(
                    f"could not discard the updater's {label} ({e}); "
                    f"the original is kept at {bak}")
                continue
            try:
                if bak.exists():
                    shutil.move(bak, current)
            except Exception as e:
                errors.append(
                    f"could not restore the base {label} from {bak} "
                    f"({e})")
        if errors:
            raise Exception(
                "Base identity restore incomplete: "
                + "; ".join(errors) + ".")

    def _run_base_game(self, args, log_file, label):
        """Run the game on the base prefix, retrying once on a
        nonzero exit (upstream behaviour). Returns the final exit
        code. Caller owns the exclusive lock and file staging."""
        env = self.game_env(self.wine_prefix)
        cmd = [self.wine_cmd,
               str(self.wine_prefix
                   / f"drive_c/Program Files/Guild Wars 2/{self.game_exe}")]
        cmd += list(args)
        if DEBUG:
            print(f"DEBUG: Executing {cmd} with "
                  f"WINEPREFIX={env.get('WINEPREFIX', '')}")
        with open(log_file, "w") as log:
            result = run_cmd(cmd, env=env, stdout=log, stderr=log)
        last_rc = result.returncode
        if last_rc != 0:
            print(f"{label} exited with code {last_rc}; "
                  "retrying once...")
            with open(log_file, "a") as log:
                result = run_cmd(cmd, env=env, stdout=log, stderr=log)
            last_rc = result.returncode
        return last_rc

    def _maintenance_refusal(self, operation, account=None):
        """Exception naming the running/mounted accounts blocking a
        maintenance operation, or None when the base is idle."""
        active = self.running_or_mounted_accounts()
        if not active:
            return None
        subject = (f"configure {account}" if account else operation)
        return Exception(
            f"Cannot {subject} while accounts are running or "
            f"mounted: {', '.join(active)}. Close/unmount them "
            "first (Update does that for you; Configure does not).")

    def run_configure(self, name, args):
        """Configure one account on the base prefix: stage its
        identity files, run for a manual login, save the fresh
        files back. Exclusive: refused while any account is running
        or mounted (named in the refusal), while an interrupted
        update is flagged or base state is corrupt (the base may
        be partial; the remedy is Update), or while another
        maintenance run holds
        the base lock. A nonzero game exit does not raise — it is
        the user closing the game."""
        validate_account_name(name)
        block = self.update_block_message()
        if block is not None:
            raise UpdateInProgressError(block)
        refusal = self._maintenance_refusal("configure", account=name)
        if refusal is not None:
            raise refusal
        try:
            lock = BaseLock(self.runtime_dir, mode="exclusive",
                            operation="Configure", account=name)
            lock.acquire()
        except BaseLockUnavailable as e:
            refusal = self._maintenance_refusal("configure",
                                                account=name)
            if refusal is not None:
                raise refusal from e
            raise Exception(
                f"Cannot configure {name}: {e}") from e
        try:
            # Re-check under the lock: the flag is only written
            # under the exclusive lock, so this closes the race
            # with an update that started after the first check.
            block = self.update_block_message()
            if block is not None:
                raise UpdateInProgressError(block)
            self._run_configure_locked(name, args)
        finally:
            lock.release()

    def _run_configure_locked(self, name, args):
        paths = self._base_identity_paths()
        account_dat = self.data_dir / f"{name}.dat"
        account_gfx = self.data_dir / f"{name}.xml"
        try:
            self._move_base_identity_aside(paths)
            # Stage the account's Local.dat (skip a 0-byte marker:
            # the game cannot open a 0-byte archive, so a fresh
            # account must start with no Local.dat and create one
            # on login).
            if account_dat.exists() and account_dat.stat().st_size > 0:
                shutil.copy(account_dat, paths["local_dat"])
            # Stage GFX: the account's own, else the template, else
            # the base's own (moved aside above) as a last resort.
            if account_gfx.exists():
                shutil.copy(account_gfx, paths["gfx_xml"])
            elif (self.data_dir / self.gfx_file).exists():
                shutil.copy(self.data_dir / self.gfx_file,
                            paths["gfx_xml"])
            elif paths["gfx_bak"].exists():
                shutil.copy(paths["gfx_bak"], paths["gfx_xml"])
        except Exception:
            # Staging failed before the game ran: discard any
            # partially staged account files and put the base
            # originals back. The account backup is untouched —
            # saving a partial stage over it would corrupt it.
            try:
                self._discard_and_restore_base_identity(paths)
            except Exception as restore_error:
                print(f"WARNING: base identity restore after a "
                      f"failed Configure setup also failed: "
                      f"{restore_error}")
            raise

        # Configure is a login run, never an update: a stray -image
        # in GW2_FLAGS must not turn it into a credential-scrubbing
        # updater run whose output is then saved as the login.
        clean_args = [a for a in args if a != "-image"]
        if len(clean_args) != len(list(args)):
            print("Warning: ignoring -image in Configure arguments; "
                  "Configure is a login run, not an update.")
        print(f"Running Configure for {name}...")
        try:
            self._run_base_game(clean_args,
                                self.runtime_dir / f"{name}.log",
                                f"Configure run for {name}")
        finally:
            # Save the fresh files and restore the base originals no
            # matter how the run ended, then refresh the snapshot
            # sidecar to describe the fresh login — otherwise the
            # next launch's identity check would refuse the login
            # Configure just set up.
            self._restore_configure_files(
                paths["local_dat"], paths["dat_bak"], account_dat,
                paths["gfx_xml"], paths["gfx_bak"], account_gfx)
            self._refresh_snapshot_sidecar(name)

    def run_update_image_locked(self):
        """One account-independent `-image` run on the base prefix.
        Caller (the stop-the-world update worker) holds the
        exclusive base lock and has written the update marker;
        clients are closed and overlays unmounted already.

        No account file is staged, read, or written. The base's own
        Local.dat/GFX are moved aside first and restored after, so
        the updater's credential-less rewrite never scrubs the main
        login. Output goes to `update.log` (one run, one log; the
        supervisor truncates per-account logs, so the update record
        must not live there). Raises on a nonzero exit after the
        one retry, or when the base identity restore cannot
        complete — either way the caller leaves the marker set."""
        paths = self._base_identity_paths()
        self._move_base_identity_aside(paths)
        print("Running game-file update (-image) on the base "
              "install...")
        try:
            last_rc = self._run_base_game(
                ["-image"], self.runtime_dir / "update.log",
                "Updater (-image)")
        finally:
            self._discard_and_restore_base_identity(paths)
        if last_rc != 0:
            raise Exception(
                f"Updater (-image) failed with exit code {last_rc} "
                "on both attempts; the game files may be "
                "incomplete.")

    def _restore_configure_files(self, local_dat, dat_bak, account_dat,
                                 gfx_xml, gfx_bak, account_gfx):
        """Save the fresh Configure files into the account files,
        then move the base originals back (never copy)."""
        self._save_configure_file(local_dat, dat_bak, account_dat,
                                  "Local.dat")
        self._save_configure_file(gfx_xml, gfx_bak, account_gfx,
                                  "GFX settings")

    @staticmethod
    def _save_configure_file(current, backup, account_file, label):
        """Move `current` (the fresh login/settings) into the
        account file, rotating the previous backup to
        `<account file>.bak` first, then move the base backup back.
        If the save move fails, the fresh file is left in place and
        the backup is NOT restored over it — restoring would
        destroy the fresh login."""
        saved = not current.exists()
        try:
            if current.exists():
                if account_file.exists():
                    # Two-slot rotation, same as the teardown
                    # snapshot: the previous saved login survives
                    # as <account file>.bak instead of being
                    # overwritten outright. Best-effort — a rotation
                    # failure warns and the save proceeds.
                    try:
                        _atomic_copy(
                            account_file,
                            account_file.with_name(
                                account_file.name + ".bak"))
                    except Exception as e:
                        print(f"WARNING: could not rotate the "
                              f"previous {label} backup ({e}); "
                              "overwriting it.")
                shutil.move(current, account_file)
                saved = True
        except Exception as e:
            print(f"WARNING: could not save {label} for account "
                  f"({e}); leaving the fresh file in place and NOT "
                  "restoring the backup.")
        if backup.exists() and saved:
            shutil.move(backup, current)
