"""Copy-up tripwire for writable (normal) launches.

A writable launch against a stale base makes the client patch
``Gw2.dat`` inside its overlay; overlayfs copy-up can put a ~94 GB
archive copy in the upper. The tripwire polls the game-file subtree
in BOTH ``upper-<name>`` and ``work-<name>`` while the client runs
and trips on archive growth, bounding the copy to roughly
poll-interval x disk-write-speed and classifying the condition as
"base behind" so the user runs Update instead.

Why both dirs: fuse-overlayfs may build the copy-up in the workdir
and rename it into the upper at the end, in which case watching
only the upper sees nothing until the copy completes. Which staging
location fuse-overlayfs actually uses could not be measured in the
development sandbox (no fuse-overlayfs binary, no /dev/fuse there),
so both are watched regardless — the game subtree in each, plus the
whole work dir total, in case the staging file is anonymous or
outside the mirrored subtree.

Tripwire keys on *divergent* growth: apparent size (st_size) minus
bytes in shared extents (FIEMAP), per file. Live data settled the
reflink question: fuse-overlayfs copy-up on btrfs is a reflink —
the whole ~94 GB archive appears in the upper in well under a
second at zero exclusive allocation (``btrfs filesystem du``
shows it fully shared), yet ``st_blocks`` still reports the full
size, so neither apparent nor allocated bytes can tell a free
reflink copy-up from a real copy. Shared-extent bytes can: a
patch download diverges extents as it writes them, a mere
open/touch copy-up diverges (almost) nothing. Where FIEMAP is
unavailable (tmpfs, ancient fs), shared reads as 0 and divergent
falls back to apparent size — the old conservative behaviour.

Read-only (-shareArchive) launches never poll: the client cannot
write the archive in shared mode, so there is nothing to bound.
"""
import fcntl
import os
import shutil
import stat as stat_module
import struct
from pathlib import Path

# Poll cadence for a writable launch. 0.5 s bounds the copy to
# roughly half a second of disk writes (well under ~1 GB on any
# realistic drive) while the measurement itself — stat-walking the
# small game-file subtree in two dirs — is negligible at this rate,
# including for the whole session: a mid-session archive growth is
# still a patch download, and killing it still protects the disk.
TRIPWIRE_POLL_SECS = 0.5

# Growth budget for everything in the game dir that is not Gw2.dat
# (Gw2-64.exe, bin/, bin64/, patch temp files, logs). Not zero: a
# metadata touch copies the whole file up, and Gw2-64.exe alone is
# ~43 MB, so a zero/small budget would kill a session for a benign
# touch on a current base. 128 MiB tolerates the exe copy-up plus a
# few DLL touches; measured on divergent bytes (see below), a
# reflinked exe copy-up costs ~nothing against this budget. A
# real patch still trips primarily on the archive bucket.
EXE_BIN_BUDGET_BYTES = 128 * 1024 * 1024

# Growth budget for the WHOLE work dir. The game-subtree buckets
# above mirror the prefix path; if fuse-overlayfs stages copy-up
# anonymously or elsewhere in the workdir, only the whole-work
# total sees it. Normal overlay operations stage small files there
# (identity files, cache), so the budget is larger than the
# exe/bin one — still three orders of magnitude below the archive.
WORK_STAGING_BUDGET_BYTES = 512 * 1024 * 1024

# Growth budget for DIVERGENT Gw2.dat bytes in the overlay (apparent
# size minus shared-extent bytes; see the module docstring). Zero
# apparent growth is not required: opening the archive read-write
# copy-ups (reflinks) the whole file on every writable launch,
# up-to-date or not, and a stray small write diverges its extent.
# 512 MiB of real divergent data — a patch actually downloading
# into the throwaway upper — is what trips, bounding the wasted
# download a refused launch leaves behind.
ARCHIVE_DIVERGENT_BUDGET_BYTES = 512 * 1024 * 1024

# Files smaller than this skip the FIEMAP shared-extent scan and
# count fully as divergent (apparent): only a file this large can
# blow a budget by reflink alone, and the scan is per-poll work.
_SHARED_SCAN_MIN_BYTES = 1024 * 1024

# Free-space floor for starting a writable launch. Deliberately
# small (not archive-sized): the tripwire bounds copy-up, so the
# floor only has to cover Local.dat patching, cache, logs, and the
# tripwire's own bound. Below it, a writable launch is refused
# rather than started into a nearly-full disk.
WRITABLE_FREE_SPACE_FLOOR_BYTES = 2 * 1024 * 1024 * 1024

_GAME_SUBTREE = Path("drive_c/Program Files/Guild Wars 2")


class InsufficientDiskError(Exception):
    """Free space is below the writable-launch floor. The launch
    is refused before setup, fail closed."""


def _allocated(stat_result):
    return getattr(stat_result, "st_blocks", 0) * 512


# FIEMAP (Linux): struct fiemap + struct fiemap_extent.
_FIEMAP_IOC = 0xC020660B
_FIEMAP_EXTENT_SHARED = 0x2000
_FIEMAP_HDR = struct.Struct("QQIIII")
_FIEMAP_EXT = struct.Struct("QQQQQIIII")  # logical, phys, len, rsv*2, flags, rsv*3
_FIEMAP_BATCH = 4096
_SHARED_CACHE = {}
_SHARED_CACHE_MAX = 8192


def _shared_bytes(path):
    """Bytes in shared (reflinked) extents of `path`, via FIEMAP.
    0 on any failure (unsupported fs, vanished file): callers treat
    that as fully divergent, the conservative fallback. Batched so
    a fragmented 94 GB archive (tens of thousands of extents) is a
    handful of ioctls, ~0.1 s worst case."""
    total = 0
    start = 0
    try:
        fd = os.open(path, os.O_RDONLY)
    except Exception:
        return 0
    try:
        while True:
            buf = bytearray(_FIEMAP_HDR.size
                            + _FIEMAP_BATCH * _FIEMAP_EXT.size)
            _FIEMAP_HDR.pack_into(buf, 0, start, (1 << 64) - 1 - start,
                                  0, 0, _FIEMAP_BATCH, 0)
            fcntl.ioctl(fd, _FIEMAP_IOC, buf, True)
            _s, _l, _flags, mapped, _count, _r = \
                _FIEMAP_HDR.unpack_from(buf, 0)
            mapped = min(mapped, _FIEMAP_BATCH)
            last_end = start
            for i in range(mapped):
                ext = _FIEMAP_EXT.unpack_from(
                    buf, _FIEMAP_HDR.size + i * _FIEMAP_EXT.size)
                if ext[5] & _FIEMAP_EXTENT_SHARED:
                    total += ext[2]
                last_end = ext[0] + ext[2]
            if mapped < _FIEMAP_BATCH:
                return total
            start = last_end
    except Exception:
        return 0
    finally:
        try:
            os.close(fd)
        except Exception:
            pass


def _divergent_bytes(path, st):
    """Apparent size minus shared-extent bytes for one file: what
    copy-up of this file actually cost in exclusive disk. Small
    and non-regular files skip the scan (counted fully
    divergent). Cached by (path, ino, size, mtime_ns, blocks) —
    a patch write changes mtime and misses; an idle reflinked
    archive hits and costs one stat per poll."""
    size = st.st_size
    if size < _SHARED_SCAN_MIN_BYTES \
            or not stat_module.S_ISREG(st.st_mode):
        return size
    key = (str(path), st.st_ino, size, st.st_mtime_ns, st.st_blocks)
    shared = _SHARED_CACHE.get(key)
    if shared is None:
        shared = _shared_bytes(path)
        if len(_SHARED_CACHE) >= _SHARED_CACHE_MAX:
            _SHARED_CACHE.clear()
        _SHARED_CACHE[key] = shared
    return max(0, size - shared)


def _measure_game_subtree(root):
    """(archive_bytes, archive_allocated, archive_divergent,
    other_bytes, other_allocated, other_divergent) for the game
    dir under one overlay root (upper or work). Never raises:
    missing dirs and vanished files measure as zero. The addons/
    subtree is excluded — the launcher seeds it into the upper
    itself, so its size is not client patch behavior."""
    archive = archive_alloc = archive_div = 0
    other = other_alloc = other_div = 0
    game_dir = Path(root) / _GAME_SUBTREE
    try:
        if not game_dir.is_dir():
            return archive, archive_alloc, archive_div, \
                other, other_alloc, other_div
        for dirpath, dirnames, filenames in os.walk(game_dir):
            rel_dir = Path(dirpath).relative_to(game_dir)
            if rel_dir == Path("."):
                # Never descend into addons/ (launcher-seeded).
                dirnames[:] = [d for d in dirnames
                               if d.lower() != "addons"]
            for fname in filenames:
                fpath = os.path.join(dirpath, fname)
                try:
                    st = os.lstat(fpath)
                except Exception:
                    continue
                if rel_dir == Path(".") and fname.lower() == "gw2.dat":
                    archive += st.st_size
                    archive_alloc += _allocated(st)
                    archive_div += _divergent_bytes(fpath, st)
                else:
                    other += st.st_size
                    other_alloc += _allocated(st)
                    other_div += _divergent_bytes(fpath, st)
    except Exception:
        pass
    return archive, archive_alloc, archive_div, \
        other, other_alloc, other_div


def _measure_tree_total(root):
    """(apparent, allocated, divergent) bytes for a whole
    directory tree. Never raises."""
    total = total_alloc = total_div = 0
    try:
        if not Path(root).is_dir():
            return total, total_alloc, total_div
        for dirpath, _dirnames, filenames in os.walk(root):
            for fname in filenames:
                fpath = os.path.join(dirpath, fname)
                try:
                    st = os.lstat(fpath)
                except Exception:
                    continue
                total += st.st_size
                total_alloc += _allocated(st)
                total_div += _divergent_bytes(fpath, st)
    except Exception:
        pass
    return total, total_alloc, total_div


def measure_overlay_game(upper_dir, work_dir):
    """One tripwire measurement of an account's overlay dirs.

    Flat dict, trace-ready: archive/other apparent+allocated+
    divergent bytes summed over the upper and work game subtrees
    (with the archive split by root, so the log shows where the
    copy appeared), plus the whole-work-dir totals for anonymous
    staging. Never raises.
    """
    up_arch, up_arch_alloc, up_arch_div, \
        up_other, up_other_alloc, up_other_div = \
        _measure_game_subtree(upper_dir)
    wk_arch, wk_arch_alloc, wk_arch_div, \
        wk_other, wk_other_alloc, wk_other_div = \
        _measure_game_subtree(work_dir)
    work_total, work_total_alloc, work_total_div = \
        _measure_tree_total(work_dir)
    return {
        "archive_bytes": up_arch + wk_arch,
        "archive_allocated_bytes": up_arch_alloc + wk_arch_alloc,
        "archive_divergent_bytes": up_arch_div + wk_arch_div,
        "upper_archive_bytes": up_arch,
        "work_archive_bytes": wk_arch,
        "other_bytes": up_other + wk_other,
        "other_allocated_bytes": up_other_alloc + wk_other_alloc,
        "other_divergent_bytes": up_other_div + wk_other_div,
        "work_total_bytes": work_total,
        "work_total_allocated_bytes": work_total_alloc,
        "work_total_divergent_bytes": work_total_div,
    }


class CopyUpTripwire:
    """Baseline-relative copy-up detector for one writable launch.

    The baseline is measured after setup, before the game starts:
    a fresh upper measures ~zero, template-upper/crash-residue game
    files are part of the baseline and do not false-trip, and only
    GROWTH against the baseline counts. A pre-existing upper
    Gw2.dat is the "holds own game copy" state: it is reported
    (baseline_archive_present) and classified by the caller, never
    silently deleted; growth beyond it still trips.

    check() returns None, or a trip dict (reason + baseline/current
    measurements) the first time a budget is exceeded. Peak values
    are tracked on every check for teardown telemetry, tripped or
    not — a clean writable launch leaves evidence of its peak
    upper game-dir size.
    """

    def __init__(self, upper_dir, work_dir,
                 exe_bin_budget=EXE_BIN_BUDGET_BYTES,
                 work_staging_budget=WORK_STAGING_BUDGET_BYTES,
                 archive_divergent_budget=
                 ARCHIVE_DIVERGENT_BUDGET_BYTES):
        self.upper_dir = Path(upper_dir)
        self.work_dir = Path(work_dir)
        self.exe_bin_budget = exe_bin_budget
        self.work_staging_budget = work_staging_budget
        self.archive_divergent_budget = archive_divergent_budget
        self.baseline = measure_overlay_game(upper_dir, work_dir)
        self.peak = dict(self.baseline)
        self.tripped = None

    @property
    def baseline_archive_present(self):
        return self.baseline["archive_bytes"] > 0

    def check(self):
        """Poll once. Returns the trip dict on the first trip,
        None otherwise (including after a trip — one
        classification, not repeated spam). Never raises."""
        if self.tripped is not None:
            return None
        try:
            current = measure_overlay_game(self.upper_dir,
                                           self.work_dir)
        except Exception:
            return None
        for key, value in current.items():
            if value > self.peak.get(key, 0):
                self.peak[key] = value
        reason = None
        archive_growth = (current["archive_bytes"]
                          - self.baseline["archive_bytes"])
        archive_div_growth = (
            current["archive_divergent_bytes"]
            - self.baseline["archive_divergent_bytes"])
        other_growth = (current["other_bytes"]
                        - self.baseline["other_bytes"])
        other_div_growth = (current["other_divergent_bytes"]
                            - self.baseline["other_divergent_bytes"])
        work_growth = (current["work_total_bytes"]
                       - self.baseline["work_total_bytes"])
        work_div_growth = (current["work_total_divergent_bytes"]
                           - self.baseline["work_total_divergent_bytes"])
        # All three budgets are on DIVERGENT bytes: a reflink
        # copy-up (the normal case on btrfs) is apparent growth
        # at ~zero exclusive cost and must not trip; a patch
        # writing real data diverges extents and trips here.
        if archive_div_growth > self.archive_divergent_budget:
            reason = (f"Gw2.dat grew by {archive_div_growth} "
                      f"divergent bytes in the overlay "
                      f"(archive copy-up; {archive_growth} apparent "
                      f"bytes, budget {self.archive_divergent_budget})")
        elif other_div_growth > self.exe_bin_budget:
            reason = (f"game files other than Gw2.dat grew by "
                      f"{other_div_growth} divergent bytes in the "
                      f"overlay (budget {self.exe_bin_budget})")
        elif work_div_growth > self.work_staging_budget:
            reason = (f"overlay work dir grew by {work_div_growth} "
                      f"divergent bytes (staging budget "
                      f"{self.work_staging_budget}; copy-up staging)")
        if reason is None:
            return None
        self.tripped = {
            "reason": reason,
            "archive_growth_bytes": archive_growth,
            "archive_divergent_growth_bytes": archive_div_growth,
            "other_growth_bytes": other_growth,
            "other_divergent_growth_bytes": other_div_growth,
            "work_growth_bytes": work_growth,
            "work_divergent_growth_bytes": work_div_growth,
            "baseline": dict(self.baseline),
            "current": current,
        }
        return self.tripped


def free_space_bytes(path):
    """Free bytes on the filesystem holding `path` (nearest
    existing ancestor when the path itself does not exist yet),
    or None when it cannot be measured. Never raises."""
    try:
        candidate = Path(path)
        while not candidate.exists() and candidate.parent != candidate:
            candidate = candidate.parent
        return shutil.disk_usage(candidate).free
    except Exception:
        return None


def check_writable_free_space(path,
                              floor=WRITABLE_FREE_SPACE_FLOOR_BYTES):
    """Refuse a writable launch start below the free-space floor.
    An unmeasurable filesystem does not refuse (the tripwire is
    the bound; the floor is only a backstop). Raises
    InsufficientDiskError with the numbers named."""
    free = free_space_bytes(path)
    if free is not None and free < floor:
        raise InsufficientDiskError(
            f"Only {free} bytes free on the runtime filesystem, "
            f"below the {floor}-byte floor for a writable launch. "
            "Free up disk space, then launch again. Read-only "
            "launches are unaffected.")
    return free
