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
        self.terminated = False
        self.killed = False

    def poll(self):
        if self._on_poll is not None:
            self._on_poll()
        return self._rc

    def wait(self, timeout=None):
        return self._rc

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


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
        # Teardown snapshot/telemetry recording (snapshot step 1).
        self.snapshot_calls = []
        self.telemetry_calls = []
        self.cleanup_calls = []
        self.snapshot_raises = False
        self.telemetry_result = {
            "game_dir_present": False, "game_dir_bytes": 0,
            "gw2_dat_present": False, "gw2_dat_bytes": 0}

    def check_reqs(self):
        pass

    def setup_dirs(self):
        pass

    def setup_account(self, name):
        return 1

    def check_base_fingerprint(self):
        # Real base-state file in the tmp runtime dir (so marker /
        # halt tests refuse), with a fixed fingerprint.  Current
        # stamp == current epoch, so a read-only login failure
        # classifies as ambiguous (step 4).
        from gw2_alt_gui.base_state import check_fingerprint
        fingerprint = {
            "archive_name": "Gw2.dat", "archive_size": None,
            "archive_mtime_ns": None, "exe_name": "Gw2-64.exe",
            "exe_size": None, "exe_mtime_ns": None}
        return check_fingerprint(self.runtime_dir, fingerprint)

    def account_epoch_stamp(self, name):
        return 1

    def launch_plan(self, name, state=None):
        from gw2_alt_gui.base_state import launch_plan
        return launch_plan(
            backup_verified=True,
            stamp=getattr(self, "_stamp", 1),
            epoch=state.epoch if state is not None else 1,
            upper_archive_present=False,
            update_in_progress=(
                state.update_in_progress
                if state is not None else False),
            base_behind=(
                state.base_behind if state is not None else False))

    def update_block_message(self):
        from gw2_alt_gui.safety import update_marker_present
        if update_marker_present(self.runtime_dir):
            from gw2_alt_gui.safety import (
                update_in_progress_message)
            return update_in_progress_message()
        return None

    def game_env(self, prefix):
        return {}

    def snapshot_account_state(self, name, epoch=None):
        self.snapshot_calls.append(name)
        if self.snapshot_raises:
            raise Exception("disk full")
        return {"dat_bytes": 10, "gfx_bytes": 5,
                "epoch": epoch, "epoch_stamped": epoch is not None,
                "fingerprint_bumped": False}

    def upper_game_telemetry(self, name):
        self.telemetry_calls.append(name)
        return dict(self.telemetry_result)

    def cleanup_account(self, name):
        self.cleanup_calls.append(name)


def _supervisor_config(tmp_path):
    return {
        "GW2_BASE_WINEPREFIX": str(tmp_path / "prefix"),
        "GW2_ALT_RUNTIME_DIR": str(tmp_path),
        "GW2_ALT_DATA_DIR": str(tmp_path / "data"),
        "WINE": "wine",
        "GW2_FLAGS": [],
    }


def _run_supervisor(monkeypatch, tmp_path, name="alt1", on_poll=None,
                    normal_launch=False, record_kwargs=None):
    """Run supervisor_main against the fakes; return (rc, popen_calls)."""
    popen_calls = []

    def _fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        if record_kwargs is not None:
            record_kwargs.append(kwargs)
        return _FakeProc(on_poll=on_poll)

    monkeypatch.setattr(sup, "GW2Launcher",
                        lambda config: _FakeLauncher(config))
    monkeypatch.setattr(sup, "check_writable_free_space",
                        lambda path: 10 ** 12)
    monkeypatch.setattr(sup, "popen_cmd", _fake_popen)
    monkeypatch.setattr(sup, "run_cmd", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sup, "check_output_cmd",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, ["xdotool"])))
    rc = supervisor_main(name, _supervisor_config(tmp_path),
                         normal_launch=normal_launch)
    return rc, popen_calls


def _trace_launch_modes(tmp_path, name="alt1"):
    """The `normal` field of every launch event in the trace file."""
    import json
    trace = tmp_path / f"{name}.trace.jsonl"
    modes = []
    for line in trace.read_text().splitlines():
        record = json.loads(line)
        if record["event"] == "launch":
            modes.append(record["normal"])
    return modes


def test_supervisor_default_cmd_includes_share_archive(
        tmp_path, monkeypatch):
    # The default launch is shared/read-only: -shareArchive is in
    # the game command on both attempts, and the trace says so.
    rc, popen_calls = _run_supervisor(monkeypatch, tmp_path)
    assert rc == 1
    assert len(popen_calls) == 2
    for cmd in popen_calls:
        assert cmd[0] == "wine"
        assert cmd[1].endswith("Gw2-64.exe")
        assert cmd[2] == "-shareArchive"
    assert _trace_launch_modes(tmp_path) == [False, False]


def test_supervisor_normal_launch_cmd_omits_share_archive(
        tmp_path, monkeypatch):
    # A normal launch is writable: the game command has no
    # -shareArchive anywhere (neither as a flag nor smuggled into
    # the flags tail), on both attempts, and the trace says so.
    rc, popen_calls = _run_supervisor(
        monkeypatch, tmp_path, normal_launch=True)
    assert rc == 1
    assert len(popen_calls) == 2
    for cmd in popen_calls:
        assert "-shareArchive" not in cmd
        assert cmd[1].endswith("Gw2-64.exe")
    assert _trace_launch_modes(tmp_path) == [True, True]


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
                                cover_login=False,
                                placements=None,
                                normal_launch=False,
                                game_rc=1,
                                snapshot_raises=False,
                                setup_error=None,
                                shutdown_after=None,
                                on_sleep=None,
                                disk_floor_raises=False,
                                stamp=1):
    """Run supervisor_main with a found window. `world` is when the
    main window appears, as a click count: "launched" (after the
    first 2FA click), "slow" (after the second 2FA click), "never"
    (the window never leaves the login size). `cover_login` covers
    the LOG IN button on every step. `placements` overrides the
    stubbed settings.json window_placements (default: this account
    alone at (0, 0)). `game_rc` is the fake game's exit code;
    `shutdown_after` raises the supervisor's shutdown exception
    from sleep once the fake clock passes it (game still running).
    Returns (rc, calls) where calls records the supervisor's
    run_cmd invocations ("run"), the sequence's run_cmd invocations
    ("click"), the spacing stamp writes ("recorded"), the fake
    launcher ("launcher"), and the fake game processes ("procs");
    the status file is left in tmp_path for assertion."""
    _FakeWatcher.instances.clear()
    run_calls = []
    lc_calls = []
    popen_calls = []
    recorded = []
    procs = []
    launchers = []
    clock = _FakeClock()
    # The fake pointer starts at (0, 0) and moves on mousemove, so
    # the sequence's post-click pointer check and conditional
    # restore see a real pointer, not a fixed (0, 0).
    pointer = {"xy": (0, 0)}

    def _fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        proc = _FakeProcDelayed(rc=game_rc,
                                polls_before_exit=polls_before_exit)
        procs.append(proc)
        return proc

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
            self.snapshot_raises = snapshot_raises
            self._stamp = stamp
            launchers.append(self)

        def account_epoch_stamp(self, name):
            return self._stamp

        def setup_account(self, n):
            if setup_error is not None:
                raise setup_error
            if setup_raises:
                raise Exception("overlay mount failed")
            return self._stamp

    main_after = {"launched": 2, "slow": 3, "never": None}[world]

    def _clicks_so_far():
        return len([c for c in lc_calls
                    if c[:2] == ["xdotool", "click"]
                    or (c[:2] == ["xdotool", "mousemove"]
                        and "click" in c)])

    def _fake_geometry(wid):
        if main_after is not None and _clicks_so_far() >= main_after:
            return dict(MAIN_GEOM_DICT)
        return dict(LOGIN_GEOM_DICT)

    def _fake_coverer(wid, x, y):
        # The LOG IN point is (222, 634); the 2FA point is (527, 627).
        if cover_login and x < 300:
            return (777, "Firefox")
        return None

    def _fake_placement_check_output(cmd, **kwargs):
        # The supervisor's trace reads the window geometry through
        # placement.window_geometry (its own check_output_cmd
        # binding): answer from the same fake geometry.
        if cmd[:2] == ["xdotool", "getwindowgeometry"]:
            geom = _fake_geometry(cmd[3])
            return (f"X={geom['x']}\nY={geom['y']}\n"
                    f"WIDTH={geom['width']}\nHEIGHT={geom['height']}\n"
                    "SCREEN=0\n")
        raise AssertionError(f"unexpected placement xdotool call: {cmd}")

    def _fake_lc_run(cmd, **kw):
        lc_calls.append(list(cmd))
        if cmd[:2] == ["xdotool", "mousemove"]:
            if len(cmd) > 3 and cmd[2] == "--sync":
                pointer["xy"] = (int(cmd[3]), int(cmd[4]))
            else:
                pointer["xy"] = (int(cmd[2]), int(cmd[3]))
        return types.SimpleNamespace(returncode=0)

    if placements is None:
        placements = {name: {"x": 0, "y": 0, "width": 1120,
                             "height": 976}}

    import gw2_alt_gui.placement as placement_mod

    monkeypatch.setattr(sup, "GW2Launcher",
                        lambda config: _Launcher(config))
    if disk_floor_raises:
        from gw2_alt_gui.tripwire import InsufficientDiskError

        def _floor_refuse(path):
            raise InsufficientDiskError(
                "Only 1 bytes free on the runtime filesystem, "
                "below the 2147483648-byte floor for a writable "
                "launch.")
        monkeypatch.setattr(sup, "check_writable_free_space",
                            _floor_refuse)
    else:
        monkeypatch.setattr(sup, "check_writable_free_space",
                            lambda path: 10 ** 12)
    monkeypatch.setattr(sup, "HUNT_POLL_SECS", 1)
    def _sleep(seconds):
        clock.sleep(seconds)
        if on_sleep is not None:
            on_sleep(clock.now)
        if (shutdown_after is not None
                and clock.now >= shutdown_after):
            raise sup._SupervisorShutdown("test shutdown")
    monkeypatch.setattr(sup.time, "sleep", _sleep)
    monkeypatch.setattr(sup.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(sup, "popen_cmd", _fake_popen)
    monkeypatch.setattr(sup, "run_cmd",
                        lambda *args, **kwargs: run_calls.append(args))
    monkeypatch.setattr(sup, "check_output_cmd", _fake_check_output)
    monkeypatch.setattr(sup, "apply_stored_placement",
                        lambda n, wid=None: placement_applied)
    monkeypatch.setattr(sup, "load_settings",
                        lambda: {"window_placements": placements})
    monkeypatch.setattr(sup, "PlacementDriftWatcher", _FakeWatcher)
    monkeypatch.setattr(placement_mod, "check_output_cmd",
                        _fake_placement_check_output)
    # The sequence's own X11 helpers (login_click module): stub the
    # geometry/coverer/mouse, record its xdotool calls, and take the
    # spacing out of the picture (it is tested in test_login_click;
    # the stamp file would otherwise mix the real wall clock into
    # this fake-clock world).
    monkeypatch.setattr(lc, "_window_geometry", _fake_geometry)
    monkeypatch.setattr(lc, "_find_coverer", _fake_coverer)
    monkeypatch.setattr(lc, "get_mouse_location",
                        lambda: pointer["xy"])
    monkeypatch.setattr(lc, "run_cmd", _fake_lc_run)
    monkeypatch.setattr(lc.shutil, "which",
                        lambda name: f"/usr/bin/{name}"
                        if name == "xdotool" else None)
    monkeypatch.setattr(lc, "wait_login_click_spacing",
                        lambda *args, **kwargs: None)
    monkeypatch.setattr(lc, "record_login_click",
                        lambda *args, **kwargs: recorded.append(args))
    rc = supervisor_main(name, _supervisor_config(tmp_path),
                         normal_launch=normal_launch)
    return rc, {"run": run_calls, "click": lc_calls,
                "popen": popen_calls, "recorded": recorded,
                "launcher": launchers[0] if launchers else None,
                "procs": procs}


def _renames(calls):
    """set_window (rename) invocations among the recorded run_cmd calls."""
    return [c for c in calls["run"]
            if c and c[0][1:3] == ["set_window", "--name"]]


def _clicks(calls):
    """Real pointer clicks among the sequence's recorded calls.
    One invocation per click: mousemove --sync X Y click 1."""
    return [c for c in calls["click"]
            if c[:2] == ["xdotool", "click"]
            or (c[:2] == ["xdotool", "mousemove"] and "click" in c)]


def _lowers(calls):
    """windowlower invocations (failed-login parking) among the
    sequence's recorded calls."""
    return [c for c in calls["click"]
            if c[:2] == ["xdotool", "windowlower"]]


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
    # The window never leaves the login size: the sequence runs a
    # first cycle (LOG IN, 2FA, 2FA), then ONE retry LOG IN click
    # and a second cycle (2FA, 2FA), and only then fails — six
    # clicks per attempt, two attempts. The failed login window is
    # parked (windowlower) once per attempt.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never")
    assert rc == 1
    assert _status(tmp_path) == "failed"
    # Step 4 classification: stamp current, so ambiguous — the
    # status reason names [Update] / [Refresh login] and no
    # auto-escalation; the original sequence reason rides the log.
    assert "ambiguous login failure (stamp current)" in (
        _status_reason(tmp_path))
    assert "[Update]" in _status_reason(tmp_path)
    assert "[Refresh login]" in _status_reason(tmp_path)
    assert "no auto-escalation" in _status_reason(tmp_path)
    assert len(_renames(calls)) == 2
    assert len(_clicks(calls)) == 12
    assert len(_lowers(calls)) == 2
    assert _activates(calls) == []
    assert "Auto-click parking failed login window for alt1 " \
        "(windowlower)." in (tmp_path / "alt1.log").read_text()
    assert "Auto-click retrying LOG IN for alt1: clicked at (222, 634)" \
        in (tmp_path / "alt1.log").read_text()
    assert "Login classification for alt1: ambiguous login failure" \
        in (tmp_path / "alt1.log").read_text()
    assert "no main window after login sequence" \
        in (tmp_path / "alt1.log").read_text()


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


# --- trace file + duplicate-placement warning ---

import json


def _read_trace(tmp_path, name="alt1"):
    path = tmp_path / f"{name}.trace.jsonl"
    return [json.loads(line)
            for line in path.read_text().splitlines() if line.strip()]


def test_supervisor_trace_file_records_launch_events(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1
    assert _status(tmp_path) == "launched"
    events = _read_trace(tmp_path)
    kinds = [event["event"] for event in events]
    # Step 4 base-state/plan events precede the launch; the launch
    # is delimited by its pid; the window sighting, the rename, and
    # the placement all appear before the clicks.
    assert kinds[0] == "base_state"
    assert "launch_plan" in kinds
    assert kinds.index("launch_plan") < kinds.index("launch")
    launch = [e for e in events if e["event"] == "launch"][0]
    assert launch["pid"] == 123456
    assert kinds.index("window_found") < kinds.index("renamed")
    assert kinds.index("renamed") < kinds.index("placement_applied")
    assert kinds.index("placement_applied") < kinds.index("click_attempt")
    # The placement event records the TARGET from settings.json
    # (the shared-slot data bug is visible here) and the geometry
    # read right after the apply.
    placement = [e for e in events
                 if e["event"] == "placement_applied"][0]
    assert placement["target"] == {"x": 0, "y": 0, "width": 1120,
                                   "height": 976}
    assert placement["actual_after"] == dict(LOGIN_GEOM_DICT)
    # The clicks, the main window, and the resolution, in order.
    attempts = [e for e in events if e["event"] == "click_attempt"]
    assert [e["kind"] for e in attempts] == ["LOG IN", "REMIND ME LATER"]
    assert all(e["outcome"] == "clicked" for e in attempts)
    assert kinds.index("main_window") < kinds.index("status")
    # Two "status" events for the first attempt: the sequence's
    # resolution, then the supervisor's status-file write — and the
    # write IS the gate release, so it follows immediately.
    status_events = [e for e in events if e["event"] == "status"]
    assert status_events[0]["outcome"] == "launched"
    gate_idx = kinds.index("gate_released")
    assert kinds[gate_idx - 1] == "status"
    assert events[gate_idx]["outcome"] == "launched"
    # Every event carries a millisecond wall-clock timestamp.
    for event in events:
        assert "." in event["ts"]
        assert isinstance(event["mono"], float)


def test_supervisor_trace_records_failed_retry(tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never")
    assert rc == 1
    assert _status(tmp_path) == "failed"
    events = _read_trace(tmp_path)
    attempts = [e for e in events if e["event"] == "click_attempt"]
    # Two attempts; per attempt: LOG IN, 2FA, 2FA, retry LOG IN,
    # 2FA, 2FA — six click_attempts, twelve total.
    assert len(attempts) == 12
    login_attempts = [e for e in attempts if e["kind"] == "LOG IN"]
    assert len(login_attempts) == 4
    assert all(e["outcome"] == "clicked" for e in login_attempts)
    status = [e for e in events if e["event"] == "status"][0]
    assert status["outcome"] == "failed"
    assert status["reason"] == (
        "no main window after login sequence (retried LOG IN once)")
    # One parking per attempt.
    assert len(_lowers(calls)) == 2


def test_supervisor_duplicate_placement_warning(tmp_path, monkeypatch):
    # Another account's stored placement is within 8 px of this
    # one's: the log names it (the shared-slot data bug, surfaced
    # where the launch is prepared — not silently).
    placements = {
        "alt1": {"x": 2566, "y": 1028, "width": 1120, "height": 976},
        "alt3": {"x": 2566, "y": 1028, "width": 1120, "height": 976},
        "alt2": {"x": 100, "y": 50, "width": 1120, "height": 976},
    }
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, placements=placements)
    assert rc == 1
    assert _status(tmp_path) == "launched"
    log = (tmp_path / "alt1.log").read_text()
    assert ("Warning: stored placement for alt1 collides with alt3's "
            "stored placement (both near +2566+1028)." in log)
    # alt2, at a different spot, is not named.
    assert "alt2" not in log


def test_supervisor_no_duplicate_warning_without_collision(
        tmp_path, monkeypatch):
    placements = {
        "alt1": {"x": 2566, "y": 1028, "width": 1120, "height": 976},
        "alt3": {"x": 100, "y": 50, "width": 1120, "height": 976},
    }
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, placements=placements)
    assert rc == 1
    assert "collides with" not in (tmp_path / "alt1.log").read_text()


# --- teardown snapshot conditions + telemetry (snapshot step 1) ---
#
# The snapshot is taken only when ALL of: writable launch, login
# resolved `launched`, clean teardown (game exited on its own with
# code 0). Each test below breaks exactly one condition.

def test_snapshot_taken_writable_launched_clean_exit(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=0,
        polls_before_exit=200)
    assert rc == 0
    assert _status(tmp_path) == "launched"
    launcher = calls["launcher"]
    assert launcher.snapshot_calls == ["alt1"]
    assert launcher.telemetry_calls == ["alt1"]
    assert launcher.cleanup_calls == ["alt1"]
    log = (tmp_path / "alt1.log").read_text()
    assert "Snapshot saved for alt1: Local.dat (10 bytes)" in log
    assert "Upper telemetry for alt1: game dir 0 bytes in upper, " \
        "Gw2.dat absent from upper." in log
    events = _read_trace(tmp_path)
    snapshot = [e for e in events if e["event"] == "snapshot"]
    assert snapshot == [dict(snapshot[0], taken=True, dat_bytes=10,
                             gfx_bytes=5, epoch=1,
                             epoch_stamped=True)]
    assert snapshot[0]["taken"] is True
    telemetry = [e for e in events if e["event"] == "upper_telemetry"]
    assert len(telemetry) == 1
    assert telemetry[0]["gw2_dat_present"] is False
    assert telemetry[0]["game_dir_bytes"] == 0


def test_snapshot_skipped_readonly_launch(tmp_path, monkeypatch):
    # A read-only client's Local.dat is never saved back, even after
    # a launched login and a clean exit.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=False, game_rc=0,
        polls_before_exit=200)
    assert rc == 0
    assert _status(tmp_path) == "launched"
    assert calls["launcher"].snapshot_calls == []
    assert calls["launcher"].telemetry_calls == ["alt1"]
    snapshot = [e for e in _read_trace(tmp_path)
                if e["event"] == "snapshot"]
    assert len(snapshot) == 1
    assert snapshot[0]["taken"] is False
    assert snapshot[0]["reason"] == "read-only launch"


def test_snapshot_skipped_failed_login(tmp_path, monkeypatch):
    # Writable + clean exit, but the login never resolved launched:
    # the overlay Local.dat may be credential-less — never snapshot.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never", normal_launch=True,
        game_rc=0, polls_before_exit=400)
    assert rc == 0
    assert _status(tmp_path) == "failed"
    assert calls["launcher"].snapshot_calls == []
    snapshot = [e for e in _read_trace(tmp_path)
                if e["event"] == "snapshot"]
    assert snapshot[0]["taken"] is False
    assert "login outcome" in snapshot[0]["reason"]


def test_snapshot_skipped_game_crash_exit(tmp_path, monkeypatch):
    # Writable + launched, but the game exited nonzero (crash/kill):
    # not a clean teardown, no snapshot.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=1,
        polls_before_exit=200)
    assert rc == 1
    assert _status(tmp_path) == "launched"
    assert calls["launcher"].snapshot_calls == []
    snapshot = [e for e in _read_trace(tmp_path)
                if e["event"] == "snapshot"]
    assert snapshot[0]["taken"] is False
    assert "did not exit cleanly" in snapshot[0]["reason"]


def test_snapshot_skipped_supervisor_terminates_game(
        tmp_path, monkeypatch):
    # Writable + launched, but the supervisor is shut down while the
    # game is still running and has to terminate it: not clean.
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=0,
        polls_before_exit=100000, shutdown_after=1030.0)
    assert rc == 0
    assert _status(tmp_path) == "launched"
    assert calls["procs"][0].terminated is True
    assert calls["launcher"].snapshot_calls == []
    assert calls["launcher"].cleanup_calls == ["alt1"]


def test_snapshot_failure_does_not_break_cleanup(tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=0,
        polls_before_exit=200, snapshot_raises=True)
    assert rc == 0
    launcher = calls["launcher"]
    assert launcher.snapshot_calls == ["alt1"]
    # Telemetry and upper cleanup still ran after the failure.
    assert launcher.telemetry_calls == ["alt1"]
    assert launcher.cleanup_calls == ["alt1"]
    log = (tmp_path / "alt1.log").read_text()
    assert "Snapshot failed for alt1: disk full" in log
    assert "Upper telemetry for alt1" in log


def test_identity_refusal_logged_and_status_error(tmp_path, monkeypatch):
    # No verified saved login: setup refuses before any game start,
    # the refusal line reaches the per-account log (mirrored to the
    # GUI event log by prefix), and the status reason carries it.
    from gw2_alt_gui.launcher import IdentityRefusalError
    error = IdentityRefusalError(
        "Account alt1 has no saved login. Run Configure (first "
        "login) to set up this account's login before launching.")
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, setup_error=error)
    assert rc == 1
    assert calls["popen"] == []  # game never started
    assert _status(tmp_path) == "error"
    assert "no saved login" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "Launch refused for alt1: Account alt1 has no saved login" in log
    assert (tmp_path / "alt1.err").exists()


# --- step 2: base lock + interrupted-update marker ---------------------

def test_supervisor_refused_by_update_marker(tmp_path, monkeypatch):
    # Interrupted update: launch refuses before setup/mount, game
    # never starts, status/log carry the remedy, and overlay
    # cleanup does NOT run (this supervisor mounted nothing;
    # maintenance owns residue handling).
    from gw2_alt_gui.safety import write_update_marker
    write_update_marker(tmp_path)
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1
    assert calls["popen"] == []
    assert _status(tmp_path) == "error"
    assert "Update didn't finish" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "Launch refused for alt1: Update didn't finish" in log
    assert calls["launcher"].cleanup_calls == []
    assert (tmp_path / "alt1.err").exists()


def test_supervisor_refused_while_exclusive_lock_held(
        tmp_path, monkeypatch):
    # Maintenance holds the exclusive base lock: the supervisor's
    # shared attempt fails closed with a clear refusal.
    from gw2_alt_gui.safety import BaseLock
    with BaseLock(tmp_path, mode="exclusive", operation="Update"):
        rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1
    assert calls["popen"] == []
    assert _status(tmp_path) == "error"
    assert "maintenance" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "Launch refused for alt1:" in log
    assert calls["launcher"].cleanup_calls == []


def test_supervisor_holds_shared_lock_and_passes_fd_to_game(
        tmp_path, monkeypatch):
    # While the game runs, the supervisor's shared lock blocks an
    # exclusive maintenance attempt; the game child is spawned
    # with the lock fd in pass_fds (orphan backstop); after the
    # supervisor exits, the lock is released.
    from gw2_alt_gui.safety import BaseLock, BaseLockUnavailable
    kwargs_seen = []
    lock_blocked = []

    def _on_poll():
        if lock_blocked:
            return
        try:
            BaseLock(tmp_path, mode="exclusive").acquire()
        except BaseLockUnavailable:
            lock_blocked.append(True)
        else:
            lock_blocked.append(False)

    rc, popen_calls = _run_supervisor(
        monkeypatch, tmp_path, on_poll=_on_poll,
        record_kwargs=kwargs_seen)
    assert rc == 1  # fake game exits nonzero on both attempts
    assert lock_blocked == [True]
    assert kwargs_seen
    for kwargs in kwargs_seen:
        pass_fds = kwargs.get("pass_fds") or ()
        assert len(pass_fds) == 1
        assert isinstance(pass_fds[0], int)
    # Released at supervisor exit.
    with BaseLock(tmp_path, mode="exclusive"):
        pass


# --- step 3: copy-up tripwire -------------------------------------------
#
# A writable launch whose overlay Gw2.dat grows is stopped,
# classified base-behind, and halts later writable launches until
# a successful Update. Growth is simulated by writing into the
# upper dir from the fake clock's sleep hook.

def _upper_game_dir(tmp_path, name="alt1"):
    return (tmp_path / f"upper-{name}"
            / "drive_c/Program Files/Guild Wars 2")


def test_tripwire_stops_writable_launch_and_classifies(
        tmp_path, monkeypatch):
    from gw2_alt_gui.safety import base_behind_present
    grown = []

    def _grow(now):
        if not grown:
            grown.append(True)
            game_dir = _upper_game_dir(tmp_path)
            game_dir.mkdir(parents=True)
            with open(game_dir / "Gw2.dat", "wb") as f:
                # Sparse and unshared: divergent == apparent,
                # past the 512 MiB archive-divergent budget.
                f.truncate(600 * 1024 * 1024)

    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=0,
        polls_before_exit=100000, on_sleep=_grow)
    assert rc == 1
    # Client killed, no retry into the same patch.
    assert calls["procs"][0].terminated is True
    assert len(calls["popen"]) == 1
    # Classification: status, log prompt, halt state, .err, trace.
    assert _status(tmp_path) == "base-behind"
    assert "run [Update] game files" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert ("Base behind for alt1: Gw2.dat grew by 629145600 "
            "divergent bytes") in log
    assert "Run Update game files" in log
    assert base_behind_present(tmp_path)
    assert "Base install is behind" in (
        tmp_path / "alt1.err").read_text()
    events = _read_trace(tmp_path)
    tripped = [e for e in events
               if e["event"] == "tripwire" and e["phase"] == "tripped"]
    assert len(tripped) == 1
    assert tripped[0]["archive_growth_bytes"] == 600 * 1024 * 1024
    assert tripped[0]["archive_divergent_growth_bytes"] == \
        600 * 1024 * 1024
    assert tripped[0]["baseline"]["archive_bytes"] == 0
    # No snapshot of a mid-patch Local.dat, cleanup still ran.
    assert calls["launcher"].snapshot_calls == []
    assert calls["launcher"].cleanup_calls == ["alt1"]
    snapshot = [e for e in events if e["event"] == "snapshot"]
    assert snapshot[0]["taken"] is False
    assert "tripwire" in snapshot[0]["reason"]


def test_tripwire_after_launched_skips_snapshot_even_on_clean_rc(
        tmp_path, monkeypatch):
    # Login resolves launched, THEN the archive grows. The
    # terminated game's wait() returns 0 in the fake — the trip
    # flag alone must force the snapshot skip.
    from gw2_alt_gui.safety import base_behind_present
    grown = []

    def _grow_late(now):
        if now >= 1012.0 and not grown:
            grown.append(True)
            game_dir = _upper_game_dir(tmp_path)
            game_dir.mkdir(parents=True)
            with open(game_dir / "Gw2.dat", "wb") as f:
                f.truncate(600 * 1024 * 1024)

    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=0,
        polls_before_exit=100000, on_sleep=_grow_late)
    assert rc == 1
    assert grown == [True]
    # The launched record stands (exactly-once status); the
    # classification rides log/trace/halt state.
    assert _status(tmp_path) == "launched"
    assert calls["procs"][0].terminated is True
    assert calls["launcher"].snapshot_calls == []
    assert base_behind_present(tmp_path)
    assert "Base behind for alt1" in (tmp_path / "alt1.log").read_text()


def test_readonly_launch_never_trips(tmp_path, monkeypatch):
    from gw2_alt_gui.safety import base_behind_present
    grown = []

    def _grow(now):
        if not grown:
            grown.append(True)
            game_dir = _upper_game_dir(tmp_path)
            game_dir.mkdir(parents=True)
            with open(game_dir / "Gw2.dat", "wb") as f:
                f.truncate(1024 * 1024)

    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=False, game_rc=0,
        polls_before_exit=200, on_sleep=_grow)
    assert rc == 0
    assert _status(tmp_path) == "launched"
    assert not base_behind_present(tmp_path)
    assert "Base behind" not in (tmp_path / "alt1.log").read_text()
    assert calls["procs"][0].terminated is False


def test_preexisting_upper_archive_classified_not_false_trip(
        tmp_path, monkeypatch):
    # Crash-residue/template Gw2.dat already in the upper at
    # baseline: classified in the log, kept, no trip, launch
    # proceeds and snapshots normally.
    from gw2_alt_gui.safety import base_behind_present
    game_dir = _upper_game_dir(tmp_path)
    game_dir.mkdir(parents=True)
    with open(game_dir / "Gw2.dat", "wb") as f:
        f.truncate(5000)
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True, game_rc=0,
        polls_before_exit=200)
    assert rc == 0
    assert _status(tmp_path) == "launched"
    assert calls["launcher"].snapshot_calls == ["alt1"]
    assert not base_behind_present(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "already holds its own Gw2.dat copy (5000 bytes" in log
    events = _read_trace(tmp_path)
    baseline = [e for e in events
                if e["event"] == "tripwire"
                and e["phase"] == "baseline"]
    assert baseline[0]["archive_bytes"] == 5000


def test_writable_launch_refused_while_base_behind_halt(
        tmp_path, monkeypatch):
    from gw2_alt_gui.safety import write_base_behind
    write_base_behind(tmp_path, "alt9", "Gw2.dat grew by 1 bytes")
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True)
    assert rc == 1
    assert calls["popen"] == []
    assert _status(tmp_path) == "error"
    assert "Base install is behind" in _status_reason(tmp_path)
    assert "Launch refused for alt1: Base install is behind" in (
        tmp_path / "alt1.log").read_text()
    assert calls["launcher"].cleanup_calls == []


def test_readonly_launch_unaffected_by_base_behind_halt(
        tmp_path, monkeypatch):
    from gw2_alt_gui.safety import write_base_behind
    write_base_behind(tmp_path, "alt9", "Gw2.dat grew by 1 bytes")
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=False, game_rc=0,
        polls_before_exit=200)
    assert rc == 0
    assert _status(tmp_path) == "launched"


def test_writable_launch_refused_below_disk_floor(
        tmp_path, monkeypatch):
    rc, calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, normal_launch=True,
        disk_floor_raises=True)
    assert rc == 1
    assert calls["popen"] == []
    assert _status(tmp_path) == "error"
    assert "floor for a writable launch" in _status_reason(tmp_path)
    assert calls["launcher"].cleanup_calls == []


# --- step 4: classification wiring -------------------------------------

def test_supervisor_readonly_exit_before_window_archive_behind(
        tmp_path, monkeypatch):
    # Read-only client exits before any window: archive-behind
    # classification in status reason, log, and .err; no retry
    # escalation beyond the existing one relaunch.
    rc, _calls = _run_supervisor(monkeypatch, tmp_path)
    assert rc == 1
    assert _status(tmp_path) == "window-never-found"
    assert "archive behind" in _status_reason(tmp_path)
    assert "[Update]" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "Login classification for alt1: archive behind" in log
    assert "Launch plan for alt1: ready" in log
    assert "archive behind" in (tmp_path / "alt1.err").read_text()


def test_supervisor_stale_stamp_failed_login_not_refreshed(
        tmp_path, monkeypatch):
    rc, _calls = _run_supervisor_with_window(
        monkeypatch, tmp_path, world="never", stamp=None)
    assert rc == 1
    assert _status(tmp_path) == "failed"
    assert "login not refreshed" in _status_reason(tmp_path)
    assert "[Refresh login]" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "Launch plan for alt1: needs-refresh" in log
    assert "Login classification for alt1: login not refreshed" in log


def test_supervisor_refused_by_corrupt_base_state(
        tmp_path, monkeypatch):
    (tmp_path / "base-state.json").write_text("corrupt!")
    rc, calls = _run_supervisor_with_window(monkeypatch, tmp_path)
    assert rc == 1
    assert calls["popen"] == []
    assert _status(tmp_path) == "error"
    assert "Base state is corrupt" in _status_reason(tmp_path)
    log = (tmp_path / "alt1.log").read_text()
    assert "Launch refused for alt1: Base state is corrupt" in log
    assert calls["launcher"].cleanup_calls == []
