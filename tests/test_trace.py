"""TraceWriter: the per-account, per-launch JSONL trace.

One JSON object per line, millisecond wall-clock timestamps plus a
monotonic clock, appended to <runtime_dir>/<name>.trace.jsonl. The
writer never raises — a trace failure must never fail a launch.
"""
import json
from datetime import datetime

from gw2_alt_gui.trace import TraceWriter


def _read(path):
    return [json.loads(line)
            for line in path.read_text().splitlines() if line.strip()]


def test_trace_appends_jsonl_with_ms_timestamps(tmp_path):
    path = tmp_path / "alt1.trace.jsonl"
    tracer = TraceWriter(path)
    tracer.emit("launch", pid=4242)
    tracer.emit("click_attempt", kind="LOG IN", point=[222, 634],
                outcome="clicked")
    events = _read(path)
    assert len(events) == 2
    assert events[0]["event"] == "launch"
    assert events[0]["pid"] == 4242
    assert events[1]["event"] == "click_attempt"
    assert events[1]["kind"] == "LOG IN"
    assert events[1]["point"] == [222, 634]
    for event in events:
        # ISO wall clock with milliseconds, plus a monotonic clock.
        parsed = datetime.fromisoformat(event["ts"])
        assert parsed.microsecond % 1000 == 0
        assert isinstance(event["mono"], float)
    # Monotonic clock does not run backwards.
    assert events[1]["mono"] >= events[0]["mono"]


def test_trace_creates_parent_dirs(tmp_path):
    path = tmp_path / "nested" / "deep" / "alt1.trace.jsonl"
    TraceWriter(path).emit("launch", pid=1)
    assert path.exists()
    assert _read(path)[0]["event"] == "launch"


def test_trace_never_raises_on_unwritable_path(tmp_path):
    # The parent is a regular file, so no directory can be created
    # under it — emitting must swallow the failure, not raise.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    tracer = TraceWriter(blocker / "alt1.trace.jsonl")
    tracer.emit("launch", pid=1)  # no raise
    tracer.emit("status", outcome="failed")  # no raise


def test_trace_never_raises_on_unserializable_fields(tmp_path):
    path = tmp_path / "alt1.trace.jsonl"
    tracer = TraceWriter(path)

    class Unserializable:
        def __str__(self):
            return "some-object"

    tracer.emit("click_attempt", kind="LOG IN", weird=Unserializable())
    assert _read(path)[0]["weird"] == "some-object"


def test_trace_emits_every_skip_without_dedup(tmp_path):
    # The human log dedupes repeated skip lines; the trace records
    # every attempt, so a 16 s stall is visible as a run of skips.
    path = tmp_path / "alt1.trace.jsonl"
    tracer = TraceWriter(path)
    for delta in ([300, 400], [200, 200], [0, 0]):
        tracer.emit("click_skipped", kind="REMIND ME LATER",
                    reason="user is using the mouse",
                    pointer_delta=delta)
    events = _read(path)
    assert len(events) == 3
    assert [e["pointer_delta"] for e in events] == [
        [300, 400], [200, 200], [0, 0]]


def test_trace_none_path_is_a_noop():
    # A caller without a runtime dir passes None: emitting is a
    # no-op, never a crash.
    tracer = TraceWriter(None)
    tracer.emit("launch", pid=1)
