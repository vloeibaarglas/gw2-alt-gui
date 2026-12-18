"""The sidebar's single Launch button and the update-then-launch flow.

Drives the real GW2Window headlessly (QT_QPA_PLATFORM=offscreen) with a
real launcher over temp dirs; only the message boxes, the updater and
the queue's spawn step are stubbed. Skipped where PySide6 (or the
system libraries it needs) is unavailable, like the other GUI tests.
"""
import hashlib
import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QMessageBox
except Exception as exc:  # missing PySide6 or libEGL etc.
    pytest.skip(f"PySide6 not usable here: {exc}",
                allow_module_level=True)

from gw2_alt_gui import base_state  # noqa: E402
from gw2_alt_gui import queue as queue_mod  # noqa: E402
from gw2_alt_gui.gui import main_window as mw  # noqa: E402
from gw2_alt_gui.launcher import GW2Launcher  # noqa: E402
from gw2_alt_gui.safety import (  # noqa: E402
    clear_base_behind,
    write_base_behind,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Boxes:
    """Records and answers every QMessageBox the window opens."""

    def __init__(self, answer=QMessageBox.Yes):
        self.answer = answer
        self.calls = []

    def install(self, monkeypatch):
        for kind in ("question", "warning", "information", "critical"):
            monkeypatch.setattr(
                QMessageBox, kind,
                staticmethod(self._make(kind)))

    def _make(self, kind):
        def box(_parent, title, text, *a, **k):
            self.calls.append((kind, title, text))
            return self.answer
        return box

    def titles(self, kind=None):
        return [t for k, t, _ in self.calls if kind in (None, k)]


@pytest.fixture
def env(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    (tmp_path / "prefix").mkdir()
    config = {
        "GW2_BASE_WINEPREFIX": str(tmp_path / "prefix"),
        "GW2_ALT_RUNTIME_DIR": str(tmp_path / "run"),
        "GW2_ALT_DATA_DIR": str(tmp_path / "data"),
        "WINE": "wine",
        "GW2_FLAGS": "",
        "GW2_LAUNCH_DELAY": 0.05,
    }
    monkeypatch.setattr(GW2Launcher, "check_reqs", lambda self: None)
    boxes = _Boxes()
    boxes.install(monkeypatch)
    queue_mod._LAUNCH_QUEUE.clear()
    # Created by the window's launcher at construction.
    (tmp_path / "data").mkdir()
    window = mw.GW2Window(config)
    window.timer.stop()  # polling is driven explicitly
    window._tmp = tmp_path
    yield window, boxes
    window.timer.stop()
    window.close()
    queue_mod._LAUNCH_QUEUE.clear()


def _epoch(window):
    return base_state.load_base_state(window.launcher.runtime_dir).epoch


def _make_account(window, name, stamp="current"):
    """A configured account: backup + a sidecar carrying its stamp."""
    data = window.launcher.data_dir
    blob = f"login-{name}".encode()
    (data / f"{name}.dat").write_bytes(blob)
    if stamp is None:
        return
    epoch = _epoch(window) if stamp == "current" else stamp
    (data / f"{name}.dat.snapshot.json").write_text(json.dumps({
        "sha256": hashlib.sha256(blob).hexdigest(),
        "epoch": epoch}))


def _select(window, *names):
    window.refresh_list()
    window.tree.clearSelection()
    for item in window._items():
        item.setSelected(item.text(0) in names)
    window.update_selection_ui()


def test_sidebar_is_launch_and_configure_only(env):
    window, _ = env
    for gone in ("btn_normal", "btn_update", "btn_clean"):
        assert not hasattr(window, gone), gone
    assert window.btn_run.text() == "Launch selected"
    assert window.btn_configure.text().startswith("Configure")
    # Stop queue is a queue control, not a launch choice: it only
    # appears while launches are pending.
    assert window.btn_stop_queue.isHidden()
    queue_mod._LAUNCH_QUEUE.append("pending")
    try:
        window.update_selection_ui()
        assert not window.btn_stop_queue.isHidden()
    finally:
        queue_mod._LAUNCH_QUEUE.clear()
    window.update_selection_ui()
    assert window.btn_stop_queue.isHidden()


def test_maintenance_actions_live_in_a_menu(env):
    window, _ = env
    menus = {a.text(): a.menu() for a in window.menuBar().actions()}
    items = [a.text() for a in menus["Maintenance"].actions()]
    assert "Update game files…" in items
    assert any(i.startswith("Unmount overlays") for i in items)
    accounts = [a.text() for a in menus["Accounts"].actions()]
    assert "Refresh login (writable launch)" in accounts


def test_label_states_the_plan(env):
    window, _ = env
    _make_account(window, "ready1")
    _make_account(window, "ready2")
    _make_account(window, "stale1", stamp=None)
    window.refresh_list()
    _select(window, "ready1", "ready2", "stale1")
    # The button stays short enough for the sidebar; the plan sits
    # on a wrapped hint line under it.
    assert window.btn_run.text() == "Launch 3"
    assert not window.launch_hint.isHidden()
    assert window.launch_hint.text() == "1 will refresh login first."
    assert window.btn_run.isEnabled()
    assert "stale1: refresh login (writable launch)" \
        in window.btn_run.toolTip()
    _select(window, "ready1", "ready2")
    assert window.btn_run.text() == "Launch 2"
    assert window.launch_hint.isHidden()


def test_launch_picks_each_mode_and_refreshes_first(env, monkeypatch):
    window, boxes = env
    _make_account(window, "ready1")
    _make_account(window, "stale1", stamp=None)
    (window.launcher.data_dir / "unset.dat").write_bytes(b"")
    captured = []
    monkeypatch.setattr(
        mw, "enqueue_batch",
        lambda batch, *a, **k: captured.append(
            (list(batch.refresh), list(batch.read_only))))
    _select(window, "ready1", "stale1", "unset")
    window.do_action("run")
    assert captured == [(["stale1"], ["ready1"])]
    # The unconfigured account is explained, never launched.
    info = [c for c in boxes.calls if c[0] == "information"]
    assert info and "unset" in info[0][2] and "Configure" in info[0][2]


def test_force_refresh_menu_action_launches_writable(env, monkeypatch):
    window, _ = env
    _make_account(window, "ready1")
    captured = []
    monkeypatch.setattr(
        mw, "enqueue_batch",
        lambda batch, *a, **k: captured.append(
            (list(batch.refresh), list(batch.read_only))))
    _select(window, "ready1")
    window.do_action("refresh")
    assert captured == [(["ready1"], [])]


def test_launch_on_stale_base_updates_once_then_resumes(
        env, monkeypatch):
    window, boxes = env
    _make_account(window, "a")
    _make_account(window, "b", stamp=None)
    runtime = window.launcher.runtime_dir
    write_base_behind(runtime, "a", "Gw2.dat grew by 1 bytes")
    captured = []
    monkeypatch.setattr(
        mw, "enqueue_batch",
        lambda batch, *a, **k: captured.append(
            (list(batch.refresh), list(batch.read_only))))
    updates = []

    def fake_update_worker(launcher, maintenance_begun=False):
        assert maintenance_begun is True
        try:
            updates.append("ran")
            clear_base_behind(launcher.runtime_dir)
            return True
        finally:
            queue_mod.end_maintenance()

    monkeypatch.setattr(mw, "update_worker", fake_update_worker)
    _select(window, "a", "b")
    window.do_action("run")

    # One combined confirm: it names the reason and the auto-launch.
    questions = [c for c in boxes.calls if c[0] == "question"]
    assert len(questions) == 1
    assert "updated before launching" in questions[0][2]
    assert "2 selected account(s) will be launched" in questions[0][2]
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    assert updates == ["ran"]
    assert captured == []  # nothing launched against the stale base

    window.poll_status()  # GUI thread consumes the outcome, resumes
    assert captured == [(["b"], ["a"])]


def test_declined_update_launches_nothing(env, monkeypatch):
    window, boxes = env
    boxes.answer = QMessageBox.No
    _make_account(window, "a")
    write_base_behind(window.launcher.runtime_dir, "a", "grew")
    captured = []
    monkeypatch.setattr(
        mw, "enqueue_batch", lambda batch, *a, **k: captured.append(1))
    _select(window, "a")
    window.do_action("run")
    assert captured == []
    assert not queue_mod.is_maintenance_active()


def test_failed_update_warns_and_does_not_resume(env, monkeypatch):
    window, boxes = env
    _make_account(window, "a")
    write_base_behind(window.launcher.runtime_dir, "a", "grew")
    captured = []
    monkeypatch.setattr(
        mw, "enqueue_batch", lambda batch, *a, **k: captured.append(1))

    def failing(launcher, maintenance_begun=False):
        queue_mod.end_maintenance()
        return False

    monkeypatch.setattr(mw, "update_worker", failing)
    _select(window, "a")
    window.do_action("run")
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    window.poll_status()
    assert captured == []
    assert "Update did not finish" in boxes.titles("warning")


def test_tripwire_mid_batch_offers_one_update_prompt(env, monkeypatch):
    window, boxes = env
    _make_account(window, "a", stamp=None)
    monkeypatch.setattr(
        mw, "enqueue_batch", lambda batch, *a, **k: None)
    monkeypatch.setattr(
        mw, "update_worker",
        lambda launcher, maintenance_begun=False:
        (queue_mod.end_maintenance(), False)[1])
    _select(window, "a")
    window.do_action("run")  # normal launch: queued, no prompt
    assert boxes.titles("question") == []
    # The tripwire stops the refresh client: base-behind appears.
    write_base_behind(window.launcher.runtime_dir, "a", "grew")
    window.poll_status()
    assert boxes.titles("question") == ["Confirm update"]
    # Once per halt: later polls stay quiet until it clears.
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    window._update_outcome = None
    window.poll_status()
    assert boxes.titles("question") == ["Confirm update"]


def test_interrupted_update_marker_offers_update_via_launch(
        env, monkeypatch):
    window, boxes = env
    _make_account(window, "a")
    from gw2_alt_gui.safety import write_update_marker
    write_update_marker(window.launcher.runtime_dir)
    monkeypatch.setattr(
        mw, "enqueue_batch", lambda batch, *a, **k: None)
    monkeypatch.setattr(
        mw, "update_worker",
        lambda launcher, maintenance_begun=False:
        (queue_mod.end_maintenance(), False)[1])
    _select(window, "a")
    # Launch stays enabled (its plan asks for the remedy) while
    # Configure, which writes the base, is blocked.
    assert window.btn_run.isEnabled()
    assert not window.btn_configure.isEnabled()
    window.do_action("run")
    assert boxes.titles("question") == ["Confirm update"]
    assert "didn't finish" in boxes.calls[0][2]
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    window._update_outcome = None


def test_leftover_overlay_copy_is_removed_on_confirm(env, monkeypatch):
    window, boxes = env
    _make_account(window, "a")
    removed = []
    monkeypatch.setattr(
        window.launcher, "cleanup_account", removed.append)
    state = {"residue": True}
    real = window.launcher.upper_archive_present
    monkeypatch.setattr(
        window.launcher, "upper_archive_present",
        lambda name: state["residue"] if name == "a" else real(name))
    # Removing the leftover clears the residue condition.
    monkeypatch.setattr(
        window.launcher, "cleanup_account",
        lambda name: (removed.append(name),
                      state.update(residue=False)))
    captured = []
    monkeypatch.setattr(
        mw, "enqueue_batch",
        lambda batch, *a, **k: captured.append(
            (list(batch.refresh), list(batch.read_only))))
    _select(window, "a")
    window.do_action("run")
    assert removed == ["a"]
    assert "Leftover game files" in boxes.titles("question")
    assert captured == [([], ["a"])]


# --- the update loop: Update succeeded, tripwire stops the refresh
# --- client again, same prompt again ----------------------------------

def _run_update_then_resume(window, monkeypatch, boxes, captured):
    """Click Launch on a stale base, accept the Update, let it
    succeed, and let the GUI resume the batch."""
    monkeypatch.setattr(
        mw, "enqueue_batch",
        lambda batch, *a, **k: captured.append(
            (list(batch.refresh), list(batch.read_only))))

    def fake_update_worker(launcher, maintenance_begun=False):
        try:
            clear_base_behind(launcher.runtime_dir)
            return True
        finally:
            queue_mod.end_maintenance()

    monkeypatch.setattr(mw, "update_worker", fake_update_worker)
    window.do_action("run")
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    window.poll_status()  # consume outcome, resume the launch


def test_update_that_does_not_help_does_not_loop(env, monkeypatch):
    window, boxes = env
    _make_account(window, "a", stamp=None)
    runtime = window.launcher.runtime_dir
    write_base_behind(runtime, "a", "Gw2.dat grew by 4096 bytes (upper)")
    captured = []
    _select(window, "a")
    _run_update_then_resume(window, monkeypatch, boxes, captured)
    assert captured == [(["a"], [])]          # resumed once
    assert boxes.titles("question") == ["Confirm update"]

    # The refresh client is stopped by the tripwire AGAIN, right
    # after a successful update.
    write_base_behind(runtime, "a", "Gw2.dat grew by 8192 bytes (upper)")
    window.poll_status()

    # No second Update offer: it just ran and did not help.
    assert boxes.titles("question") == ["Confirm update"]
    warnings = [c for c in boxes.calls if c[0] == "warning"
                and c[1] == "Still behind after update"]
    assert len(warnings) == 1
    # The recorded reason is shown so the cause can be diagnosed, and
    # the way out is named.
    assert "8192 bytes" in warnings[0][2]
    assert "Clear" in warnings[0][2] and "Configure" in warnings[0][2]
    # And it stays quiet on later polls.
    window.poll_status()
    window.poll_status()
    assert len([c for c in boxes.calls
                if c[1] == "Still behind after update"]) == 1


def test_new_user_launch_after_failed_update_offers_update_again(
        env, monkeypatch):
    window, boxes = env
    _make_account(window, "a", stamp=None)
    runtime = window.launcher.runtime_dir
    write_base_behind(runtime, "a", "grew")
    captured = []
    _select(window, "a")
    _run_update_then_resume(window, monkeypatch, boxes, captured)
    write_base_behind(runtime, "a", "grew again")
    window.poll_status()
    assert boxes.titles("question") == ["Confirm update"]
    # The user deliberately clicks Launch again: that is a fresh
    # request, so the Update is offered again (they may know ArenaNet
    # patched twice).
    window.do_action("run")
    assert boxes.titles("question") == ["Confirm update",
                                        "Confirm update"]
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    window._update_outcome = None


def test_first_prompt_shows_the_recorded_reason(env, monkeypatch):
    window, boxes = env
    _make_account(window, "a", stamp=None)
    write_base_behind(window.launcher.runtime_dir, "a",
                      "Gw2-64.exe/bin grew by 999 bytes (upper)")
    monkeypatch.setattr(
        mw, "update_worker",
        lambda launcher, maintenance_begun=False:
        (queue_mod.end_maintenance(), False)[1])
    _select(window, "a")
    window.do_action("run")
    question = [c for c in boxes.calls if c[0] == "question"][0]
    assert "999 bytes" in question[2]
    deadline = time.time() + 5
    while window._update_outcome is None and time.time() < deadline:
        time.sleep(0.02)
    window._update_outcome = None


def test_clear_halt_menu_action_reenables_launches(env):
    window, boxes = env
    runtime = window.launcher.runtime_dir
    write_base_behind(runtime, "a", "grew")
    window.update_selection_ui()
    assert window.act_clear_halt.isEnabled()
    window.act_clear_halt.trigger()
    assert not base_state.base_behind_present(runtime)
    window.update_selection_ui()
    assert not window.act_clear_halt.isEnabled()
