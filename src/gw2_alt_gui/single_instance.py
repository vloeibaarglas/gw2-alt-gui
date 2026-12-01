"""Single-instance guard: one launcher window per user.

The GUI launcher takes a non-blocking exclusive ``fcntl.flock`` on
``launcher.lock`` in the runtime dir (``GW2_ALT_RUNTIME_DIR``, default
``~/.cache/gw2alts/``) and holds it for the whole process lifetime. A
second copy sees the lock is held and exits instead of opening another
window.

This is deliberately NOT a PID file (see safety.ExclusiveLock, which
is the O_EXCL + PID scheme used for exclusive base-prefix operations):
flock is released by the kernel the moment the holder dies or crashes,
so there is no stale lock to reclaim and no PID-reuse race. The PID
written into the lock file is diagnostics only — never used to judge
staleness.

The lock fd is opened O_CLOEXEC: the launcher spawns long-lived
supervisor child processes, and an inherited fd would keep the lock
alive after the GUI itself died. Qt-free, so it is unit-testable
headlessly.
"""
import fcntl
import os
from pathlib import Path

LOCK_FILE_NAME = "launcher.lock"

# The live lock, if any. Held at module level so the lock survives for
# the process lifetime — if the file object were garbage-collected the
# lock would drop mid-run. Only the GUI path takes it (see __main__).
_ACTIVE_LOCK = None


class SingleInstanceLock:
    """Non-blocking exclusive flock on ``<runtime_dir>/launcher.lock``.

    ``acquire()`` returns True when this process now holds the lock
    (the single instance) and False when another copy already holds
    it. It raises OSError only when the lock file itself cannot be
    set up (unwritable runtime dir, ...); the caller decides what to
    do then — the guard is best-effort, not a reason to refuse to
    launch at all.
    """

    def __init__(self, runtime_dir):
        self.path = Path(runtime_dir) / LOCK_FILE_NAME
        self._fd = None

    @property
    def held(self):
        return self._fd is not None

    def acquire(self):
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        try:
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode())
        except OSError:
            pass  # diagnostics only; the lock itself is what matters
        self._fd = fd
        return True

    def release(self):
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError(
                f"Another copy of the launcher is already running "
                f"(lock file {self.path} is held).")
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def take_single_instance_lock(runtime_dir):
    """Take the single-instance lock and keep it for the process lifetime.

    Returns the lock when this process is the single instance, None
    when another copy already holds it. Raises OSError when the lock
    file cannot be set up (see SingleInstanceLock.acquire).
    """
    global _ACTIVE_LOCK
    lock = SingleInstanceLock(runtime_dir)
    if lock.acquire():
        _ACTIVE_LOCK = lock
        return lock
    return None
