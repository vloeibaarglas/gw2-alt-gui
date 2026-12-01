"""Window geometry parsing and placement storage (placement.py)."""
from gw2_alt_gui.placement import (
    clear_window_placement,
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
