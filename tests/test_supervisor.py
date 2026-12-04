"""Game-vs-patcher window check (supervisor.py): the owning process's
cmdline must name the game exe. No display, no game — the cmdline
parsing is fed fake bytes and the verdict is tested with a stubbed
process-exe lookup."""
import os
import re

import gw2_alt_gui.supervisor as sup
from gw2_alt_gui.supervisor import (
    _cmdline_exe_names,
    _is_game_window,
    _window_process_exes,
    _window_search_pattern,
)


def test_cmdline_exe_names_game():
    # Wine runs the Windows exe as an argument, not argv[0]; the exe
    # is a later field, Unix path.
    raw = (b"/usr/bin/wine\0"
           b"/home/vloblo/.cache/gw2alts/alt/pfx/drive_c/Program Files/"
           b"Guild Wars 2/Gw2-64.exe\0-shareArchive\0")
    assert _cmdline_exe_names(raw) == ["Gw2-64.exe"]


def test_cmdline_exe_names_windows_path():
    raw = b"C:\\Program Files\\Guild Wars 2\\Gw2.exe\0"
    assert _cmdline_exe_names(raw) == ["Gw2.exe"]


def test_cmdline_exe_names_none():
    assert _cmdline_exe_names(b"") == []
    # No .exe anywhere: a wineserver-style cmdline.
    assert _cmdline_exe_names(b"/usr/bin/wineserver\0-p\0") == []
    # Bare exe name with no path at all still counts.
    assert _cmdline_exe_names(b"wine\0Gw2-64.exe\0") == ["Gw2-64.exe"]


def test_window_process_exes_current_process():
    # The pytest process names no .exe: readable, empty result.
    assert _window_process_exes(os.getpid()) == []


def test_window_process_exes_unreadable(monkeypatch):
    def _boom(*args, **kwargs):
        raise FileNotFoundError("no such pid")

    monkeypatch.setattr(sup, "open", _boom, raising=False)
    assert _window_process_exes(999999) is None


def test_is_game_window_match(monkeypatch):
    monkeypatch.setattr(sup, "_window_process_exes",
                        lambda pid: ["Gw2-64.exe"])
    assert _is_game_window("12345", "Gw2-64.exe")


def test_is_game_window_case_insensitive(monkeypatch):
    monkeypatch.setattr(sup, "_window_process_exes",
                        lambda pid: ["gw2-64.exe"])
    assert _is_game_window("12345", "Gw2-64.exe")


def test_is_game_window_patcher(monkeypatch):
    # The patcher is a different wine process (Gw2.exe), not the game.
    monkeypatch.setattr(sup, "_window_process_exes",
                        lambda pid: ["Gw2.exe"])
    assert not _is_game_window("12345", "Gw2-64.exe")


def test_is_game_window_unreadable_cmdline(monkeypatch):
    # Unreadable cmdline — or one naming no .exe — never skips the
    # window: skipping a real game window is the failure we just saw;
    # accepting a patcher is cosmetic (a rename plus a failed match).
    monkeypatch.setattr(sup, "_window_process_exes", lambda pid: None)
    assert _is_game_window("12345", "Gw2-64.exe")
    monkeypatch.setattr(sup, "_window_process_exes", lambda pid: [])
    assert _is_game_window("12345", "Gw2-64.exe")


def test_window_search_pattern_matches_unrenamed():
    assert re.search(_window_search_pattern("alt3"), "Guild Wars 2")


def test_window_search_pattern_matches_own_renamed():
    # The hunt renames the window to "Guild Wars 2 - <name>" on first
    # sighting; a retry must find it again under the new name.
    assert re.search(_window_search_pattern("alt3"), "Guild Wars 2 - alt3")


def test_window_search_pattern_rejects_other_accounts():
    pat = _window_search_pattern("alt3")
    assert not re.search(pat, "Guild Wars 2 - alt")
    assert not re.search(pat, "Guild Wars 2 - alt34")
    assert not re.search(pat, "Guild Wars 2 - alt3 - extra")
    assert not re.search(pat, "Guild Wars 2 - alt2")


def test_window_search_pattern_escapes_name():
    # Names are validated to [A-Za-z0-9_-], but the pattern must not
    # treat a regex character in the name as a pattern operator.
    pat = _window_search_pattern("a.b")
    assert re.search(pat, "Guild Wars 2 - a.b")
    assert not re.search(pat, "Guild Wars 2 - aXb")


# --- supervisor_main retry / .err / no-relaunch marker (S13 + C4) ---
#
# Drive supervisor_main with a stubbed launcher and a fake game
# process whose poll() already reports a nonzero exit: the window
# hunt loop breaks on its first check, so no xdotool, window, or
# sleep is ever needed and the run exits promptly.

import subprocess
from pathlib import Path

from gw2_alt_gui.supervisor import supervisor_main


class _FakeProc:
    """Stand-in for the Wine child: already exited with rc."""

    def __init__(self, pid=123456, rc=1, on_poll=None):
        self.pid = pid
        self._rc = rc
        self._on_poll = on_poll

    def poll(self):
        if self._on_poll is not None:
            self._on_poll()
        return self._rc

    def wait(self, timeout=None):
        return self._rc

    def terminate(self):
        pass

    def kill(self):
        pass


class _FakeLauncher:
    """Stand-in for GW2Launcher: setup/cleanup are no-ops, the
    runtime dir is the test tmp dir."""

    def __init__(self, config):
        self.runtime_dir = Path(config["GW2_ALT_RUNTIME_DIR"])
        self.wine_cmd = "wine"
        self.game_exe = "Gw2-64.exe"
        self.flags = []
        self.memory_limit_cmd = []
        self.login_click_retry_secs = 10
        self.auto_click_login = False

    def check_reqs(self):
        pass

    def setup_dirs(self):
        pass

    def setup_account(self, name):
        pass

    def game_env(self, prefix):
        return {}

    def cleanup_account(self, name):
        pass


def _supervisor_config(tmp_path):
    return {
        "GW2_BASE_WINEPREFIX": str(tmp_path / "prefix"),
        "GW2_ALT_RUNTIME_DIR": str(tmp_path),
        "GW2_ALT_DATA_DIR": str(tmp_path / "data"),
        "WINE": "wine",
        "GW2_FLAGS": [],
    }


def _run_supervisor(monkeypatch, tmp_path, name="alt1", on_poll=None):
    """Run supervisor_main against the fakes; return (rc, popen_calls)."""
    popen_calls = []

    def _fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        return _FakeProc(on_poll=on_poll)

    monkeypatch.setattr(sup, "GW2Launcher",
                        lambda config: _FakeLauncher(config))
    monkeypatch.setattr(sup, "popen_cmd", _fake_popen)
    monkeypatch.setattr(sup, "run_cmd", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sup, "check_output_cmd",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, ["xdotool"])))
    rc = supervisor_main(name, _supervisor_config(tmp_path))
    return rc, popen_calls


def test_supervisor_retries_once_then_writes_err(tmp_path, monkeypatch):
    # Both launch attempts exit nonzero (rc 1): supervisor_main
    # retries once, then returns 1 and writes <name>.err.
    rc, popen_calls = _run_supervisor(monkeypatch, tmp_path)
    assert rc == 1
    assert len(popen_calls) == 2
    err = tmp_path / "alt1.err"
    assert err.exists()
    assert "Game exited with code 1" in err.read_text()


def test_supervisor_no_relaunch_marker_suppresses_retry(
        tmp_path, monkeypatch):
    # C4: a .no-relaunch marker appearing after the first attempt's
    # nonzero exit (here: created by the fake proc's first poll, i.e.
    # between launch and the exit check) suppresses the relaunch —
    # the game is launched exactly once. The marker is created only
    # on the first poll: cleanup() polls the proc again in its
    # finally, and must not recreate it.
    name = "alt1"
    marker = tmp_path / f"{name}.no-relaunch"
    created = []

    def _on_poll():
        if not created:
            created.append(True)
            marker.write_text("")

    rc, popen_calls = _run_supervisor(
        monkeypatch, tmp_path, name=name, on_poll=_on_poll)
    assert rc == 1
    assert len(popen_calls) == 1
    assert created == [True]
    # The supervisor consumes the marker when it sees it.
    assert not marker.exists()
    err = tmp_path / "alt1.err"
    assert err.exists()
    assert "Game exited with code 1" in err.read_text()


# --- readiness gate: login-status file + launch-behind ---
#
# Drive supervisor_main with a fake game process whose window IS
# found (stubbed xdotool), so the rename / placement / click /
# status paths run. HUNT_POLL_SECS is 0 in these tests so the 5 s
# hunt loop runs instantly.


class _FakeProcDelayed(_FakeProc):
    """A game process that stays alive for `polls_before_exit`
    poll() calls, then reports `rc`."""

    def __init__(self, pid=123456, rc=1, polls_before_exit=0):
        super().__init__(pid=pid, rc=rc)
        self._polls = 0
        self._polls_before_exit = polls_before_exit

    def poll(self):
        self._polls += 1
        if self._polls <= self._polls_before_exit:
            return None
        return self._rc


class _FakeWatcher:
    """Stand-in for PlacementDriftWatcher: records construction and
    polls, always stays watching."""

    instances = []

    def __init__(self, wid, target, **kwargs):
        self.wid = wid
        self.target = dict(target)
        self.polls = 0
        _FakeWatcher.instances.append(self)

    def poll(self, now=None):
        self.polls += 1
        return "watching"


def _click_stub(behavior):
    """Fake maybe_click_login. `behavior` is "clicked" (mark done),
    "gave-up" (mark done + gave up), "attempt-only" (record the
    attempt, resolve nothing), or "none" (do nothing). Records calls
    on the function object."""
    calls = []

    def fake(state, wid, name, now, log=print, spacing_dir=None,
             spacing_secs=None):
        calls.append((wid, name))
        if behavior == "clicked":
            state.mark_clicked()
        elif behavior == "gave-up":
            state.gave_up = True
            state.done = True
        elif behavior == "attempt-only":
            state.note_attempt(now)

    fake.calls = calls
    return fake


def _run_supervisor_with_window(monkeypatch, tmp_path, name="alt1",
                                auto_click=True, click_behavior="clicked",
                                polls_before_exit=2,
                                placement_applied=True,
                                setup_raises=False):
    """Run supervisor_main with a found window. Returns (rc, calls)
    where calls records run_cmd invocations and maybe_click_login
    calls; the status file is left in tmp_path for assertion."""
    _FakeWatcher.instances.clear()
    run_calls = []
    popen_calls = []

    def _fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        return _FakeProcDelayed(polls_before_exit=polls_before_exit)

    def _fake_check_output(cmd, **kwargs):
        # Any xdotool search finds window 12345; its pid is the
        # fake game pid, so the ancestry check reaches the target
        # immediately. /proc reads for that pid fail (no such pid),
        # which the supervisor treats as "accept the window".
        if cmd[1] == "search":
            return "12345\n"
        if cmd[1] == "getwindowpid":
            return "123456\n"
        raise AssertionError(f"unexpected xdotool call: {cmd}")

    class _Launcher(_FakeLauncher):
        def __init__(self, config):
            super().__init__(config)
            self.auto_click_login = auto_click

        def setup_account(self, n):
            if setup_raises:
                raise Exception("overlay mount failed")

    click_stub = _click_stub(click_behavior)

    monkeypatch.setattr(sup, "GW2Launcher",
                        lambda config: _Launcher(config))
    monkeypatch.setattr(sup, "HUNT_POLL_SECS", 0)
    monkeypatch.setattr(sup, "popen_cmd", _fake_popen)
    monkeypatch.setattr(sup, "run_cmd",
                        lambda *args, **kwargs: run_calls.append(args))
    monkeypatch.setattr(sup, "check_output_cmd", _fake_check_output)
    monkeypatch.setattr(sup, "maybe_click_login", click_stub)
    monkeypatch.setattr(sup, "apply_stored_placement",
                        lambda n, wid=None: placement_applied)
    monkeypatch.setattr(sup, "load_settings",
                        lambda: {"window_placements": {
                            name: {"x": 0, "y": 0, "width": 1120,
                                   "height": 976}}})
    monkeypatch.setattr(sup, "PlacementDriftWatcher", _FakeWatcher)
    rc = supervisor_main(name, _supervisor_config(tmp_path))
    return rc, {"run": run_calls, "click": click_stub.calls,
                "popen": popen_calls}


def _renames(calls):
    """set_window (rename) invocations among the recorded run_cmd calls."""
    return [c for c in calls["run"]
            if c and c[0][1:3] == ["set_window", "--name"]]


def _status(tmp_path, name="alt1"):
    # The outcome is the first line; a reason may follow on line 2.
    return (tmp_path / f"{name}.login-status").read_text().splitlines()[0].strip()


def test_supervisor_status_clicked(tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1  # the fake game exits nonzero on both attempts
    assert _status(tmp_path) == "clicked"
    # Exactly one rename + click per attempt (two attempts): the
    # status is written once and never overwritten by the second
    # attempt's exit.
    assert len(_renames(calls)) == 2
    assert len(calls["click"]) == 2


def test_supervisor_status_gave_up(tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, click_behavior="gave-up")
    assert rc == 1
    assert _status(tmp_path) == "gave-up"


def test_supervisor_status_disabled_when_feature_off(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, auto_click=False)
    assert rc == 1
    assert _status(tmp_path) == "disabled"
    # The feature is off, so maybe_click_login is never called — but
    # the window is still prepared on sighting, as before.
    assert calls["click"] == []
    assert len(_renames(calls)) == 2


def test_supervisor_status_window_never_found(tmp_path, monkeypatch):
    # The existing no-window harness: xdotool never finds a window
    # and the game exits immediately on both attempts.
    rc, _ = _run_supervisor(monkeypatch, tmp_path)
    assert rc == 1
    assert _status(tmp_path) == "window-never-found"


def test_supervisor_status_exited_when_game_dies_unresolved(
        tmp_path, monkeypatch):
    # The window is found but the click never resolves (the stub
    # does nothing): the game exiting releases the gate as "exited".
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, click_behavior="none")
    assert rc == 1
    assert _status(tmp_path) == "exited"


def test_supervisor_status_error_on_setup_failure(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, setup_raises=True)
    assert rc == 1
    assert _status(tmp_path) == "error"
    assert (tmp_path / "alt1.err").exists()


def test_supervisor_launch_behind_no_retouch_while_not_due(
        tmp_path, monkeypatch):
    # The click stub records the attempt but resolves nothing, so the
    # next hunt iteration finds the window with the click NOT due
    # (retry interval): the supervisor must neither re-prepare the
    # window nor re-click until the interval elapses. Two attempts x
    # one prepare + one click each — not one per hunt iteration.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, click_behavior="attempt-only")
    assert rc == 1
    assert _status(tmp_path) == "exited"
    assert len(_renames(calls)) == 2
    assert len(calls["click"]) == 2


def test_supervisor_drift_watcher_started_when_placed(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1
    assert len(_FakeWatcher.instances) == 2  # one per attempt
    assert all(w.wid == "12345" for w in _FakeWatcher.instances)
    assert all(w.polls >= 1 for w in _FakeWatcher.instances)


def test_supervisor_no_drift_watcher_without_placement(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, placement_applied=False)
    assert rc == 1
    assert _FakeWatcher.instances == []
    assert _status(tmp_path) == "clicked"
