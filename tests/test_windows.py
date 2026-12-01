"""Window activation and grid layout (windows.py).

The fake xdotool emulates the REAL xdotool regex search: the search
pattern is applied with re.search against each window's name, so an
unanchored or substring pattern would match "alt2"/"alt3" too — the
tests below pin the anchored "^Guild Wars 2 - <name>$" behaviour.
"""
import re

import pytest

import gw2_alt_gui.windows as windows
from gw2_alt_gui.windows import activate_window, perform_grid_layout

NAME_TABLE = {
    "111": "Guild Wars 2 - alt",
    "222": "Guild Wars 2 - alt2",
    "333": "Guild Wars 2 - alt3",
}

MONITOR_1080P = [{"x": 0, "y": 0, "width": 1920, "height": 1080}]


def _fake_check_output_cmd(name_table):
    """Emulate `xdotool search --name <regex>`: return the wids whose
    window name matches the pattern, one per line."""

    def fake(cmd, text=True):
        if cmd[:3] == ["xdotool", "search", "--name"]:
            pattern = cmd[3]
            return "\n".join(
                wid for wid, name in name_table.items() if re.search(pattern, name)
            )
        raise AssertionError(f"unexpected check_output_cmd call: {cmd!r}")

    return fake


def _stub(monkeypatch, name_table=None, monitors=None):
    """Patch windows' proc/monitors hooks; return the recorded run_cmd calls."""
    run_calls = []
    monkeypatch.setattr(
        windows, "check_output_cmd", _fake_check_output_cmd(name_table or {})
    )
    monkeypatch.setattr(windows, "run_cmd", lambda cmd: run_calls.append(list(cmd)))
    monkeypatch.setattr(
        windows, "get_monitors", lambda: list(monitors if monitors is not None else MONITOR_1080P)
    )
    return run_calls


def _windowsize_calls(run_calls):
    return [c for c in run_calls if c[:2] == ["xdotool", "windowsize"]]


# Item 1 — anchoring: "alt" must match only wid 111, never 222/333.


def test_activate_window_only_exact_account(monkeypatch):
    run_calls = _stub(monkeypatch, NAME_TABLE)
    activate_window("alt")
    assert run_calls == [["xdotool", "windowactivate", "111"]]


def test_grid_layout_only_exact_account(monkeypatch):
    run_calls = _stub(monkeypatch, NAME_TABLE)
    assert perform_grid_layout(None, 0, ["alt"]) == 1
    wids = {c[2] for c in run_calls if c[1] in ("windowsize", "windowmove")}
    assert wids == {"111"}


# S3 — no running windows for the selected accounts.


def test_grid_layout_no_running_windows(monkeypatch):
    run_calls = _stub(monkeypatch, {})
    assert perform_grid_layout(None, 0, ["alt"]) == (
        "No running game windows found for the selected accounts."
    )
    assert run_calls == []


# S4 — degenerate aspect ratios fall back to 16:9.


@pytest.mark.parametrize("ar_str", ["0:5", "1:0", "inf", "-1", "nan"])
def test_grid_layout_aspect_ratio_fallback(monkeypatch, ar_str):
    run_calls = _stub(monkeypatch, NAME_TABLE)
    assert perform_grid_layout(None, 0, ["alt"], ar_str=ar_str) == 1
    # Cell 1920x1080 at 16:9 fills the cell exactly.
    assert _windowsize_calls(run_calls) == [
        ["xdotool", "windowsize", "111", "1920", "1080"]
    ]


# S4 — a monitor with no usable size is an error, not a crash.


def test_grid_layout_zero_height_monitor(monkeypatch):
    run_calls = _stub(
        monkeypatch, NAME_TABLE, monitors=[{"x": 0, "y": 0, "width": 1920, "height": 0}]
    )
    result = perform_grid_layout(None, 0, ["alt"])
    assert isinstance(result, str)
    assert "no usable size" in result
    assert run_calls == []


# S4 — window sizes are clamped inside the cell for any aspect ratio.


@pytest.mark.parametrize("ar_str", ["21:9", "4:3", "1:1", "16:9", "100:1", "1:100"])
def test_grid_layout_windowsize_clamped_to_cell(monkeypatch, ar_str):
    run_calls = _stub(monkeypatch, NAME_TABLE)
    assert perform_grid_layout(None, 0, ["alt"], ar_str=ar_str) == 1
    sizes = _windowsize_calls(run_calls)
    assert sizes, f"no windowsize call for ar_str={ar_str!r}"
    for call in sizes:
        w, h = int(call[3]), int(call[4])
        assert 1 <= w <= 1920, f"width {w} out of cell for ar_str={ar_str!r}"
        assert 1 <= h <= 1080, f"height {h} out of cell for ar_str={ar_str!r}"
