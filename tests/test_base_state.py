"""Step 4 base state: epoch/fingerprint, legacy folding, corrupt
handling, pure launch plan, and pure failure classification."""
import json
import os
import threading

import pytest

import gw2_alt_gui.base_state as base_state_mod
from gw2_alt_gui.base_state import (
    CorruptBaseStateError,
    base_behind_present,
    base_state_path,
    check_fingerprint,
    classify_failure,
    clear_base_behind,
    clear_update_in_progress,
    complete_successful_update,
    compute_fingerprint,
    launch_plan,
    load_base_state,
    set_base_behind,
    set_update_in_progress,
    update_in_progress_present,
)


def _fingerprint(**overrides):
    fingerprint = {
        "archive_name": "Gw2.dat",
        "archive_size": 1000,
        "archive_mtime_ns": 111,
        "exe_name": "Gw2-64.exe",
        "exe_size": 100,
        "exe_mtime_ns": 222,
    }
    fingerprint.update(overrides)
    return fingerprint


def _read_state(tmp_path):
    return json.loads(base_state_path(tmp_path).read_text())


# --- creation, fingerprint, epoch -------------------------------------

def test_first_run_creates_state_at_epoch_above_known_stamps(tmp_path):
    result = check_fingerprint(
        tmp_path, _fingerprint(), minimum_epoch=7)
    assert result.created is True
    assert result.bumped is False
    assert result.state.epoch == 7
    assert result.state.fingerprint == _fingerprint()
    assert _read_state(tmp_path)["epoch"] == 7
    assert _read_state(tmp_path)["update_in_progress"] is False
    assert _read_state(tmp_path)["base_behind"] is False


def test_fingerprint_unchanged_no_bump(tmp_path):
    check_fingerprint(tmp_path, _fingerprint())
    result = check_fingerprint(tmp_path, _fingerprint())
    assert result.bumped is False
    assert result.state.epoch == 1
    assert result.changed_fields == ()


@pytest.mark.parametrize("overrides,label", [
    ({"archive_size": 1001}, "Gw2.dat size"),
    ({"archive_mtime_ns": 112}, "Gw2.dat mtime_ns"),
    ({"exe_name": "Gw2.exe"}, "exe name"),
    ({"exe_size": 101}, "exe size"),
    ({"exe_mtime_ns": 223}, "exe mtime_ns"),
    ({"archive_size": None, "archive_mtime_ns": None},
     "Gw2.dat size"),
])
def test_fingerprint_change_bumps_epoch(tmp_path, overrides, label):
    check_fingerprint(tmp_path, _fingerprint())
    result = check_fingerprint(
        tmp_path, _fingerprint(**overrides))
    assert result.bumped is True
    assert result.previous_epoch == 1
    assert result.state.epoch == 2
    assert any(label in field for field in result.changed_fields)
    # Checking the new fingerprint again does not bump again.
    assert check_fingerprint(
        tmp_path, _fingerprint(**overrides)).state.epoch == 2


def test_compute_fingerprint_fields_and_missing_files(tmp_path):
    game_dir = tmp_path / "Guild Wars 2"
    game_dir.mkdir()
    (game_dir / "Gw2.dat").write_bytes(b"x" * 123)
    (game_dir / "Gw2-64.exe").write_bytes(b"y" * 45)
    fingerprint = compute_fingerprint(game_dir, "Gw2-64.exe")
    assert fingerprint["archive_name"] == "Gw2.dat"
    assert fingerprint["archive_size"] == 123
    assert fingerprint["archive_mtime_ns"] == (
        game_dir / "Gw2.dat").stat().st_mtime_ns
    assert fingerprint["exe_name"] == "Gw2-64.exe"
    assert fingerprint["exe_size"] == 45
    assert fingerprint["exe_mtime_ns"] == (
        game_dir / "Gw2-64.exe").stat().st_mtime_ns
    missing = compute_fingerprint(tmp_path / "nope", "Gw2-64.exe")
    assert missing["archive_size"] is None
    assert missing["archive_mtime_ns"] is None
    assert missing["exe_size"] is None
    assert missing["exe_mtime_ns"] is None


def test_external_change_detected_by_later_check(tmp_path):
    # Startup check records the fingerprint; a later queue check
    # after an external (Lutris) change bumps exactly once.
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    archive = game_dir / "Gw2.dat"
    archive.write_bytes(b"x" * 10)
    (game_dir / "Gw2-64.exe").write_bytes(b"y")
    first = check_fingerprint(
        tmp_path, compute_fingerprint(game_dir))
    assert first.state.epoch == 1
    archive.write_bytes(b"x" * 11)
    second = check_fingerprint(
        tmp_path, compute_fingerprint(game_dir))
    assert second.bumped is True
    assert second.state.epoch == 2


def test_fingerprint_check_deferred_while_update_flagged(tmp_path):
    check_fingerprint(tmp_path, _fingerprint())
    set_update_in_progress(tmp_path)
    result = check_fingerprint(
        tmp_path, _fingerprint(archive_size=9999))
    assert result.deferred_update_in_progress is True
    assert result.bumped is False
    assert result.state.epoch == 1
    assert result.state.fingerprint == _fingerprint()


def test_concurrent_fingerprint_checks_bump_once(tmp_path):
    check_fingerprint(tmp_path, _fingerprint())
    results = []

    def _check():
        results.append(check_fingerprint(
            tmp_path, _fingerprint(archive_size=2000)))

    threads = [threading.Thread(target=_check) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert [r.state.epoch for r in results] == [2] * 8
    assert sum(1 for r in results if r.bumped) == 1


# --- legacy folding -----------------------------------------------------

def test_legacy_marker_and_halt_fold_into_json(tmp_path):
    (tmp_path / "update_in_progress").write_text(
        "pid=1 started=then\n")
    (tmp_path / "base_behind").write_text(
        "account=alt tripped=then detail=grew\n")
    state = load_base_state(tmp_path)
    assert state.update_in_progress is True
    assert state.base_behind is True
    assert "pid=1" in state.update_detail
    assert "account=alt" in state.base_behind_detail
    # Legacy files removed only after JSON state is durable.
    assert base_state_path(tmp_path).exists()
    assert not (tmp_path / "update_in_progress").exists()
    assert not (tmp_path / "base_behind").exists()


def test_legacy_flags_or_into_existing_state(tmp_path):
    check_fingerprint(tmp_path, _fingerprint())
    (tmp_path / "base_behind").write_text("account=alt detail=grew\n")
    state = load_base_state(tmp_path)
    assert state.epoch == 1
    assert state.base_behind is True
    assert not (tmp_path / "base_behind").exists()
    assert _read_state(tmp_path)["base_behind"] is True


def test_flag_set_clear_lifecycle_in_json(tmp_path):
    # A read of missing state does not create it: first-run epoch
    # initialization belongs to the fingerprint check, which knows
    # the account stamps.
    assert not update_in_progress_present(tmp_path)
    assert not base_behind_present(tmp_path)
    assert not base_state_path(tmp_path).exists()
    set_update_in_progress(tmp_path, detail="pid=9")
    assert update_in_progress_present(tmp_path)
    assert _read_state(tmp_path)["update_detail"] == "pid=9"
    assert clear_update_in_progress(tmp_path) is True
    assert not update_in_progress_present(tmp_path)
    set_base_behind(tmp_path, "alt", "Gw2.dat grew")
    assert base_behind_present(tmp_path)
    assert clear_base_behind(tmp_path) is True
    assert not base_behind_present(tmp_path)
    assert clear_base_behind(tmp_path) is False
    assert not (tmp_path / "update_in_progress").exists()
    assert not (tmp_path / "base_behind").exists()


# --- atomic writes -------------------------------------------------------

def test_atomic_write_failure_keeps_legacy_and_no_temp(
        tmp_path, monkeypatch):
    (tmp_path / "update_in_progress").write_text("pid=1\n")

    def _boom(src, dst):
        raise OSError("rename failed")

    monkeypatch.setattr(base_state_mod.os, "replace", _boom)
    with pytest.raises(OSError, match="rename failed"):
        load_base_state(tmp_path)
    # Previous/legacy state untouched, temp cleaned up.
    assert (tmp_path / "update_in_progress").exists()
    assert not base_state_path(tmp_path).exists()
    assert list(tmp_path.glob(".base-state.json.tmp-*")) == []


def test_atomic_write_fsyncs_file_and_directory(tmp_path, monkeypatch):
    fsynced = []
    real_fsync = os.fsync

    def _record(fd):
        fsynced.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(base_state_mod.os, "fsync", _record)
    check_fingerprint(tmp_path, _fingerprint())
    # At least the temp file and its directory.
    assert len(fsynced) >= 2
    assert list(tmp_path.glob(".base-state.json.tmp-*")) == []


# --- corrupt state --------------------------------------------------------

@pytest.mark.parametrize("content", [
    "not json",
    "[]",
    '{"version": 99, "epoch": 1, "fingerprint": null,'
    ' "update_in_progress": false, "base_behind": false}',
    '{"version": 1, "epoch": 0, "fingerprint": null,'
    ' "update_in_progress": false, "base_behind": false}',
    '{"version": 1, "epoch": 1, "fingerprint": null,'
    ' "update_in_progress": "yes", "base_behind": false}',
    '{"version": 1, "epoch": 1, "fingerprint": {"x": 1},'
    ' "update_in_progress": false, "base_behind": false}',
])
def test_corrupt_state_fails_closed(tmp_path, content):
    base_state_path(tmp_path).write_text(content)
    assert update_in_progress_present(tmp_path) is True
    assert base_behind_present(tmp_path) is True
    with pytest.raises(CorruptBaseStateError):
        load_base_state(tmp_path)
    with pytest.raises(CorruptBaseStateError):
        check_fingerprint(tmp_path, _fingerprint())
    with pytest.raises(CorruptBaseStateError):
        clear_update_in_progress(tmp_path)
    with pytest.raises(CorruptBaseStateError):
        clear_base_behind(tmp_path)
    # Ordinary paths never overwrite the corrupt evidence.
    assert base_state_path(tmp_path).read_text() == content


def test_corrupt_state_marker_fallback_then_update_replaces(tmp_path):
    base_state_path(tmp_path).write_text("corrupt!")
    # Update sets the legacy marker as fallback before -image.
    path = set_update_in_progress(tmp_path, detail="pid=2")
    assert path == tmp_path / "update_in_progress"
    assert update_in_progress_present(tmp_path)
    assert base_state_path(tmp_path).read_text() == "corrupt!"
    # Only successful-update completion replaces corrupt state.
    completion = complete_successful_update(
        tmp_path, fingerprint=_fingerprint(), minimum_epoch=5)
    assert completion.replaced_corrupt is True
    assert completion.state.epoch == 5
    assert completion.state.update_in_progress is False
    assert completion.state.base_behind is False
    assert not (tmp_path / "update_in_progress").exists()
    assert list(tmp_path.glob("base-state.json.corrupt-*"))
    assert not update_in_progress_present(tmp_path)


def test_successful_update_noop_fingerprint_no_bump(tmp_path):
    check_fingerprint(tmp_path, _fingerprint())
    set_update_in_progress(tmp_path)
    set_base_behind(tmp_path, "alt", "grew")
    completion = complete_successful_update(
        tmp_path, fingerprint=_fingerprint())
    assert completion.bumped is False
    assert completion.state.epoch == 1
    assert completion.cleared_update_in_progress is True
    assert completion.cleared_base_behind is True
    assert not update_in_progress_present(tmp_path)
    assert not base_behind_present(tmp_path)


def test_successful_update_changed_fingerprint_bumps(tmp_path):
    check_fingerprint(tmp_path, _fingerprint())
    set_update_in_progress(tmp_path)
    completion = complete_successful_update(
        tmp_path, fingerprint=_fingerprint(archive_size=2000))
    assert completion.bumped is True
    assert completion.previous_epoch == 1
    assert completion.state.epoch == 2
    assert completion.state.update_in_progress is False


# --- launch plan table -----------------------------------------------------

@pytest.mark.parametrize("kwargs,state,mode,action_part", [
    # Not set up.
    (dict(backup_verified=False, stamp=None, epoch=3),
     "not-set-up", "refuse", "[Set up login]"),
    # Ready.
    (dict(backup_verified=True, stamp=3, epoch=3),
     "ready", "read-only", "read-only"),
    # Needs refresh: stale, unknown, legacy 0, ahead/mismatch.
    (dict(backup_verified=True, stamp=2, epoch=3),
     "needs-refresh", "writable-tripwired", "[Refresh login]"),
    (dict(backup_verified=True, stamp=None, epoch=3),
     "needs-refresh", "writable-tripwired", "[Refresh login]"),
    (dict(backup_verified=True, stamp=0, epoch=1),
     "needs-refresh", "writable-tripwired", "[Refresh login]"),
    (dict(backup_verified=True, stamp=4, epoch=3),
     "needs-refresh", "writable-tripwired", "[Refresh login]"),
    # Holds own game copy.
    (dict(backup_verified=True, stamp=3, epoch=3,
          upper_archive_present=True),
     "holds-own-game-copy", "refuse", "[Update]"),
    # Blocked by interrupted update.
    (dict(backup_verified=True, stamp=3, epoch=3,
          update_in_progress=True),
     "blocked", "refuse", "[Update]"),
    # Corrupt state.
    (dict(backup_verified=True, stamp=3, epoch=3,
          state_corrupt=True),
     "blocked", "refuse", "[Update]"),
])
def test_launch_plan_table(kwargs, state, mode, action_part):
    plan = launch_plan(**kwargs)
    assert plan.state == state
    assert plan.mode == mode
    assert action_part in plan.action
    assert plan.why


def test_launch_plan_precedence_combinations():
    # Marker beats not-set-up and holds-copy (fail closed first).
    plan = launch_plan(
        backup_verified=False, stamp=None, epoch=3,
        upper_archive_present=True, update_in_progress=True)
    assert plan.state == "blocked"
    # Not set up beats holds-copy and halt.
    plan = launch_plan(
        backup_verified=False, stamp=None, epoch=3,
        upper_archive_present=True, base_behind=True)
    assert plan.state == "not-set-up"
    # Holds-copy beats ready stamp; action offers Update or Reset.
    plan = launch_plan(
        backup_verified=True, stamp=3, epoch=3,
        upper_archive_present=True)
    assert plan.state == "holds-own-game-copy"
    assert "[Reset]" in plan.action
    # Halt + needs-refresh: state stays needs-refresh, mode refuses
    # until Update.
    plan = launch_plan(
        backup_verified=True, stamp=2, epoch=3, base_behind=True)
    assert plan.state == "needs-refresh"
    assert plan.mode == "refuse"
    assert "[Update]" in plan.action
    # Halt + ready: read-only still allowed.
    plan = launch_plan(
        backup_verified=True, stamp=3, epoch=3, base_behind=True)
    assert plan.state == "ready"
    assert plan.mode == "read-only"
    assert "writable launches only" in plan.why
    # Holds-copy + halt: Update first (clears halt too).
    plan = launch_plan(
        backup_verified=True, stamp=3, epoch=3,
        upper_archive_present=True, base_behind=True)
    assert plan.state == "holds-own-game-copy"
    assert "base-behind halt" in plan.action


# --- failure classification table -------------------------------------------

@pytest.mark.parametrize("kwargs,classification,parts", [
    (dict(outcome="window-never-found", writable=False,
          stamp=3, epoch=3),
     "archive-behind", ["archive behind", "[Update]"]),
    (dict(outcome="failed", writable=False, stamp=3, epoch=3),
     "ambiguous-login-failure",
     ["pending patch", "2FA", "network", "throttle",
      "[Update]", "[Refresh login]", "no auto-escalation"]),
    (dict(outcome="failed", writable=False, stamp=2, epoch=3),
     "login-not-refreshed", ["[Refresh login]", "[Update]"]),
    (dict(outcome="failed", writable=False, stamp=None, epoch=3),
     "login-not-refreshed", ["unknown stamp"]),
    (dict(outcome="failed", writable=True, stamp=2, epoch=3),
     "refresh-failed", ["stamp stays behind"]),
    (dict(outcome="window-never-found", writable=True,
          stamp=2, epoch=3),
     "refresh-failed", ["[Refresh login]"]),
    (dict(outcome="base-behind", writable=True),
     "base-behind", ["[Update]"]),
    (dict(outcome="error", update_failed=True),
     "update-incomplete", ["flag stays set", "[Update]"]),
    (dict(outcome="exited", writable=False, stamp=3, epoch=3),
     "client-exited", ["[Update]", "[Refresh login]"]),
    (dict(outcome="disabled", writable=False, stamp=3, epoch=3),
     "login-not-verified", ["auto-click is off"]),
    (dict(outcome="launched", writable=False, stamp=3, epoch=3),
     "launched", ["no failure"]),
])
def test_classification_table(kwargs, classification, parts):
    result = classify_failure(**kwargs)
    assert result.classification == classification
    for part in parts:
        assert part in result.message
    # No classification ever auto-escalates into another login.
    assert result.auto_escalate is False
