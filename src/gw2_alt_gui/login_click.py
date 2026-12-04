"""LOG IN auto-click: one real mouse click on the game's LOG IN button.

No passwords, no typing, no keyring. The game itself remembers each
account's login (Local.dat, saved at Configure); the only missing step
is pressing LOG IN, after which the game's own 5-second auto-play
takes over.

The click is purely geometric — window measurement plus a fixed
offset. No screenshot and no image matching. That is deliberate,
and the login window makes it sound:

* The login window is ALWAYS fixed-size 1120x976 (min == max,
  confirmed live with xprop), and the login form has not changed in
  a decade. The LOG IN button sits at the same place in that window
  every time.
* The offset is MEASURED from real captures, not guessed,
  and expressed as FRACTIONS of the window size, so the click math
  uses the live geometry: the white "LOG IN" text centre in the
  black-background capture is (122, 584) in 1120x976, i.e.
  x = 122/1120, y = 584/976. The orange button face in the
  art-background screenshot maps to (129.5, 585) in the same
  coordinates (the white screenshot is a crop of the window at
  offset (35, 198) — confirmed by the input fields and the progress
  bar landing on exactly the same rows under that shift), so the
  two measurements agree within 8 px; the fractions reproduce
  (122, 584) exactly at the gated size, in the middle of a ~137 px
  wide clickable face. The earlier stripped fraction (0.105w/0.634h,
  y=619) is NOT reused: its y is ~35 px below the measured button.
  The fractions are for robustness of the click math, not a licence
  to click other-sized windows: the 1120x976 size gate still applies.
* A single untouched account already proved the coordinate mapping:
  xdotool's geometry origin is the same client-area origin the
  screenshots used, so origin + offset lands on the button.

Safety invariants — a click is never a guess:
* Click ONLY when the window is the 1120x976 login window (within
  the 8 px tolerance xdotool geometry has always carried — the same
  tolerance the old screenshot/geometry check used). Any other size
  is not the login window: no click, retry later. The patcher needs
  no size test here: the supervisor already tells patcher from game
  by the owning process's cmdline (Gw2.exe vs Gw2-64.exe), so a
  patcher window never reaches this code — and this setup has no
  separate patcher window at all (the game opens straight to login
  as Gw2-64.exe).
* The window must be active first (see _ensure_active), and the
  geometry is re-read immediately before the click: if it moved
  since the check, no click happens from stale coordinates.
* The click point must be visible: immediately before the click,
  the stacking order is checked (see _find_coverer) and no click
  happens when another window covers the LOG IN button. A covered
  window keeps its geometry, so neither the activation nor the
  movement check can see occlusion — and a real pointer click lands
  on whatever is topmost at those coordinates. A covered point is
  a "not yet", not a failure: the next attempt re-raises and
  re-checks. The check fails open (an unreadable stacking list
  means the click proceeds as before), and it cannot see native
  Wayland windows — see below.
* One click per launch attempt, inside a 120 s window counted from
  when the game window first becomes active (activation refused
  while the user is busy does not burn the deadline). A click that
  leaves the window at the login size is retried, not terminal: at
  most 3 clicks per launch, each from fresh geometry,
  GW2_LOGIN_CLICK_RETRY_SECS apart (default 5 s).
* Success is verified WITHOUT a screenshot: after the click, the
  window is polled until it leaves the 1120x976 login size (the
  game leaves the fixed-size login window for the game window) or
  15 s pass. The game can take a few seconds to leave the login
  screen, so the poll waits before concluding a miss — a slow
  transition is not a miss. If the window is gone entirely (id
  invalid), that also counts as left: the game either transitioned
  or exited, and either way there is nothing left to click.
* Activation is requested once and then polled for effect — never
  hammered. A refused `windowactivate` makes the desktop mark the
  window "demands attention" (taskbar flash / attention sound); the
  click flow is the only supervisor caller of it, and re-issuing the
  request on every attempt re-rings that bell. So: skip the request
  entirely when the window is already active, issue it at most once
  per attempt, poll the active state a few times with short sleeps,
  and rate-limit requests across attempts (GW2_ACTIVATION_RETRY_SECS,
  default 15 s — relaxed from 30 s at Jerry's word, because a refused
  activation was leaving the click waiting dozens of seconds; the
  trade-off is a refused request can re-ring the attention bell at
  most every 15 s now instead of 30 s). A window that
  never becomes active is never clicked into blind.
* The pointer position is saved before the click and restored after.
* Everything is behind GW2_AUTO_CLICK_LOGIN (default off).

The 2FA signup prompt ("REMIND ME LATER", see dismiss_2fa_prompt)
is a second, separate click after a verified LOG IN click: one
attempt, no retry budget, no login-size gate (the post-login window
is the game window at character select, not the 1120x976 login
window), and it never holds the queue gate — the "clicked" status
is written before it runs. Its button position is a configured
fraction pair (GW2_2FA_BUTTON_OFFSET_FRAC); until that offset is
measured from a full-window screenshot it is empty and the dismiss
is disabled — a guessed position must never click blind on
character select.

Wayland limit, stated plainly: the stacking check reads X11's
_NET_CLIENT_LIST_STACKING, which only lists X11 windows. The game
runs under XWayland, so it is in that list — but a native Wayland
window covering the login button is not, and this check cannot see
it. The raise in _ensure_active still brings the game window above
it in the compositor's stacking, and a click that lands on the
wrong window is still caught by the size verification and retried,
bounded at 3 clicks — so the Wayland case is bounded, not silent.
On a pure X11 desktop the check is complete.
"""
import os
import re
import shutil
import time
from pathlib import Path

from .placement import parse_window_geometry
from .proc import check_output_cmd, run_cmd

# The login window is fixed-size (xprop WM_NORMAL_HINTS min == max).
LOGIN_WINDOW_WIDTH = 1120
LOGIN_WINDOW_HEIGHT = 976
# Centre of the LOG IN button as fractions of the window size,
# measured from real captures (see the module docstring):
# the white LOG IN text centre is (122, 584) in 1120x976, and the
# orange button face maps to (129.5, 585) — the two agree within
# 8 px. The fractions reproduce (122, 584) exactly at the gated
# size; the click uses the LIVE geometry, so the point follows the
# window wherever the window manager put it.
LOGIN_BUTTON_OFFSET_FRAC = (122 / 1120, 584 / 976)
# xdotool geometry vs the real window size may differ by a few px
# (borders, rounding); beyond this the window is not the login
# window and no click happens.
GEOMETRY_TOLERANCE_PX = 8

# One click per launch attempt, at most this long after the game window
# first becomes active (see LoginClickState: the deadline does not run
# while activation has never succeeded, so a refused activation while
# the user is busy does not burn the window).
LOGIN_CLICK_TIMEOUT_SECS = 120
# Click attempts at most this often inside the timeout window.
# Default for GW2_LOGIN_CLICK_RETRY_SECS (config.sh / Settings):
# the supervisor passes the configured value into LoginClickState,
# and this constant is what the state falls back to. Relaxed from
# 10 s: a refused activation was leaving the click waiting dozens
# of seconds, and the retry interval paces every attempt.
LOGIN_CLICK_MIN_INTERVAL_SECS = 5
# A click that leaves the window at the login size is retried, at
# most this many clicks per launch, each from fresh geometry. (A slow
# login transition is not a miss: the verification below polls for
# the window leaving the login size, and a retry only happens when
# it is genuinely still there.)
MAX_CLICKS_PER_LAUNCH = 3
# Settle after a click before checking whether the window left the
# login size. The game can take a few seconds to leave the login
# screen; 1 s was short enough to mistake a slow transition for a
# missed click.
CLICK_SETTLE_SECS = 3.0
# How long after a click to keep polling the window size for the
# login-to-game transition (settle included).
CLICK_VERIFY_TIMEOUT_SECS = 15
# Poll interval while waiting for the size change.
CLICK_VERIFY_POLL_SECS = 1.0
# Activation: one windowactivate request per attempt, then poll the
# active state this many times with this delay — the window manager
# can take a moment to apply the request. Re-issuing the request is
# what re-rings the desktop's attention bell, so it is deliberately
# not retried in a tight loop.
ACTIVATION_POLLS = 3
ACTIVATION_POLL_DELAY_SECS = 0.5
# ... and across attempts, a windowactivate request is issued at most
# this often, so a window the user keeps foregrounded does not get
# its attention bell rung on every attempt for the whole launch.
# Default for GW2_ACTIVATION_RETRY_SECS (config.sh / Settings):
# the supervisor passes the configured value into LoginClickState,
# and this constant is what the state falls back to. Relaxed from
# 30 s at Jerry's word — a refused activation was the "dozens of
# seconds" wait between the window popping up and the click; the
# trade-off is a refused request can re-ring the bell at most
# every 15 s now instead of 30 s.
ACTIVATION_RETRY_MIN_SECS = 15


def is_login_size(geom):
    """True when `geom` is the 1120x976 login window (within the
    geometry tolerance). Any other size is not the login window:
    the game already left it, or the window is something else."""
    if geom is None:
        return False
    return (abs(geom["width"] - LOGIN_WINDOW_WIDTH) <= GEOMETRY_TOLERANCE_PX
            and abs(geom["height"] - LOGIN_WINDOW_HEIGHT)
            <= GEOMETRY_TOLERANCE_PX)


def click_point(geom):
    """Window geometry -> absolute screen coordinates of the LOG IN
    button: window origin + the measured fractional offset applied
    to the LIVE window size."""
    return (geom["x"] + round(LOGIN_BUTTON_OFFSET_FRAC[0]
                              * geom["width"]),
            geom["y"] + round(LOGIN_BUTTON_OFFSET_FRAC[1]
                              * geom["height"]))


# --- 2FA "REMIND ME LATER" dismiss: measured offset + anchor rule ---
# Reference capture the button offset was measured from (Jerry's
# full post-login READY screenshot, 1204x584): the REMIND ME LATER
# centre is (255, 345) px in it, i.e. fractions (0.212, 0.591) of
# the capture — "SIGN UP FOR 2FA" (100, 346) and "READY" (802, 512)
# are the neighbouring landmarks. The window's right edge is unclear
# in that capture (transparency), so the x fraction is NOT applied
# to the live window width: the click is anchored to the window's
# top-left corner and scaled by HEIGHT only (Jerry: "left side
# should be anchored"). The button sits at a fixed distance from
# the left edge, so a wider live window must not push it right.
TWO_FA_REFERENCE_WIDTH = 1204
TWO_FA_REFERENCE_HEIGHT = 584
TWO_FA_BUTTON_OFFSET_FRAC = (0.212, 0.591)


def two_fa_click_point(geom, offset_frac):
    """Window geometry -> absolute screen coordinates of the
    REMIND ME LATER button: window origin + the measured offset,
    scaled by live height / reference height on BOTH axes (the
    anchor rule above). At the reference height the offset is an
    exact pixel offset from the top-left corner."""
    scale = geom["height"] / TWO_FA_REFERENCE_HEIGHT
    return (geom["x"] + round(offset_frac[0] * TWO_FA_REFERENCE_WIDTH
                              * scale),
            geom["y"] + round(offset_frac[1] * TWO_FA_REFERENCE_HEIGHT
                              * scale))


def _window_geometry(wid):
    """parse_window_geometry() for `wid`, or None when xdotool fails."""
    try:
        out = check_output_cmd(["xdotool", "getwindowgeometry", "--shell",
                                str(wid)], text=True)
    except Exception:
        return None
    return parse_window_geometry(out)


# Cross-account LOG IN click spacing (Gw2Launcher's login limiter,
# as a cheap backstop). Serialized, readiness-gated launches already
# space clicks by the launch duration; this only guards the
# pathological case — a crash-relaunched account clicking while
# another account is also clicking — against ArenaNet's per-IP
# login throttle. A shared timestamp file in the runtime dir records
# the last click (wall clock, so it is comparable across processes
# and boots); each supervisor waits until the spacing has passed
# since it before clicking, then records its own click.
# GW2_LOGIN_CLICK_SPACING_SECS (config.sh / Settings, default 3 s);
# it is deliberately NOT GW2_LOGIN_CLICK_RETRY_SECS (that is the
# per-launch retry interval, a different thing).
LOGIN_CLICK_SPACING_SECS = 3.0
LOGIN_CLICK_STAMP_FILENAME = ".last-login-click"


def _click_stamp_path(runtime_dir):
    return Path(runtime_dir) / LOGIN_CLICK_STAMP_FILENAME


def wait_login_click_spacing(runtime_dir, now=None, sleep=None,
                             spacing_secs=None):
    """Sleep until `spacing_secs` have passed since the last recorded
    cross-account LOG IN click. No-op when there is no stamp yet,
    the stamp is unreadable, or it lies in the future (stale from a
    clock change — never sleep on a guess). The sleep is capped at
    the spacing itself. `sleep` is resolved at call time (not bound
    as a default) so tests can stub the clock. `spacing_secs` is the
    configured GW2_LOGIN_CLICK_SPACING_SECS; None takes the default."""
    if runtime_dir is None:
        return
    if sleep is None:
        sleep = time.sleep
    if spacing_secs is None:
        spacing_secs = LOGIN_CLICK_SPACING_SECS
    now = time.time() if now is None else now
    try:
        last = float(_click_stamp_path(runtime_dir).read_text().strip())
    except Exception:
        return
    if last > now:
        return
    delay = spacing_secs - (now - last)
    if delay > 0:
        sleep(min(delay, spacing_secs))


def record_login_click(runtime_dir, now=None):
    """Record a LOG IN click time (atomic temp file + rename, never
    raises — a failed write only weakens the backstop)."""
    if runtime_dir is None:
        return
    now = time.time() if now is None else now
    try:
        target = _click_stamp_path(runtime_dir)
        tmp = Path(str(target) + ".tmp")
        tmp.write_text(f"{now}\n")
        os.replace(tmp, target)
    except Exception:
        pass


def get_mouse_location():
    """Current pointer (x, y), or None when xdotool fails."""
    try:
        out = check_output_cmd(["xdotool", "getmouselocation", "--shell"],
                               text=True).strip()
    except Exception:
        return None
    pos = {}
    for line in out.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            pos[key.strip()] = value.strip()
    try:
        return (int(pos["X"]), int(pos["Y"]))
    except (KeyError, ValueError):
        return None


def get_active_window():
    """Id of the currently active window, or None when xdotool fails."""
    try:
        return check_output_cmd(["xdotool", "getactivewindow"],
                                text=True).strip() or None
    except Exception:
        return None


def _ensure_active(wid, state=None):
    """(True, "") when window `wid` is active, else (False, reason).

    Activation is requested once and then polled for effect — never
    hammered. A refused `windowactivate` makes the desktop mark the
    window "demands attention" (taskbar flash / attention sound), so:
    the request is skipped entirely when the window is already
    active, issued at most once per attempt, and rate-limited across
    attempts via the state (ACTIVATION_RETRY_MIN_SECS). On first
    success the state's click deadline is anchored (it counts from
    when the window becomes usable, not from first sighting).
    """
    if get_active_window() == str(wid):
        if state is not None:
            state.note_activated(time.monotonic())
        return True, ""
    now = time.monotonic()
    if state is not None and not state.can_activate(now):
        return False, ("game window not active; waiting before "
                       "re-activating")
    if state is not None:
        state.note_activate(now)
    run_cmd(["xdotool", "windowactivate", str(wid)], check=False)
    for _ in range(ACTIVATION_POLLS):
        time.sleep(ACTIVATION_POLL_DELAY_SECS)
        if get_active_window() == str(wid):
            if state is not None:
                state.note_activated(time.monotonic())
            return True, ""
    return False, "game window did not become active"


def _geom_summary(geom):
    """Geometry as the log prints it: 1120x976+1440+777."""
    return (f"{geom['width']}x{geom['height']}"
            f"+{geom['x']}+{geom['y']}")


# _NET_WM_DESKTOP value meaning "on all desktops" (EWMH): a sticky
# window is visible on every desktop, so it can cover the click
# point no matter which desktop is current.
STICKY_DESKTOP = 0xFFFFFFFF


def _stacking_order():
    """Window ids bottom-to-top from the root window's
    _NET_CLIENT_LIST_STACKING (EWMH), or None when the list cannot
    be read. None means "check unavailable" — the caller fails open
    and clicks anyway (see _find_coverer). xprop prints the list as
    `_NET_CLIENT_LIST_STACKING(WINDOW): window id # 0x..., 0x...`,
    wrapped across lines when long, so the ids are picked out by
    regex rather than by splitting on commas. A missing property
    ("not found") has no "window id #" marker and also yields None.
    """
    try:
        out = check_output_cmd(["xprop", "-root",
                                "_NET_CLIENT_LIST_STACKING"], text=True)
    except Exception:
        return None
    marker = "window id #"
    if marker not in out:
        return None
    return [int(token, 16)
            for token in re.findall(r"0x[0-9a-fA-F]+",
                                    out.split(marker, 1)[1])]


def _current_desktop():
    """Index of the current virtual desktop, or None when unreadable
    (the desktop filter is then skipped — fail open)."""
    try:
        out = check_output_cmd(["xprop", "-root", "_NET_CURRENT_DESKTOP"],
                               text=True)
    except Exception:
        return None
    for line in out.splitlines():
        if "_NET_CURRENT_DESKTOP" in line and "=" in line:
            try:
                return int(line.split("=", 1)[1].strip())
            except ValueError:
                return None
    return None


def _window_visibility(wid):
    """(hidden, desktop) for a window: hidden True when
    _NET_WM_STATE_HIDDEN is set (minimized/iconified, EWMH);
    desktop is its _NET_WM_DESKTOP, or None when unreadable. Fail
    open on any error: (False, None) — a window whose state cannot
    be read is treated as visible on this desktop, so the check
    never blocks a click on a guess about state it could not read.
    """
    try:
        out = check_output_cmd(["xprop", "-id", str(wid),
                                "_NET_WM_STATE", "_NET_WM_DESKTOP"],
                               text=True)
    except Exception:
        return False, None
    hidden = "_NET_WM_STATE_HIDDEN" in out
    desktop = None
    for line in out.splitlines():
        if "_NET_WM_DESKTOP" in line and "=" in line:
            try:
                desktop = int(line.split("=", 1)[1].strip())
            except ValueError:
                desktop = None
    return hidden, desktop


def _window_name(wid):
    """Window title, or "" when it cannot be read (the caller falls
    back to the window id)."""
    try:
        return check_output_cmd(["xdotool", "getwindowname", str(wid)],
                                text=True).strip()
    except Exception:
        return ""


def _point_in_geom(x, y, geom):
    return (geom["x"] <= x < geom["x"] + geom["width"]
            and geom["y"] <= y < geom["y"] + geom["height"])


def _find_coverer(wid, sx, sy):
    """(wid, name) of the topmost window above `wid` covering the
    point (sx, sy), or None when nothing covers it — including when
    the stacking list cannot be read at all.

    The walk is top-down from _NET_CLIENT_LIST_STACKING (EWMH,
    bottom-to-top): only windows above the game window can cover
    the point, and the first one found is the topmost coverer, so
    the walk stops there. A window counts only when it is visible
    and on the current desktop: minimized windows
    (_NET_WM_STATE_HIDDEN) and windows on another virtual desktop
    cannot cover the point. Sticky windows (_NET_WM_DESKTOP
    0xFFFFFFFF, on all desktops) do count. Native Wayland windows
    do not appear in this X11 list at all — see the module
    docstring — so a Wayland window covering the point cannot be
    detected here; the raise + retry + size verification still
    bound that case.

    Fail open, by design: an unreadable stacking list, a game
    window absent from it, or an unreadable per-window state all
    mean "no coverer found" and the click proceeds, exactly as
    before this check existed. Nothing is logged on the fail-open
    path. The check is cheap: only windows above the game window
    are inspected, and only a window whose rectangle actually
    contains the point costs a state/desktop read.
    """
    try:
        game_wid = int(wid)
    except (TypeError, ValueError):
        return None
    stack = _stacking_order()
    if not stack or game_wid not in stack:
        return None
    current = _current_desktop()
    for other in reversed(stack):
        if other == game_wid:
            break
        geom = _window_geometry(other)
        if geom is None or not _point_in_geom(sx, sy, geom):
            continue
        hidden, desktop = _window_visibility(other)
        if hidden:
            continue
        if (current is not None and desktop is not None
                and desktop != current and desktop != STICKY_DESKTOP):
            continue
        return other, _window_name(other)
    return None


def _window_exists(wid):
    """True when xdotool can still see the window id at all (the name
    may be empty — only the exit code decides)."""
    try:
        check_output_cmd(["xdotool", "getwindowname", str(wid)], text=True)
        return True
    except Exception:
        return False


def _verify_left_login_size(wid, clicked_mono):
    """Poll the window size until it leaves the 1120x976 login size
    or CLICK_VERIFY_TIMEOUT_SECS pass since the click. Returns
    (True, "") on success — the window resized (login accepted) or
    is gone entirely (transitioned or exited; either way there is
    nothing left to click) — else (False, reason)."""
    while True:
        geom = _window_geometry(wid)
        if geom is None:
            # Unreadable geometry is not proof the window is gone:
            # xdotool itself can fail. Only a window that no longer
            # exists counts as left; anything else is unverified, so
            # the retry budget is spent instead of marking the launch
            # done. (Known residual: a click that actually succeeded
            # but went unverified waits out the deadline without a
            # second click landing, since the window is no longer
            # login-size.)
            if _window_exists(wid):
                return False, "could not read window geometry"
            return True, "window is gone"
        if not is_login_size(geom):
            return True, (f"window is now "
                          f"{geom['width']}x{geom['height']}")
        if time.monotonic() >= clicked_mono + CLICK_VERIFY_TIMEOUT_SECS:
            return False, ("window is still the "
                           f"{LOGIN_WINDOW_WIDTH}x{LOGIN_WINDOW_HEIGHT} "
                           "login window")
        time.sleep(CLICK_VERIFY_POLL_SECS)


def attempt_login_click(wid, state=None):
    """Try once to click LOG IN in window `wid`. `state` is the
    LoginClickState for this launch (or None: activation
    rate-limiting and deadline anchoring are then skipped).
    Returns (clicked, confirmed, reason):
    * (False, False, reason) — no click happened (not active, not
      the login size, window moved, LOG IN button covered, ...). The
      caller retries later.
    * (True, True, reason) — clicked and the window left the login
      size after the settle: done.
    * (True, False, reason) — clicked but the window is still the
      login size after the verification window: a real miss OR a
      slow transition. NOT terminal — the caller counts it and
      retries from fresh state, up to MAX_CLICKS_PER_LAUNCH per
      launch.
    Never raises for expected failures, and never clicks unless the
    window is the 1120x976 login window, active, and freshly
    measured.

    Order: save the pointer, make the window active (requested once,
    then polled — see _ensure_active), read geometry fresh and check
    it is the login size, then read the geometry AGAIN immediately
    before the click and refuse to click if the window moved (the
    click coordinates are window origin + the fractional offset
    applied to the live size, so a stale origin lands the click
    somewhere else entirely). Then check the stacking order at the
    exact point that will be clicked (see _find_coverer): a real
    pointer click lands on whatever is topmost there, and a covered
    window keeps its geometry, so neither the activation nor the
    movement check can see occlusion. Click with real XTEST input (mousemove --sync + click, not a synthetic window
    event, not Enter), restore the pointer, then verify by polling
    the window size: it should leave 1120x976 (login accepted, the
    game takes over). The reason names the window geometry the click
    coordinates were derived from, so the log can check the math.
    """
    if not shutil.which("xdotool"):
        return False, False, "xdotool is missing"
    mouse_before = get_mouse_location()
    try:
        # Raise first: a real pointer click lands on whatever is on
        # top at those coordinates, so the game window must be on top.
        # Requested once and polled, never hammered (a refused
        # request re-rings the desktop's attention bell).
        active, reason = _ensure_active(wid, state)
        if not active:
            return False, False, reason
        geom = _window_geometry(wid)
        if geom is None:
            return False, False, "could not read window geometry"
        if not is_login_size(geom):
            return False, False, (
                f"window is {geom['width']}x{geom['height']}, not the "
                f"{LOGIN_WINDOW_WIDTH}x{LOGIN_WINDOW_HEIGHT} login "
                "window")
        # Fresh geometry, read immediately before the click: the
        # window may have moved since the check (user dragging, WM
        # repositioning). The click coordinates are window origin +
        # fixed offset, so a stale origin lands the click somewhere
        # else entirely — abort and let the next attempt start from
        # fresh state instead.
        fresh = _window_geometry(wid)
        if fresh is None:
            return False, False, "could not re-read window geometry"
        if any(abs(fresh[k] - geom[k]) > GEOMETRY_TOLERANCE_PX
               for k in ("x", "y", "width", "height")):
            return False, False, (
                f"window moved during match (geometry {_geom_summary(geom)} "
                f"-> {_geom_summary(fresh)}); will retry")
        geom = fresh
        sx, sy = click_point(geom)
        # Stacking check, immediately before the click and on the
        # exact point that will be clicked: a real pointer click
        # lands on whatever is topmost at those coordinates. A
        # covered point is a "not yet" — no click, and no second
        # activation (that would bypass _ensure_active's rate limit
        # and re-ring the attention bell); the next attempt
        # re-raises and re-checks. A fail-open check (see
        # _find_coverer) returns None here and the click proceeds.
        coverer = _find_coverer(wid, sx, sy)
        if coverer is not None:
            cover_wid, cover_name = coverer
            who = (f"{cover_name!r} (window {cover_wid})"
                   if cover_name else f"window {cover_wid}")
            return False, False, (
                f"LOG IN button covered by {who}; will retry")
        run_cmd(["xdotool", "mousemove", "--sync", str(sx), str(sy)],
                check=False)
        run_cmd(["xdotool", "click", "1"], check=False)
        # Verification, after a settle: the game can take a few
        # seconds to leave the login screen, so a window still at
        # the login size immediately after the click is a slow
        # transition, not proof of a miss — but if it is still there
        # after the verification window, the click did not land and
        # the caller retries from fresh state.
        clicked_mono = time.monotonic()
        time.sleep(CLICK_SETTLE_SECS)
        clicked_reason = (f"clicked at ({sx}, {sy}) "
                          f"[window {_geom_summary(geom)}]")
        left, verify_reason = _verify_left_login_size(wid, clicked_mono)
        if left:
            return True, True, f"{clicked_reason}; {verify_reason}"
        return True, False, (f"{clicked_reason}, but the "
                             f"{verify_reason}")
    finally:
        if mouse_before is not None:
            try:
                run_cmd(["xdotool", "mousemove",
                         str(mouse_before[0]), str(mouse_before[1])],
                        check=False)
            except Exception:
                pass


def auto_click_config(launcher):
    """(enabled, reason). Enabled only when the flag is on — the
    click is geometric, so there is no template to resolve and no
    screenshot tool to require."""
    if not getattr(launcher, "auto_click_login", False):
        return False, "GW2_AUTO_CLICK_LOGIN is off"
    return True, ""


class LoginClickState:
    """Per-launch-attempt auto-click state: done after a verified
    click, dead after the timeout, and click attempts at most every
    `retry_interval_secs` — GW2_LOGIN_CLICK_RETRY_SECS from config.sh
    (default LOGIN_CLICK_MIN_INTERVAL_SECS = 5 s) — so a window that
    is not the login size does not burn CPU in the supervisor's hunt
    loop.

    The timeout counts from when the window first becomes ACTIVE, not
    from first sighting: the supervisor constructs the state with
    deadline = sighting + timeout, and the first successful activation
    re-anchors it. A window that can never be activated (the user
    keeps it foregrounded) therefore never burns its deadline — it
    just keeps being retried while the game lives. Clicks are
    bounded: a click that leaves the window at the login size counts
    against MAX_CLICKS_PER_LAUNCH, and the launch gives up once they
    are spent. Activation requests are rate-limited too
    (GW2_ACTIVATION_RETRY_SECS, default ACTIVATION_RETRY_MIN_SECS =
    15 s), so a refused activation does not re-ring the desktop's
    attention bell every attempt. `give_up_reason` names why the
    launch gave up (budget spent / deadline expired), for the
    login-status file — None when it has not given up.
    """

    def __init__(self, deadline_mono, retry_interval_secs=None,
                 activation_retry_secs=None):
        self.deadline = deadline_mono
        self.done = False
        self.gave_up = False
        self.give_up_reason = None
        self.last_reason = None
        self.last_attempt_mono = 0.0
        self.activated = False
        self.clicks = 0
        self.last_activate_mono = 0.0
        # The retry interval comes from config (see launcher); anything
        # missing, unparsable, or below 1 s falls back to the default
        # instead of spinning tight or never retrying.
        try:
            interval = (float(retry_interval_secs)
                        if retry_interval_secs is not None
                        else LOGIN_CLICK_MIN_INTERVAL_SECS)
        except (TypeError, ValueError):
            interval = LOGIN_CLICK_MIN_INTERVAL_SECS
        self.retry_interval_secs = (interval if interval >= 1
                                    else LOGIN_CLICK_MIN_INTERVAL_SECS)
        # Same pattern for the activation rate-limit: the configured
        # GW2_ACTIVATION_RETRY_SECS, else the default.
        try:
            act = (float(activation_retry_secs)
                   if activation_retry_secs is not None
                   else ACTIVATION_RETRY_MIN_SECS)
        except (TypeError, ValueError):
            act = ACTIVATION_RETRY_MIN_SECS
        self.activation_retry_secs = (act if act >= 1
                                      else ACTIVATION_RETRY_MIN_SECS)

    def note_activated(self, now):
        """First successful activation: anchor the deadline here."""
        if not self.activated:
            self.activated = True
            self.deadline = now + LOGIN_CLICK_TIMEOUT_SECS

    def can_activate(self, now):
        """True when a windowactivate request may be issued (rate
        limit across attempts — a refused request must not re-ring
        the desktop's attention bell on every attempt)."""
        return now - self.last_activate_mono >= self.activation_retry_secs

    def note_activate(self, now):
        self.last_activate_mono = now

    def note_click_missed(self):
        """A click that left the window at the login size. Returns
        True when the launch's click budget is spent."""
        self.clicks += 1
        return self.clicks >= MAX_CLICKS_PER_LAUNCH

    def should_attempt(self, now):
        return (not self.done
                and (not self.activated or now < self.deadline)
                and now - self.last_attempt_mono >= self.retry_interval_secs)

    def note_attempt(self, now):
        self.last_attempt_mono = now

    def expired(self, now):
        return self.activated and now >= self.deadline

    def mark_clicked(self):
        self.done = True


def maybe_click_login(state, wid, name, now, log=print, spacing_dir=None,
                      spacing_secs=None):
    """One auto-click step for the supervisor loop. No-op when the
    feature is off, done, or not due yet; logs state changes and the
    first skip reason only, so the per-account log stays terse — except
    that every click is logged (at most MAX_CLICKS_PER_LAUNCH of them),
    because a click is the event the log is for.

    `spacing_dir` is the runtime dir holding the shared last-click
    stamp: before clicking, the step waits out the cross-account
    spacing (see wait_login_click_spacing) and records its own click
    afterwards, so two accounts never click LOG IN within
    `spacing_secs` of each other (configured
    GW2_LOGIN_CLICK_SPACING_SECS; None takes the default). None
    skips the spacing (the supervisor always passes its runtime
    dir). On give-up, `state.give_up_reason` names why — the
    supervisor writes it into the login-status file."""
    if state is None or state.done:
        return
    if state.expired(now):
        if not state.gave_up:
            state.gave_up = True
            state.give_up_reason = (
                f"{LOGIN_CLICK_TIMEOUT_SECS}s deadline expired")
            state.done = True
            log(f"Auto-click LOG IN gave up for {name}: login did not "
                f"complete within {LOGIN_CLICK_TIMEOUT_SECS}s after the "
                "window became active; leaving the login screen as-is.")
        return
    if not state.should_attempt(now):
        return
    state.note_attempt(now)
    wait_login_click_spacing(spacing_dir, spacing_secs=spacing_secs)
    clicked, confirmed, reason = attempt_login_click(wid, state)
    if clicked:
        record_login_click(spacing_dir)
    if clicked and confirmed:
        state.mark_clicked()
        log(f"Auto-clicked LOG IN for {name}: {reason}.")
    elif clicked:
        # Clicked, but the window is still the login size after the
        # verification window: a real miss, a pointer grabbed
        # mid-sequence, or a slow transition. Not terminal — retry
        # from fresh state, bounded.
        if state.note_click_missed():
            state.gave_up = True
            state.give_up_reason = (
                f"click budget spent, {MAX_CLICKS_PER_LAUNCH} "
                "missed clicks")
            state.done = True
            log(f"Auto-click LOG IN gave up for {name}: still the "
                f"{LOGIN_WINDOW_WIDTH}x{LOGIN_WINDOW_HEIGHT} login "
                f"window after {MAX_CLICKS_PER_LAUNCH} clicks — check "
                "the account's saved login.")
        else:
            log(f"Auto-clicked LOG IN for {name}: {reason} — retrying "
                f"(click {state.clicks} of {MAX_CLICKS_PER_LAUNCH}).")
    elif reason != state.last_reason:
        state.last_reason = reason
        log(f"Auto-click LOG IN not yet for {name}: {reason}.")


def dismiss_2fa_prompt(wid, offset_frac, name, state=None, log=print):
    """One click on the two-factor signup prompt's REMIND ME LATER
    button, after a verified LOG IN click. `offset_frac` is the
    button centre as (x, y) fractions of the 1204x584 reference
    capture (GW2_2FA_BUTTON_OFFSET_FRAC, measured from a full-window
    screenshot with the prompt visible) — applied with the
    height-scaling anchor rule in two_fa_click_point, not as
    fractions of the live window size. None means unconfigured and
    this function is never called (the supervisor logs that once
    instead of clicking blind). Returns True when the click
    happened.

    Same safety shape as the login click, minus what does not
    apply: the window must be active first (same _ensure_active and
    rate-limit) and the geometry is read fresh immediately before
    the click; the stacking check refuses a covered button; the
    pointer is saved and restored. Differences, all deliberate:
    there is NO 1120x976 size gate (the post-login window is the
    game window at character select, at the account's own
    resolution), NO verification (nothing geometric changes when
    the prompt is dismissed — the window stays the same size, so
    there is nothing to poll for), and NO retry — one attempt, log
    the outcome, move on. The click point comes from
    two_fa_click_point: the measured offset, anchored to the
    window's top-left corner and scaled by height only — never a
    width fraction of the live window. The caller waits
    GW2_2FA_DISMISS_DELAY_SECS after the verified LOG IN click
    before calling this, and only calls it once per launch. That
    delay is SHORT on purpose (default 1 s): the 2FA text is part
    of the READY screen itself, which has auto-play checked and
    fires ~5 s after the screen appears — and the verified LOG IN
    click IS the READY screen appearing, so the countdown is
    already running; waiting the full 5 s would miss it."""
    if offset_frac is None:
        return False
    if not shutil.which("xdotool"):
        log(f"2FA dismiss not done for {name}: xdotool is missing.")
        return False
    mouse_before = get_mouse_location()
    try:
        active, reason = _ensure_active(wid, state)
        if not active:
            log(f"2FA dismiss not done for {name}: {reason}.")
            return False
        geom = _window_geometry(wid)
        if geom is None:
            log(f"2FA dismiss not done for {name}: could not read "
                "window geometry.")
            return False
        sx, sy = two_fa_click_point(geom, offset_frac)
        coverer = _find_coverer(wid, sx, sy)
        if coverer is not None:
            cover_wid, cover_name = coverer
            who = (f"{cover_name!r} (window {cover_wid})"
                   if cover_name else f"window {cover_wid}")
            log(f"2FA dismiss not done for {name}: REMIND ME LATER "
                f"button covered by {who}; skipping.")
            return False
        run_cmd(["xdotool", "mousemove", "--sync", str(sx), str(sy)],
                check=False)
        run_cmd(["xdotool", "click", "1"], check=False)
        log(f"2FA dismiss clicked for {name}: clicked at ({sx}, {sy}) "
            f"[window {_geom_summary(geom)}].")
        return True
    finally:
        if mouse_before is not None:
            try:
                run_cmd(["xdotool", "mousemove",
                         str(mouse_before[0]), str(mouse_before[1])],
                        check=False)
            except Exception:
                pass
