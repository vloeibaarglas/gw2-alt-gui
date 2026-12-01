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

def format_last_launched(runtime_dir, name):
    """Relative local-time display, e.g. "2 days ago (11/28/26, 3:45 PM)",
    or "Never" when there is no recorded launch. The relative part is
    floored to whole units (25 hours -> "1 day ago"); a future timestamp
    (clock skew) reads "just now", never a negative relative time. The
    parenthetical time is local MM/DD/YY + 12-hour clock, built with %I
    (portable across platforms) with its leading zero stripped."""
    dt = read_last_launched(runtime_dir, name)
    if dt is None:
        return "Never"
    now = datetime.datetime.now(datetime.timezone.utc)
    elapsed = (now - dt).total_seconds()
    if elapsed < 60:
        rel = "just now"
    elif elapsed < 3600:
        n = int(elapsed // 60)
        rel = f"{n} minute{'s' if n != 1 else ''} ago"
    elif elapsed < 86400:
        n = int(elapsed // 3600)
        rel = f"{n} hour{'s' if n != 1 else ''} ago"
    else:
        n = int(elapsed // 86400)
        rel = f"{n} day{'s' if n != 1 else ''} ago"
    local = dt.astimezone()
    # "%m/%d/%y, %I:%M %p" -> "11/28/26, 03:45 PM"; the only ", " in the
    # string precedes the hour, so stripping ", 0" drops %I's leading
    # zero without touching the date ("12:15 AM" is already unpadded).
    stamp = local.strftime("%m/%d/%y, %I:%M %p").replace(", 0", ", ")
    return f"{rel} ({stamp})"
