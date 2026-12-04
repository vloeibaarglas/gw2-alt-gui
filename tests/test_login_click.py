"""LOG IN auto-click: geometric click (no display, no game).

The click is window origin + a measured fixed offset into the
1120x976 login window — no screenshot, no template matching. These
tests drive attempt_login_click / maybe_click_login with stubbed-out
xdotool (a fake clock stands in for time.sleep / time.monotonic, so
the 15 s verification window runs instantly)."""
import inspect
import types

import gw2_alt_gui.login_click as lc
from gw2_alt_gui.login_click import (
    CLICK_SETTLE_SECS,
    CLICK_VERIFY_TIMEOUT_SECS,
    LOGIN_BUTTON_OFFSET_FRAC,
    LOGIN_CLICK_TIMEOUT_SECS,
    LOGIN_WINDOW_HEIGHT,
    LOGIN_WINDOW_WIDTH,
    MAX_CLICKS_PER_LAUNCH,
    LoginClickState,
    attempt_login_click,
    auto_click_config,
    click_point,
    is_login_size,
    maybe_click_login,
)


# --- the measured offset ---

def test_button_offset_fractions_reproduce_the_measured_centre():
    """The offset is fractional, from the measured white LOG IN text
    centre (122, 584) in the 1120x976 captures: x = 122/1120,
    y = 584/976. The orange button face maps to (129.5, 585) in the
    same coordinates — the two agree within 8 px — and the face
    spans x 61-198, y 568-602, so the reproduced point sits inside
    it."""
    assert LOGIN_BUTTON_OFFSET_FRAC == (122 / 1120, 584 / 976)
    assert LOGIN_WINDOW_WIDTH == 1120
    assert LOGIN_WINDOW_HEIGHT == 976
    point = click_point({"x": 0, "y": 0, "width": 1120, "height": 976})
    assert point == (122, 584)
    face = (61, 198, 568, 602)  # x0, x1, y0, y1, window coords
    assert face[0] <= point[0] <= face[1]
    assert face[2] <= point[1] <= face[3]
    assert abs(point[0] - 129.5) <= 10
    assert abs(point[1] - 585) <= 10


def test_click_point_is_origin_plus_fractional_offset():
    assert click_point({"x": 1440, "y": 777, "width": 1120,
                        "height": 976}) == (1562, 1361)
    assert click_point({"x": 0, "y": 0, "width": 1120,
                        "height": 976}) == (122, 584)


def test_is_login_size():
    assert is_login_size({"x": 0, "y": 0, "width": 1120, "height": 976})
    # The 8 px tolerance xdotool geometry has always carried.
    assert is_login_size({"x": 0, "y": 0, "width": 1115, "height": 976})
    assert is_login_size({"x": 0, "y": 0, "width": 1120, "height": 970})
    assert not is_login_size({"x": 0, "y": 0, "width": 1100, "height": 976})
    assert not is_login_size({"x": 0, "y": 0, "width": 1120, "height": 900})
    assert not is_login_size({"x": 0, "y": 0, "width": 1920, "height": 1080})
    assert not is_login_size(None)


# --- click state (unchanged semantics) ---

def test_login_click_state_once_only():
    state = LoginClickState(deadline_mono=1000.0)
    assert state.should_attempt(100.0)
    state.mark_clicked()
    assert not state.should_attempt(101.0)


def test_login_click_state_timeout():
    # The deadline counts from first ACTIVATION, not from first
    # sighting: a state whose window never became active never
    # expires, however far past its nominal deadline it is.
    state = LoginClickState(deadline_mono=1000.0)
    assert not state.expired(999.0)
    assert not state.expired(5000.0)
    assert state.should_attempt(5000.0)
    # First activation anchors the deadline: activated at 900, the
    # 120 s window runs to 1020.
    state.note_activated(900.0)
    assert not state.expired(1019.0)
    assert state.expired(1020.0)
    assert not state.should_attempt(1020.0)
    # Anchoring happens once: a second activation does not extend it.
    state.note_activated(1000.0)
    assert state.expired(1020.0)


def test_login_click_state_activation_cooldown():
    state = LoginClickState(deadline_mono=1000.0)
    assert state.can_activate(100.0)
    state.note_activate(100.0)
    assert not state.can_activate(110.0)
    assert not state.can_activate(114.0)
    assert state.can_activate(115.0)


def test_login_click_state_click_budget():
    state = LoginClickState(deadline_mono=1000.0)
    assert state.clicks == 0
    assert not state.note_click_missed()
    assert not state.note_click_missed()
    assert state.clicks == 2
    assert state.note_click_missed()
    assert state.clicks == 3


def test_login_click_state_min_interval():
    state = LoginClickState(deadline_mono=1000.0)
    assert state.should_attempt(100.0)
    state.note_attempt(100.0)
    assert not state.should_attempt(104.0)
    assert state.should_attempt(105.0)


def test_login_click_state_retry_interval_default():
    # The default interval is 5 s (GW2_LOGIN_CLICK_RETRY_SECS).
    state = LoginClickState(deadline_mono=1000.0)
    assert state.retry_interval_secs == 5
    assert state.should_attempt(100.0)
    state.note_attempt(100.0)
    assert not state.should_attempt(104.0)
    assert state.should_attempt(105.0)


def test_login_click_state_retry_interval_custom():
    state = LoginClickState(deadline_mono=1000.0, retry_interval_secs=5)
    assert state.retry_interval_secs == 5
    assert state.should_attempt(100.0)
    state.note_attempt(100.0)
    assert not state.should_attempt(104.0)
    assert state.should_attempt(105.0)


def test_login_click_state_retry_interval_invalid_falls_back():
    # Missing, unparsable, zero, and negative intervals all fall back
    # to the 5 s default — never a tight spin, never no retry.
    for bad in (None, "bogus", 0, -5):
        state = LoginClickState(deadline_mono=1000.0,
                                retry_interval_secs=bad)
        assert state.retry_interval_secs == 5


# --- config gate ---

def _fake_launcher(**overrides):
    launcher = types.SimpleNamespace(auto_click_login=False)
    for key, value in overrides.items():
        setattr(launcher, key, value)
    return launcher


def test_auto_click_config_flag_off():
    ok, reason = auto_click_config(_fake_launcher())
    assert not ok
    assert "off" in reason


def test_auto_click_config_flag_on():
    # Flag on is all it takes now: no template to resolve, no
    # screenshot tool to require.
    ok, reason = auto_click_config(_fake_launcher(auto_click_login=True))
    assert ok
    assert reason == ""


# --- click orchestration with stubbed xdotool ---

class _FakeRun:
    """Stand-in for subprocess.run: records commands."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return types.SimpleNamespace(returncode=0)


class _FakeClock:
    """time.sleep / time.monotonic with a clock that only advances
    when slept, so the 15 s verification window runs instantly."""

    def __init__(self, start=1000.0):
        self.now = start
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now


def _stub_clock(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(lc.time, "sleep", clock.sleep)
    monkeypatch.setattr(lc.time, "monotonic", clock.monotonic)
    return clock


def _stub_xdotool(monkeypatch, fake_run, geometries, active_wid="12345"):
    """getwindowgeometry yields `geometries` in order (the last one
    repeats), so a test can move the window between reads or resize
    it after the click. getmouselocation / getactivewindow are
    fixed."""
    calls = {"n": 0}

    def fake_check_output(cmd, **kwargs):
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            return "X=10\nY=20\nSCREEN=0\nWINDOW=99\n"
        if cmd[:2] == ["xdotool", "getwindowgeometry"]:
            idx = min(calls["n"], len(geometries) - 1)
            calls["n"] += 1
            x, y, w, h = geometries[idx]
            return f"X={x}\nY={y}\nWIDTH={w}\nHEIGHT={h}\nSCREEN=0\n"
        if cmd[:2] == ["xdotool", "getactivewindow"]:
            return active_wid
        raise AssertionError(f"unexpected xdotool call: {cmd}")

    # xdotool does not exist in this sandbox; the fake run stands
    # in for it. The click issues no screenshot command.
    monkeypatch.setattr(
        lc.shutil, "which",
        lambda name: f"/usr/bin/{name}" if name == "xdotool" else None)
    monkeypatch.setattr(lc, "run_cmd", fake_run)
    monkeypatch.setattr(lc, "check_output_cmd", fake_check_output)


def _click_calls(fake_run):
    """(mousemove targets, clicks) recorded."""
    moves = [c for c in fake_run.calls if c[:2] == ["xdotool", "mousemove"]]
    clicks = [c for c in fake_run.calls if c[:2] == ["xdotool", "click"]]
    return moves, clicks


LOGIN_GEOM = (100, 50, 1120, 976)
LEFT_GEOM = (100, 50, 1600, 900)


def test_attempt_click_happy_path(monkeypatch):
    # Geometry: login size for the check + re-read, then resized
    # after the click (login accepted, game takes over).
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run,
                  [LOGIN_GEOM, LOGIN_GEOM, LEFT_GEOM])
    clock = _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert clicked
    assert confirmed
    assert "clicked at (222, 634)" in reason
    # The reason names the geometry the click was derived from.
    assert "[window 1120x976+100+50]" in reason
    assert "1600x900" in reason
    moves, clicks = _click_calls(fake_run)
    # Move to the button (geometry origin 100,50 + offset 130,585),
    # then click, then the pointer restored to (10, 20).
    assert ["xdotool", "mousemove", "--sync", "222", "634"] in moves
    assert ["xdotool", "click", "1"] in clicks
    assert moves[-1] == ["xdotool", "mousemove", "10", "20"]
    # No screenshot tool anywhere in the click path.
    assert not any(c[0] == "import" for c in fake_run.calls)
    # The verification waited the settle, then polled the size.
    assert CLICK_SETTLE_SECS in clock.slept


def test_attempt_no_click_when_window_not_login_size(monkeypatch):
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [(100, 50, 1920, 1080)])
    _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert not clicked
    assert not confirmed
    assert "1920x1080" in reason
    assert "not the 1120x976 login window" in reason
    _, clicks = _click_calls(fake_run)
    assert clicks == []


def test_attempt_skips_when_window_not_active(monkeypatch):
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM], active_wid="99999")
    _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert not clicked
    assert not confirmed
    assert "did not become active" in reason
    _, clicks = _click_calls(fake_run)
    assert clicks == []
    # Activation is requested ONCE, then the active state is polled:
    # re-issuing windowactivate is what re-rings the desktop's
    # attention bell, so a refused activation must not hammer it.
    activates = [c for c in fake_run.calls
                 if c[:2] == ["xdotool", "windowactivate"]]
    assert len(activates) == 1


def test_attempt_click_still_login_size_is_not_terminal(monkeypatch):
    # The window never leaves the login size: the click happened,
    # but verification still sees it. That is (True, False) — a
    # retry, not a success and not a terminal failure.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM])
    clock = _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert clicked
    assert not confirmed
    assert "clicked at (222, 634)" in reason
    assert "still the 1120x976 login window" in reason
    assert "[window 1120x976+100+50]" in reason
    # The verification waited the settle, then polled the size for
    # the whole window (not a single 1 s check).
    assert CLICK_SETTLE_SECS in clock.slept
    assert clock.slept.count(1.0) >= CLICK_VERIFY_TIMEOUT_SECS - 4
    _, clicks = _click_calls(fake_run)
    assert clicks == [["xdotool", "click", "1"]]


def test_activation_skipped_when_already_active(monkeypatch):
    # The window is already active: windowactivate must not be issued
    # at all — a refused request is what rings the desktop's
    # attention bell, and an already-active window needs no request.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run,
                  [LOGIN_GEOM, LOGIN_GEOM, LEFT_GEOM])
    _stub_clock(monkeypatch)
    clicked, confirmed, _ = attempt_login_click("12345")
    assert clicked and confirmed
    activates = [c for c in fake_run.calls
                 if c[:2] == ["xdotool", "windowactivate"]]
    assert activates == []


def test_activation_cooldown_across_attempts(monkeypatch):
    # The window never becomes active: the first attempt issues one
    # windowactivate; a second attempt moments later must NOT issue
    # another (rate limit), it just reports waiting.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM], active_wid="99999")
    _stub_clock(monkeypatch)
    state = LoginClickState(deadline_mono=100000.0)
    clicked, confirmed, reason = attempt_login_click("12345", state)
    assert not clicked
    assert "did not become active" in reason
    clicked, confirmed, reason = attempt_login_click("12345", state)
    assert not clicked
    assert "waiting before re-activating" in reason
    activates = [c for c in fake_run.calls
                 if c[:2] == ["xdotool", "windowactivate"]]
    assert len(activates) == 1


def test_attempt_aborts_when_window_moves(monkeypatch):
    # Geometry changes between the check and the re-read right
    # before the click: the offset no longer maps to the screen, so
    # no click happens from the stale coordinates.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run,
                  [(100, 50, 1120, 976), (300, 60, 1120, 976)])
    _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert not clicked
    assert not confirmed
    assert "window moved during match" in reason
    assert "1120x976+100+50" in reason
    assert "1120x976+300+60" in reason
    moves, clicks = _click_calls(fake_run)
    assert clicks == []
    # No move to the button at all — only the pointer restore.
    assert moves == [["xdotool", "mousemove", "10", "20"]]


def test_moved_window_between_attempts_changes_click_point(monkeypatch):
    # Two attempts, window at a different place each time: the click
    # point must follow the FRESH geometry, not the first attempt's.
    _stub_clock(monkeypatch)
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run,
                  [LOGIN_GEOM, LOGIN_GEOM, LEFT_GEOM])
    clicked, confirmed, _ = attempt_login_click("12345")
    assert clicked and confirmed
    moves, _ = _click_calls(fake_run)
    assert ["xdotool", "mousemove", "--sync", "222", "634"] in moves

    moved = (200, 60, 1120, 976)
    moved_left = (200, 60, 1600, 900)
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run,
                  [moved, moved, moved_left])
    clicked, confirmed, _ = attempt_login_click("12345")
    assert clicked and confirmed
    moves, _ = _click_calls(fake_run)
    assert ["xdotool", "mousemove", "--sync", "322", "644"] in moves


def test_attempt_confirms_when_window_is_gone(monkeypatch):
    # The window id goes invalid after the click (the game
    # transitioned into a new window, or exited): there is nothing
    # left to click, so that counts as left, not as a miss.
    fake_run = _FakeRun()
    calls = {"n": 0}

    def fake_check_output(cmd, **kwargs):
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            return "X=10\nY=20\nSCREEN=0\nWINDOW=99\n"
        if cmd[:2] == ["xdotool", "getwindowgeometry"]:
            calls["n"] += 1
            if calls["n"] <= 2:
                return "X=100\nY=50\nWIDTH=1120\nHEIGHT=976\nSCREEN=0\n"
            raise AssertionError("window gone")
        if cmd[:2] == ["xdotool", "getwindowname"]:
            raise AssertionError("window gone")
        if cmd[:2] == ["xdotool", "getactivewindow"]:
            return "12345"
        raise AssertionError(f"unexpected xdotool call: {cmd}")

    monkeypatch.setattr(
        lc.shutil, "which",
        lambda name: f"/usr/bin/{name}" if name == "xdotool" else None)
    monkeypatch.setattr(lc, "run_cmd", fake_run)
    monkeypatch.setattr(lc, "check_output_cmd", fake_check_output)
    _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert clicked
    assert confirmed
    assert "window is gone" in reason


def test_attempt_unverified_when_geometry_fails_but_window_exists(monkeypatch):
    # xdotool fails to read the geometry after the click, but the
    # window still exists: that is UNVERIFIED, not "gone" — the
    # click must not be marked confirmed.
    fake_run = _FakeRun()
    calls = {"n": 0}

    def fake_check_output(cmd, **kwargs):
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            return "X=10\nY=20\nSCREEN=0\nWINDOW=99\n"
        if cmd[:2] == ["xdotool", "getwindowgeometry"]:
            calls["n"] += 1
            if calls["n"] <= 2:
                return "X=100\nY=50\nWIDTH=1120\nHEIGHT=976\nSCREEN=0\n"
            raise AssertionError("geometry unreadable")
        if cmd[:2] == ["xdotool", "getwindowname"]:
            return "Guild Wars 2 - alt\n"
        if cmd[:2] == ["xdotool", "getactivewindow"]:
            return "12345"
        raise AssertionError(f"unexpected xdotool call: {cmd}")

    monkeypatch.setattr(
        lc.shutil, "which",
        lambda name: f"/usr/bin/{name}" if name == "xdotool" else None)
    monkeypatch.setattr(lc, "run_cmd", fake_run)
    monkeypatch.setattr(lc, "check_output_cmd", fake_check_output)
    _stub_clock(monkeypatch)
    clicked, confirmed, reason = attempt_login_click("12345")
    assert clicked
    assert not confirmed
    assert "could not read window geometry" in reason
    _, clicks = _click_calls(fake_run)
    assert clicks == [["xdotool", "click", "1"]]


def test_no_template_machinery_left_in_module():
    # The click path is geometric: no template matching, no
    # screenshot helper, no capture helper.
    for name in ("find_login_button", "find_login_button_in_files",
                 "capture_window_screenshot", "capture_login_window",
                 "bundled_login_template_path",
                 "bundled_login_template_paths",
                 "resolve_login_template_path",
                 "resolve_login_template_paths",
                 "geometry_matches_screenshot"):
        assert not hasattr(lc, name), name
    params = list(inspect.signature(attempt_login_click).parameters)
    assert params == ["wid", "state"]
    params = list(inspect.signature(maybe_click_login).parameters)
    assert params == ["state", "wid", "name", "now", "log", "spacing_dir",
                      "spacing_secs"]


# --- maybe_click_login: retries, deadline, give-up ---

def test_maybe_click_login_gives_up(monkeypatch):
    state = LoginClickState(deadline_mono=1000.0)
    # The deadline runs from first activation, so anchor it: the
    # window became active at 880, giving a 120 s window to 1000.
    state.note_activated(880.0)
    state.done = False
    logged = []
    maybe_click_login(state, "12345", "alt", 1000.0, log=logged.append)
    assert state.done
    assert state.gave_up
    assert state.give_up_reason == "120s deadline expired"
    assert any("gave up" in line for line in logged)
    # Second call is a no-op.
    maybe_click_login(state, "12345", "alt", 1001.0, log=logged.append)
    assert len([line for line in logged if "gave up" in line]) == 1


def test_maybe_click_login_deadline_counts_from_first_activation(monkeypatch):
    """The click deadline is anchored when the window first becomes
    active, not when the supervisor first sees it — and not at hunt
    start. A window sighted 150 s after hunt start, whose activation
    keeps being refused, must not burn its 120 s while it was never
    usable."""
    calls = []

    def fake_attempt(*args, **kwargs):
        calls.append(args)
        return False, False, "window is 1920x1080, not the 1120x976 login window"

    monkeypatch.setattr(lc, "attempt_login_click", fake_attempt)
    hunt_start = 1000.0
    sighting = hunt_start + 150.0
    # Exactly how the supervisor constructs the state on first
    # sighting: deadline = sighting + timeout (a placeholder until
    # the first activation re-anchors it).
    state = LoginClickState(deadline_mono=sighting + LOGIN_CLICK_TIMEOUT_SECS)
    logged = []
    # Never activated: far past the nominal deadline, still alive.
    maybe_click_login(state, "12345", "alt", sighting, log=logged.append)
    assert len(calls) == 1
    assert not state.done
    maybe_click_login(state, "12345", "alt",
                      sighting + 1000.0, log=logged.append)
    assert len(calls) == 2
    assert not state.done
    assert not any("gave up" in line for line in logged)
    # The window becomes active at sighting + 1000: the 120 s window
    # runs from there.
    state.note_activated(sighting + 1000.0)
    maybe_click_login(state, "12345", "alt",
                      sighting + 1000.0 + 100.0, log=logged.append)
    assert len(calls) == 3
    assert not state.done
    maybe_click_login(state, "12345", "alt",
                      sighting + 1000.0 + LOGIN_CLICK_TIMEOUT_SECS,
                      log=logged.append)
    assert state.done and state.gave_up
    assert any("gave up" in line for line in logged)


def test_slow_transition_retries_then_confirms(monkeypatch):
    """Regression: a window still at the login size after the first
    click is a slow login transition (or a miss), not a terminal
    failure and not a success. The launch retries from fresh state
    and only finishes once the window has left the login size."""
    script = iter([
        (True, False, "clicked at (222, 634) [window 1120x976+100+50], "
                      "but the window is still the 1120x976 login window"),
        (True, True, "clicked at (222, 634) [window 1120x976+100+50]; "
                     "window is now 1600x900"),
    ])
    monkeypatch.setattr(lc, "attempt_login_click",
                        lambda *a, **k: next(script))
    state = LoginClickState(deadline_mono=100000.0)
    state.note_activated(100.0)
    logged = []
    maybe_click_login(state, "12345", "alt", 100.0, log=logged.append)
    assert state.clicks == 1
    assert not state.done
    assert any("retrying (click 1 of 3)" in line for line in logged)
    maybe_click_login(state, "12345", "alt", 116.0, log=logged.append)
    assert state.done
    assert not state.gave_up
    assert any("Auto-clicked LOG IN" in line for line in logged)


def test_maybe_click_gives_up_after_three_missed_clicks(monkeypatch):
    """Three clicks, window still at the login size every time: the
    launch gives up with the saved-login hint, and a fourth call is
    a no-op."""
    calls = []

    def fake_attempt(*args, **kwargs):
        calls.append(1)
        return (True, False, "clicked at (222, 634) "
                             "[window 1120x976+100+50], but the window "
                             "is still the 1120x976 login window")

    monkeypatch.setattr(lc, "attempt_login_click", fake_attempt)
    state = LoginClickState(deadline_mono=100000.0)
    state.note_activated(100.0)
    logged = []
    for t in (100.0, 116.0, 132.0, 148.0):
        maybe_click_login(state, "12345", "alt", t, log=logged.append)
    assert len(calls) == MAX_CLICKS_PER_LAUNCH
    assert state.done and state.gave_up
    assert any("still the 1120x976 login window after 3 clicks" in line
               for line in logged)
    assert any("saved login" in line for line in logged)


# --- cross-account click spacing ---

from gw2_alt_gui.login_click import (
    LOGIN_CLICK_SPACING_SECS,
    record_login_click,
    wait_login_click_spacing,
)


def test_click_spacing_waits_the_remainder(tmp_path):
    # Another account clicked 1 s ago: this supervisor waits ~2 s.
    slept = []
    record_login_click(tmp_path, now=1000.0)
    wait_login_click_spacing(tmp_path, now=1001.0, sleep=slept.append)
    assert len(slept) == 1
    assert abs(slept[0] - (LOGIN_CLICK_SPACING_SECS - 1.0)) < 1e-9


def test_click_spacing_no_wait_when_gap_elapsed(tmp_path):
    slept = []
    record_login_click(tmp_path, now=1000.0)
    wait_login_click_spacing(tmp_path, now=1000.0 + LOGIN_CLICK_SPACING_SECS,
                             sleep=slept.append)
    assert slept == []


def test_click_spacing_no_wait_without_stamp(tmp_path):
    slept = []
    wait_login_click_spacing(tmp_path, now=1000.0, sleep=slept.append)
    assert slept == []


def test_click_spacing_no_wait_when_stamp_is_in_the_future(tmp_path):
    # A stamp ahead of now (clock change, stale file) never blocks.
    slept = []
    record_login_click(tmp_path, now=2000.0)
    wait_login_click_spacing(tmp_path, now=1000.0, sleep=slept.append)
    assert slept == []


def test_click_spacing_no_wait_when_stamp_unreadable(tmp_path):
    slept = []
    (tmp_path / ".last-login-click").write_text("not-a-number\n")
    wait_login_click_spacing(tmp_path, now=1000.0, sleep=slept.append)
    assert slept == []


def test_click_spacing_no_wait_when_runtime_dir_is_none():
    # spacing_dir=None (e.g. a direct maybe_click_login caller that
    # has no runtime dir) skips the spacing entirely.
    wait_login_click_spacing(None, now=1000.0,
                             sleep=lambda s: (_ for _ in ()).throw(
                                 AssertionError("must not sleep")))


def test_record_login_click_is_atomic_and_never_raises(tmp_path):
    record_login_click(tmp_path, now=1000.0)
    assert (tmp_path / ".last-login-click").read_text().strip() == "1000.0"
    record_login_click(tmp_path, now=1001.5)
    assert (tmp_path / ".last-login-click").read_text().strip() == "1001.5"
    record_login_click(None, now=1001.5)  # no raise


def test_maybe_click_login_records_its_click(tmp_path, monkeypatch):
    # A click through maybe_click_login records the shared stamp, so
    # the next account's supervisor waits its turn.
    def fake_attempt(wid, state=None):
        return True, True, "clicked at (122, 584) [window 1120x976+0+0]"

    monkeypatch.setattr(lc, "attempt_login_click", fake_attempt)
    monkeypatch.setattr(lc, "wait_login_click_spacing",
                        lambda *args, **kwargs: None)
    state = LoginClickState(deadline_mono=10000.0)
    logged = []
    maybe_click_login(state, "12345", "alt", 1000.0, log=logged.append,
                      spacing_dir=tmp_path)
    assert state.done
    assert (tmp_path / ".last-login-click").exists()


def test_maybe_click_login_waits_spacing_before_clicking(
        tmp_path, monkeypatch):
    # The wait happens before the click, not after: a recent stamp
    # from another account delays this account's attempt.
    waited = []
    record_login_click(tmp_path, now=1000.0)

    def fake_wait(runtime_dir, now=None, sleep=None, spacing_secs=None):
        waited.append(runtime_dir)

    def fake_attempt(wid, state=None):
        return False, False, "game window did not become active"

    monkeypatch.setattr(lc, "wait_login_click_spacing", fake_wait)
    monkeypatch.setattr(lc, "attempt_login_click", fake_attempt)
    state = LoginClickState(deadline_mono=10000.0)
    maybe_click_login(state, "12345", "alt", 1000.0, log=lambda line: None,
                      spacing_dir=tmp_path)
    assert waited == [tmp_path]


# --- configurable timings: activation retry, give-up reasons ---

def test_login_click_state_activation_retry_configurable():
    state = LoginClickState(deadline_mono=1000.0, activation_retry_secs=60)
    assert state.activation_retry_secs == 60
    state.note_activate(100.0)
    assert not state.can_activate(150.0)
    assert state.can_activate(160.0)


def test_login_click_state_activation_retry_invalid_falls_back():
    # Missing, unparsable, zero, and negative values all fall back to
    # the 15 s default — a refused activation must not re-ring the
    # desktop attention bell on every attempt.
    for bad in (None, "bogus", 0, -5):
        state = LoginClickState(deadline_mono=1000.0,
                                activation_retry_secs=bad)
        assert state.activation_retry_secs == 15


def test_timing_constants_are_the_relaxed_defaults():
    from gw2_alt_gui.login_click import (
        ACTIVATION_RETRY_MIN_SECS,
        LOGIN_CLICK_MIN_INTERVAL_SECS,
        LOGIN_CLICK_SPACING_SECS,
    )

    assert ACTIVATION_RETRY_MIN_SECS == 15  # was 30
    assert LOGIN_CLICK_MIN_INTERVAL_SECS == 5  # was 10
    assert LOGIN_CLICK_SPACING_SECS == 3.0


def test_maybe_click_login_give_up_reason_deadline():
    state = LoginClickState(deadline_mono=1000.0)
    state.note_activated(880.0)
    logged = []
    maybe_click_login(state, "12345", "alt", 1000.0, log=logged.append)
    assert state.done and state.gave_up
    assert state.give_up_reason == "120s deadline expired"


def test_maybe_click_login_give_up_reason_budget(monkeypatch):
    def fake_attempt(wid, state=None):
        return True, False, "still the 1120x976 login window"

    monkeypatch.setattr(lc, "attempt_login_click", fake_attempt)
    state = LoginClickState(deadline_mono=10000.0)
    logged = []
    for i in range(MAX_CLICKS_PER_LAUNCH):
        maybe_click_login(state, "12345", "alt", 1000.0 + i * 5.0,
                          log=logged.append)
    assert state.done and state.gave_up
    assert state.give_up_reason == "click budget spent, 3 missed clicks"


def test_maybe_click_login_spacing_secs_param(tmp_path, monkeypatch):
    # A custom spacing reaches wait_login_click_spacing (the
    # supervisor passes GW2_LOGIN_CLICK_SPACING_SECS through).
    waited = []

    def fake_wait(runtime_dir, now=None, sleep=None, spacing_secs=None):
        waited.append(spacing_secs)

    def fake_attempt(wid, state=None):
        return False, False, "game window did not become active"

    monkeypatch.setattr(lc, "wait_login_click_spacing", fake_wait)
    monkeypatch.setattr(lc, "attempt_login_click", fake_attempt)
    state = LoginClickState(deadline_mono=10000.0)
    maybe_click_login(state, "12345", "alt", 1000.0, log=lambda l: None,
                      spacing_dir=tmp_path, spacing_secs=7.5)
    assert waited == [7.5]


def test_click_spacing_custom_value(tmp_path):
    slept = []
    record_login_click(tmp_path, now=1000.0)
    wait_login_click_spacing(tmp_path, now=1001.0, sleep=slept.append,
                             spacing_secs=10.0)
    assert len(slept) == 1
    assert abs(slept[0] - 9.0) < 1e-9


# --- 2FA dismiss: one click at origin + measured offset ---

from gw2_alt_gui.login_click import dismiss_2fa_prompt


def _stub_2fa_world(monkeypatch, geometry=None, coverer=None,
                    xdotool=True):
    """Stub the X11 helpers dismiss_2fa_prompt needs."""
    run_calls = []
    monkeypatch.setattr(lc, "run_cmd",
                        lambda cmd, **kw: run_calls.append(list(cmd)) or
                        types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(lc, "get_mouse_location", lambda: (0, 0))
    monkeypatch.setattr(lc, "_ensure_active", lambda wid, state=None:
                        (True, ""))
    monkeypatch.setattr(lc, "_window_geometry",
                        lambda wid: geometry)
    monkeypatch.setattr(lc, "_find_coverer", lambda wid, x, y: coverer)
    monkeypatch.setattr(lc.shutil, "which",
                        lambda name: "/usr/bin/xdotool" if xdotool else None)
    return run_calls


def test_dismiss_2fa_clicks_at_origin_plus_offset(monkeypatch):
    # The offset is anchored to the window's top-left corner and
    # scaled by height only (scale 1080/584 here), never a width
    # fraction of the live window: x = 100 + 0.5*1204*1080/584.
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080})
    logged = []
    assert dismiss_2fa_prompt("12345", (0.5, 0.5), "alt", log=logged.append)
    assert ["xdotool", "mousemove", "--sync", "1213", "590"] in run_calls
    assert ["xdotool", "click", "1"] in run_calls
    # The pointer is restored afterwards.
    assert ["xdotool", "mousemove", "0", "0"] in run_calls
    assert any("2FA dismiss clicked for alt: clicked at (1213, 590)"
               in line for line in logged)


def test_dismiss_2fa_no_offset_never_clicks(monkeypatch):
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080})
    logged = []
    assert not dismiss_2fa_prompt("12345", None, "alt", log=logged.append)
    assert run_calls == []
    assert logged == []


def test_dismiss_2fa_covered_button_skips(monkeypatch):
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080},
        coverer=(777, "Firefox"))
    logged = []
    assert not dismiss_2fa_prompt("12345", (0.5, 0.5), "alt",
                                  log=logged.append)
    assert not any(c[:2] == ["xdotool", "click"] for c in run_calls)
    assert any("covered by" in line for line in logged)


def test_dismiss_2fa_no_geometry_skips(monkeypatch):
    run_calls = _stub_2fa_world(monkeypatch, geometry=None)
    logged = []
    assert not dismiss_2fa_prompt("12345", (0.5, 0.5), "alt",
                                  log=logged.append)
    assert not any(c[:2] == ["xdotool", "click"] for c in run_calls)
    assert any("could not read window geometry" in line for line in logged)


def test_dismiss_2fa_no_xdotool_skips(monkeypatch):
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080}, xdotool=False)
    logged = []
    assert not dismiss_2fa_prompt("12345", (0.5, 0.5), "alt",
                                  log=logged.append)
    assert run_calls == []
    assert any("xdotool is missing" in line for line in logged)


# --- 2FA click point: measured offset + height-scaling anchor rule ---

from gw2_alt_gui.login_click import (
    TWO_FA_BUTTON_OFFSET_FRAC,
    TWO_FA_REFERENCE_HEIGHT,
    TWO_FA_REFERENCE_WIDTH,
    two_fa_click_point,
)


def test_two_fa_measured_offset_reproduces_the_capture():
    # The reference capture is 1204x584; the REMIND ME LATER centre
    # is (255, 345) px in it.
    assert TWO_FA_REFERENCE_WIDTH == 1204
    assert TWO_FA_REFERENCE_HEIGHT == 584
    assert TWO_FA_BUTTON_OFFSET_FRAC == (0.212, 0.591)
    assert two_fa_click_point(
        {"x": 0, "y": 0, "width": 1204, "height": 584},
        TWO_FA_BUTTON_OFFSET_FRAC) == (255, 345)


def test_two_fa_click_point_scales_by_height_only():
    # At double the reference height the offset doubles on both
    # axes; at the reference height but a WIDER window the point
    # does not move — the button is anchored to the left edge, so
    # the live width never enters the computation.
    assert two_fa_click_point(
        {"x": 0, "y": 0, "width": 2408, "height": 1168},
        TWO_FA_BUTTON_OFFSET_FRAC) == (510, 690)
    assert two_fa_click_point(
        {"x": 0, "y": 0, "width": 1920, "height": 584},
        TWO_FA_BUTTON_OFFSET_FRAC) == (255, 345)
    assert two_fa_click_point(
        {"x": 100, "y": 50, "width": 1920, "height": 584},
        TWO_FA_BUTTON_OFFSET_FRAC) == (355, 395)
