"""Window geometry parsing and placement storage (placement.py)."""
import re

import gw2_alt_gui.placement as placement
from gw2_alt_gui.placement import (
    clear_window_placement,
    find_account_window,
    find_placement_collisions,
    get_window_placement,
    parse_window_geometry,
    set_window_placement,
)

SAMPLE_XDOTOOL = """Window id: 12345678
  Position: 100,200 (screen: 0)
  Geometry: 960x540
X=100
Y=200
WIDTH=960
HEIGHT=540
SCREEN=0
"""


def test_parse_window_geometry_sample():
    assert parse_window_geometry(SAMPLE_XDOTOOL) == {
        "x": 100,
        "y": 200,
        "width": 960,
        "height": 540,
    }


def test_parse_window_geometry_incomplete():
    assert parse_window_geometry("X=100\nY=200\nWIDTH=960\n") is None
    assert parse_window_geometry("") is None
    assert parse_window_geometry("X=abc\nY=200\nWIDTH=960\nHEIGHT=540\n") is None


def test_placement_round_trip():
    settings = {}
    assert get_window_placement(settings, "main") is None
    set_window_placement(settings, "main", {"x": 0, "y": 0, "width": 960, "height": 540})
    assert get_window_placement(settings, "main") == {
        "x": 0,
        "y": 0,
        "width": 960,
        "height": 540,
    }
    assert clear_window_placement(settings, "main") is True
    assert get_window_placement(settings, "main") is None
    assert clear_window_placement(settings, "main") is False


def test_placement_rejects_bad_shapes():
    assert get_window_placement({"window_placements": {"a": {"x": 0}}}, "a") is None
    bad = {"window_placements": {"a": {"x": 0, "y": 0, "width": 0, "height": 540}}}
    assert get_window_placement(bad, "a") is None
    assert get_window_placement({"window_placements": "nope"}, "a") is None


def test_find_placement_collisions_names_same_slot():
    # Two accounts whose stored placements are the same spot — the
    # 2026-12-04 shared-slot data bug — are named, not silently
    # stacked.
    settings = {"window_placements": {
        "alt1": {"x": 2566, "y": 1028, "width": 1120, "height": 976},
        "alt3": {"x": 2566, "y": 1028, "width": 1120, "height": 976},
        "alt2": {"x": 100, "y": 50, "width": 1120, "height": 976},
    }}
    geom = {"x": 2566, "y": 1028, "width": 1120, "height": 976}
    assert find_placement_collisions(settings, "alt1", geom) == ["alt3"]


def test_find_placement_collisions_within_tolerance():
    # Within 8 px on both axes counts as the same slot (a KWin
    # cascade nudge, not a distinct cell); 9 px out does not.
    settings = {"window_placements": {
        "alt1": {"x": 2566, "y": 1028, "width": 1120, "height": 976},
        "near": {"x": 2574, "y": 1020, "width": 1120, "height": 976},
        "far": {"x": 2575, "y": 1028, "width": 1120, "height": 976},
    }}
    geom = {"x": 2566, "y": 1028, "width": 1120, "height": 976}
    assert find_placement_collisions(settings, "alt1", geom) == ["near"]


def test_find_placement_collisions_ignores_self_and_bad_shapes():
    settings = {"window_placements": {
        "alt1": {"x": 0, "y": 0, "width": 1120, "height": 976},
        "broken": {"x": 0},
        "other": {"x": "nope", "y": 0, "width": 1120, "height": 976},
    }}
    geom = {"x": 0, "y": 0, "width": 1120, "height": 976}
    assert find_placement_collisions(settings, "alt1", geom) == []
    assert find_placement_collisions({}, "alt1", geom) == []
    assert find_placement_collisions({"window_placements": "nope"},
                                     "alt1", geom) == []
    assert find_placement_collisions(settings, "alt1", None) == []


# Item 1 — find_account_window uses the anchored "^Guild Wars 2 - <name>$"
# search, so "alt" must not resolve to the "alt2"/"alt3" windows.


def _stub_xdotool_search(monkeypatch, name_table):
    """Fake xdotool emulating the real regex search: return the wids
    whose window name matches the pattern, one per line."""

    def fake(cmd, text=True):
        assert cmd[:3] == ["xdotool", "search", "--name"], cmd
        pattern = cmd[3]
        return "\n".join(
            wid for wid, name in name_table.items() if re.search(pattern, name)
        )

    monkeypatch.setattr(placement, "check_output_cmd", fake)


def test_find_account_window_exact_match(monkeypatch):
    name_table = {
        "111": "Guild Wars 2 - alt",
        "222": "Guild Wars 2 - alt2",
        "333": "Guild Wars 2 - alt3",
    }
    _stub_xdotool_search(monkeypatch, name_table)
    assert find_account_window("alt") == "111"
    assert find_account_window("alt2") == "222"


def test_find_account_window_missing_is_none(monkeypatch):
    _stub_xdotool_search(
        monkeypatch,
        {
            "111": "Guild Wars 2 - alt",
            "222": "Guild Wars 2 - alt2",
            "333": "Guild Wars 2 - alt3",
        },
    )
    assert find_account_window("missing") is None



# --- PlacementDriftWatcher ---

from gw2_alt_gui.placement import PlacementDriftWatcher

TARGET = {"x": 0, "y": 0, "width": 1120, "height": 976}


class _FakeWindow:
    """A window whose geometry the test moves around; apply() records
    the re-applications."""

    def __init__(self, geom):
        self.geom = dict(geom)
        self.applied = []

    def read(self, wid):
        return dict(self.geom)

    def apply(self, wid, geom):
        self.applied.append(dict(geom))
        self.geom = dict(geom)


def _watcher(fake, now=1000.0, deadline_secs=15):
    return PlacementDriftWatcher("12345", TARGET,
                                 deadline_secs=deadline_secs,
                                 read_geom=fake.read, apply=fake.apply,
                                 now=now)


def test_drift_watcher_done_after_two_holds():
    fake = _FakeWindow(TARGET)
    watcher = _watcher(fake)
    assert watcher.poll(now=1000.0) == "watching"  # first hold
    assert watcher.poll(now=1005.0) == "done"  # second hold
    assert watcher.finished
    assert fake.applied == []  # never drifted, never re-applied


def test_drift_watcher_reapplies_stable_drift_then_holds():
    # The window manager moved the window once and left it there:
    # re-apply the target, then it holds.
    fake = _FakeWindow({"x": 500, "y": 300, "width": 1120, "height": 976})
    watcher = _watcher(fake)
    assert watcher.poll(now=1000.0) == "watching"
    assert fake.applied == [TARGET]
    assert watcher.poll(now=1005.0) == "watching"  # first hold
    assert watcher.poll(now=1010.0) == "done"  # second hold


def test_drift_watcher_reapplies_when_apply_does_not_stick():
    # The re-apply does not stick (the window stays where the WM put
    # it): the next read is the same drifted geometry, so it is
    # stable drift again — re-applied, bounded by the deadline, not
    # mistaken for a user drag.
    drifted = {"x": 500, "y": 300, "width": 1120, "height": 976}
    reads = [dict(drifted), dict(drifted), dict(TARGET), dict(TARGET)]
    applied = []

    def read(wid):
        return dict(reads.pop(0))

    watcher = PlacementDriftWatcher("12345", TARGET, read_geom=read,
                                    apply=lambda w, g: applied.append(dict(g)),
                                    now=1000.0, deadline_secs=30)
    assert watcher.poll(now=1000.0) == "watching"
    assert watcher.poll(now=1005.0) == "watching"
    assert len(applied) == 2
    assert watcher.poll(now=1010.0) == "watching"  # first hold
    assert watcher.poll(now=1015.0) == "done"


def test_drift_watcher_aborts_on_user_drag():
    # First read at target (hold 1); then the window jumps somewhere
    # that is neither the previous reading nor the target: the user
    # dragged it — stop correcting, never fight the user.
    fake = _FakeWindow(TARGET)
    watcher = _watcher(fake)
    assert watcher.poll(now=1000.0) == "watching"
    fake.geom = {"x": 900, "y": 700, "width": 1120, "height": 976}
    assert watcher.poll(now=1005.0) == "aborted"
    assert watcher.finished
    assert fake.applied == []
    # A later poll is a no-op: the abort sticks.
    assert watcher.poll(now=1010.0) == "aborted"


def test_drift_watcher_aborts_when_game_leaves_login_size():
    # The game window resizing out of the login size reads as a jump
    # too: correction stops (the click has resolved by then anyway).
    fake = _FakeWindow(TARGET)
    watcher = _watcher(fake)
    assert watcher.poll(now=1000.0) == "watching"
    fake.geom = {"x": 0, "y": 0, "width": 1920, "height": 1080}
    assert watcher.poll(now=1005.0) == "aborted"


def test_drift_watcher_expires_at_deadline():
    fake = _FakeWindow({"x": 500, "y": 300, "width": 1120, "height": 976})
    watcher = _watcher(fake, deadline_secs=15)
    assert watcher.poll(now=1000.0) == "watching"
    assert watcher.poll(now=1016.0) == "expired"
    assert watcher.finished


def test_drift_watcher_unreadable_geometry_keeps_watching():
    # xdotool failing to read is not drift: keep watching until the
    # deadline (or a readable geometry) instead of aborting.
    reads = [None, dict(TARGET), dict(TARGET)]

    def read(wid):
        return reads.pop(0)

    watcher = PlacementDriftWatcher("12345", TARGET, read_geom=read,
                                    apply=lambda w, g: None, now=1000.0)
    assert watcher.poll(now=1000.0) == "watching"
    assert watcher.poll(now=1005.0) == "watching"
    assert watcher.poll(now=1010.0) == "done"


def test_drift_watcher_small_nudge_reapplies_not_aborts():
    # A few px of window-manager nudging after a drifted reading is
    # within tolerance of the last reading: re-applied as stable
    # drift, not a user drag. (A nudge from exactly the target would
    # count as "at target" — the tolerance is 8 px either way.)
    fake = _FakeWindow({"x": 500, "y": 300, "width": 1120, "height": 976})
    watcher = _watcher(fake)
    assert watcher.poll(now=1000.0) == "watching"  # re-applied
    assert fake.applied == [TARGET]
    fake.geom = {"x": 505, "y": 300, "width": 1120, "height": 976}
    assert watcher.poll(now=1005.0) == "watching"  # re-applied again
    assert fake.applied == [TARGET, TARGET]
