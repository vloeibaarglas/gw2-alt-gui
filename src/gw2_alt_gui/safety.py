"""Safety helpers (see CHANGES.md / the audit): account-name
validation, the exclusive-mode lockfile, verified unmounts, timestamped
backups instead of overwriting .bak files, and memory-limit commands."""
import datetime
import getpass
import os
import re
import shutil
import time
from pathlib import Path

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


def _pid_is_launcher_or_supervisor(pid):
    """Cmdline identity for a lock holder pid: True when it looks like
    this launcher (or one of its supervisors), False when it is
    clearly something else, None when the cmdline cannot be read —
    the caller then falls back to liveness alone."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
    except Exception:
        return None
    text = raw.decode(errors="replace")
    return "gw2_alt_gui" in text or "gw2-alt-gui" in text


EXCLUSIVE_LOCK_NAME = "using_base_install.lock"

class ExclusiveLock:
    """O_EXCL lockfile for exclusive (base-prefix) operations.

    Records the holder pid; a lock whose pid is dead is stale and is
    reclaimed. Only the holder may release it.
    """
    def __init__(self, runtime_dir):
        self.path = Path(runtime_dir) / EXCLUSIVE_LOCK_NAME
        self.acquired = False

    def acquire(self):
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, str(os.getpid()).encode())
                finally:
                    os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                try:
                    holder = int(self.path.read_text().strip())
                except Exception:
                    holder = None
                if holder is not None:
                    try:
                        os.kill(holder, 0)
                    except ProcessLookupError:
                        pass  # stale lock: pid is dead, reclaim below
                    except PermissionError:
                        raise Exception(
                            f"An exclusive operation is already running (PID {holder}). "
                            "Refusing to run a second one."
                        )
                    else:
                        # Alive — but is it really this launcher? A dead
                        # holder pid reused by an unrelated process
                        # would falsely block acquisition forever, so
                        # check the cmdline identity; an unreadable
                        # cmdline falls back to liveness alone.
                        if _pid_is_launcher_or_supervisor(holder) is not False:
                            raise Exception(
                                f"An exclusive operation is already running (PID {holder}). "
                                "Refusing to run a second one."
                            )
                        # Pid reused by something else: stale, reclaim.
                # Stale or unreadable lock: remove and retry once.
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
        raise Exception(f"Could not acquire exclusive lock at {self.path}")

    def release(self):
        if not self.acquired:
            return
        try:
            if self.path.exists() and self.path.read_text().strip() == str(os.getpid()):
                self.path.unlink()
        except Exception:
            pass
        self.acquired = False

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False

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
