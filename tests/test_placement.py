"""Window geometry parsing and placement storage (placement.py)."""
import re

import gw2_alt_gui.placement as placement
from gw2_alt_gui.placement import (
    clear_window_placement,
    find_account_window,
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

