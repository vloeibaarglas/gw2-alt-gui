"""The single Launch action: per-account plans -> one batch.

Covers the decision table (ready / needs-refresh / not-set-up /
holds-own-game-copy / blocked / base-behind), the button label and
tooltip, the queue ordering (refresh first), and the fail-closed
paths. No Qt, no processes.
"""
import time
import types

import pytest

from gw2_alt_gui import base_state
from gw2_alt_gui import queue as queue_mod
from gw2_alt_gui.launch_batch import resolve_launch_batch
from gw2_alt_gui.login_status import write_login_status
from gw2_alt_gui.queue import enqueue_batch, prepare_launch_batch
from test_queue import (
    _FakePlanLauncher,
    _drain_worker,
    _enqueue_with_fake_popen,
    _reset_queue_state,
    _wait_until,
)

EPOCH = 3


def _plan(**kw):
    args = dict(backup_verified=True, stamp=EPOCH, epoch=EPOCH)
    args.update(kw)
    return base_state.launch_plan(**args)


class _Launcher:
    """Plans keyed by account name; everything else is the real
    pure planner, so the decision table is the production one."""

    def __init__(self, plans):
        self.plans = plans
        self.seen_state = []

    def launch_plan(self, name, state=None):
        self.seen_state.append(state)
        return self.plans[name]


def _state(**kw):
    return types.SimpleNamespace(
        epoch=EPOCH, base_behind=False, update_in_progress=False, **kw)


def test_mixed_selection_is_sorted_into_modes():
    launcher = _Launcher({
        "ready1": _plan(),
        "stale1": _plan(stamp=EPOCH - 1),
        "unset": _plan(backup_verified=False),
        "residue": _plan(upper_archive_present=True),
        "ready2": _plan(),
        "stale2": _plan(stamp=None),
    })
    batch = resolve_launch_batch(
        launcher, list(launcher.plans), state=_state())
    assert batch.refresh == ["stale1", "stale2"]
    assert batch.read_only == ["ready1", "ready2"]
    assert [n for n, _ in batch.not_set_up] == ["unset"]
    assert [n for n, _ in batch.needs_reset] == ["residue"]
    assert batch.needs_update is None
    # Residue accounts launch after cleanup, so they count.
    assert batch.count == 5
    assert batch.launchable == ["stale1", "stale2", "ready1", "ready2"]


def test_label_names_what_will_happen():
    launcher = _Launcher({
        "a": _plan(), "b": _plan(), "c": _plan(stamp=1),
        "d": _plan(backup_verified=False)})
    batch = resolve_launch_batch(
        launcher, ["a", "b", "c", "d"], state=_state())
    assert batch.label() == (
        "Launch 3 (1 will refresh login first; 1 not set up)")
    assert batch.short_label() == "Launch 3"
    assert batch.hint() == "1 will refresh login first; 1 not set up."
    only_ready = resolve_launch_batch(
        launcher, ["a", "b"], state=_state())
    assert only_ready.label() == "Launch 2"
    assert only_ready.hint() == ""
    nothing = resolve_launch_batch(launcher, [], state=_state())
    assert nothing.label() == "Launch selected"
    only_unset = resolve_launch_batch(launcher, ["d"], state=_state())
    assert only_unset.label() == "Launch selected"


def test_tooltip_has_a_line_per_account_with_why():
    launcher = _Launcher({
        "a": _plan(), "c": _plan(stamp=1),
        "d": _plan(backup_verified=False)})
    batch = resolve_launch_batch(
        launcher, ["a", "c", "d"], active=["a"], state=_state())
    tip = batch.tooltip()
    assert "c: refresh login (writable launch)" in tip
    assert "behind base epoch 3" in tip
    assert "d: not set up" in tip
    assert "a: already running or queued" in tip


def test_active_accounts_are_never_relaunched():
    launcher = _Launcher({"a": _plan(), "b": _plan()})
    batch = resolve_launch_batch(
        launcher, ["a", "b"], active=["a"], state=_state())
    assert batch.already_active == ["a"]
    assert batch.read_only == ["b"]
    assert "a" not in launcher.plans or "a" not in batch.plans


def test_base_behind_requires_update_but_keeps_the_batch_for_resume():
    launcher = _Launcher({
        "ready": _plan(),
        # Plan says refuse (refresh halted while base-behind); the
        # batch still files it as a refresh to resume after Update.
        "stale": _plan(stamp=1, base_behind=True)})
    state = _state()
    state.base_behind = True
    batch = resolve_launch_batch(launcher, ["ready", "stale"],
                                 state=state)
    assert batch.needs_update is not None
    assert "archive" in batch.needs_update
    assert batch.read_only == ["ready"]
    assert batch.refresh == ["stale"]
    assert batch.label() == "Launch 2 (game update needed first)"


def test_blocked_plan_requires_update_with_its_reason():
    launcher = _Launcher({
        "a": _plan(update_in_progress=True),
        "b": _plan(update_in_progress=True)})
    batch = resolve_launch_batch(launcher, ["a", "b"], state=_state())
    assert "earlier update didn't finish" in batch.needs_update
    assert batch.launchable == []


def test_corrupt_state_plans_as_blocked_update_request():
    launcher = _Launcher({"a": _plan(state_corrupt=True)})
    batch = resolve_launch_batch(launcher, ["a"], state=None)
    assert "corrupt" in batch.needs_update


def test_force_refresh_makes_ready_accounts_writable():
    # "Refresh login": an ambiguous read-only failure with a current
    # stamp — the plan alone would pick read-only again.
    launcher = _Launcher({"a": _plan(), "unset": _plan(
        backup_verified=False)})
    batch = resolve_launch_batch(
        launcher, ["a", "unset"], state=_state(), force_refresh=True)
    assert batch.refresh == ["a"]
    assert batch.read_only == []
    # Forcing never bypasses the identity guard.
    assert [n for n, _ in batch.not_set_up] == ["unset"]


# --- prepare_launch_batch / enqueue_batch (queue integration) ---------

class _QueueLauncher(_FakePlanLauncher):
    """Fingerprint/plan stand-in whose stamps come from a dict."""

    def __init__(self, runtime_dir, stamps):
        super().__init__(runtime_dir)
        self.stamps = stamps

    def load_base_state(self):
        return base_state.load_base_state(self.runtime_dir)

    def launch_plan(self, name, state=None):
        return base_state.launch_plan(
            backup_verified=True, stamp=self.stamps[name],
            epoch=state.epoch if state is not None else 1,
            update_in_progress=(
                state.update_in_progress if state is not None
                else False),
            base_behind=(
                state.base_behind if state is not None else False))


def test_prepare_logs_plans_and_skips_running(tmp_path, monkeypatch):
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _QueueLauncher(tmp_path, {"a": None, "b": None})
    monkeypatch.setattr(
        queue_mod, "account_status",
        lambda _l, n: "Running" if n == "a" else "Stopped")
    batch = prepare_launch_batch(launcher, ["a", "b"])
    assert batch.already_active == ["a"]
    assert batch.refresh == ["b"]
    assert any("Launch plan for b: needs-refresh" in e for e in events)


def test_prepare_without_record_writes_nothing(tmp_path, monkeypatch):
    # Labelling the button must not write base-state.json or log.
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    launcher = _QueueLauncher(tmp_path, {"a": None})
    launcher.fingerprint = dict(launcher.fingerprint)
    base_state.load_base_state(tmp_path)  # first-run record exists
    before = (tmp_path / "base-state.json").read_text()
    batch = prepare_launch_batch(launcher, ["a"], record=False)
    assert batch.refresh == ["a"]
    assert events == []
    assert (tmp_path / "base-state.json").read_text() == before


def test_prepare_corrupt_state_fails_closed_as_update_request(
        tmp_path, monkeypatch):
    _reset_queue_state()
    events = []
    monkeypatch.setattr(queue_mod, "log_event", events.append)
    (tmp_path / "base-state.json").write_text("corrupt!")
    batch = prepare_launch_batch(
        _QueueLauncher(tmp_path, {"a": None}), ["a"])
    assert "corrupt" in batch.needs_update.lower()
    assert batch.launchable == []
    assert any("Launch blocked" in e for e in events)


def test_enqueue_batch_starts_refresh_accounts_first(
        tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    launcher = _Launcher({
        "r1": _plan(), "r2": _plan(),
        "s1": _plan(stamp=1), "s2": _plan(stamp=1)})
    batch = resolve_launch_batch(
        launcher, ["r1", "s1", "r2", "s2"], state=_state())
    assert enqueue_batch(batch, 0.05, 4, tmp_path, 30) is True
    try:
        # The worker clears a stale status file just before it
        # spawns, so resolve each gate only once that account runs.
        for i, name in enumerate(("s1", "s2", "r1"), start=1):
            assert _wait_until(lambda: len(procs) == i, timeout=8)
            write_login_status(tmp_path, name, "launched")
        assert _wait_until(lambda: len(procs) == 4, timeout=8)
        order = [(p.cmd[-2] if p.cmd[-1] == "--normal-launch"
                  else p.cmd[-1], "writable"
                  if p.cmd[-1] == "--normal-launch" else "read-only")
                 for p in procs]
        assert order == [("s1", "writable"), ("s2", "writable"),
                         ("r1", "read-only"), ("r2", "read-only")]
    finally:
        _drain_worker(procs)


def test_enqueue_batch_queues_nothing_while_update_needed(
        tmp_path, monkeypatch):
    _reset_queue_state()
    procs = _enqueue_with_fake_popen(monkeypatch)
    launcher = _Launcher({"a": _plan()})
    state = _state()
    state.base_behind = True
    batch = resolve_launch_batch(launcher, ["a"], state=state)
    assert enqueue_batch(batch, 0.05, 4, tmp_path, 30) is False
    time.sleep(0.3)
    assert procs == []
    assert queue_mod._LAUNCH_QUEUE == []
    assert queue_mod.queued_count() == 0


@pytest.mark.parametrize("n", [0, 3])
def test_queued_count_reports_pending(n):
    _reset_queue_state()
    queue_mod._LAUNCH_QUEUE.extend(f"x{i}" for i in range(n))
    try:
        assert queue_mod.queued_count() == n
    finally:
        _reset_queue_state()
