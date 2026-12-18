"""Base-install state: epoch, fingerprint, interrupted-update and
base-behind flags, the pure launch-plan function, and pure failure
classification.

This module is deliberately Qt-free and has no launcher imports.  It
owns ``base-state.json`` in the runtime directory:

    {
      "version": 1,
      "epoch": 1,
      "fingerprint": {
        "archive_name": "Gw2.dat",
        "archive_size": 123,
        "archive_mtime_ns": 456,
        "exe_name": "Gw2-64.exe",
        "exe_size": 789,
        "exe_mtime_ns": 1011
      },
      "update_in_progress": false,
      "update_detail": null,
      "base_behind": false,
      "base_behind_detail": null,
      "updated_at": "..."
    }

The fingerprint is only a hint that the base install changed.  A
false bump costs an unnecessary writable refresh; a missed change
degrades to an ambiguous failure message.  It is never a safety
mechanism: the base flock, interrupted-update flag, identity guard,
and copy-up tripwire provide the safety properties.

Missing state is a first run and is created at an epoch above every
known account stamp supplied by the caller (at least 1), so legacy
epoch-0/unknown stamps plan as needing refresh.  Corrupt state fails
closed: ordinary reads report both safety flags as present, ordinary
writes do not overwrite the evidence, and only a fully successful
Update may replace it.  The two legacy one-flag files from steps 2
and 3 are folded in with OR semantics and removed only after the
merged JSON state is durable.
"""
import datetime
import fcntl
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


BASE_STATE_NAME = "base-state.json"
BASE_STATE_LOCK_NAME = "base-state.lock"
LEGACY_UPDATE_MARKER_NAME = "update_in_progress"
LEGACY_BASE_BEHIND_NAME = "base_behind"
BASE_STATE_VERSION = 1
MAX_EPOCH = 1_000_000_000

_FINGERPRINT_FIELDS = (
    ("archive_name", "archive name"),
    ("archive_size", "Gw2.dat size"),
    ("archive_mtime_ns", "Gw2.dat mtime_ns"),
    ("exe_name", "exe name"),
    ("exe_size", "exe size"),
    ("exe_mtime_ns", "exe mtime_ns"),
)


class BaseStateError(Exception):
    """Base-state could not be read or written safely."""


class CorruptBaseStateError(BaseStateError):
    """base-state.json exists but is not a valid state record.

    This is a fail-closed condition, not a reason to silently start
    again at epoch 1: the file may be the only record that an update
    was interrupted or that writable launches were halted.  A
    successful Update is the remedy and is the only operation allowed
    to replace the corrupt record.
    """


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_epoch(value):
    return _is_int(value) and 1 <= value <= MAX_EPOCH


def _now_iso():
    return datetime.datetime.now().astimezone().isoformat(
        timespec="seconds")


@dataclass
class BaseState:
    epoch: int
    fingerprint: dict | None = None
    update_in_progress: bool = False
    update_detail: str | None = None
    base_behind: bool = False
    base_behind_detail: str | None = None
    updated_at: str | None = None
    version: int = BASE_STATE_VERSION
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        record = dict(self.extra)
        record.update({
            "version": self.version,
            "epoch": self.epoch,
            "fingerprint": self.fingerprint,
            "update_in_progress": self.update_in_progress,
            "update_detail": self.update_detail,
            "base_behind": self.base_behind,
            "base_behind_detail": self.base_behind_detail,
            "updated_at": self.updated_at,
        })
        return record

    def copy(self):
        return BaseState(
            epoch=self.epoch,
            fingerprint=(dict(self.fingerprint)
                         if self.fingerprint is not None else None),
            update_in_progress=self.update_in_progress,
            update_detail=self.update_detail,
            base_behind=self.base_behind,
            base_behind_detail=self.base_behind_detail,
            updated_at=self.updated_at,
            version=self.version,
            extra=dict(self.extra),
        )


@dataclass(frozen=True)
class FingerprintCheck:
    state: BaseState
    created: bool = False
    migrated_legacy: bool = False
    bumped: bool = False
    previous_epoch: int | None = None
    changed_fields: tuple = ()
    recorded_fingerprint: bool = False
    deferred_update_in_progress: bool = False


@dataclass(frozen=True)
class UpdateCompletion:
    state: BaseState
    created: bool = False
    migrated_legacy: bool = False
    bumped: bool = False
    previous_epoch: int | None = None
    changed_fields: tuple = ()
    recorded_fingerprint: bool = False
    cleared_update_in_progress: bool = False
    cleared_base_behind: bool = False
    replaced_corrupt: bool = False


@dataclass(frozen=True)
class LaunchPlan:
    state: str
    mode: str
    why: str
    action: str
    stamp: int | None
    epoch: int | None

    def log_line(self, name):
        return (f"Launch plan for {name}: {self.state} — {self.why} "
                f"Recommended: {self.action}.")


@dataclass(frozen=True)
class FailureClassification:
    classification: str
    message: str
    action: str
    auto_escalate: bool = False


def base_state_path(runtime_dir):
    return Path(runtime_dir) / BASE_STATE_NAME


def legacy_update_marker_path(runtime_dir):
    return Path(runtime_dir) / LEGACY_UPDATE_MARKER_NAME


def legacy_base_behind_path(runtime_dir):
    return Path(runtime_dir) / LEGACY_BASE_BEHIND_NAME


def corrupt_base_state_message(detail=None):
    message = (
        "Base state is corrupt: base-state.json could not be read "
        "as a valid epoch/fingerprint record, so launches and "
        "Configure are blocked fail-closed. Run Update game files "
        "and let it succeed; a successful update replaces the "
        "corrupt state.")
    if detail:
        message += f" ({detail})"
    return message


@contextmanager
def _state_lock(runtime_dir):
    """Serialize base-state transactions across GUI, queue worker,
    supervisors, Configure, and Update.

    This is a short transaction lock only.  Callers that also need
    the base-install flock take that first and this second, giving a
    consistent lock order.  The lock file is never unlinked, for the
    same inode-splitting reason as the base-install lock.
    """
    runtime_dir = Path(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(runtime_dir / BASE_STATE_LOCK_NAME,
                 os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield runtime_dir
    finally:
        try:
            os.close(fd)
        except Exception:
            pass


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write_state(runtime_dir, state):
    """Write base-state.json atomically and durably.

    Temp file in the same directory, fsync, rename, directory fsync.
    A failure before rename leaves the previous state (and any legacy
    flag files) untouched and removes the temp file.
    """
    runtime_dir = Path(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    state.updated_at = _now_iso()
    target = base_state_path(runtime_dir)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".base-state.json.tmp-", dir=runtime_dir)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state.to_dict(), f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise
    _fsync_directory(runtime_dir)
    return target


def _validate_fingerprint(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise CorruptBaseStateError("fingerprint is not an object")
    fingerprint = {}
    for key, _label in _FINGERPRINT_FIELDS:
        if key not in value:
            raise CorruptBaseStateError(
                f"fingerprint is missing {key}")
        fingerprint[key] = value[key]
    for key in ("archive_name", "exe_name"):
        if not isinstance(fingerprint[key], str) \
                or not fingerprint[key]:
            raise CorruptBaseStateError(
                f"fingerprint {key} is not a non-empty string")
    for prefix in ("archive", "exe"):
        size = fingerprint[f"{prefix}_size"]
        mtime = fingerprint[f"{prefix}_mtime_ns"]
        if (size is None) != (mtime is None):
            raise CorruptBaseStateError(
                f"fingerprint {prefix} size/mtime are inconsistent")
        if size is not None and (
                not _is_int(size) or size < 0
                or not _is_int(mtime) or mtime < 0):
            raise CorruptBaseStateError(
                f"fingerprint {prefix} size/mtime are invalid")
    return fingerprint


def _parse_state(raw):
    if not isinstance(raw, dict):
        raise CorruptBaseStateError("state is not an object")
    version = raw.get("version")
    if not _is_int(version) or version != BASE_STATE_VERSION:
        raise CorruptBaseStateError(
            f"unsupported state version {version!r}")
    epoch = raw.get("epoch")
    if not _valid_epoch(epoch):
        raise CorruptBaseStateError(f"invalid epoch {epoch!r}")
    for key in ("update_in_progress", "base_behind"):
        if not isinstance(raw.get(key), bool):
            raise CorruptBaseStateError(f"{key} is not a boolean")
    for key in ("update_detail", "base_behind_detail", "updated_at"):
        if raw.get(key) is not None \
                and not isinstance(raw.get(key), str):
            raise CorruptBaseStateError(f"{key} is not a string/null")
    known = {
        "version", "epoch", "fingerprint", "update_in_progress",
        "update_detail", "base_behind", "base_behind_detail",
        "updated_at",
    }
    return BaseState(
        epoch=epoch,
        fingerprint=_validate_fingerprint(raw.get("fingerprint")),
        update_in_progress=raw["update_in_progress"],
        update_detail=raw.get("update_detail"),
        base_behind=raw["base_behind"],
        base_behind_detail=raw.get("base_behind_detail"),
        updated_at=raw.get("updated_at"),
        version=version,
        extra={k: v for k, v in raw.items() if k not in known},
    )


def _read_state_file(runtime_dir):
    """(state, corrupt_error); state is None when missing/corrupt."""
    path = base_state_path(runtime_dir)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None, None
    except Exception as e:
        return None, CorruptBaseStateError(
            f"could not read {path}: {e}")
    try:
        return _parse_state(json.loads(text)), None
    except CorruptBaseStateError as e:
        return None, e
    except Exception as e:
        return None, CorruptBaseStateError(
            f"could not parse {path}: {e}")


def _read_legacy(runtime_dir):
    result = {}
    for key, path in (
            ("update", legacy_update_marker_path(runtime_dir)),
            ("halt", legacy_base_behind_path(runtime_dir))):
        present = path.exists() or path.is_symlink()
        detail = None
        if present:
            try:
                detail = path.read_text().strip()[:500] or None
            except Exception:
                detail = None
        result[key] = (present, detail)
    return result


def _remove_legacy(runtime_dir):
    """Remove legacy flag files after JSON state is durable.

    Returns True when no legacy file remains.  A removal failure is
    not fatal to the already-durable state: the next load folds the
    legacy flags in again with OR semantics.
    """
    removed_any = False
    remains = False
    for path in (legacy_update_marker_path(runtime_dir),
                 legacy_base_behind_path(runtime_dir)):
        try:
            path.unlink()
            removed_any = True
        except FileNotFoundError:
            pass
        except Exception:
            remains = True
    if removed_any:
        try:
            _fsync_directory(runtime_dir)
        except Exception:
            remains = True
    return not remains


def _merge_legacy(state, legacy):
    changed = False
    update_present, update_detail = legacy["update"]
    halt_present, halt_detail = legacy["halt"]
    if update_present and not state.update_in_progress:
        state.update_in_progress = True
        state.update_detail = update_detail
        changed = True
    elif update_present and state.update_detail is None \
            and update_detail is not None:
        state.update_detail = update_detail
        changed = True
    if halt_present and not state.base_behind:
        state.base_behind = True
        state.base_behind_detail = halt_detail
        changed = True
    elif halt_present and state.base_behind_detail is None \
            and halt_detail is not None:
        state.base_behind_detail = halt_detail
        changed = True
    return changed


def _initial_epoch(minimum_epoch):
    if _valid_epoch(minimum_epoch):
        return minimum_epoch
    return 1


def _load_or_create_locked(runtime_dir, fingerprint=None,
                           minimum_epoch=1):
    """Load/migrate/create under the state lock.

    Returns (state, created, migrated_legacy).  Raises
    CorruptBaseStateError without modifying a corrupt record.
    """
    state, corrupt = _read_state_file(runtime_dir)
    if corrupt is not None:
        raise corrupt
    legacy = _read_legacy(runtime_dir)
    legacy_present = legacy["update"][0] or legacy["halt"][0]
    if state is None:
        state = BaseState(
            epoch=_initial_epoch(minimum_epoch),
            fingerprint=(dict(fingerprint)
                         if fingerprint is not None else None),
            update_in_progress=legacy["update"][0],
            update_detail=legacy["update"][1],
            base_behind=legacy["halt"][0],
            base_behind_detail=legacy["halt"][1],
        )
        _atomic_write_state(runtime_dir, state)
        migrated = legacy_present and _remove_legacy(runtime_dir)
        return state, True, migrated
    changed = _merge_legacy(state, legacy)
    if changed:
        _atomic_write_state(runtime_dir, state)
    migrated = False
    if legacy_present:
        migrated = _remove_legacy(runtime_dir)
    return state, False, migrated


def load_base_state(runtime_dir, minimum_epoch=1):
    """Load base state, migrating legacy flags or creating the
    first-run record.  Raises CorruptBaseStateError for corrupt
    state; callers that must fail closed catch it."""
    with _state_lock(runtime_dir) as runtime:
        state, _created, _migrated = _load_or_create_locked(
            runtime, minimum_epoch=minimum_epoch)
        return state.copy()


def compute_fingerprint(game_dir, exe_name="Gw2-64.exe"):
    """Fingerprint the base game files in `game_dir`.

    Exact fields: archive name, Gw2.dat size and mtime_ns, exe name,
    exe size and mtime_ns.  A missing/unreadable file is represented
    by null size/mtime; appearing or disappearing is therefore a
    fingerprint change.  No file contents are read.
    """
    game_dir = Path(game_dir)
    exe_name = Path(str(exe_name)).name or "Gw2-64.exe"

    def _stat(name):
        try:
            st = (game_dir / name).stat()
        except Exception:
            return None, None
        return st.st_size, st.st_mtime_ns

    archive_size, archive_mtime = _stat("Gw2.dat")
    exe_size, exe_mtime = _stat(exe_name)
    return {
        "archive_name": "Gw2.dat",
        "archive_size": archive_size,
        "archive_mtime_ns": archive_mtime,
        "exe_name": exe_name,
        "exe_size": exe_size,
        "exe_mtime_ns": exe_mtime,
    }


def describe_fingerprint_changes(old, new):
    if old is None:
        return ("fingerprint recorded",)
    changes = []
    for key, label in _FINGERPRINT_FIELDS:
        if old.get(key) != new.get(key):
            changes.append(
                f"{label} {old.get(key)!r} -> {new.get(key)!r}")
    return tuple(changes)


def check_fingerprint(runtime_dir, fingerprint, minimum_epoch=1):
    """Check/record a fingerprint, bumping epoch on change.

    First creation records the fingerprint without an extra bump:
    the initial epoch already sits above legacy stamps.  While an
    interrupted update is flagged the check is deferred — the base
    may be partial, and the successful Update that clears the flag
    records the final fingerprint atomically with the clear.
    """
    fingerprint = _validate_fingerprint(fingerprint)
    if fingerprint is None:
        raise ValueError("fingerprint must not be None")
    with _state_lock(runtime_dir) as runtime:
        state, created, migrated = _load_or_create_locked(
            runtime, fingerprint=fingerprint,
            minimum_epoch=minimum_epoch)
        if created:
            return FingerprintCheck(
                state=state.copy(), created=True,
                migrated_legacy=migrated,
                recorded_fingerprint=True)
        if state.update_in_progress:
            return FingerprintCheck(
                state=state.copy(), migrated_legacy=migrated,
                deferred_update_in_progress=True)
        if state.fingerprint is None:
            state.fingerprint = dict(fingerprint)
            _atomic_write_state(runtime, state)
            return FingerprintCheck(
                state=state.copy(), migrated_legacy=migrated,
                recorded_fingerprint=True)
        changes = describe_fingerprint_changes(
            state.fingerprint, fingerprint)
        if not changes:
            return FingerprintCheck(
                state=state.copy(), migrated_legacy=migrated)
        previous_epoch = state.epoch
        state.epoch = min(MAX_EPOCH, state.epoch + 1)
        state.fingerprint = dict(fingerprint)
        _atomic_write_state(runtime, state)
        return FingerprintCheck(
            state=state.copy(), migrated_legacy=migrated,
            bumped=True, previous_epoch=previous_epoch,
            changed_fields=changes)


def _write_legacy_flag(path, detail):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        f.write(detail + "\n")
        f.flush()
        os.fsync(f.fileno())
    _fsync_directory(path.parent)
    return path


def set_update_in_progress(runtime_dir, detail=None):
    """Set the interrupted-update flag durably before `-image`.

    Returns the path that now carries the flag.  Normally that is
    base-state.json.  If the JSON state is corrupt, the legacy marker
    file is written as a fallback and the corrupt record is left in
    place: both block launches, and the successful Update replaces
    the corrupt record and removes the fallback.
    """
    if detail is None:
        detail = (f"pid={os.getpid()} started={_now_iso()}")
    with _state_lock(runtime_dir) as runtime:
        try:
            state, _created, _migrated = _load_or_create_locked(
                runtime)
        except CorruptBaseStateError:
            return _write_legacy_flag(
                legacy_update_marker_path(runtime), detail)
        state.update_in_progress = True
        state.update_detail = detail
        _atomic_write_state(runtime, state)
        _remove_legacy(runtime)
        return base_state_path(runtime)


def clear_update_in_progress(runtime_dir):
    """Clear only the interrupted-update flag.  Corrupt state is not
    cleared by this ordinary path; successful Update completion is
    the only corrupt-state remedy."""
    with _state_lock(runtime_dir) as runtime:
        state, _created, _migrated = _load_or_create_locked(runtime)
        was_present = state.update_in_progress
        if was_present or state.update_detail is not None:
            state.update_in_progress = False
            state.update_detail = None
            _atomic_write_state(runtime, state)
        _remove_legacy(runtime)
        return was_present


def set_base_behind(runtime_dir, account, detail):
    """Record the tripwire base-behind halt.  Corrupt JSON state gets
    the same legacy-file fallback as the update flag."""
    record = f"account={account} tripped={_now_iso()} detail={detail}"
    with _state_lock(runtime_dir) as runtime:
        try:
            state, _created, _migrated = _load_or_create_locked(
                runtime)
        except CorruptBaseStateError:
            return _write_legacy_flag(
                legacy_base_behind_path(runtime), record)
        state.base_behind = True
        state.base_behind_detail = record
        _atomic_write_state(runtime, state)
        _remove_legacy(runtime)
        return base_state_path(runtime)


def clear_base_behind(runtime_dir):
    """Clear only the base-behind halt; returns whether it was set.
    Corrupt state raises rather than clearing fail-closed state."""
    with _state_lock(runtime_dir) as runtime:
        state, _created, _migrated = _load_or_create_locked(runtime)
        was_present = state.base_behind
        if was_present or state.base_behind_detail is not None:
            state.base_behind = False
            state.base_behind_detail = None
            _atomic_write_state(runtime, state)
        _remove_legacy(runtime)
        return was_present


def _flag_present(runtime_dir, flag):
    try:
        with _state_lock(runtime_dir) as runtime:
            state, corrupt = _read_state_file(runtime)
            if corrupt is not None:
                return True
            legacy = _read_legacy(runtime)
            if state is None and not (
                    legacy["update"][0] or legacy["halt"][0]):
                # Missing state + no legacy flags: not present,
                # and a read must not create first-run state before
                # the startup/enqueue check can initialize the
                # epoch above known account stamps.
                return False
            state, _created, _migrated = _load_or_create_locked(
                runtime)
            return bool(getattr(state, flag))
    except Exception:
        # Corrupt/unreadable/unwritable safety state fails closed.
        return True


def update_in_progress_present(runtime_dir):
    return _flag_present(runtime_dir, "update_in_progress")


def base_behind_present(runtime_dir):
    return _flag_present(runtime_dir, "base_behind")


def base_behind_detail(runtime_dir):
    try:
        with _state_lock(runtime_dir) as runtime:
            state, corrupt = _read_state_file(runtime)
            if corrupt is not None:
                raise corrupt
            legacy = _read_legacy(runtime)
            if state is None and not legacy["halt"][0]:
                return None
            state, _created, _migrated = _load_or_create_locked(
                runtime)
            return state.base_behind_detail
    except CorruptBaseStateError as e:
        return corrupt_base_state_message(str(e))
    except Exception:
        return None


def base_state_corrupt_detail(runtime_dir):
    """Corrupt-state detail, or None when state is missing/valid.
    Does not create or migrate state."""
    _state, corrupt = _read_state_file(Path(runtime_dir))
    return str(corrupt) if corrupt is not None else None


def complete_successful_update(runtime_dir, fingerprint=None,
                               minimum_epoch=1):
    """Atomically finish a successful Update in base state.

    Called only after `-image` and shadow-drop have succeeded.  It
    records the final fingerprint (bumping epoch if it changed),
    clears both safety flags, folds/removes legacy files, and is
    the one operation allowed to replace corrupt state.  If this
    write fails, the flags/corrupt record remain and launches stay
    blocked — the safe outcome.
    """
    if fingerprint is not None:
        fingerprint = _validate_fingerprint(fingerprint)
    with _state_lock(runtime_dir) as runtime:
        state, corrupt = _read_state_file(runtime)
        legacy = _read_legacy(runtime)
        legacy_present = legacy["update"][0] or legacy["halt"][0]
        if corrupt is not None:
            # Preserve the corrupt bytes for diagnosis, best-effort:
            # the update has succeeded, so evidence preservation must
            # not keep launches blocked forever.
            try:
                stamp = datetime.datetime.now().strftime(
                    "%Y%m%d-%H%M%S")
                backup = runtime / (
                    f"{BASE_STATE_NAME}.corrupt-{stamp}")
                n = 0
                while backup.exists():
                    n += 1
                    backup = runtime / (
                        f"{BASE_STATE_NAME}.corrupt-{stamp}-{n}")
                shutil.copyfile(base_state_path(runtime), backup)
            except Exception:
                pass
            state = BaseState(
                epoch=_initial_epoch(minimum_epoch),
                fingerprint=(dict(fingerprint)
                             if fingerprint is not None else None))
            _atomic_write_state(runtime, state)
            migrated = legacy_present and _remove_legacy(runtime)
            return UpdateCompletion(
                state=state.copy(), created=True,
                migrated_legacy=migrated,
                recorded_fingerprint=fingerprint is not None,
                cleared_update_in_progress=True,
                cleared_base_behind=True,
                replaced_corrupt=True)
        if state is None:
            state = BaseState(
                epoch=_initial_epoch(minimum_epoch),
                fingerprint=(dict(fingerprint)
                             if fingerprint is not None else None))
            cleared_update = legacy["update"][0]
            cleared_halt = legacy["halt"][0]
            _atomic_write_state(runtime, state)
            migrated = legacy_present and _remove_legacy(runtime)
            return UpdateCompletion(
                state=state.copy(), created=True,
                migrated_legacy=migrated,
                recorded_fingerprint=fingerprint is not None,
                cleared_update_in_progress=cleared_update,
                cleared_base_behind=cleared_halt)
        _merge_legacy(state, legacy)
        cleared_update = state.update_in_progress
        cleared_halt = state.base_behind
        bumped = False
        previous_epoch = None
        changes = ()
        recorded = False
        if fingerprint is not None:
            if state.fingerprint is None:
                state.fingerprint = dict(fingerprint)
                recorded = True
            else:
                changes = describe_fingerprint_changes(
                    state.fingerprint, fingerprint)
                if changes:
                    previous_epoch = state.epoch
                    state.epoch = min(MAX_EPOCH, state.epoch + 1)
                    state.fingerprint = dict(fingerprint)
                    bumped = True
        state.update_in_progress = False
        state.update_detail = None
        state.base_behind = False
        state.base_behind_detail = None
        _atomic_write_state(runtime, state)
        migrated = legacy_present and _remove_legacy(runtime)
        return UpdateCompletion(
            state=state.copy(), migrated_legacy=migrated,
            bumped=bumped, previous_epoch=previous_epoch,
            changed_fields=changes, recorded_fingerprint=recorded,
            cleared_update_in_progress=cleared_update,
            cleared_base_behind=cleared_halt)


def format_fingerprint_check(result, context="Base state"):
    """Human log lines for a fingerprint check result."""
    state = result.state
    lines = []
    if result.created:
        lines.append(
            f"{context}: initialized base-state.json at epoch "
            f"{state.epoch}. Existing saved logins with an unknown "
            "or older stamp plan as needs-refresh until one "
            "writable refresh snapshots each account.")
    if result.migrated_legacy:
        lines.append(
            f"{context}: folded legacy update/base-behind flag "
            "files into base-state.json.")
    if result.deferred_update_in_progress:
        lines.append(
            f"{context}: fingerprint check deferred at epoch "
            f"{state.epoch} because an update didn't finish; "
            "run Update game files.")
    elif result.bumped:
        lines.append(
            f"{context}: base fingerprint changed "
            f"({'; '.join(result.changed_fields)}); epoch "
            f"{result.previous_epoch} -> {state.epoch}. Accounts "
            f"stamped before {state.epoch} now plan as "
            "needs-refresh.")
    elif result.recorded_fingerprint and not result.created:
        lines.append(
            f"{context}: recorded base fingerprint at epoch "
            f"{state.epoch} (no epoch bump).")
    elif not result.created:
        lines.append(
            f"{context}: base fingerprint unchanged; epoch "
            f"{state.epoch}.")
    return lines


def _normalise_stamp(stamp):
    return stamp if _valid_epoch(stamp) else None


def launch_plan(backup_verified, stamp, epoch,
                upper_archive_present=False,
                update_in_progress=False,
                base_behind=False,
                state_corrupt=False):
    """Pure launch plan from explicit on-disk state values.

    Precedence is fail-closed first:
    corrupt state / interrupted update, then not set up, then holds
    own game copy, then needs-refresh (halted when base-behind), then
    ready.  A base-behind halt does not block a ready read-only plan;
    it blocks the writable refresh a stale account needs.
    """
    stamp = _normalise_stamp(stamp)
    epoch = epoch if _valid_epoch(epoch) else None
    if state_corrupt:
        return LaunchPlan(
            state="blocked", mode="refuse",
            why="base-state.json is corrupt, so epoch and safety "
                "flags cannot be trusted",
            action="run [Update] game files and let it succeed",
            stamp=stamp, epoch=epoch)
    if update_in_progress:
        return LaunchPlan(
            state="blocked", mode="refuse",
            why="an earlier update didn't finish, so the base "
                "install may be incomplete",
            action="run [Update] game files and let it succeed",
            stamp=stamp, epoch=epoch)
    if epoch is None:
        return LaunchPlan(
            state="blocked", mode="refuse",
            why="the base epoch is unknown",
            action="run [Update] game files and let it succeed",
            stamp=stamp, epoch=epoch)
    if not backup_verified:
        return LaunchPlan(
            state="not-set-up", mode="refuse",
            why="the saved login is missing, empty, or unverified",
            action="use [Set up login] (Configure) first",
            stamp=stamp, epoch=epoch)
    if upper_archive_present:
        action = ("run [Update] game files or [Reset] the overlay "
                  "(Clean account)")
        if base_behind:
            action = ("run [Update] game files (it also clears "
                      "the base-behind halt), or [Reset] the "
                      "overlay and then update")
        return LaunchPlan(
            state="holds-own-game-copy", mode="refuse",
            why="the overlay upper already holds its own Gw2.dat "
                "copy (template or crash residue), shadowing the "
                "base archive",
            action=action, stamp=stamp, epoch=epoch)
    if stamp is None or stamp != epoch:
        if stamp is None:
            why = (f"the saved-login stamp is unknown and the base "
                   f"epoch is {epoch}")
        elif stamp < epoch:
            why = (f"the saved login was refreshed at epoch "
                   f"{stamp}, behind base epoch {epoch}")
        else:
            why = (f"the saved-login stamp {stamp} does not match "
                   f"base epoch {epoch} (state may have been "
                   "restored or replaced)")
        if base_behind:
            return LaunchPlan(
                state="needs-refresh", mode="refuse",
                why=why + "; writable refresh is halted because "
                          "the base is behind",
                action="run [Update] game files, then refresh "
                       "the login",
                stamp=stamp, epoch=epoch)
        return LaunchPlan(
            state="needs-refresh", mode="writable-tripwired",
            why=why,
            action="launch writable ([Refresh login]) so the "
                   "client can patch Local.dat, then snapshot it",
            stamp=stamp, epoch=epoch)
    why = f"the saved login was refreshed at current epoch {epoch}"
    if base_behind:
        why += ("; the base-behind halt blocks writable launches "
                "only, not this read-only launch")
    return LaunchPlan(
        state="ready", mode="read-only", why=why,
        action="launch read-only (-shareArchive)",
        stamp=stamp, epoch=epoch)


def classify_failure(outcome, writable=False, stamp=None, epoch=None,
                     tripwire=False, update_failed=False):
    """Pure failure classification.  Never auto-escalates: a network
    or 2FA failure must not cause a second login attempt by itself.
    The message names the user's options instead."""
    stamp = _normalise_stamp(stamp)
    epoch = epoch if _valid_epoch(epoch) else None
    if tripwire or outcome == "base-behind":
        return FailureClassification(
            classification="base-behind",
            message=("base behind: a writable launch started "
                     "patching Gw2.dat in its overlay and was "
                     "stopped; run [Update] game files"),
            action="run [Update] game files")
    if update_failed:
        return FailureClassification(
            classification="update-incomplete",
            message=("update incomplete: the interrupted-update "
                     "flag stays set and launches/Configure remain "
                     "blocked; run [Update] again and let it "
                     "succeed"),
            action="run [Update] game files again")
    if outcome == "launched":
        return FailureClassification(
            classification="launched",
            message="login launched; no failure classification",
            action="none")
    if outcome == "disabled":
        return FailureClassification(
            classification="login-not-verified",
            message=("login not verified: auto-click is off, so "
                     "the login phase was not checked"),
            action="log in manually; use [Refresh login] if the "
                   "plan says needs-refresh")
    if not writable and outcome == "window-never-found":
        return FailureClassification(
            classification="archive-behind",
            message=("archive behind: the read-only client exited "
                     "before a window appeared; run [Update] "
                     "game files, then launch again"),
            action="run [Update] game files")
    if not writable and outcome == "failed":
        if stamp is not None and epoch is not None \
                and stamp == epoch:
            return FailureClassification(
                classification="ambiguous-login-failure",
                message=("ambiguous login failure (stamp current): "
                         "pending patch, 2FA, network, or throttle; "
                         "choose [Update] or [Refresh login]; "
                         "no auto-escalation"),
                action="choose [Update] or [Refresh login]")
        return FailureClassification(
            classification="login-not-refreshed",
            message=("login not refreshed: the saved login is "
                     "behind or has an unknown stamp; choose "
                     "[Refresh login], or [Update] first if the "
                     "base is behind"),
            action="choose [Refresh login] or [Update]")
    if writable and outcome in ("failed", "window-never-found",
                                "exited"):
        return FailureClassification(
            classification="refresh-failed",
            message=("refresh failed: the writable launch did not "
                     "complete login, so the stamp stays behind; "
                     "retry [Refresh login] or run [Update] if "
                     "the base is behind"),
            action="retry [Refresh login] or run [Update]")
    if outcome == "exited":
        return FailureClassification(
            classification="client-exited",
            message=("client exited before login resolved; check "
                     "the account log, then choose [Update] or "
                     "[Refresh login] if it repeats"),
            action="check the log; choose [Update] or "
                   "[Refresh login] if it repeats")
    if outcome in ("clicked", "gave-up"):
        return FailureClassification(
            classification="ambiguous-login-failure",
            message=("ambiguous login failure: choose [Update] "
                     "or [Refresh login]; no auto-escalation"),
            action="choose [Update] or [Refresh login]")
    return FailureClassification(
        classification="launch-error",
        message=("launch error: check the account log/.err; no "
                 "automatic retry or escalation was started"),
        action="check the account log/.err")
