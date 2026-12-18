"""Safety helpers: account-name validation, the shared/exclusive
base-install flock, verified unmounts, timestamped backups instead
of overwriting .bak files, and memory-limit commands.

The interrupted-update and base-behind flags live in
``base-state.json`` (see base_state.py); the marker/halt helpers
below are compatibility wrappers over that one durable record."""
import datetime
import fcntl
import getpass
import os
import re
import shutil
import time
from pathlib import Path

from . import base_state as _base_state
from .proc import run_cmd


ACCOUNT_NAME_RE = re.compile(r'^[A-Za-z0-9_-]+$')

def validate_account_name(name):
    """Reject any account name that is not a plain [A-Za-z0-9_-] token.

    Account names flow into filesystem paths (and, via xdotool, into regex
    searches), so anything with '/', '..', whitespace or a leading '-' is
    refused. Raises ValueError on the first problem found.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Account name must not be empty.")
    if name.startswith('-'):
        raise ValueError(f"Invalid account name {name!r}: must not start with '-'.")
    if not ACCOUNT_NAME_RE.match(name):
        raise ValueError(
            f"Invalid account name {name!r}: use only letters, digits, '_' and '-'."
        )
    return name

def is_valid_account_name(name):
    try:
        validate_account_name(name)
        return True
    except ValueError:
        return False

def current_username():
    """$USER is not guaranteed to exist; fall back to getpass / home dir."""
    try:
        return getpass.getuser()
    except Exception:
        pass
    user = os.environ.get('USER') or os.environ.get('LOGNAME')
    if user:
        return user
    return Path.home().name

def timestamp_suffix():
    return datetime.datetime.now().strftime('%Y%m%d-%H%M%S')

def backup_existing(path):
    """Move an existing file/dir aside to a timestamped backup; never overwrite."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return None
    dest = path.with_name(path.name + '.bak-' + timestamp_suffix())
    n = 0
    while dest.exists() or dest.is_symlink():
        n += 1
        dest = path.with_name(f"{path.name}.bak-{timestamp_suffix()}-{n}")
    shutil.move(str(path), str(dest))
    return dest

def is_mounted(path):
    """True only if path is currently a mountpoint (per /proc/mounts)."""
    try:
        return os.path.ismount(str(path))
    except Exception:
        return False

def safe_unmount(path):
    """Unmount an overlay, verifying the mount is really gone.

    Tries a normal unmount, then a lazy unmount; returns True only once
    the path is no longer a mountpoint. Returns False (and deletes nothing)
    if the mount survives.
    """
    path = str(path)
    if not is_mounted(path):
        return True
    for args in (["fusermount", "-u", path], ["fusermount", "-uz", path]):
        try:
            run_cmd(args, check=False)
        except Exception:
            pass
        time.sleep(0.5)
        if not is_mounted(path):
            return True
    return False

def pid_file_is_live(pid_file):
    """True when the pid file names a live process. A file whose pid
    is dead is stale: it is removed and this returns False, so a
    crashed supervisor never leaves an account stuck "Running" and
    never blocks rename/delete. An unparsable file is not live either
    (left in place — only a dead pid is removed). A pid that exists
    but cannot be signalled (PermissionError) is alive."""
    try:
        pid = int(Path(pid_file).read_text().strip())
    except Exception:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        try:
            Path(pid_file).unlink()
        except Exception:
            pass
        return False
    except PermissionError:
        return True
    except Exception:
        return False
    return True


BASE_LOCK_NAME = "using_base_install.lock"


class BaseLockUnavailable(Exception):
    """The base-install flock could not be taken in the requested
    mode. Supervisors treat this as a launch refusal (fail closed);
    Update/Configure treat it as a maintenance refusal."""


class UpdateInProgressError(Exception):
    """An interrupted update is flagged in base-state.json (or the
    state is corrupt). Launches and Configure are refused until a
    successful Update clears/replaces it."""


class BaseLock:
    """Shared/exclusive ``fcntl.flock`` on the base-install lockfile.

    Every supervisor holds a shared lock for its whole life, so any
    number of overlay clients coexist; Update and Configure take the
    exclusive lock non-blocking and are refused while a supervisor
    (or another maintenance run) holds the file. The kernel releases
    flock when the last fd for the open file description closes, so
    a crashed holder never leaves a stale lock and there is no PID
    reuse race. The lock file itself is deliberately never unlinked
    on release: unlinking while another process holds an fd to the
    old inode would let a third process create and lock a different
    inode, splitting the lock.

    The fd is inheritable and supervisors pass it to the game child
    with ``pass_fds``. If the supervisor dies but the game survives,
    the inherited fd keeps the shared lock held and Update stays
    blocked. Whether every layer of the umu/Proton process tree
    preserves that fd into the final game process is not something
    this code can guarantee; the supervisor's own hold is the
    primary mechanism and inheritance is the orphan backstop.
    """

    def __init__(self, runtime_dir, mode="exclusive", operation=None,
                 account=None):
        if mode not in ("shared", "exclusive"):
            raise ValueError(f"unknown base lock mode {mode!r}")
        self.path = Path(runtime_dir) / BASE_LOCK_NAME
        self.mode = mode
        self.operation = operation
        self.account = account
        self._fd = None

    @property
    def fd(self):
        """The held lock fd, or None. Supervisors pass this to the
        game child so an orphaned game keeps blocking maintenance."""
        return self._fd

    @property
    def held(self):
        return self._fd is not None

    def acquire(self):
        if self._fd is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # No O_CLOEXEC: inheritance by the game child is deliberate
        # (see the class docstring). Other children spawned by the
        # holder do not inherit it unless explicitly passed, because
        # subprocess defaults to close_fds=True.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            os.set_inheritable(fd, True)
            operation = (fcntl.LOCK_SH if self.mode == "shared"
                         else fcntl.LOCK_EX)
            fcntl.flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            if self.mode == "shared":
                detail = ("base-install maintenance (Update or "
                          "Configure) is running")
            else:
                detail = ("a game client, supervisor, Update, or "
                          "Configure is using the base install")
            raise BaseLockUnavailable(
                f"Could not take the {self.mode} base-install lock: "
                f"{detail}. Refusing to continue.")
        except Exception:
            os.close(fd)
            raise
        self._fd = fd
        if self.mode == "exclusive":
            # Diagnostics only; never used to judge staleness.
            try:
                label = self.operation or "exclusive"
                if self.account:
                    label = f"{label} {self.account}"
                os.ftruncate(fd, 0)
                os.write(fd, f"{os.getpid()} {label}\n".encode())
                os.fsync(fd)
            except Exception:
                pass
        return self

    def release(self):
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        # Close only, never LOCK_UN: flock locks live on the open
        # file description, and an explicit unlock through this fd
        # would drop the lock even while a game child still holds
        # the inherited fd — defeating the orphan backstop. Closing
        # releases exactly when the last inherited fd closes.
        try:
            os.close(fd)
        except Exception:
            pass

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


def base_lock_holders(runtime_dir):
    """Best-effort list of (pid, command name) for processes that hold
    an fd on the base-install lockfile — the supervisors, orphaned
    games, and lingering wineservers that keep maintenance blocked.
    flock itself cannot say who holds it, and "an orphaned game may
    hold it" gives the user nothing to act on. Scans /proc; processes
    that cannot be inspected are skipped, so this can miss holders
    but never raises or reports a non-holder. Diagnostics only: the
    lock, not this list, is the safety mechanism."""
    holders = []
    try:
        target = os.stat(Path(runtime_dir) / BASE_LOCK_NAME)
    except Exception:
        return holders
    me = os.getpid()
    try:
        pids = [e for e in os.listdir("/proc") if e.isdigit()]
    except Exception:
        return holders
    for entry in pids:
        pid = int(entry)
        if pid == me:
            continue
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                try:
                    st = os.stat(f"/proc/{pid}/fd/{fd}")
                except Exception:
                    continue
                if (st.st_ino, st.st_dev) == (target.st_ino,
                                              target.st_dev):
                    try:
                        with open(f"/proc/{pid}/comm") as f:
                            comm = f.read().strip()
                    except Exception:
                        comm = "?"
                    holders.append((pid, comm))
                    break
        except Exception:
            continue
    return sorted(holders)


def describe_base_lock_holders(runtime_dir):
    """One-line, user-facing form of base_lock_holders ("" when none
    could be identified)."""
    holders = base_lock_holders(runtime_dir)
    if not holders:
        return ""
    return ("Holding the base lock: "
            + ", ".join(f"{comm} (pid {pid})" for pid, comm in holders)
            + ".")


def update_marker_path(runtime_dir):
    """Path carrying the interrupted-update flag: base-state.json.

    The legacy ``update_in_progress`` file is folded into that JSON
    record on first read/write and removed only after the merged
    state is durable.  It reappears only as a fallback while the
    JSON state itself is corrupt (see base_state.py)."""
    return _base_state.base_state_path(runtime_dir)


def update_marker_present(runtime_dir):
    return _base_state.update_in_progress_present(runtime_dir)


def write_update_marker(runtime_dir):
    """Set + fsync the interrupted-update flag in base-state.json.
    Called under the exclusive base lock, immediately before
    `-image` starts: from this point, a crash or failure must leave
    launches blocked until a successful Update clears the flag.
    The flag is cleared only by successful-update completion (or
    this module's clear wrapper in tests/maintenance paths), never
    by a failed or aborted update."""
    return _base_state.set_update_in_progress(runtime_dir)


def clear_update_marker(runtime_dir):
    """Clear the interrupted-update flag in base-state.json.

    Corrupt base state raises instead of clearing: only a fully
    successful Update may replace corrupt state."""
    return _base_state.clear_update_in_progress(runtime_dir)


def update_in_progress_message():
    return ("Update didn't finish: a previous game-file update was "
            "interrupted or failed, so the base install may be "
            "incomplete. Run Update game files and let it succeed "
            "before launching or configuring accounts.")


def build_memory_limit_cmd(config):
    """systemd-run scope capping RAM per account (upstream GW2_MEMORY_MAX)."""
    mem_max = config.get('GW2_MEMORY_MAX') or ''
    if not mem_max:
        return []
    if not shutil.which("systemd-run"):
        print("Warning: GW2_MEMORY_MAX is set but systemd-run is missing; "
              "running without a memory limit.")
        return []
    uid_cgroup = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice")
    if not (uid_cgroup / "memory.max").exists():
        print("Warning: GW2_MEMORY_MAX set but cgroup memory controller is not "
              "delegated to the user scope; running without a memory limit.")
        return []
    cmd = ["systemd-run", "--user", "--scope", "--slice", "gw2-alts",
           "-p", f"MemoryMax={mem_max}"]
    if config.get('GW2_MEMORY_HIGH'):
        cmd += ["-p", f"MemoryHigh={config['GW2_MEMORY_HIGH']}"]
    if config.get('GW2_MEMORY_SWAP'):
        cmd += ["-p", f"MemorySwapMax={config['GW2_MEMORY_SWAP']}"]
    return cmd




class BaseBehindError(Exception):
    """The copy-up tripwire classified the base install as behind
    (a writable launch started patching Gw2.dat in its overlay).
    Writable launches are refused until a successful Update
    clears the state; read-only launches are unaffected."""


def base_behind_path(runtime_dir):
    """Path carrying the base-behind halt: base-state.json.

    The legacy ``base_behind`` file is folded into that JSON record
    on first read/write and removed only after the merged state is
    durable.  It reappears only as a fallback while the JSON state
    itself is corrupt (see base_state.py)."""
    return _base_state.base_state_path(runtime_dir)


def base_behind_present(runtime_dir):
    return _base_state.base_behind_present(runtime_dir)


def write_base_behind(runtime_dir, account, detail):
    """Record the base-behind classification in base-state.json
    (atomic + fsynced, so it survives a GUI/supervisor crash)."""
    return _base_state.set_base_behind(runtime_dir, account, detail)


def read_base_behind_detail(runtime_dir):
    """The recorded classification detail, or None when absent.
    Corrupt base state returns the fail-closed corrupt message."""
    return _base_state.base_behind_detail(runtime_dir)


def clear_base_behind(runtime_dir):
    """Clear the halt state after a successful Update. Returns
    True when a state was present (so the caller can log that
    writable launches are re-enabled).  Corrupt base state raises:
    only successful-update completion may replace it."""
    return _base_state.clear_base_behind(runtime_dir)


def base_behind_message():
    return ("Base install is behind: a refresh launch started "
            "patching Gw2.dat inside its overlay and was stopped so "
            "the archive is not duplicated into every account. Run "
            "Update game files (Maintenance menu) and let it "
            "succeed; Launch resumes afterwards. Launches are "
            "blocked until the update succeeds.")