"""Last-launched formatting (tracking.py): relative time + local stamp."""
import datetime

from gw2_alt_gui.tracking import format_last_launched, read_last_launched


def _write_stamp(runtime_dir, name, dt):
    (runtime_dir / f"{name}.launched").write_text(dt.isoformat() + "\n")


def test_never(tmp_path):
    assert format_last_launched(tmp_path, "main") == "Never"
    assert read_last_launched(tmp_path, "main") is None


def test_just_now(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now - datetime.timedelta(seconds=30))
    assert format_last_launched(tmp_path, "main").startswith("just now (")


def test_minutes_hours_days(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "a", now - datetime.timedelta(minutes=5))
    assert format_last_launched(tmp_path, "a").startswith("5 minutes ago (")
    _write_stamp(tmp_path, "b", now - datetime.timedelta(minutes=1))
    assert format_last_launched(tmp_path, "b").startswith("1 minute ago (")
    _write_stamp(tmp_path, "c", now - datetime.timedelta(hours=3))
    assert format_last_launched(tmp_path, "c").startswith("3 hours ago (")
    _write_stamp(tmp_path, "d", now - datetime.timedelta(days=2))
    assert format_last_launched(tmp_path, "d").startswith("2 days ago (")


def test_future_timestamp_reads_just_now(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now + datetime.timedelta(hours=1))
    assert format_last_launched(tmp_path, "main").startswith("just now (")


def test_parenthesised_local_time_format(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    _write_stamp(tmp_path, "main", now - datetime.timedelta(hours=2))
    text = format_last_launched(tmp_path, "main")
    # "... ago (MM/DD/YY, h:MM AM/PM)" — e.g. "2 hours ago (11/30/26, 2:15 PM)"
    stamp = text[text.index("(") + 1 : text.index(")")]
    local = (now - datetime.timedelta(hours=2)).astimezone()
    assert stamp == local.strftime("%m/%d/%y, %I:%M %p").replace(", 0", ", ")
