"""Per-account JSONL trace of one launch: every click decision,
window sighting, placement, and status, with millisecond
timestamps.

The human-readable per-account log (`<name>.log`) dedupes repeated
skip reasons, so it hid the 2026-12-04 live run's 16 s found-to-click
gaps (refused attempts with an unchanged reason never re-logged).
The trace does not dedup: one JSON object per line, one line per
event, appended to `<runtime_dir>/<name>.trace.jsonl` (one file per
account, appended across launches — the `launch` event, with the
game pid, delimits launches inside the file). It is additional to
the human log, never a replacement for it.

Events (all carry `ts`, the wall-clock ISO timestamp with
milliseconds in local time, and `mono`, the monotonic clock, so a
trace line can be correlated with the human log and with the other
events in the same launch):

* launch{pid, normal} — the game process started. `normal` is
  True when the launch omits -shareArchive (a writable, single
  account launch that can patch its own files).
* window_found{wid, geom} — the hunt first sighted the window, and
  where it was (KWin's cascade position, before placement).
* renamed{wid} — the window was renamed to "Guild Wars 2 - <name>".
* placement_applied{target, actual_after} — the stored placement
  was applied: the target from settings.json, and the geometry
  read right after (the move is asynchronous, so the window may
  still be in transit — that itself is worth seeing).
* click_attempt{kind, point, geom, pointer_before, pointer_after,
  coverer, outcome, reason, restore_skipped} — one per invocation
  of the shared click primitive: what xdotool was asked to do, where
  the pointer was before and after, who covered the point (if
  anyone), and whether the click fired ("clicked"), was refused
  ("covered"), or the primitive itself failed ("error"). `point`
  is the INTENDED point — the log's "clicked at (x, y)" has the
  same meaning, and `pointer_after` is what audits it: a pointer
  far from the point after the click means the user's mouse stole
  it.
* click_skipped{kind, reason, pointer_delta} — a click the
  sequence did not make, and why. This is the event the human log
  dedupes, so the trace is the only place every attempt appears:
  a deferral (the user is using the mouse — `pointer_delta` is the
  movement that caused it) or a pre-click refusal (the window
  moved, geometry unreadable — `pointer_delta` null). A covered
  button is NOT recorded here: the primitive already recorded it
  as a click_attempt with outcome "covered".
* user_active{pointer_delta} — the pointer moved since the last
  sample while a click was due; always paired with a click_skipped
  for the deferred click.
* size_transition{from, to} — the window's size changed between
  hunt iterations (login size -> main window size, normally).
* main_window{geom} — the main window was detected; the login
  phase resolved as launched.
* status{outcome, reason} — the login-status file was written
  (exactly once per run).
* gate_released{outcome} — the status write released the queue
  gate; the next account may start. Emitted right after `status`
  because the file write IS the release.
* snapshot{taken, reason?, dat_bytes?, gfx_bytes?} — the teardown
  identity snapshot decision: taken (with the backed-up sizes) or
  skipped/failed with the reason (read-only launch, login outcome,
  unclean exit, or the failure). Emitted in cleanup, before the
  upper is deleted.
* upper_telemetry{game_dir_present, game_dir_bytes,
  game_dir_allocated_bytes, gw2_dat_present, gw2_dat_bytes,
  gw2_dat_allocated_bytes, peak_*} — the game-file subtree size in
  the upper at teardown, measured directly (apparent and allocated
  bytes; allocated far below apparent would prove reflink copy-up).
  Writable launches add peak_* fields from the tripwire's polling.
  The running answer to whether writable launches write the
  archive (copy-up).
* tripwire{phase, ...} — copy-up tripwire events on a writable
  launch: phase "baseline" (measurement before the game starts,
  including a pre-existing upper Gw2.dat — the "holds own game
  copy" state) and phase "tripped" (reason, growth, and the
  baseline/current measurements; the client was killed and the
  base classified behind).

The writer never raises: a failed append (unwritable runtime dir,
a full disk) must not take down a launch. The file is opened
lazily, in append mode, on the first emit — so a writer created
before the runtime dir exists still works once it does.
"""
import json
import time
from datetime import datetime
from pathlib import Path


def _local_iso_ms():
    """Wall-clock ISO timestamp with milliseconds, local time (the
    human log's clock, so the two files correlate)."""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class TraceWriter:
    """Append-only JSONL writer for one account's launch trace."""

    def __init__(self, path):
        # None means "no trace file": emitting is a no-op, never a
        # crash — a caller without a runtime dir passes None.
        self.path = Path(path) if path is not None else None

    def emit(self, event, **fields):
        """Append one event. Never raises."""
        if self.path is None:
            return
        try:
            record = {"ts": _local_iso_ms(),
                      "mono": time.monotonic(),
                      "event": event}
            record.update(fields)
            line = json.dumps(record, default=str) + "\n"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a") as f:
                f.write(line)
        except Exception:
            pass
