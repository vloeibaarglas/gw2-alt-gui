"""Last-launched tracking: the supervisor writes one ISO-8601 UTC
timestamp per account (<runtime_dir>/<name>.launched) once the renamed
game window is confirmed alive; the GUI renders it as relative time."""
import datetime
import os
from pathlib import Path

from .safety import validate_account_name


def record_last_launched(runtime_dir, name):
    """Write the UTC timestamp of a confirmed Run launch. Atomic-ish
    (temp file + rename) so a crash cannot leave a half-written file.
    Never raises — a failed write must not break the launch."""
    try:
        validate_account_name(name)
        target = Path(runtime_dir) / f"{name}.launched"
        tmp = Path(str(target) + ".tmp")
        tmp.write_text(datetime.datetime.now(datetime.timezone.utc).isoformat() + "\n")
        os.replace(tmp, target)
    except Exception as e:
        print(f"Warning: could not record launch time for {name}: {e}")

def read_last_launched(runtime_dir, name):
    """Stored launch time as an aware UTC datetime, or None when the
    account has no confirmed Run launch yet (or the file is unreadable)."""
    try:
        validate_account_name(name)
        raw = (Path(runtime_dir) / f"{name}.launched").read_text().strip()
        if not raw:
            return None
        dt = datetime.datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except Exception:
        return None

def _absolute_stamp(dt):
    """Local "MM/DD/YY, h:MM AM/PM" for a stored UTC datetime, built
    with %I (portable across platforms) with its leading zero stripped:
    "%m/%d/%y, %I:%M %p" -> "11/28/26, 03:45 PM"; the only ", " in the
    string precedes the hour, so stripping ", 0" drops %I's leading
    zero without touching the date ("12:15 AM" is already unpadded)."""
    local = dt.astimezone()
    return local.strftime("%m/%d/%y, %I:%M %p").replace(", 0", ", ")


def format_last_launched_absolute(runtime_dir, name):
    """Absolute local launch time, e.g. "11/28/26, 3:45 PM", or None
    when there is no recorded launch. For tooltips — the list cell
    shows the relative time only (see format_last_launched)."""
    dt = read_last_launched(runtime_dir, name)
    if dt is None:
        return None
    return _absolute_stamp(dt)


def format_last_launched(runtime_dir, name):
    """Relative display only, e.g. "2 days ago", or "Never" when there
    is no recorded launch. The relative part is floored to whole units
    (25 hours -> "1 day ago"); a future timestamp (clock skew) reads
    "just now", never a negative relative time. The absolute local time
    lives in format_last_launched_absolute (tooltip), not in the cell,
    so the column stays narrow."""
    dt = read_last_launched(runtime_dir, name)
    if dt is None:
        return "Never"
    now = datetime.datetime.now(datetime.timezone.utc)
    elapsed = (now - dt).total_seconds()
    if elapsed < 60:
        return "just now"
    if elapsed < 3600:
        n = int(elapsed // 60)
        return f"{n} minute{'s' if n != 1 else ''} ago"
    if elapsed < 86400:
        n = int(elapsed // 3600)
        return f"{n} hour{'s' if n != 1 else ''} ago"
    n = int(elapsed // 86400)
    return f"{n} day{'s' if n != 1 else ''} ago"
