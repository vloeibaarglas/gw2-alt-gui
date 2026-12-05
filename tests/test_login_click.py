"""LOG IN auto-click: geometric click + straight-line sequence
(no display, no game).

The click is window origin + a measured fixed offset into the
1120x976 login window — no screenshot, no template matching, no
activation. These tests drive click_login_button / click_2fa_button
/ LoginSequence with stubbed-out xdotool (a fake clock stands in for
time.sleep / time.monotonic, so the sequence's waits run instantly)."""
import inspect
import types

import gw2_alt_gui.login_click as lc
from gw2_alt_gui.login_click import (
    AUTOPLAY_WAIT_SECS,
    FINAL_WAIT_SECS,
    LOGIN_BUTTON_OFFSET_FRAC,
    LOGIN_WINDOW_HEIGHT,
    LOGIN_WINDOW_WIDTH,
    POST_LOGIN_DELAY_SECS,
    LoginSequence,
    auto_click_config,
    click_2fa_button,
    click_login_button,
    click_point,
    is_login_size,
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
    """Stand-in for subprocess.run: records commands, and tracks the
    pointer the way a real X server would — a mousemove moves it,
    so getmouselocation (below) reads back where the pointer
    actually is. Tests that simulate the user moving the mouse set
    `pointer` directly."""

    def __init__(self):
        self.calls = []
        self.pointer = (10, 20)

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if cmd[:2] == ["xdotool", "mousemove"]:
            if len(cmd) > 3 and cmd[2] == "--sync":
                # Combined mousemove --sync X Y click 1.
                self.pointer = (int(cmd[3]), int(cmd[4]))
            else:
                self.pointer = (int(cmd[2]), int(cmd[3]))
        return types.SimpleNamespace(returncode=0)


class _FakeClock:
    """time.sleep / time.monotonic with a clock that only advances
    when slept."""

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


def _stub_xdotool(monkeypatch, fake_run, geometries, mouse_readings=None):
    """getwindowgeometry yields `geometries` in order (the last one
    repeats), so a test can move the window between reads.
    getmouselocation reads the fake pointer (which the fake run
    moves on mousemove) — or, when `mouse_readings` is given, the
    readings in order, so a test can have the user move the mouse
    between the click's own pointer reads."""
    calls = {"n": 0}
    readings = list(mouse_readings or [])

    def fake_check_output(cmd, **kwargs):
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            if readings:
                x, y = readings.pop(0)
            else:
                x, y = fake_run.pointer
            return f"X={x}\nY={y}\nSCREEN=0\nWINDOW=99\n"
        if cmd[:2] == ["xdotool", "getwindowgeometry"]:
            idx = min(calls["n"], len(geometries) - 1)
            calls["n"] += 1
            x, y, w, h = geometries[idx]
            return f"X={x}\nY={y}\nWIDTH={w}\nHEIGHT={h}\nSCREEN=0\n"
        raise AssertionError(f"unexpected xdotool call: {cmd}")

    # xdotool does not exist in this sandbox; the fake run stands
    # in for it. The click issues no screenshot command.
    monkeypatch.setattr(
        lc.shutil, "which",
        lambda name: f"/usr/bin/{name}" if name == "xdotool" else None)
    monkeypatch.setattr(lc, "run_cmd", fake_run)
    monkeypatch.setattr(lc, "check_output_cmd", fake_check_output)


def _click_calls(fake_run):
    """(mousemove targets, clicks, raises, activates) recorded.
    The click is one invocation — mousemove --sync X Y click 1 —
    so a click is a mousemove command containing "click"."""
    moves = [c for c in fake_run.calls if c[:2] == ["xdotool", "mousemove"]]
    clicks = [c for c in fake_run.calls
              if c[:2] == ["xdotool", "click"]
              or (c[:2] == ["xdotool", "mousemove"] and "click" in c)]
    raises = [c for c in fake_run.calls
              if c[:2] == ["xdotool", "windowraise"]]
    activates = [c for c in fake_run.calls
                 if c[:2] == ["xdotool", "windowactivate"]]
    return moves, clicks, raises, activates


LOGIN_GEOM = (100, 50, 1120, 976)


def test_click_login_happy_path(monkeypatch):
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM, LOGIN_GEOM])
    _stub_clock(monkeypatch)
    clicked, reason = click_login_button("12345", "alt")
    assert clicked
    assert reason == ("clicked at (222, 634) "
                      "[window 1120x976+100+50]")
    moves, clicks, raises, activates = _click_calls(fake_run)
    # Raise, then one invocation for the click (mousemove --sync X Y
    # click 1), then the pointer restored.
    assert ["xdotool", "windowraise", "12345"] in raises
    assert ["xdotool", "mousemove", "--sync", "222", "634", "click", "1"] \
        in moves
    assert clicks == [["xdotool", "mousemove", "--sync", "222", "634",
                       "click", "1"]]
    assert moves[-1] == ["xdotool", "mousemove", "10", "20"]
    # No activation anywhere in the click path, and no screenshot
    # tool either.
    assert activates == []
    assert not any(c[0] == "import" for c in fake_run.calls)


def test_click_login_no_click_when_window_not_login_size(monkeypatch):
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [(100, 50, 1920, 1080)])
    _stub_clock(monkeypatch)
    clicked, reason = click_login_button("12345", "alt")
    assert not clicked
    assert "1920x1080" in reason
    assert "not the 1120x976 login window" in reason
    _, clicks, _, _ = _click_calls(fake_run)
    assert clicks == []


def test_click_login_aborts_when_window_moves(monkeypatch):
    # Geometry changes between the check and the re-read right
    # before the click: the offset no longer maps to the screen, so
    # no click happens from the stale coordinates.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run,
                  [(100, 50, 1120, 976), (300, 60, 1120, 976)])
    _stub_clock(monkeypatch)
    clicked, reason = click_login_button("12345", "alt")
    assert not clicked
    assert "window moved during match" in reason
    assert "1120x976+100+50" in reason
    assert "1120x976+300+60" in reason
    moves, clicks, _, _ = _click_calls(fake_run)
    assert clicks == []
    # No move to the button at all — only the pointer restore is
    # absent too: the click never started, so nothing moved.
    assert moves == []


def test_moved_window_between_attempts_changes_click_point(monkeypatch):
    # Two attempts, window at a different place each time: the click
    # point must follow the FRESH geometry, not the first attempt's.
    _stub_clock(monkeypatch)
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM, LOGIN_GEOM])
    clicked, _ = click_login_button("12345", "alt")
    assert clicked
    moves, _, _, _ = _click_calls(fake_run)
    assert ["xdotool", "mousemove", "--sync", "222", "634", "click", "1"] \
        in moves

    moved = (200, 60, 1120, 976)
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [moved, moved])
    clicked, _ = click_login_button("12345", "alt")
    assert clicked
    moves, _, _, _ = _click_calls(fake_run)
    assert ["xdotool", "mousemove", "--sync", "322", "644", "click", "1"] \
        in moves


def test_click_login_no_geometry_skips(monkeypatch):
    fake_run = _FakeRun()

    def fake_check_output(cmd, **kwargs):
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            return "X=10\nY=20\nSCREEN=0\nWINDOW=99\n"
        raise AssertionError("geometry unreadable")

    monkeypatch.setattr(
        lc.shutil, "which",
        lambda name: f"/usr/bin/{name}" if name == "xdotool" else None)
    monkeypatch.setattr(lc, "run_cmd", fake_run)
    monkeypatch.setattr(lc, "check_output_cmd", fake_check_output)
    _stub_clock(monkeypatch)
    clicked, reason = click_login_button("12345", "alt")
    assert not clicked
    assert "could not read window geometry" in reason
    _, clicks, _, _ = _click_calls(fake_run)
    assert clicks == []


def test_click_login_no_xdotool_skips(monkeypatch):
    fake_run = _FakeRun()
    monkeypatch.setattr(lc.shutil, "which", lambda name: None)
    monkeypatch.setattr(lc, "run_cmd", fake_run)
    clicked, reason = click_login_button("12345", "alt")
    assert not clicked
    assert reason == "xdotool is missing"
    assert fake_run.calls == []


def test_no_activation_or_template_machinery_left_in_module():
    # The click path is geometric and activation-free: no
    # windowactivate caller, no template matching, no screenshot
    # helper, no verify-and-retry state.
    for name in ("_ensure_active", "get_active_window",
                 "attempt_login_click", "LoginClickState",
                 "maybe_click_login", "dismiss_2fa_prompt",
                 "_verify_left_login_size", "MAX_CLICKS_PER_LAUNCH",
                 "LOGIN_CLICK_TIMEOUT_SECS", "CLICK_VERIFY_TIMEOUT_SECS",
                 "find_login_button", "find_login_button_in_files",
                 "capture_window_screenshot", "capture_login_window",
                 "bundled_login_template_path",
                 "bundled_login_template_paths",
                 "resolve_login_template_path",
                 "resolve_login_template_paths",
                 "geometry_matches_screenshot"):
        assert not hasattr(lc, name), name
    params = list(inspect.signature(click_login_button).parameters)
    assert params == ["wid", "name", "trace"]
    params = list(inspect.signature(click_2fa_button).parameters)
    assert params == ["wid", "offset_frac", "name", "trace"]


def test_sequence_wait_constants_are_jerrys_flow():
    # 3 s after the LOG IN click, 5 s for auto-play, 10 s final.
    assert POST_LOGIN_DELAY_SECS == 3.0
    assert AUTOPLAY_WAIT_SECS == 5.0
    assert FINAL_WAIT_SECS == 10.0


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
    # spacing_dir=None (e.g. a direct LoginSequence caller that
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


def test_click_spacing_custom_value(tmp_path):
    slept = []
    record_login_click(tmp_path, now=1000.0)
    wait_login_click_spacing(tmp_path, now=1001.0, sleep=slept.append,
                             spacing_secs=10.0)
    assert len(slept) == 1
    assert abs(slept[0] - 9.0) < 1e-9


# --- 2FA click: one click at origin + measured offset ---

def _stub_2fa_world(monkeypatch, geometry=None, coverer=None,
                    xdotool=True):
    """Stub the X11 helpers click_2fa_button needs. The fake pointer
    starts at (0, 0) and moves on mousemove, like a real X server."""
    run_calls = []
    pointer = {"xy": (0, 0)}

    def fake_run(cmd, **kw):
        run_calls.append(list(cmd))
        if cmd[:2] == ["xdotool", "mousemove"]:
            if len(cmd) > 3 and cmd[2] == "--sync":
                pointer["xy"] = (int(cmd[3]), int(cmd[4]))
            else:
                pointer["xy"] = (int(cmd[2]), int(cmd[3]))
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(lc, "run_cmd", fake_run)
    monkeypatch.setattr(lc, "get_mouse_location",
                        lambda: pointer["xy"])
    monkeypatch.setattr(lc, "_window_geometry",
                        lambda wid: geometry)
    monkeypatch.setattr(lc, "_find_coverer", lambda wid, x, y: coverer)
    monkeypatch.setattr(lc.shutil, "which",
                        lambda name: "/usr/bin/xdotool" if xdotool else None)
    return run_calls


def test_click_2fa_at_origin_plus_offset(monkeypatch):
    # The offset is anchored to the window's top-left corner and
    # scaled by height only (scale 1080/584 here), never a width
    # fraction of the live window: x = 100 + 0.5*1204*1080/584.
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080})
    clicked, reason = click_2fa_button("12345", (0.5, 0.5), "alt")
    assert clicked
    assert reason == ("clicked at (1213, 590) "
                      "[window 1920x1080+100+50]")
    assert ["xdotool", "windowraise", "12345"] in run_calls
    assert ["xdotool", "mousemove", "--sync", "1213", "590", "click", "1"] \
        in run_calls
    # The pointer is restored afterwards, and no activation.
    assert ["xdotool", "mousemove", "0", "0"] in run_calls
    assert not any(c[:2] == ["xdotool", "windowactivate"]
                   for c in run_calls)


def test_click_2fa_at_login_size(monkeypatch):
    # At the 1120x976 login size the 2FA click lands at (527, 627)
    # absolute for a window at (100, 50) — (427, 577) relative — the
    # REMIND ME LATER position, well right of the LOG IN button at
    # (122, 584) relative.
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1120,
                               "height": 976})
    clicked, reason = click_2fa_button(
        "12345", (0.212, 0.591), "alt")
    assert clicked
    assert ["xdotool", "mousemove", "--sync", "527", "627", "click", "1"] \
        in run_calls
    assert reason == ("clicked at (527, 627) "
                      "[window 1120x976+100+50]")


def test_click_2fa_no_offset_never_clicks(monkeypatch):
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080})
    clicked, reason = click_2fa_button("12345", None, "alt")
    assert not clicked
    assert reason == "button offset not configured"
    assert run_calls == []


def test_click_2fa_covered_button_skips(monkeypatch):
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080},
        coverer=(777, "Firefox"))
    clicked, reason = click_2fa_button("12345", (0.5, 0.5), "alt")
    assert not clicked
    assert "REMIND ME LATER button covered by 'Firefox'" in reason
    assert not any(c[:2] == ["xdotool", "click"] for c in run_calls)


def test_click_2fa_no_geometry_skips(monkeypatch):
    run_calls = _stub_2fa_world(monkeypatch, geometry=None)
    clicked, reason = click_2fa_button("12345", (0.5, 0.5), "alt")
    assert not clicked
    assert reason == "could not read window geometry"
    assert not any(c[:2] == ["xdotool", "click"] for c in run_calls)


def test_click_2fa_no_xdotool_skips(monkeypatch):
    run_calls = _stub_2fa_world(
        monkeypatch, geometry={"x": 100, "y": 50, "width": 1920,
                               "height": 1080}, xdotool=False)
    clicked, reason = click_2fa_button("12345", (0.5, 0.5), "alt")
    assert not clicked
    assert reason == "xdotool is missing"
    assert run_calls == []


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


# --- LoginSequence: Jerry's straight-line flow ---

LEFT_GEOM = {"x": 100, "y": 50, "width": 1600, "height": 900}
LOGIN_GEOM_DICT = {"x": 100, "y": 50, "width": 1120, "height": 976}


class _SeqWorld:
    """Stub X11 world for a LoginSequence: the window is the login
    window until `main_visible` is set, then it is the main window.
    Records run_cmd calls; the fake clock is shared with the
    sequence (its _clicked_mono comes from lc.time.monotonic)."""

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.clock = _FakeClock()
        monkeypatch.setattr(lc.time, "sleep", self.clock.sleep)
        monkeypatch.setattr(lc.time, "monotonic", self.clock.monotonic)
        self.run_calls = []
        # The fake pointer starts at (0, 0) and moves on mousemove,
        # like a real X server. A test simulates the user by setting
        # `self.pointer` directly between steps, or by pushing
        # scripted readings into `self.mouse_readings` (consumed in
        # order by getmouselocation, before the stateful pointer).
        self.pointer = [0, 0]
        self.mouse_readings = []

        def fake_run(cmd, **kw):
            self.run_calls.append(list(cmd))
            if cmd[:2] == ["xdotool", "mousemove"]:
                if len(cmd) > 3 and cmd[2] == "--sync":
                    self.pointer = [int(cmd[3]), int(cmd[4])]
                else:
                    self.pointer = [int(cmd[2]), int(cmd[3])]
            return types.SimpleNamespace(returncode=0)

        monkeypatch.setattr(lc, "run_cmd", fake_run)

        def fake_mouse_location():
            if self.mouse_readings:
                return self.mouse_readings.pop(0)
            return tuple(self.pointer)

        monkeypatch.setattr(lc, "get_mouse_location",
                            fake_mouse_location)
        monkeypatch.setattr(lc.shutil, "which",
                            lambda name: f"/usr/bin/{name}"
                            if name == "xdotool" else None)
        self.main_visible = False
        self.coverer = None
        monkeypatch.setattr(lc, "_window_geometry",
                            lambda wid: LEFT_GEOM if self.main_visible
                            else dict(LOGIN_GEOM_DICT))
        monkeypatch.setattr(lc, "_find_coverer",
                            lambda wid, x, y: self.coverer)

    def step(self, seq, t, prepare=None):
        """One hunt iteration at fake time `t`."""
        self.clock.now = t
        return seq.step("12345", t, prepare=prepare)

    def clicks(self):
        # One invocation per click: mousemove --sync X Y click 1.
        return [c for c in self.run_calls
                if c[:2] == ["xdotool", "click"]
                or (c[:2] == ["xdotool", "mousemove"] and "click" in c)]

    def moves(self):
        return [c for c in self.run_calls
                if c[:3] == ["xdotool", "mousemove", "--sync"]]

    def activates(self):
        return [c for c in self.run_calls
                if c[:2] == ["xdotool", "windowactivate"]]

    def lowers(self):
        return [c for c in self.run_calls
                if c[:2] == ["xdotool", "windowlower"]]


def _sequence(monkeypatch, **overrides):
    world = _SeqWorld(monkeypatch)
    logged = []
    kwargs = dict(two_fa_offset_frac=(0.212, 0.591),
                  spacing_dir=None, log=logged.append)
    kwargs.update(overrides)
    seq = LoginSequence("alt", **kwargs)
    return world, seq, logged


def test_sequence_happy_path_launches_after_first_2fa(monkeypatch):
    # LOG IN click at t=1000, 2FA click at t=1003, main window at
    # t=1005 — the second 2FA click never runs.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.clicks() == [["xdotool", "mousemove", "--sync",
                               "222", "634", "click", "1"]]
    assert world.moves() == [["xdotool", "mousemove", "--sync",
                              "222", "634", "click", "1"]]
    assert any("Auto-clicked LOG IN for alt: clicked at (222, 634)"
               in line for line in logged)
    # Before the 3 s delay: no 2FA click.
    assert world.step(seq, 1001.0) == (None, None)
    assert world.step(seq, 1002.0) == (None, None)
    assert len(world.clicks()) == 1
    # At the delay: the first 2FA click, at the login-size point.
    assert world.step(seq, 1003.0) == (None, None)
    assert len(world.clicks()) == 2
    assert ["xdotool", "mousemove", "--sync", "527", "627", "click", "1"] \
        in world.moves()
    assert any("2FA dismiss clicked for alt: clicked at (527, 627)"
               in line for line in logged)
    # Main window appears: launched, no second 2FA click.
    world.main_visible = True
    assert world.step(seq, 1005.0) == (
        "launched", "main window is now 1600x900")
    assert seq.done and seq.outcome == "launched"
    assert len(world.clicks()) == 2
    assert any("Auto-click launched for alt: main window is now "
               "1600x900" in line for line in logged)
    # Terminal: a further step returns the same outcome.
    assert world.step(seq, 1006.0) == (
        "launched", "main window is now 1600x900")
    # No activation anywhere in the sequence.
    assert world.activates() == []


def test_sequence_slow_transition_second_2fa_click(monkeypatch):
    # The window is still the login window after the 5 s autoplay
    # wait: the 2FA button is clicked again, then the main window
    # appears — launched with 3 clicks total.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.step(seq, 1003.0) == (None, None)
    assert len(world.clicks()) == 2
    # Still the login window through the autoplay deadline.
    assert world.step(seq, 1007.0) == (None, None)
    assert len(world.clicks()) == 2
    assert world.step(seq, 1008.0) == (None, None)
    assert len(world.clicks()) == 3
    assert world.moves().count(["xdotool", "mousemove", "--sync",
                                "527", "627", "click", "1"]) == 2
    # Main window appears inside the final wait: launched.
    world.main_visible = True
    assert world.step(seq, 1010.0) == (
        "launched", "main window is now 1600x900")
    assert len(world.clicks()) == 3
    assert world.activates() == []


def test_sequence_failure_when_no_main_window(monkeypatch):
    # The window never leaves the login size: after the second 2FA
    # click and the 10 s final wait, the sequence does ONE more LOG
    # IN click and runs a second cycle — and only then fails, noting
    # the retry. The failed login window is parked (windowlower) so
    # it does not cover the next account's 2FA button.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.step(seq, 1003.0) == (None, None)
    assert world.step(seq, 1008.0) == (None, None)
    assert len(world.clicks()) == 3
    # Inside the final wait: still running.
    assert world.step(seq, 1017.0) == (None, None)
    # At the final deadline: the retry LOG IN click lands.
    assert world.step(seq, 1018.0) == (None, None)
    assert len(world.clicks()) == 4
    assert any("Auto-click retrying LOG IN for alt: clicked at "
               "(222, 634)" in line for line in logged)
    # Second cycle: 2FA at +3 s, second 2FA at +8 s, final wait to
    # +18 s, then the failure — with the retry noted.
    assert world.step(seq, 1021.0) == (None, None)
    assert len(world.clicks()) == 5
    assert world.step(seq, 1026.0) == (None, None)
    assert len(world.clicks()) == 6
    assert world.step(seq, 1035.0) == (None, None)
    assert world.step(seq, 1036.0) == (
        "failed", "no main window after login sequence "
                  "(retried LOG IN once)")
    assert seq.done and seq.outcome == "failed"
    assert any("Auto-click failed for alt: no main window after "
               "login sequence (retried LOG IN once)"
               in line for line in logged)
    assert world.step(seq, 1037.0) == (
        "failed", "no main window after login sequence "
                  "(retried LOG IN once)")
    assert world.activates() == []
    # The failed login window was parked exactly once.
    assert world.lowers() == [["xdotool", "windowlower", "12345"]]
    assert any("Auto-click parking failed login window for alt "
               "(windowlower)." in line for line in logged)


def test_sequence_already_past_login_launches_without_click(monkeypatch):
    # The first sighted window is already the main window: no click
    # at all, and prepare is not called (the supervisor prepares
    # after the outcome instead).
    world, seq, logged = _sequence(monkeypatch)
    world.main_visible = True
    prepared = []
    assert world.step(seq, 1000.0,
                      prepare=lambda wid: prepared.append(wid)) == (
        "launched", "main window is now 1600x900")
    assert world.clicks() == []
    assert prepared == []


def test_sequence_prepare_runs_before_login_click(monkeypatch):
    world, seq, logged = _sequence(monkeypatch)
    prepared = []
    assert world.step(seq, 1000.0,
                      prepare=lambda wid: prepared.append(wid)) == (
        None, None)
    assert prepared == ["12345"]
    assert len(world.clicks()) == 1


def test_sequence_login_click_covered_retries(monkeypatch):
    # The LOG IN button is covered on the first step: no click, a
    # "not yet" line — and the next step retries from fresh state.
    world, seq, logged = _sequence(monkeypatch)
    world.coverer = (777, "Firefox")
    assert world.step(seq, 1000.0) == (None, None)
    assert world.clicks() == []
    assert any("Auto-click LOG IN not yet for alt: LOG IN button "
               "covered by 'Firefox'" in line for line in logged)
    world.coverer = None
    assert world.step(seq, 1001.0) == (None, None)
    assert len(world.clicks()) == 1
    assert world.activates() == []


def test_sequence_2fa_off_skips_both_clicks(monkeypatch):
    world, seq, logged = _sequence(monkeypatch, dismiss_2fa=False)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.step(seq, 1003.0) == (None, None)
    assert world.step(seq, 1008.0) == (None, None)
    assert len(world.clicks()) == 1  # only the LOG IN click
    assert any("2FA dismiss skipped for alt: GW2_DISMISS_2FA_PROMPT "
               "is off." in line for line in logged)
    # The skip is logged once, not on every step.
    assert len([line for line in logged
                if "2FA dismiss skipped" in line]) == 1
    world.main_visible = True
    assert world.step(seq, 1010.0) == (
        "launched", "main window is now 1600x900")


def test_sequence_2fa_offset_unconfigured_skips_both_clicks(monkeypatch):
    world, seq, logged = _sequence(monkeypatch, two_fa_offset_frac=None)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.step(seq, 1003.0) == (None, None)
    assert world.step(seq, 1008.0) == (None, None)
    assert len(world.clicks()) == 1
    assert any("2FA dismiss disabled: button offset not configured."
               in line for line in logged)
    assert len([line for line in logged
                if "button offset not configured" in line]) == 1
    world.main_visible = True
    assert world.step(seq, 1010.0) == (
        "launched", "main window is now 1600x900")


def test_sequence_2fa_covered_first_click_retries_then_lands(monkeypatch):
    # The first 2FA click is covered: it retries on the next step
    # and lands once the coverer is gone — inside its retry window.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    world.coverer = (777, "Firefox")
    assert world.step(seq, 1003.0) == (None, None)
    assert len(world.clicks()) == 1
    assert any("2FA dismiss not done for alt: REMIND ME LATER button "
               "covered by 'Firefox'" in line for line in logged)
    world.coverer = None
    assert world.step(seq, 1004.0) == (None, None)
    assert len(world.clicks()) == 2
    world.main_visible = True
    assert world.step(seq, 1005.0) == (
        "launched", "main window is now 1600x900")


def test_sequence_zero_waits_runs_straight_through(monkeypatch):
    world, seq, logged = _sequence(
        monkeypatch, post_login_delay_secs=0, autoplay_wait_secs=0,
        final_wait_secs=0)
    assert world.step(seq, 1000.0) == (None, None)
    assert len(world.clicks()) == 1
    # Same instant the first 2FA click's retry window is already
    # over (delay + autoplay = 0), so wait_2fa skips its click and
    # wait_autoplay fires the only 2FA click of the first cycle;
    # the final wait is already expired too.
    assert world.step(seq, 1000.0) == (None, None)
    assert len(world.clicks()) == 2
    # Third step: the final wait is expired, so the retry LOG IN
    # click fires.
    assert world.step(seq, 1000.0) == (None, None)
    assert len(world.clicks()) == 3
    assert any("Auto-click retrying LOG IN for alt: clicked at "
               "(222, 634)" in line for line in logged)
    # Fourth step: the second cycle's single 2FA click.
    assert world.step(seq, 1000.0) == (None, None)
    assert len(world.clicks()) == 4
    # Fifth step: the second final wait is expired and the retry
    # is spent — the failure, with the retry noted.
    assert world.step(seq, 1000.0) == (
        "failed", "no main window after login sequence "
                  "(retried LOG IN once)")
    assert len(world.clicks()) == 4


def test_sequence_wait_fallbacks():
    from gw2_alt_gui.login_click import _wait_secs

    assert _wait_secs(None, 3.0) == 3.0
    assert _wait_secs("bogus", 3.0) == 3.0
    assert _wait_secs(-5, 3.0) == 3.0
    assert _wait_secs(0, 3.0) == 0
    assert _wait_secs("2.5", 3.0) == 2.5
    assert _wait_secs(7, 3.0) == 7.0


# --- single invocation, conditional restore, deferral, retry ---

def test_click_login_single_invocation(monkeypatch):
    # The mousemove and the click are ONE xdotool invocation —
    # there is no separate `click` command for the user's mouse to
    # interpose between.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM, LOGIN_GEOM])
    _stub_clock(monkeypatch)
    clicked, _ = click_login_button("12345", "alt")
    assert clicked
    assert ["xdotool", "click", "1"] not in fake_run.calls
    assert len([c for c in fake_run.calls if "click" in c]) == 1
    assert ["xdotool", "mousemove", "--sync", "222", "634", "click", "1"] \
        in fake_run.calls


def test_click_login_pointer_moved_during_click_skips_restore(monkeypatch):
    # The user moves the mouse between the click's own pointer
    # reads: the post-click read is far from the click point, so
    # the click is flagged as possibly stolen and the pointer is
    # left where the user put it — not dragged back.
    fake_run = _FakeRun()
    _stub_xdotool(monkeypatch, fake_run, [LOGIN_GEOM, LOGIN_GEOM],
                  mouse_readings=[(10, 20), (999, 999), (999, 999)])
    _stub_clock(monkeypatch)
    clicked, reason = click_login_button("12345", "alt")
    assert clicked
    assert "pointer at (999, 999) after click — click may have been stolen" \
        in reason
    assert "pointer restore skipped (user moved the mouse)" in reason
    assert ["xdotool", "mousemove", "10", "20"] not in fake_run.calls


def test_sequence_2fa_deferred_when_pointer_moves(monkeypatch):
    # The user starts moving the mouse during the 3 s post-login
    # wait: the 2FA click is skipped this step and retried on the
    # next one, once the pointer is still again.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    assert len(world.clicks()) == 1
    world.pointer = [300, 400]
    assert world.step(seq, 1003.0) == (None, None)
    assert len(world.clicks()) == 1
    assert any("2FA dismiss not done for alt: user is using the "
               "mouse (pointer moved (300, 400) px); will retry"
               in line for line in logged)
    # Pointer still at (300, 400): the next step clicks.
    assert world.step(seq, 1004.0) == (None, None)
    assert len(world.clicks()) == 2
    world.main_visible = True
    assert world.step(seq, 1005.0) == (
        "launched", "main window is now 1600x900")


def test_sequence_login_retry_deferred_when_pointer_moves(monkeypatch):
    # The retry LOG IN click is deferred the same way — and the
    # deferral does not consume the retry: the next step lands it
    # and the second cycle runs.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.step(seq, 1003.0) == (None, None)
    assert world.step(seq, 1008.0) == (None, None)
    assert world.step(seq, 1017.0) == (None, None)
    world.pointer = [300, 400]
    assert world.step(seq, 1018.0) == (None, None)
    assert len(world.clicks()) == 3
    assert any("Auto-click LOG IN not yet for alt: user is using "
               "the mouse (pointer moved (300, 400) px); will retry"
               in line for line in logged)
    # Pointer still: the retry lands on the next step.
    assert world.step(seq, 1019.0) == (None, None)
    assert len(world.clicks()) == 4
    assert any("Auto-click retrying LOG IN for alt: clicked at "
               "(222, 634)" in line for line in logged)
    assert world.step(seq, 1022.0) == (None, None)
    assert world.step(seq, 1027.0) == (None, None)
    world.main_visible = True
    assert world.step(seq, 1030.0) == (
        "launched", "main window is now 1600x900")


def test_sequence_login_retry_refused_fails_immediately(monkeypatch):
    # The retry LOG IN click is covered: the retry was the last
    # chance, so the sequence fails now — naming the refusal — and
    # parks the failed login window.
    world, seq, logged = _sequence(monkeypatch)
    assert world.step(seq, 1000.0) == (None, None)
    assert world.step(seq, 1003.0) == (None, None)
    assert world.step(seq, 1008.0) == (None, None)
    assert world.step(seq, 1017.0) == (None, None)
    world.coverer = (777, "Firefox")
    assert world.step(seq, 1018.0) == (
        "failed", "no main window after login sequence "
                  "(retried LOG IN once; retry refused: LOG IN button "
                  "covered by 'Firefox' (window 777))")
    assert len(world.clicks()) == 3
    assert world.lowers() == [["xdotool", "windowlower", "12345"]]
    assert any("Auto-click failed for alt: no main window after "
               "login sequence (retried LOG IN once; retry refused: "
               "LOG IN button covered by 'Firefox' (window 777))"
               in line for line in logged)


# --- trace: every skip recorded, no dedup ---

import json

from gw2_alt_gui.trace import TraceWriter


def _read_trace(path):
    return [json.loads(line)
            for line in path.read_text().splitlines() if line.strip()]


def test_sequence_trace_records_every_skip(monkeypatch, tmp_path):
    tracer = TraceWriter(tmp_path / "alt.trace.jsonl")
    world, seq, logged = _sequence(monkeypatch, trace=tracer)
    assert world.step(seq, 1000.0) == (None, None)
    # Two deferrals in a row, the pointer moving each time: both
    # are recorded (the trace never dedups — the deduped human log
    # is what hid the 16 s gaps in the 2026-12-04 run).
    world.pointer = [300, 400]
    assert world.step(seq, 1003.0) == (None, None)
    world.pointer = [500, 600]
    assert world.step(seq, 1004.0) == (None, None)
    assert world.step(seq, 1005.0) == (None, None)
    world.main_visible = True
    assert world.step(seq, 1006.0) == (
        "launched", "main window is now 1600x900")

    events = _read_trace(tmp_path / "alt.trace.jsonl")
    assert events
    for event in events:
        assert "ts" in event and "." in event["ts"]
        assert isinstance(event["mono"], float)
    kinds = [event["event"] for event in events]
    assert kinds.count("click_attempt") == 2
    assert kinds.count("click_skipped") == 2
    assert kinds.count("user_active") == 2
    skips = [e for e in events if e["event"] == "click_skipped"]
    assert skips[0]["pointer_delta"] == [300, 400]
    assert skips[1]["pointer_delta"] == [200, 200]
    assert skips[0]["kind"] == "REMIND ME LATER"
    login_click = [e for e in events
                   if e["event"] == "click_attempt"
                   and e["kind"] == "LOG IN"][0]
    assert login_click["point"] == [222, 634]
    assert login_click["pointer_before"] == [0, 0]
    assert login_click["pointer_after"] == [222, 634]
    assert login_click["outcome"] == "clicked"
    assert "size_transition" in kinds
    assert "main_window" in kinds
    assert events[-1]["event"] == "status"
    assert events[-1]["outcome"] == "launched"
