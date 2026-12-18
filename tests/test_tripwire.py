"""Copy-up tripwire (tripwire.py + safety base-behind state):
measurement buckets, baseline-relative trip conditions, budgets,
free-space floor, and the halt-state lifecycle."""
import os

import pytest

from gw2_alt_gui.safety import (
    base_behind_message,
    base_behind_present,
    clear_base_behind,
    read_base_behind_detail,
    write_base_behind,
)
from gw2_alt_gui.tripwire import (
    ARCHIVE_DIVERGENT_BUDGET_BYTES,
    EXE_BIN_BUDGET_BYTES,
    WORK_STAGING_BUDGET_BYTES,
    WRITABLE_FREE_SPACE_FLOOR_BYTES,
    CopyUpTripwire,
    InsufficientDiskError,
    check_writable_free_space,
    measure_overlay_game,
)

GAME = "drive_c/Program Files/Guild Wars 2"


def _dirs(tmp_path):
    upper = tmp_path / "upper-alt1"
    work = tmp_path / "work-alt1"
    (upper / GAME).mkdir(parents=True)
    (work / GAME).mkdir(parents=True)
    return upper, work


def _write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)


def test_measure_buckets_archive_other_and_work(tmp_path):
    upper, work = _dirs(tmp_path)
    _write(upper / GAME / "Gw2.dat", 1000)
    _write(upper / GAME / "Gw2-64.exe", 100)
    _write(upper / GAME / "bin64" / "a.dll", 10)
    _write(work / GAME / "Gw2.dat", 500)
    _write(work / "staging.tmp", 7)
    # Launcher-seeded addons never count.
    _write(upper / GAME / "addons" / "big.bin", 99999)
    m = measure_overlay_game(upper, work)
    assert m["archive_bytes"] == 1500
    assert m["upper_archive_bytes"] == 1000
    assert m["work_archive_bytes"] == 500
    assert m["other_bytes"] == 110
    assert m["work_total_bytes"] == 507
    # Allocated blocks recorded alongside apparent size.
    assert m["archive_allocated_bytes"] % 512 == 0
    assert m["work_total_allocated_bytes"] % 512 == 0
    # Sub-scan-threshold files count fully as divergent (no
    # FIEMAP scan, shared reads as 0).
    assert m["archive_divergent_bytes"] == 1500
    assert m["other_divergent_bytes"] == 110
    assert m["work_total_divergent_bytes"] == 507


def test_measure_missing_dirs_is_zero_and_never_raises(tmp_path):
    m = measure_overlay_game(tmp_path / "nope", tmp_path / "nada")
    assert m["archive_bytes"] == 0
    assert m["other_bytes"] == 0
    assert m["work_total_bytes"] == 0


def test_trip_on_upper_archive_growth(tmp_path):
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work, archive_divergent_budget=1000)
    assert wire.check() is None
    _write(upper / GAME / "Gw2.dat", 4096)
    trip = wire.check()
    assert trip is not None
    assert "Gw2.dat grew by 4096 divergent bytes" in trip["reason"]
    assert trip["archive_growth_bytes"] == 4096
    assert trip["archive_divergent_growth_bytes"] == 4096
    assert trip["baseline"]["archive_bytes"] == 0
    assert trip["current"]["upper_archive_bytes"] == 4096
    # One classification, not repeated spam.
    assert wire.check() is None


def test_reflinked_archive_copyup_does_not_trip(tmp_path, monkeypatch):
    # The live failure this guards: on btrfs, opening Gw2.dat
    # read-write copy-ups (reflinks) the whole ~94 GB archive
    # into the upper on EVERY writable launch, up-to-date or
    # not — apparent growth is the full file size at ~zero
    # exclusive cost. Simulated by reporting every extent
    # shared: divergent growth stays 0 and nothing trips.
    import gw2_alt_gui.tripwire as tw
    monkeypatch.setattr(tw, "_shared_bytes",
                        lambda path: os.path.getsize(path))
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work)
    _write(upper / GAME / "Gw2.dat", 2 * 1024 * 1024)
    assert wire.check() is None
    assert wire.peak["archive_bytes"] == 2 * 1024 * 1024
    assert wire.peak["archive_divergent_bytes"] == 0


def test_partially_shared_archive_trips_on_divergent_past_budget(
        tmp_path, monkeypatch):
    # Half the archive reflinked (shared), half written fresh
    # (divergent): only the divergent half counts, and it trips
    # past a small budget.
    import gw2_alt_gui.tripwire as tw
    monkeypatch.setattr(tw, "_shared_bytes",
                        lambda path: os.path.getsize(path) // 2)
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work, archive_divergent_budget=1000)
    _write(upper / GAME / "Gw2.dat", 4096 * 1024)
    trip = wire.check()
    assert trip is not None
    assert trip["archive_divergent_growth_bytes"] == 2048 * 1024
    assert trip["archive_growth_bytes"] == 4096 * 1024


def test_trip_on_work_archive_growth(tmp_path):
    # Copy-up staged in the workdir (renamed into the upper only
    # at the end) must trip just the same.
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work, archive_divergent_budget=1000)
    _write(work / GAME / "Gw2.dat", 8192)
    trip = wire.check()
    assert trip is not None
    assert trip["current"]["work_archive_bytes"] == 8192


def test_trip_on_anonymous_work_staging_growth(tmp_path):
    # Staging outside the mirrored subtree: only the whole-work
    # total sees it, beyond its (larger) budget.
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work, work_staging_budget=1000)
    _write(work / "work" / "#12345", 500)
    assert wire.check() is None
    _write(work / "work" / "#12345", 2000)
    trip = wire.check()
    assert trip is not None
    assert "work dir grew" in trip["reason"]


def test_exe_bin_within_budget_does_not_trip_beyond_trips(tmp_path):
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work, exe_bin_budget=1000)
    _write(upper / GAME / "Gw2-64.exe", 1000)
    assert wire.check() is None
    _write(upper / GAME / "bin64" / "a.dll", 1)
    trip = wire.check()
    assert trip is not None
    assert "other than Gw2.dat grew by 1001" in trip["reason"]


def test_preexisting_archive_is_baseline_not_false_trip(tmp_path):
    # Template/crash-residue Gw2.dat at baseline: the "holds own
    # game copy" state. No false trip; growth beyond it trips.
    upper, work = _dirs(tmp_path)
    _write(upper / GAME / "Gw2.dat", 5000)
    wire = CopyUpTripwire(upper, work, archive_divergent_budget=0)
    assert wire.baseline_archive_present is True
    assert wire.check() is None
    _write(upper / GAME / "Gw2.dat", 5001)
    assert wire.check() is not None


def test_peak_tracks_without_tripping(tmp_path):
    upper, work = _dirs(tmp_path)
    wire = CopyUpTripwire(upper, work, exe_bin_budget=100000)
    _write(upper / GAME / "Gw2-64.exe", 5000)
    assert wire.check() is None
    assert wire.peak["other_bytes"] == 5000
    (upper / GAME / "Gw2-64.exe").unlink()
    assert wire.check() is None
    # Peak evidence survives the file going away.
    assert wire.peak["other_bytes"] == 5000


def test_budgets_and_floor_are_sane_constants():
    # Exe budget tolerates a whole Gw2-64.exe copy-up (~43 MB);
    # work staging budget is larger; floor is small, not
    # archive-sized.
    assert EXE_BIN_BUDGET_BYTES > 43 * 1024 * 1024
    assert WORK_STAGING_BUDGET_BYTES > EXE_BIN_BUDGET_BYTES
    assert 0 < ARCHIVE_DIVERGENT_BUDGET_BYTES <= WORK_STAGING_BUDGET_BYTES
    assert 0 < WRITABLE_FREE_SPACE_FLOOR_BYTES <= 4 * 1024 ** 3


def test_free_space_floor_refuses_below_floor(tmp_path, monkeypatch):
    import gw2_alt_gui.tripwire as tw

    class _Usage:
        free = 1024

    monkeypatch.setattr(tw.shutil, "disk_usage",
                        lambda path: _Usage())
    with pytest.raises(InsufficientDiskError, match="floor"):
        check_writable_free_space(tmp_path)


def test_free_space_floor_allows_above_floor(tmp_path, monkeypatch):
    import gw2_alt_gui.tripwire as tw

    class _Usage:
        free = WRITABLE_FREE_SPACE_FLOOR_BYTES + 1

    monkeypatch.setattr(tw.shutil, "disk_usage",
                        lambda path: _Usage())
    assert check_writable_free_space(tmp_path) == _Usage.free


def test_base_behind_state_lifecycle(tmp_path):
    assert not base_behind_present(tmp_path)
    assert read_base_behind_detail(tmp_path) is None
    write_base_behind(tmp_path, "alt1", "Gw2.dat grew by 4096 bytes")
    assert base_behind_present(tmp_path)
    detail = read_base_behind_detail(tmp_path)
    assert "account=alt1" in detail
    assert "Gw2.dat grew" in detail
    assert "Run Update game files" in base_behind_message()
    assert clear_base_behind(tmp_path) is True
    assert not base_behind_present(tmp_path)
    # Clearing when absent is a quiet False (update success path).
    assert clear_base_behind(tmp_path) is False
