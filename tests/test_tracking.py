"""Last-launched formatting (tracking.py): relative cell text, absolute
tooltip stamp."""
import datetime

from gw2_alt_gui.tracking import (
    format_last_launched,
    format_last_launched_absolute,
    read_last_launched,
)


def _write_stamp(runtime_dir, name, dt):
    (runtime_dir / f"{name}.launched").write_text(dt.isoformat() + "\n")


def test_never(tmp_path):
    assert format_last_launched(tmp_path, "main") == "Never"
    assert format_last_launched_absolute(tmp_path, "main") is None
    assert read_last_launched(tmp_path, "main") is None


def test_just_now(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now - datetime.timedelta(seconds=30))
    assert format_last_launched(tmp_path, "main") == "just now"


def test_minutes_hours_days(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "a", now - datetime.timedelta(minutes=5))
    assert format_last_launched(tmp_path, "a") == "5 minutes ago"
    _write_stamp(tmp_path, "b", now - datetime.timedelta(minutes=1))
    assert format_last_launched(tmp_path, "b") == "1 minute ago"
    _write_stamp(tmp_path, "c", now - datetime.timedelta(hours=3))
    assert format_last_launched(tmp_path, "c") == "3 hours ago"
    _write_stamp(tmp_path, "d", now - datetime.timedelta(days=2))
    assert format_last_launched(tmp_path, "d") == "2 days ago"


def test_future_timestamp_reads_just_now(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now + datetime.timedelta(hours=1))
    assert format_last_launched(tmp_path, "main") == "just now"


def test_cell_has_no_parenthesised_time(tmp_path):
    """The cell is relative-only — the absolute stamp moved to the
    tooltip (format_last_launched_absolute)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now - datetime.timedelta(hours=2))
    assert "(" not in format_last_launched(tmp_path, "main")


def test_absolute_stamp_format(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now - datetime.timedelta(hours=2))
    # "MM/DD/YY, h:MM AM/PM" — e.g. "11/30/26, 2:15 PM"
    local = (now - datetime.timedelta(hours=2)).astimezone()
    assert format_last_launched_absolute(tmp_path, "main") == local.strftime(
        "%m/%d/%y, %I:%M %p"
    ).replace(", 0", ", ")
