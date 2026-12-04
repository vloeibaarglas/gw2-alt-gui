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
        self.auto_click_login = False
        self.two_fa_dismiss_delay_secs = 3
        self.two_fa_autoplay_wait_secs = 5
        self.login_final_wait_secs = 10
        self.login_click_spacing_secs = 3.0
        self.dismiss_2fa_prompt = True
        self.two_fa_button_offset_frac = (0.212, 0.591)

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
# found (stubbed xdotool), so the rename / placement / sequence /
# status paths run. The sequence is driven for real here (its X11
# helpers are stubbed in the login_click module): the fake clock
# advances 1 s per hunt iteration (HUNT_POLL_SECS = 1), so the
# 3 s / 5 s / 10 s sequence waits run instantly.

import types

import gw2_alt_gui.login_click as lc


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


LOGIN_GEOM_DICT = {"x": 100, "y": 50, "width": 1120, "height": 976}
MAIN_GEOM_DICT = {"x": 100, "y": 50, "width": 1600, "height": 900}


class _FakeClock:
    """time.sleep / time.monotonic with a clock that only advances
    when slept."""

    def __init__(self, start=1000.0):
        self.now = start

    def sleep(self, seconds):
        self.now += seconds

    def monotonic(self):
        return self.now


def _run_supervisor_with_window(monkeypatch, tmp_path, name="alt1",
                                auto_click=True, world="launched",
                                polls_before_exit=40,
                                placement_applied=True,
                                setup_raises=False,
                                cover_login=False):
    """Run supervisor_main with a found window. `world` is when the
    main window appears, as a click count: "launched" (after the
    first 2FA click), "slow" (after the second 2FA click), "never"
    (the window never leaves the login size). `cover_login` covers
    the LOG IN button on every step. Returns (rc, calls) where
    calls records the supervisor's run_cmd invocations ("run"), the
    sequence's run_cmd invocations ("click"), and the spacing stamp
    writes ("recorded"); the status file is left in tmp_path for
    assertion."""
    _FakeWatcher.instances.clear()
    run_calls = []
    lc_calls = []
    popen_calls = []
    recorded = []
    clock = _FakeClock()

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

    main_after = {"launched": 2, "slow": 3, "never": None}[world]

    def _clicks_so_far():
        return len([c for c in lc_calls
                    if c[:2] == ["xdotool", "click"]])

    def _fake_geometry(wid):
        if main_after is not None and _clicks_so_far() >= main_after:
            return dict(MAIN_GEOM_DICT)
        return dict(LOGIN_GEOM_DICT)

    def _fake_coverer(wid, x, y):
        # The LOG IN point is (222, 634); the 2FA point is (527, 627).
        if cover_login and x < 300:
            return (777, "Firefox")
        return None

    monkeypatch.setattr(sup, "GW2Launcher",
                        lambda config: _Launcher(config))
    monkeypatch.setattr(sup, "HUNT_POLL_SECS", 1)
    monkeypatch.setattr(sup.time, "sleep", clock.sleep)
    monkeypatch.setattr(sup.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(sup, "popen_cmd", _fake_popen)
    monkeypatch.setattr(sup, "run_cmd",
                        lambda *args, **kwargs: run_calls.append(args))
    monkeypatch.setattr(sup, "check_output_cmd", _fake_check_output)
    monkeypatch.setattr(sup, "apply_stored_placement",
                        lambda n, wid=None: placement_applied)
    monkeypatch.setattr(sup, "load_settings",
                        lambda: {"window_placements": {
                            name: {"x": 0, "y": 0, "width": 1120,
                                   "height": 976}}})
    monkeypatch.setattr(sup, "PlacementDriftWatcher", _FakeWatcher)
    # The sequence's own X11 helpers (login_click module): stub the
    # geometry/coverer/mouse, record its xdotool calls, and take the
    # spacing out of the picture (it is tested in test_login_click;
    # the stamp file would otherwise mix the real wall clock into
    # this fake-clock world).
    monkeypatch.setattr(lc, "_window_geometry", _fake_geometry)
    monkeypatch.setattr(lc, "_find_coverer", _fake_coverer)
    monkeypatch.setattr(lc, "get_mouse_location", lambda: (0, 0))
    monkeypatch.setattr(lc, "run_cmd",
                        lambda cmd, **kw: lc_calls.append(list(cmd)) or
                        types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(lc.shutil, "which",
                        lambda name: f"/usr/bin/{name}"
                        if name == "xdotool" else None)
    monkeypatch.setattr(lc, "wait_login_click_spacing",
                        lambda *args, **kwargs: None)
    monkeypatch.setattr(lc, "record_login_click",
                        lambda *args, **kwargs: recorded.append(args))
    rc = supervisor_main(name, _supervisor_config(tmp_path))
    return rc, {"run": run_calls, "click": lc_calls,
                "popen": popen_calls, "recorded": recorded}


def _renames(calls):
    """set_window (rename) invocations among the recorded run_cmd calls."""
    return [c for c in calls["run"]
            if c and c[0][1:3] == ["set_window", "--name"]]


def _clicks(calls):
    """Real pointer clicks among the sequence's recorded calls."""
    return [c for c in calls["click"]
            if c[:2] == ["xdotool", "click"]]


def _raises(calls):
    return [c for c in calls["click"]
            if c[:2] == ["xdotool", "windowraise"]]


def _activates(calls):
    return [c for c in calls["click"]
            if c[:2] == ["xdotool", "windowactivate"]]


def _status(tmp_path, name="alt1"):
    # The outcome is the first line; a reason may follow on line 2.
    return (tmp_path / f"{name}.login-status").read_text().splitlines()[0].strip()


def _status_reason(tmp_path, name="alt1"):
    lines = (tmp_path / f"{name}.login-status").read_text().splitlines()
    return lines[1].strip() if len(lines) > 1 else ""


def test_supervisor_status_launched(tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1  # the fake game exits nonzero on both attempts
    assert _status(tmp_path) == "launched"
    assert "main window is now 1600x900" in _status_reason(tmp_path)
    # Exactly one rename per attempt (two attempts): the status is
    # written once and never overwritten by the second attempt's
    # exit. Two clicks total: the first attempt's LOG IN + first
    # 2FA click; the second attempt finds the main window already
    # visible and clicks nothing.
    assert len(_renames(calls)) == 2
    assert len(_clicks(calls)) == 2
    assert len(calls["recorded"]) == 1
    # No activation anywhere in the sequence.
    assert _activates(calls) == []
    assert _raises(calls) != []


def test_supervisor_status_slow_transition_launches(tmp_path, monkeypatch):
    # The main window appears only after the second 2FA click: three
    # clicks in the first attempt, none in the second.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="slow")
    assert rc == 1
    assert _status(tmp_path) == "launched"
    assert len(_renames(calls)) == 2
    assert len(_clicks(calls)) == 3
    assert _activates(calls) == []


def test_supervisor_status_failed(tmp_path, monkeypatch):
    # The window never leaves the login size: the sequence runs out
    # after the second 2FA click + the final wait, and logs a
    # failure — three clicks per attempt, two attempts.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never")
    assert rc == 1
    assert _status(tmp_path) == "failed"
    assert _status_reason(tmp_path) == "no main window after login sequence"
    assert len(_renames(calls)) == 2
    assert len(_clicks(calls)) == 6
    assert _activates(calls) == []


def test_supervisor_status_disabled_when_feature_off(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, auto_click=False)
    assert rc == 1
    assert _status(tmp_path) == "disabled"
    # The feature is off, so the sequence never runs — but the
    # window is still prepared on sighting, as before.
    assert _clicks(calls) == []
    assert len(_renames(calls)) == 2


def test_supervisor_status_window_never_found(tmp_path, monkeypatch):
    # The existing no-window harness: xdotool never finds a window
    # and the game exits immediately on both attempts.
    rc, _ = _run_supervisor(monkeypatch, tmp_path)
    assert rc == 1
    assert _status(tmp_path) == "window-never-found"


def test_supervisor_status_exited_when_game_dies_unresolved(
        tmp_path, monkeypatch):
    # The game exits two polls in, mid-sequence (the LOG IN click
    # landed but the 2FA wait never completed): the exit releases
    # the gate as "exited".
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never", polls_before_exit=2)
    assert rc == 1
    assert _status(tmp_path) == "exited"
    assert len(_renames(calls)) == 2


def test_supervisor_status_error_on_setup_failure(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, setup_raises=True)
    assert rc == 1
    assert _status(tmp_path) == "error"
    assert (tmp_path / "alt1.err").exists()


def test_supervisor_launch_behind_covered_login_click(
        tmp_path, monkeypatch):
    # The LOG IN button stays covered: the sequence retries the
    # login click every iteration but never clicks, and the window
    # is prepared exactly once per attempt — not once per hunt
    # iteration. The game exiting releases the gate as "exited".
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never", polls_before_exit=6,
        cover_login=True)
    assert rc == 1
    assert _status(tmp_path) == "exited"
    assert len(_renames(calls)) == 2
    assert _clicks(calls) == []
    assert "LOG IN button covered by 'Firefox'" in (
        tmp_path / "alt1.log").read_text()


def test_supervisor_drift_watcher_started_when_placed(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1
    assert len(_FakeWatcher.instances) == 2  # one per attempt
    assert all(w.wid == "12345" for w in _FakeWatcher.instances)
    # The first attempt's watcher polled while the sequence ran; the
    # second attempt's watcher is created after the already-launched
    # outcome, so it never polls.
    assert _FakeWatcher.instances[0].polls >= 1
    assert _status(tmp_path) == "launched"


def test_supervisor_no_drift_watcher_without_placement(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, placement_applied=False)
    assert rc == 1
    assert _FakeWatcher.instances == []
    assert _status(tmp_path) == "launched"
