"""Tailing the supervisor's lines out of a per-account log file, for
the GUI event log.

The supervisor runs in its own process and its messages go to the
terminal and to <runtime>/<name>.log — never to the GUI's in-memory
event log, which only the GUI process writes. That left the GUI log
blind to the whole login-click story: it showed "Starting alt" and
"login phase resolved (launched)" with nothing in between, so a
launch that waited dozens of seconds looked like nothing was
happening. The GUI's poll loop (every 2 s) tails each running
account's log file and mirrors just the supervisor's lines into the
event log.

Only supervisor lines are mirrored, matched by their distinctive
prefixes — the file is mostly game/Proton output, and none of that
ever reaches the GUI log:

* "Auto-click ..." / "Auto-clicked ..." — every sequence step
  outcome and failure (LoginSequence).
* "Found game window ..." / "Skipped window ..." /
  "Skipped non-game window ..." — the hunt (supervisor.py).
* "Window placement ..." — drift-correction stops.
* "Warning: xdotool never saw ..." — the Wayland-blind warning.
* "Warning: stored placement ..." — a stored placement that
  collides with another account's (supervisor.py).
* "2FA dismiss ..." — the post-login prompt dismiss.
* "Launch refused ..." — the identity guard refused the launch
  (no verified saved login; supervisor.py).
* "Snapshot saved/failed ..." — the teardown identity snapshot
  outcome (supervisor.py).
* "Upper telemetry ..." — the upper game-dir size at teardown
  (copy-up evidence; supervisor.py).
* "Base behind ..." — the copy-up tripwire stopped a writable
  launch and classified the base install as behind; the line is
  the one Update prompt (supervisor.py).
* "Launch plan ..." — the pure launch-plan state/why for this
  launch (ready / needs-refresh / holds own game copy / blocked),
  logged for the record (the single Launch button chose this
  mode from the same plan).
* "Login classification ..." — archive-behind / ambiguous login
  failure / refresh-failed classification with the [Update] /
  [Refresh login] options; nothing auto-escalates.

The tailer is offset-based: each call returns the new supervisor
lines since `offset` plus the new offset, so the caller mirrors each
line exactly once. A trailing partial line (no newline yet) is held
— the offset does not advance past it — until it completes. A file
smaller than the stored offset was truncated (the supervisor
restarts the log on each launch attempt), so reading restarts from
0. Offsets are byte offsets, computed on the raw bytes, so a
multi-byte character mid-file cannot shift them.
"""
import os

# Supervisor log-line prefixes worth mirroring into the GUI event
# log. Everything else in <name>.log is game/Proton output and is
# never mirrored.
SUPERVISOR_LOG_PREFIXES = (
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
)


def tail_supervisor_log(path, offset):
    """(lines, new_offset): new supervisor lines appended to `path`
    since byte `offset`. Each line is returned without its trailing
    newline, in file order. Only complete lines are returned; a
    trailing partial line is held until its newline arrives. A
    missing or unreadable file returns ([], offset) — the caller
    keeps its offset and retries on the next poll."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], offset
    if size < offset:
        # Truncated (supervisor restarts the log per launch
        # attempt): re-read from the start.
        offset = 0
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    if not data:
        return [], offset
    complete, sep, _partial = data.rpartition(b"\n")
    if not sep:
        # No complete line yet — hold everything.
        return [], offset
    new_offset = offset + len(complete) + 1
    lines = []
    for raw in complete.split(b"\n"):
        line = raw.decode(errors="replace").strip()
        if any(line.startswith(prefix)
               for prefix in SUPERVISOR_LOG_PREFIXES):
            lines.append(line)
    return lines, new_offset
