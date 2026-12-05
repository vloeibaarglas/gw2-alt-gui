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
  is not the login window: no click — the sequence treats it as the
  main window and resolves as launched. The patcher needs
  no size test here: the supervisor already tells patcher from game
  by the owning process's cmdline (Gw2.exe vs Gw2-64.exe), so a
  patcher window never reaches this code — and this setup has no
  separate patcher window at all (the game opens straight to login
  as Gw2-64.exe).
* No activation: a click is a real pointer click (xdotool mousemove
  + click), and the X server delivers it to whatever window is under
  the pointer whether that window is focused or not — the click
  focuses the window as a side effect. The old flow activated the
  window first, and KWin refuses `windowactivate` while the user is
  busy, which left the click waiting dozens of seconds and rang the
  desktop attention bell. Activation is gone from this path entirely
  (no `windowactivate` call anywhere in it). What activation was
  doing is raising the window, and that is now `windowraise` — a
  restack only, no focus request, no bell.
* The geometry is re-read immediately before the click: if it moved
  since the check, no click happens from stale coordinates.
* The click point must be visible: immediately before the click,
  the stacking order is checked (see _find_coverer) and no click
  happens when another window covers the button. A covered window
  keeps its geometry, so neither the raise nor the movement check
  can see occlusion — and a real pointer click lands on whatever is
  topmost at those coordinates. A covered point is a "not yet", not
  a failure: the next step re-raises and re-checks. The check fails
  open (an unreadable stacking list means the click proceeds as
  before), and it cannot see native Wayland windows — see below.
* The sequence, not a verify-and-retry loop: one LOG IN click, then
  a wait (GW2_2FA_DISMISS_DELAY_SECS, default 3 s) and the 2FA
  click, then a wait (GW2_2FA_AUTOPLAY_WAIT_SECS, default 5 s) for
  the window to disappear; if it is still there, the 2FA click
  again, then a bounded final wait (GW2_LOGIN_FINAL_WAIT_SECS,
  default 10 s) for the main window. If the final wait expires
  with no main window, the sequence tries ONE more LOG IN click
  (a first click can be swallowed by the window manager for
  focusing, or stolen by the user's mouse — size can never tell
  the login screen from the 2FA screen, so a second attempt is the
  only way to find out) and runs one second cycle from there; only
  then does it log a failure. The login window and the 2FA screen
  are the SAME 1120x976 window, so size can never verify the
  login — the sequence is the only way without visual inspection,
  and there is none here: no screenshot, no pixel check, no OCR, no
  template. Launched means a window for this account whose size is
  NOT the login size; anything else after the sequence is a logged
  failure.
* The pointer position is saved before each click and restored
  after — but only when the pointer is still where the click put
  it. If the user moved the mouse during the click, the restore is
  skipped: restoring would yank their cursor back to where it was
  before the click. A click is also deferred entirely when the
  pointer moved since the last sample (see below).
* Mouse-activity deferral: before every click the sequence samples
  the pointer. A move of more than MOUSE_MOVE_TOLERANCE_PX (5 px)
  since the last sample means the user is using the mouse, so the
  click is skipped this step and retried on the next hunt
  iteration — a click stolen by the user's mouse is worse than a
  click delayed by two seconds. The mousemove and the click go in
  a single xdotool invocation, so there is no process-spawn gap
  for the user's mouse to interpose in, and the pointer is read
  once after the click: a pointer far from the click point means
  the click may have been stolen, and the reason says so.
* Everything is behind GW2_AUTO_CLICK_LOGIN (default off).

The 2FA signup prompt ("REMIND ME LATER") is the second click in
the sequence, not a post-verification step: it runs unconditionally
a fixed wait after the LOG IN click (GW2_2FA_DISMISS_DELAY_SECS,
default 3 s), and again if the window is still there after the
autoplay wait. Its button position is a configured fraction pair
(GW2_2FA_BUTTON_OFFSET_FRAC); an empty offset disables both 2FA
clicks — a guessed position must never click blind. The first 2FA
click can land during a slow login transition (instant to 5 s), so
it may hit the login screen's empty background and prove nothing;
the second click is the safety net for that. The sequence resolves
as launched or failed only after the final wait, and the queue gate
releases on either outcome — the 2FA clicks never hold the next
launch.

Wayland limit, stated plainly: the stacking check reads X11's
_NET_CLIENT_LIST_STACKING, which only lists X11 windows. The game
runs under XWayland, so it is in that list — but a native Wayland
window covering the login button is not, and this check cannot see
it. The `windowraise` before each click still brings the game window
above it in the compositor's stacking, and a click that lands on the
wrong window is still caught by the sequence's final check (the main
window never appears, so the launch is logged as a failure) — so the
Wayland case is bounded, not silent. On a pure X11 desktop the check
is complete.

Known residuals, only a live run settles them: the first click on
a just-raised window may be swallowed by the window manager for
focusing, so the game may need the sequence's later clicks to land;
and the 2FA click position at login size (427, 577 relative) is
offset math only until it lands on REMIND ME LATER live. Pointer
motion detection cannot see a user who moves the mouse and stops
exactly between two samples — the post-click pointer check is the
backstop for that.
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

# Sequence waits (Jerry's straight-line flow — see the module
# docstring). Defaults for the config options of the same names; the
# supervisor passes the configured values into LoginSequence, and
# these constants are what the sequence falls back to.
# Post-login delay: wait after the LOG IN click before the first
# 2FA click (GW2_2FA_DISMISS_DELAY_SECS, default 3 s). The login
# transition takes instant to 5 s, so the first click can land
# during it — the second 2FA click is the safety net for that.
POST_LOGIN_DELAY_SECS = 3.0
# Autoplay wait: after the first 2FA click, wait this long for the
# window to disappear / the main window to appear
# (GW2_2FA_AUTOPLAY_WAIT_SECS, default 5 s — the READY screen's
# auto-play timer).
AUTOPLAY_WAIT_SECS = 5.0
# Final wait: after the second 2FA click, wait at most this long
# for the main window before logging a failure
# (GW2_LOGIN_FINAL_WAIT_SECS, default 10 s).
FINAL_WAIT_SECS = 10.0

# Pointer movement that counts as "the user is using the mouse":
# more than this (px, Chebyshev distance) since the last sample
# defers a click, and a pointer further than this from the click
# point after a click means the click may have been stolen. 5 px
# is above xdotool's rounding noise and below any deliberate mouse
# move. The sequence's deferral samples the pointer before every
# click; the shared click primitive reads it again after the click.
MOUSE_MOVE_TOLERANCE_PX = 5


def _pointer_delta(a, b):
    """(dx, dy) between two (x, y) pointer positions. Callers
    compare max(delta) against the tolerance — a move of a few px
    on either axis is the user's mouse; a move on one axis only is
    still a move. The tuple (not a scalar) is what the deferral
    log and the trace record, so a skip names the actual motion."""
    return (abs(a[0] - b[0]), abs(a[1] - b[1]))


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
# GW2_LOGIN_CLICK_SPACING_SECS (config.sh / Settings, default 3 s).
# The serialized, readiness-gated queue already spaces clicks by the
# launch duration; this only guards the pathological case — a
# crash-relaunched account clicking while another account is also
# clicking — against ArenaNet's per-IP login throttle.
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


def _raise_window(wid):
    """Restack window `wid` to the top without asking for focus.

    This is what activation used to do for the click path, minus the
    focus request: `windowraise` only restacks, so it does not trip
    the window manager's focus-stealing prevention and does not ring
    the desktop attention bell. The click itself focuses the window
    as a side effect. Never raises."""
    try:
        run_cmd(["xdotool", "windowraise", str(wid)], check=False)
    except Exception:
        pass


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
    detected here; the raise before each click and the sequence's
    final check still bound that case.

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


def _skipped_click(trace, kind, reason):
    """(False, reason) for a click that never reached the pointer,
    traced as a skip. The sequence's human log dedupes repeated skip
    reasons, so the trace is the only place every attempt appears —
    a pre-click refusal (window moved, geometry unreadable) is
    recorded here, never silently. A covered button is NOT recorded
    here: the primitive below already recorded it as a click_attempt
    with outcome "covered"."""
    if trace is not None:
        trace.emit("click_skipped", kind=kind, reason=reason,
                   pointer_delta=None)
    return False, reason


def _park_window(wid):
    """Best-effort windowlower: drop a failed login window below the
    other windows so it stops covering the next accounts' 2FA
    buttons (the 2026-12-04 cascade: a failed window at the shared
    placement slot covered every later account's 2FA click). Never
    raises; a failed lower must not fail the resolve."""
    try:
        run_cmd(["xdotool", "windowlower", str(wid)], check=False)
    except Exception:
        pass


def _click_at(wid, geom, sx, sy, button_label, trace=None):
    """One real-pointer click at (sx, sy) in window `wid`. Shared by
    the LOG IN click and the 2FA click.

    Raise first (see _raise_window — a restack, no focus request),
    then the stacking check on the exact point about to be clicked
    (see _find_coverer): a real pointer click lands on whatever is
    topmost there. Then the click itself: ONE xdotool invocation
    (`mousemove --sync X Y click 1` — real XTEST input, not a
    synthetic window event, not Enter). Two separate invocations
    used to leave a process-spawn gap in which the user's own mouse
    movement could interpose and steal the click, while the log
    still claimed the intended point. After the click the pointer
    is read once: a pointer far from the click point means the
    click may have been stolen, and the reason says so.

    The pointer is saved before the click and restored after — but
    only when it is still where the click put it. If the user moved
    the mouse during the click, restoring would yank their cursor
    back to where it was before the click, so the restore is
    skipped instead (and the reason says so). When the button is
    covered no mousemove ever happens, so there is nothing to
    restore. Returns (True, reason) when the click happened, else
    (False, reason) — a covered button is a skip, not a failure.
    `geom` is the geometry the point was computed from, for the
    reason line. The attempt is traced (click_attempt) when a
    tracer is passed; an unexpected failure of the primitive itself
    is traced with outcome "error" and then re-raised. Never raises
    for expected failures."""
    mouse_before = get_mouse_location()
    clicked = False
    reason = ""
    coverer = None
    pointer_after = None
    restore_skipped = False
    error = None
    try:
        _raise_window(wid)
        coverer = _find_coverer(wid, sx, sy)
        if coverer is not None:
            cover_wid, cover_name = coverer
            who = (f"{cover_name!r} (window {cover_wid})"
                   if cover_name else f"window {cover_wid}")
            reason = (f"{button_label} button covered by {who}")
        else:
            run_cmd(["xdotool", "mousemove", "--sync", str(sx),
                     str(sy), "click", "1"], check=False)
            clicked = True
            pointer_after = get_mouse_location()
            reason = (f"clicked at ({sx}, {sy}) "
                      f"[window {_geom_summary(geom)}]")
            if (pointer_after is not None
                    and max(_pointer_delta(pointer_after, (sx, sy)))
                    > MOUSE_MOVE_TOLERANCE_PX):
                reason += (f"; pointer at {pointer_after} after click "
                           "— click may have been stolen")
    except Exception as exc:  # xdotool vanished mid-click, etc.
        error = exc
    finally:
        if clicked and mouse_before is not None:
            pointer_now = get_mouse_location()
            if (pointer_now is not None
                    and max(_pointer_delta(pointer_now, (sx, sy)))
                    <= MOUSE_MOVE_TOLERANCE_PX):
                try:
                    run_cmd(["xdotool", "mousemove",
                             str(mouse_before[0]),
                             str(mouse_before[1])], check=False)
                except Exception:
                    pass
            else:
                restore_skipped = True
    if error is not None:
        if trace is not None:
            trace.emit("click_attempt", kind=button_label,
                       point=[sx, sy], geom=dict(geom),
                       pointer_before=mouse_before,
                       pointer_after=pointer_after,
                       coverer=(list(coverer) if coverer is not None
                                else None),
                       outcome="error", reason=f"click failed: {error}",
                       restore_skipped=restore_skipped)
        raise error
    if restore_skipped:
        reason += "; pointer restore skipped (user moved the mouse)"
    if trace is not None:
        trace.emit("click_attempt", kind=button_label, point=[sx, sy],
                   geom=dict(geom), pointer_before=mouse_before,
                   pointer_after=pointer_after,
                   coverer=(list(coverer) if coverer is not None
                            else None),
                   outcome="clicked" if clicked else "covered",
                   reason=reason, restore_skipped=restore_skipped)
    return clicked, reason


def click_login_button(wid, name, trace=None):
    """One geometric LOG IN click in window `wid`, no activation.
    Returns (clicked, reason); the reason names the window geometry
    the click coordinates were derived from, so the log can check
    the math. Never logs itself — the caller (LoginSequence) logs.

    Order: read geometry fresh and check it is the login size, then
    read the geometry AGAIN immediately before the click and refuse
    to click if the window moved (the click coordinates are window
    origin + the fractional offset applied to the live size, so a
    stale origin lands the click somewhere else entirely). Then
    _click_at: raise, stacking check on the exact point, real
    pointer click. Never clicks unless the window is the 1120x976
    login window and freshly measured. No verification afterwards —
    the login window and the 2FA screen are the same size, so there
    is nothing to poll for; the sequence's later steps decide the
    outcome. A refusal before the pointer is traced as a skip
    (the trace never dedups); a covered button is traced by
    _click_at itself."""
    if not shutil.which("xdotool"):
        return _skipped_click(trace, "LOG IN", "xdotool is missing")
    geom = _window_geometry(wid)
    if geom is None:
        return _skipped_click(trace, "LOG IN",
                              "could not read window geometry")
    if not is_login_size(geom):
        return _skipped_click(
            trace, "LOG IN",
            f"window is {geom['width']}x{geom['height']}, not the "
            f"{LOGIN_WINDOW_WIDTH}x{LOGIN_WINDOW_HEIGHT} login "
            "window")
    # Fresh geometry, read immediately before the click: the window
    # may have moved since the check (user dragging, WM
    # repositioning). The click coordinates are window origin +
    # fixed offset, so a stale origin lands the click somewhere else
    # entirely — abort and let the next step start from fresh state
    # instead.
    fresh = _window_geometry(wid)
    if fresh is None:
        return _skipped_click(trace, "LOG IN",
                              "could not re-read window geometry")
    if any(abs(fresh[k] - geom[k]) > GEOMETRY_TOLERANCE_PX
           for k in ("x", "y", "width", "height")):
        return _skipped_click(
            trace, "LOG IN",
            f"window moved during match (geometry {_geom_summary(geom)} "
            f"-> {_geom_summary(fresh)})")
    geom = fresh
    sx, sy = click_point(geom)
    return _click_at(wid, geom, sx, sy, "LOG IN", trace=trace)


def click_2fa_button(wid, offset_frac, name, trace=None):
    """One click on the two-factor signup prompt's REMIND ME LATER
    button in window `wid`, no activation. `offset_frac` is the
    button centre as (x, y) fractions of the 1204x584 reference
    capture (GW2_2FA_BUTTON_OFFSET_FRAC, measured from a full-window
    screenshot with the prompt visible) — applied with the
    height-scaling anchor rule in two_fa_click_point, not as
    fractions of the live window size. None means unconfigured and
    this function returns (False, "button offset not configured")
    without clicking — a guessed position must never click blind.
    Returns (clicked, reason); never logs itself — the caller
    (LoginSequence) logs.

    Same safety shape as the login click, minus the size gate: the
    prompt lives on the same 1120x976 window as the login screen,
    so there is no size to gate on, and no verification — nothing
    geometric changes when the prompt is dismissed. The click point
    comes from two_fa_click_point: the measured offset, anchored to
    the window's top-left corner and scaled by height only — never
    a width fraction of the live window."""
    if offset_frac is None:
        return _skipped_click(trace, "REMIND ME LATER",
                              "button offset not configured")
    if not shutil.which("xdotool"):
        return _skipped_click(trace, "REMIND ME LATER",
                              "xdotool is missing")
    geom = _window_geometry(wid)
    if geom is None:
        return _skipped_click(trace, "REMIND ME LATER",
                              "could not read window geometry")
    sx, sy = two_fa_click_point(geom, offset_frac)
    return _click_at(wid, geom, sx, sy, "REMIND ME LATER", trace=trace)


def auto_click_config(launcher):
    """(enabled, reason). Enabled only when the flag is on — the
    click is geometric, so there is no template to resolve and no
    screenshot tool to require."""
    if not getattr(launcher, "auto_click_login", False):
        return False, "GW2_AUTO_CLICK_LOGIN is off"
    return True, ""


class LoginSequence:
    """Jerry's straight-line login sequence for one launch attempt.

    No activation, no verification — the sequence is: LOG IN click
    → wait `post_login_delay_secs` → 2FA click → wait
    `autoplay_wait_secs` → 2FA click again if the window is still
    there → wait `final_wait_secs` → if no main window, ONE more
    LOG IN click and one second cycle from there → launched if a
    main window appears, else a logged failure. `step(wid, now,
    prepare=None)` advances it one hunt iteration and returns
    (outcome, reason): (None, None) while running, ("launched",
    reason) when the main window appears, ("failed", reason) when
    the final wait expires with no main window (after the retry).
    `done` is True once an outcome is returned. `prepare(wid)` —
    the supervisor's launch-behind rename + placement — is called
    once, immediately before the LOG IN click.

    Mouse-activity deferral: before every click the sequence
    samples the pointer; a move of more than
    MOUSE_MOVE_TOLERANCE_PX since the last sample means the user is
    using the mouse, so the click is skipped this step and retried
    on the next hunt iteration. A deferred LOG IN click just shifts
    the schedule (the waits anchor to the LOG IN click); a deferred
    2FA click retries inside its window. The first sample has no
    baseline and counts as idle; an unreadable pointer fails open.

    The waits are schedule-based from the LOG IN click: the first
    2FA click is due at click + delay and is retried each step
    until it lands or click + delay + autoplay passes (then the
    second click is due); the second 2FA click is attempted once,
    and the final wait runs to click + delay + autoplay + final.
    One cycle is bounded at delay + autoplay + final after the LOG
    IN click; two cycles are bounded at twice that (36 s with
    defaults), inside the queue's 90 s gate timeout. A step that
    finds the window already past login size resolves as launched
    without any click — the game got there on its own (auto-play
    fired before the supervisor noticed). A LOG IN click that keeps
    being skipped (covered button) retries while the game lives —
    a covered point is a "not yet", and the queue's gate timeout is
    the backstop for the queue; the old 120 s deadline gave up and
    left the account at the login screen anyway, which was no
    better.

    On a failed resolve the login window is parked (`windowlower`)
    so it drops below the next accounts' windows instead of
    covering their 2FA buttons — the 2026-12-04 cascade, where one
    failed account's window at the shared placement slot covered
    every later account's 2FA click.

    "Main window" is decided on size alone: a window for this
    account (the supervisor's hunt already matched pattern +
    cmdline ancestry) whose size is NOT the login size. A window
    that vanishes between the hunt and the geometry read is not
    proof of anything — the step waits for the next iteration.

    `trace` is an optional TraceWriter (see trace.py): every click
    decision is traced there with millisecond timestamps and never
    deduped — the human log's deduped "not yet" lines hid the
    2026-12-04 run's 16 s found-to-click gaps.
    """

    def __init__(self, name, post_login_delay_secs=None,
                 autoplay_wait_secs=None, final_wait_secs=None,
                 dismiss_2fa=True, two_fa_offset_frac=None,
                 spacing_dir=None, spacing_secs=None, log=print,
                 trace=None):
        self.name = name
        self.log = log
        self.trace = trace
        self.dismiss_2fa = dismiss_2fa
        self.two_fa_offset_frac = two_fa_offset_frac
        self.spacing_dir = spacing_dir
        self.spacing_secs = spacing_secs
        self.post_login_delay_secs = _wait_secs(
            post_login_delay_secs, POST_LOGIN_DELAY_SECS)
        self.autoplay_wait_secs = _wait_secs(
            autoplay_wait_secs, AUTOPLAY_WAIT_SECS)
        self.final_wait_secs = _wait_secs(final_wait_secs,
                                          FINAL_WAIT_SECS)
        self.phase = "login"
        self.done = False
        self.outcome = None
        self.reason = None
        self._clicked_mono = None
        self._final_deadline = None
        self._last_skip_reason = None
        self._logged_2fa_off = False
        self._logged_2fa_no_offset = False
        self._skipped = []
        self._last_pointer = None
        self._retried_login = False
        self._last_geom = None
        self._last_wid = None

    def _log(self, message):
        try:
            self.log(message)
        except Exception:
            pass

    def _emit(self, event, **fields):
        """One trace event; a no-op without a tracer."""
        if self.trace is not None:
            self.trace.emit(event, **fields)

    def _pointer_active(self):
        """(active, delta) — True when the pointer moved more than
        MOUSE_MOVE_TOLERANCE_PX since the last sample. The first
        sample has no baseline and counts as idle. The sample is
        updated on every call, so a user who stops moving is idle
        on the next step. An unreadable pointer fails open (idle):
        a click the supervisor cannot see the user for is better
        than a sequence wedged by a broken pointer read."""
        pos = get_mouse_location()
        if pos is None:
            return False, None
        if self._last_pointer is None:
            self._last_pointer = pos
            return False, (0, 0)
        delta = _pointer_delta(pos, self._last_pointer)
        self._last_pointer = pos
        return max(delta) > MOUSE_MOVE_TOLERANCE_PX, delta

    def _defer(self, kind, reason, delta):
        """Record a mouse-activity deferral: the human log gets the
        deduped "not yet" line, the trace gets the raw signal and
        the skipped click, every time (no dedup). `kind` is the
        button label ("LOG IN" / "REMIND ME LATER"), matching the
        click_attempt events for the same button. Returns False —
        the caller's "skipped but retryable" value."""
        if kind == "LOG IN":
            skip_label = "LOG IN"
            log_line = (f"Auto-click LOG IN not yet for {self.name}: "
                        f"{reason}.")
        else:  # REMIND ME LATER
            skip_label = "2FA"
            log_line = (f"2FA dismiss not done for {self.name}: "
                        f"{reason}.")
        self._skipped.append(f"{skip_label} click skipped: {reason}")
        self._emit("user_active", pointer_delta=delta)
        self._emit("click_skipped", kind=kind, reason=reason,
                   pointer_delta=delta)
        self._log_skip(log_line)
        return False

    def _log_skip(self, message):
        """Log a skip reason only when it changes, so the
        per-account log stays terse while the sequence retries."""
        if message != self._last_skip_reason:
            self._last_skip_reason = message
            self._log(message)

    def _resolve(self, outcome, reason, wid=None):
        self.done = True
        self.phase = "done"
        self.outcome = outcome
        self.reason = reason
        # The resolution event: the supervisor's write_status emits
        # status + gate_released for the queue; this one is the
        # sequence's own record, with the same outcome/reason.
        self._emit("status", outcome=outcome, reason=reason)
        if outcome == "failed" and wid is not None:
            # Park the failed login window below the others so it
            # cannot cover the next accounts' 2FA buttons; a
            # failed lower never fails the resolve.
            _park_window(wid)
            self._log(f"Auto-click parking failed login window for "
                      f"{self.name} (windowlower).")
        return outcome, reason

    def _try_2fa_click(self, wid):
        """One 2FA click attempt. Returns True when it landed, False
        when it was skipped but retryable (covered, or the user is
        using the mouse), None when the dismiss is disabled outright
        (flag off / offset unconfigured — logged once, never
        retried)."""
        if not self.dismiss_2fa:
            if not self._logged_2fa_off:
                self._logged_2fa_off = True
                self._log(f"2FA dismiss skipped for {self.name}: "
                          "GW2_DISMISS_2FA_PROMPT is off.")
            return None
        if self.two_fa_offset_frac is None:
            if not self._logged_2fa_no_offset:
                self._logged_2fa_no_offset = True
                self._log("2FA dismiss disabled: button offset not "
                          "configured.")
            return None
        active, delta = self._pointer_active()
        if active:
            reason = (f"user is using the mouse (pointer moved "
                      f"{delta} px); will retry")
            self._defer("REMIND ME LATER", reason, delta)
            return False
        clicked, reason = click_2fa_button(
            wid, self.two_fa_offset_frac, self.name, trace=self.trace)
        if clicked:
            self._log(f"2FA dismiss clicked for {self.name}: {reason}.")
            return True
        self._skipped.append(f"2FA click skipped: {reason}")
        self._log_skip(f"2FA dismiss not done for {self.name}: "
                       f"{reason}.")
        return False

    def _failure_reason(self):
        detail = "no main window after login sequence"
        if self._retried_login:
            detail += " (retried LOG IN once)"
        seen = []
        for entry in self._skipped:
            if entry not in seen:
                seen.append(entry)
        if seen:
            detail += f" ({'; '.join(seen)})"
        return detail

    def step(self, wid, now, prepare=None):
        """One hunt iteration. `wid` is the hunt's current window id
        (or None when no window was found — the supervisor then does
        not call this at all); `now` is time.monotonic() at the
        iteration. Returns (outcome, reason) — (None, None) while
        the sequence is still running."""
        if self.done:
            return self.outcome, self.reason
        geom = _window_geometry(wid) if wid is not None else None
        if geom is not None:
            if (self._last_geom is not None
                    and (geom["width"] != self._last_geom["width"]
                         or geom["height"] != self._last_geom["height"])):
                self._emit("size_transition",
                           **{"from": dict(self._last_geom),
                              "to": dict(geom)})
            self._last_geom = dict(geom)
            self._last_wid = wid
        if geom is not None and not is_login_size(geom):
            # The game is past the login screen — either it got
            # there on its own, or a click landed and auto-play
            # fired. Either way the login phase is resolved.
            self._emit("main_window", geom=dict(geom))
            self._log(f"Auto-click launched for {self.name}: main "
                      f"window is now {geom['width']}x{geom['height']}.")
            return self._resolve(
                "launched",
                f"main window is now {geom['width']}x{geom['height']}",
                wid)
        if self.phase == "login":
            if geom is None:
                return None, None
            active, delta = self._pointer_active()
            if active:
                reason = (f"user is using the mouse (pointer moved "
                          f"{delta} px); will retry")
                self._defer("LOG IN", reason, delta)
                return None, None
            if prepare is not None:
                prepare(wid)
            wait_login_click_spacing(self.spacing_dir,
                                     spacing_secs=self.spacing_secs)
            clicked, reason = click_login_button(
                wid, self.name, trace=self.trace)
            if clicked:
                record_login_click(self.spacing_dir)
                self._clicked_mono = time.monotonic()
                self.phase = "wait_2fa"
                self._log(f"Auto-clicked LOG IN for {self.name}: "
                          f"{reason}.")
            else:
                self._skipped.append(f"LOG IN click skipped: {reason}")
                self._log_skip(f"Auto-click LOG IN not yet for "
                               f"{self.name}: {reason}.")
            return None, None
        if self.phase == "wait_2fa":
            if geom is None:
                return None, None
            if now < self._clicked_mono + self.post_login_delay_secs:
                return None, None
            if now >= (self._clicked_mono + self.post_login_delay_secs
                       + self.autoplay_wait_secs):
                # The first 2FA click never landed inside its retry
                # window (covered the whole time): move on — the
                # second click is due.
                self.phase = "wait_autoplay"
                return self.step(wid, now, prepare)
            if self._try_2fa_click(wid) is True:
                self.phase = "wait_autoplay"
            return None, None
        if self.phase == "wait_autoplay":
            if geom is None:
                return None, None
            if now < (self._clicked_mono + self.post_login_delay_secs
                      + self.autoplay_wait_secs):
                return None, None
            # Second 2FA click, once: whether it lands or is
            # skipped, the final wait runs from here.
            self._try_2fa_click(wid)
            self._final_deadline = (self._clicked_mono
                                    + self.post_login_delay_secs
                                    + self.autoplay_wait_secs
                                    + self.final_wait_secs)
            self.phase = "wait_final"
            return None, None
        if self.phase == "wait_final":
            if geom is None:
                return None, None
            if now < self._final_deadline:
                return None, None
            if not self._retried_login:
                # One more LOG IN click: the first may have been
                # swallowed by the window manager for focusing, or
                # stolen by the user's mouse — size can never tell
                # the login screen from the 2FA screen, so a
                # second attempt is the only way to find out.
                # The retry itself runs in the next phase; the
                # second cycle is bounded the same way as the
                # first, so two cycles stay inside the queue's
                # 90 s gate timeout.
                self._retried_login = True
                self.phase = "retry_login"
                return self.step(wid, now, prepare)
            reason = self._failure_reason()
            self._log(f"Auto-click failed for {self.name}: {reason}.")
            return self._resolve("failed", reason, wid)
        if self.phase == "retry_login":
            if geom is None:
                return None, None
            active, delta = self._pointer_active()
            if active:
                # A deferral does not consume the retry: the user
                # is mid-gesture, so wait for the next step.
                reason = (f"user is using the mouse (pointer moved "
                          f"{delta} px); will retry")
                self._defer("LOG IN", reason, delta)
                return None, None
            wait_login_click_spacing(self.spacing_dir,
                                     spacing_secs=self.spacing_secs)
            clicked, reason = click_login_button(
                wid, self.name, trace=self.trace)
            if clicked:
                record_login_click(self.spacing_dir)
                self._clicked_mono = time.monotonic()
                self.phase = "wait_2fa"
                self._log(f"Auto-click retrying LOG IN for "
                          f"{self.name}: {reason}.")
                return None, None
            # Refused (covered / moved / unreadable): the retry was
            # the last chance — fail now, naming the refusal.
            self._skipped.append(f"LOG IN retry refused: {reason}")
            detail = ("no main window after login sequence "
                      f"(retried LOG IN once; retry refused: {reason})")
            self._log(f"Auto-click failed for {self.name}: {detail}.")
            return self._resolve("failed", detail, wid)
        return None, None


def _wait_secs(value, default):
    """A sequence wait in seconds: the configured value, or the
    default when it is missing, unparsable, or negative. Zero is a
    real wait (skip the delay) — only negatives fall back."""
    try:
        secs = float(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    return secs if secs >= 0 else default
