"""supervisor_log (supervisor_log.py): tail the supervisor lines out of
a per-account log file, for the GUI event log.

The per-account <name>.log mixes game/Proton output with supervisor
lines; only the supervisor lines are mirrored, matched by prefix.
Each line is mirrored exactly once: the caller keeps a byte offset,
partial lines are held until their newline arrives, and a file that
shrinks below the offset (the supervisor truncates the log on a new
attempt) is re-read from 0.
"""
from gw2_alt_gui.supervisor_log import (
    SUPERVISOR_LOG_PREFIXES,
    tail_supervisor_log,
)


def test_prefixes_cover_the_supervisor_lines():
    assert set(SUPERVISOR_LOG_PREFIXES) == {
        "Auto-click",
        "Auto-clicked",
        "Found game window",
        "Skipped window",
        "Skipped non-game window",
        "Window placement",
        "Warning: xdotool never saw",
        "Warning: stored placement",
        "2FA dismiss",
        "Launch refused",
        "Snapshot",
        "Upper telemetry",
        "Base behind",
        "Launch plan",
        "Login classification",
    }


def test_prefix_filter_keeps_only_supervisor_lines(tmp_path):
    log = tmp_path / "alt.log"
    log.write_text(
        "Proton: wine: loading...\n"
        "Auto-click LOG IN not yet: window not active\n"
        "some game output\n"
        "Auto-clicked LOG IN at (122, 584)\n"
        "Found game window 12345 (1120x976+0+0)\n"
        "Skipped window 999: not a game process\n"
        "Window placement: renamed to Guild Wars 2 - alt\n"
        "2FA dismiss clicked for alt: clicked at (1060, 590)\n"
        "Warning: xdotool never saw a Guild Wars 2 window for alt\n"
        "Skipped non-game window 777: not a game process\n"
        "Launch plan for alt: needs-refresh — stamp unknown\n"
        "Login classification for alt: ambiguous login failure\n"
    )
    lines, offset = tail_supervisor_log(log, 0)
    assert lines == [
        "Auto-click LOG IN not yet: window not active",
        "Auto-clicked LOG IN at (122, 584)",
        "Found game window 12345 (1120x976+0+0)",
        "Skipped window 999: not a game process",
        "Window placement: renamed to Guild Wars 2 - alt",
        "2FA dismiss clicked for alt: clicked at (1060, 590)",
        "Warning: xdotool never saw a Guild Wars 2 window for alt",
        "Skipped non-game window 777: not a game process",
        "Launch plan for alt: needs-refresh — stamp unknown",
        "Login classification for alt: ambiguous login failure",
    ]
    assert offset == log.stat().st_size


def test_offset_advances_exactly_once(tmp_path):
    log = tmp_path / "alt.log"
    log.write_text("Auto-clicked LOG IN at (122, 584)\n")
    lines, offset = tail_supervisor_log(log, 0)
    assert lines == ["Auto-clicked LOG IN at (122, 584)"]
    lines, offset2 = tail_supervisor_log(log, offset)
    assert lines == []
    assert offset2 == offset


def test_partial_line_held_until_newline(tmp_path):
    log = tmp_path / "alt.log"
    log.write_text("Auto-click LOG IN not yet: window")
    lines, offset = tail_supervisor_log(log, 0)
    assert lines == []
    assert offset == 0
    log.write_text("Auto-click LOG IN not yet: window not active\n")
    lines, offset = tail_supervisor_log(log, offset)
    assert lines == ["Auto-click LOG IN not yet: window not active"]


def test_truncation_re_reads_from_zero(tmp_path):
    log = tmp_path / "alt.log"
    log.write_text("Auto-clicked LOG IN at (122, 584)\n" * 5)
    _, offset = tail_supervisor_log(log, 0)
    # A new launch attempt truncates the log.
    log.write_text("Auto-click LOG IN not yet: retry\n")
    lines, offset = tail_supervisor_log(log, offset)
    assert lines == ["Auto-click LOG IN not yet: retry"]
    assert offset == log.stat().st_size


def test_missing_file_returns_empty(tmp_path):
    lines, offset = tail_supervisor_log(tmp_path / "nope.log", 0)
    assert lines == []
    assert offset == 0


def test_empty_file_returns_empty(tmp_path):
    log = tmp_path / "alt.log"
    log.write_text("")
    assert tail_supervisor_log(log, 0) == ([], 0)
