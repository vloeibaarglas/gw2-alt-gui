"""Stacking check for the geometric LOG IN click (no display, no game).

click_login_button must not click when another window covers the
LOG IN button: the check reads _NET_CLIENT_LIST_STACKING (bottom to
top), walks down from the top to the game window, and the first
window above it whose rectangle contains the click point is the
coverer. Minimized windows and windows on another desktop cannot
cover the point; a sticky window (on all desktops) can. An
unreadable stacking list fails open — the click proceeds, as before
the check existed. Native Wayland windows never appear in the X11
list, so they cannot be tested here; that limit is documented in
the module docstring, not in these tests."""
import types

import gw2_alt_gui.login_click as lc
from gw2_alt_gui.login_click import (
    STICKY_DESKTOP,
    _current_desktop,
    _find_coverer,
    _stacking_order,
    _window_visibility,
    click_login_button,
)

GAME_WID = 12345
BROWSER_WID = 777
OTHER_WID = 888
LOGIN_GEOM = (100, 50, 1120, 976)
# The click point for LOGIN_GEOM: origin (100, 50) + offset (122, 584).
CLICK_POINT = (222, 634)
# A rectangle containing the click point (x 200-600, y 600-700).
COVERING_GEOM = (200, 600, 400, 100)
# A rectangle nowhere near the click point.
FAR_GEOM = (2000, 100, 400, 100)


class _FakeRun:
    """Stand-in for subprocess.run: records commands."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return types.SimpleNamespace(returncode=0)


class _FakeClock:
    """time.sleep / time.monotonic with a clock that only advances
    when slept, so the sequence's waits run instantly."""

    def __init__(self, start=1000.0):
        self.now = start
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now


class _FakeWorld:
    """Stub X11 world: stacking list, per-window geometry/state/name.

    stack: window ids bottom-to-top (ints). geometries: {wid: [(x, y,
    w, h), ...]} — a sequence per window, last repeats, so the game
    window can resize after the click. states: {wid: (hidden,
    desktop)}. names: {wid: title, or an Exception to raise}.
    stacking_output / stacking_error replace the stacking-list read
    outright, to test the fail-open paths.
    """

    def __init__(self, stack, geometries, states=None, names=None,
                 current_desktop=0, stacking_output=None,
                 stacking_error=None):
        self.stack = list(stack)
        self.geometries = {int(k): list(v) for k, v in geometries.items()}
        self.states = {int(k): v for k, v in (states or {}).items()}
        self.names = {int(k): v for k, v in (names or {}).items()}
        self.current_desktop = current_desktop
        self.stacking_output = stacking_output
        self.stacking_error = stacking_error
        self.geom_calls = {}
        self.calls = []
        # The fake pointer starts at (10, 20); _setup moves it on
        # mousemove, so getmouselocation reads back where the
        # pointer actually is.
        self.pointer = (10, 20)

    def check_output(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if cmd == ["xprop", "-root", "_NET_CLIENT_LIST_STACKING"]:
            if self.stacking_error is not None:
                raise self.stacking_error
            if self.stacking_output is not None:
                return self.stacking_output
            ids = ", ".join(f"0x{w:x}" for w in self.stack)
            return ("_NET_CLIENT_LIST_STACKING(WINDOW): "
                    f"window id # {ids}\n")
        if cmd == ["xprop", "-root", "_NET_CURRENT_DESKTOP"]:
            return (f"_NET_CURRENT_DESKTOP(CARDINAL) = "
                    f"{self.current_desktop}\n")
        if cmd[:2] == ["xprop", "-id"]:
            wid = int(cmd[2])
            hidden, desktop = self.states.get(wid, (False, 0))
            state = "_NET_WM_STATE_HIDDEN" if hidden else ""
            return (f"_NET_WM_STATE(ATOM) = {state}\n"
                    f"_NET_WM_DESKTOP(CARDINAL) = {desktop}\n")
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            x, y = self.pointer
            return f"X={x}\nY={y}\nSCREEN=0\nWINDOW=99\n"
        if cmd[:2] == ["xdotool", "getwindowgeometry"]:
            wid = int(cmd[3])
            seq = self.geometries[wid]
            n = self.geom_calls.get(wid, 0)
            self.geom_calls[wid] = n + 1
            x, y, w, h = seq[min(n, len(seq) - 1)]
            return f"X={x}\nY={y}\nWIDTH={w}\nHEIGHT={h}\nSCREEN=0\n"
        if cmd[:2] == ["xdotool", "getactivewindow"]:
            return str(GAME_WID)
        if cmd[:2] == ["xdotool", "getwindowname"]:
            wid = int(cmd[2])
            value = self.names.get(wid)
            if isinstance(value, Exception):
                raise value
            return value if value is not None else f"Window {wid}"
        raise AssertionError(f"unexpected call: {cmd}")


def _setup(monkeypatch, world):
    fake_run = _FakeRun()
    clock = _FakeClock()
    monkeypatch.setattr(lc.time, "sleep", clock.sleep)
    monkeypatch.setattr(lc.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(
        lc.shutil, "which",
        lambda name: f"/usr/bin/{name}" if name == "xdotool" else None)

    def run(cmd, **kwargs):
        result = fake_run(cmd, **kwargs)
        if cmd[:2] == ["xdotool", "mousemove"]:
            if len(cmd) > 3 and cmd[2] == "--sync":
                # Combined mousemove --sync X Y click 1.
                world.pointer = (int(cmd[3]), int(cmd[4]))
            else:
                world.pointer = (int(cmd[2]), int(cmd[3]))
        return result

    monkeypatch.setattr(lc, "run_cmd", run)
    monkeypatch.setattr(lc, "check_output_cmd", world.check_output)
    return fake_run


def _click_calls(fake_run):
    moves = [c for c in fake_run.calls if c[:2] == ["xdotool", "mousemove"]]
    # One invocation per click: mousemove --sync X Y click 1.
    clicks = [c for c in fake_run.calls
              if c[:2] == ["xdotool", "click"]
              or (c[:2] == ["xdotool", "mousemove"] and "click" in c)]
    return moves, clicks


def _raises(fake_run):
    return [c for c in fake_run.calls
            if c[:2] == ["xdotool", "windowraise"]]


def _activates(fake_run):
    return [c for c in fake_run.calls
            if c[:2] == ["xdotool", "windowactivate"]]


def _world(monkeypatch, stack, coverer_geom=None, coverer_state=None,
           coverer_name="Firefox", game_geoms=None, **kwargs):
    geometries = {GAME_WID: game_geoms or
                  [LOGIN_GEOM, LOGIN_GEOM]}
    states = {}
    names = {}
    if coverer_geom is not None:
        geometries[BROWSER_WID] = [coverer_geom]
        states[BROWSER_WID] = coverer_state or (False, 0)
        names[BROWSER_WID] = coverer_name
    world = _FakeWorld(stack, geometries, states=states, names=names,
                       **kwargs)
    return _setup(monkeypatch, world), world


# --- stacking-list parsing ---

def test_stacking_order_parses_hex_bottom_to_top(monkeypatch):
    world = _FakeWorld(stack=[111, 222, GAME_WID], geometries={})
    monkeypatch.setattr(lc, "check_output_cmd", world.check_output)
    assert _stacking_order() == [111, 222, GAME_WID]


def test_stacking_order_parses_wrapped_list(monkeypatch):
    # xprop wraps long lists across lines; the ids are picked out by
    # regex, not by splitting on commas.
    out = ("_NET_CLIENT_LIST_STACKING(WINDOW): window id # 0x6f, 0xde,\n"
           "\t0x3039, 0x309\n")
    monkeypatch.setattr(lc, "check_output_cmd",
                        lambda cmd, **kwargs: out)
    assert _stacking_order() == [0x6f, 0xde, 0x3039, 0x309]


def test_stacking_order_unreadable_returns_none(monkeypatch):
    # Property absent: xprop prints "not found" and no marker.
    monkeypatch.setattr(
        lc, "check_output_cmd",
        lambda cmd, **kwargs: "_NET_CLIENT_LIST_STACKING: not found.\n")
    assert _stacking_order() is None
    # Binary missing: the call raises.
    monkeypatch.setattr(
        lc, "check_output_cmd",
        lambda cmd, **kwargs: (_ for _ in ()).throw(
            FileNotFoundError("xprop")))
    assert _stacking_order() is None


def test_current_desktop_parses_and_fails_open(monkeypatch):
    world = _FakeWorld(stack=[], geometries={}, current_desktop=2)
    monkeypatch.setattr(lc, "check_output_cmd", world.check_output)
    assert _current_desktop() == 2
    monkeypatch.setattr(
        lc, "check_output_cmd",
        lambda cmd, **kwargs: (_ for _ in ()).throw(
            FileNotFoundError("xprop")))
    assert _current_desktop() is None


def test_window_visibility_parses_hidden_and_desktop(monkeypatch):
    world = _FakeWorld(stack=[], geometries={},
                       states={BROWSER_WID: (True, 1)})
    monkeypatch.setattr(lc, "check_output_cmd", world.check_output)
    assert _window_visibility(BROWSER_WID) == (True, 1)
    world = _FakeWorld(stack=[], geometries={},
                       states={BROWSER_WID: (False, 0)})
    monkeypatch.setattr(lc, "check_output_cmd", world.check_output)
    assert _window_visibility(BROWSER_WID) == (False, 0)


def test_window_visibility_unreadable_fails_open(monkeypatch):
    monkeypatch.setattr(
        lc, "check_output_cmd",
        lambda cmd, **kwargs: (_ for _ in ()).throw(
            FileNotFoundError("xprop")))
    assert _window_visibility(BROWSER_WID) == (False, None)


# --- the check in the attempt flow ---

def test_no_coverer_click_proceeds(monkeypatch):
    # The browser is BELOW the game window in the stack: it cannot
    # cover the click point, even though its rectangle contains it.
    fake_run, _ = _world(monkeypatch, [BROWSER_WID, GAME_WID],
                         coverer_geom=COVERING_GEOM)
    clicked, reason = click_login_button(str(GAME_WID), "alt")
    assert clicked
    assert "clicked at (222, 634)" in reason
    moves, clicks = _click_calls(fake_run)
    assert ["xdotool", "mousemove", "--sync", "222", "634", "click", "1"] \
        in moves
    assert clicks == [["xdotool", "mousemove", "--sync", "222", "634",
                       "click", "1"]]


def test_coverer_above_blocks_click(monkeypatch):
    fake_run, world = _world(monkeypatch, [GAME_WID, BROWSER_WID],
                             coverer_geom=COVERING_GEOM)
    clicked, reason = click_login_button(str(GAME_WID), "alt")
    assert not clicked
    assert "LOG IN button covered by 'Firefox' (window 777)" in reason
    _, clicks = _click_calls(fake_run)
    assert clicks == []
    # No move at all — the click never started, so the pointer was
    # never moved and there is nothing to restore.
    moves, _ = _click_calls(fake_run)
    assert moves == []
    # The raise happens before the stacking check (a restack, no
    # focus request); no windowactivate anywhere in the click path.
    assert _raises(fake_run) == [["xdotool", "windowraise", "12345"]]
    assert _activates(fake_run) == []
    # The coverer's name was read (the one extra call, only on the
    # covered path).
    assert ["xdotool", "getwindowname", "777"] in world.calls


def test_window_above_not_overlapping_point_click_proceeds(monkeypatch):
    fake_run, world = _world(monkeypatch, [GAME_WID, BROWSER_WID],
                             coverer_geom=FAR_GEOM)
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked
    # The browser never overlapped the point, so its state was
    # never read: only windows containing the point cost a
    # state/desktop read.
    assert not [c for c in world.calls
                if c[:3] == ["xprop", "-id", str(BROWSER_WID)]]


def test_hidden_coverer_ignored(monkeypatch):
    # Minimized (_NET_WM_STATE_HIDDEN): on screen nowhere, so it
    # cannot cover the point.
    fake_run, _ = _world(monkeypatch, [GAME_WID, BROWSER_WID],
                         coverer_geom=COVERING_GEOM,
                         coverer_state=(True, 0))
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked


def test_other_desktop_coverer_ignored(monkeypatch):
    fake_run, _ = _world(monkeypatch, [GAME_WID, BROWSER_WID],
                         coverer_geom=COVERING_GEOM,
                         coverer_state=(False, 1),
                         current_desktop=0)
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked


def test_sticky_coverer_blocks(monkeypatch):
    # _NET_WM_DESKTOP 0xFFFFFFFF: on all desktops, so it covers the
    # point on this one too.
    fake_run, _ = _world(monkeypatch, [GAME_WID, BROWSER_WID],
                         coverer_geom=COVERING_GEOM,
                         coverer_state=(False, STICKY_DESKTOP))
    clicked, reason = click_login_button(str(GAME_WID), "alt")
    assert not clicked
    assert "LOG IN button covered by 'Firefox'" in reason


def test_topmost_coverer_wins(monkeypatch):
    # Two windows above the game window both contain the point: the
    # topmost one is named, and the walk stops there (the lower
    # coverer's name is never read).
    world = _FakeWorld(
        stack=[GAME_WID, BROWSER_WID, OTHER_WID],
        geometries={GAME_WID: [LOGIN_GEOM, LOGIN_GEOM],
                    BROWSER_WID: [COVERING_GEOM],
                    OTHER_WID: [COVERING_GEOM]},
        states={BROWSER_WID: (False, 0), OTHER_WID: (False, 0)},
        names={BROWSER_WID: "Firefox", OTHER_WID: "Konsole"})
    _setup(monkeypatch, world)
    clicked, reason = click_login_button(str(GAME_WID), "alt")
    assert not clicked
    assert "LOG IN button covered by 'Konsole' (window 888)" in reason
    assert ["xdotool", "getwindowname", "888"] in world.calls
    assert ["xdotool", "getwindowname", "777"] not in world.calls


def test_stacking_unreadable_fails_open(monkeypatch):
    # xprop missing: the check is a safety net, and the raise +
    # sequence's final check is the fallback.
    fake_run, _ = _world(
        monkeypatch, [GAME_WID, BROWSER_WID],
        coverer_geom=COVERING_GEOM,
        stacking_error=FileNotFoundError("xprop"))
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked
    # Property absent ("not found"): same fail-open.
    fake_run, _ = _world(
        monkeypatch, [GAME_WID, BROWSER_WID],
        coverer_geom=COVERING_GEOM,
        stacking_output="_NET_CLIENT_LIST_STACKING: not found.\n")
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked


def test_game_window_absent_from_stack_fails_open(monkeypatch):
    fake_run, _ = _world(monkeypatch, [BROWSER_WID, OTHER_WID],
                         coverer_geom=COVERING_GEOM)
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked


def test_check_uses_final_click_point(monkeypatch):
    # Geometry shifts 4 px between the check and the re-read (within
    # the 8 px movement tolerance): the stale point is (222, 634),
    # the final point is (226, 634). The coverer contains only the
    # final point — a check on the stale point would have clicked.
    fake_run, _ = _world(
        monkeypatch, [GAME_WID, BROWSER_WID],
        coverer_geom=(224, 600, 400, 100),
        game_geoms=[(100, 50, 1120, 976), (104, 50, 1120, 976)])
    clicked, reason = click_login_button(str(GAME_WID), "alt")
    assert not clicked
    assert "LOG IN button covered by 'Firefox'" in reason


def test_coverer_over_stale_point_only_click_proceeds(monkeypatch):
    # Mirror: the coverer contains only the stale point (222, 634),
    # not the final point (226, 634) — the click proceeds, at the
    # final coordinates.
    fake_run, _ = _world(
        monkeypatch, [GAME_WID, BROWSER_WID],
        coverer_geom=(218, 600, 6, 100),
        game_geoms=[(100, 50, 1120, 976), (104, 50, 1120, 976)])
    clicked, _ = click_login_button(str(GAME_WID), "alt")
    assert clicked
    moves, _ = _click_calls(fake_run)
    assert ["xdotool", "mousemove", "--sync", "226", "634", "click", "1"] \
        in moves


def test_coverer_name_unreadable_falls_back_to_wid(monkeypatch):
    world = _FakeWorld(
        stack=[GAME_WID, BROWSER_WID],
        geometries={GAME_WID: [LOGIN_GEOM, LOGIN_GEOM],
                    BROWSER_WID: [COVERING_GEOM]},
        states={BROWSER_WID: (False, 0)},
        names={BROWSER_WID: FileNotFoundError("getwindowname")})
    _setup(monkeypatch, world)
    clicked, reason = click_login_button(str(GAME_WID), "alt")
    assert not clicked
    assert "LOG IN button covered by window 777" in reason


def test_find_coverer_invalid_wid_returns_none():
    assert _find_coverer("not-a-window", 222, 634) is None
    assert _find_coverer(None, 222, 634) is None
