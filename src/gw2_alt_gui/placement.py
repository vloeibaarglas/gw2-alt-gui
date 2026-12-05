"""Per-account window placement, stored in settings.json under
"window_placements" and applied once per launch by the supervisor."""
import re
import time

from .config import load_settings
from .events import log_event
from .proc import check_output_cmd, run_cmd


def get_window_placement(settings, name):
    """Stored {x, y, width, height} for the account, or None. Validates shape."""
    try:
        p = settings.get("window_placements", {}).get(name)
    except AttributeError:
        return None
    if not isinstance(p, dict):
        return None
    try:
        geom = {k: int(p[k]) for k in ("x", "y", "width", "height")}
    except (KeyError, TypeError, ValueError):
        return None
    if geom["width"] <= 0 or geom["height"] <= 0:
        return None
    return geom

def set_window_placement(settings, name, geom):
    settings.setdefault("window_placements", {})[name] = dict(geom)

def clear_window_placement(settings, name):
    try:
        del settings.get("window_placements", {})[name]
        return True
    except KeyError:
        return False

def find_account_window(name):
    """Window id of the running game window for the account, or None.
    Same search Grid Layout uses (the supervisor renames windows to
    "Guild Wars 2 - <name>")."""
    try:
        res = check_output_cmd(["xdotool", "search", "--name",
                                f"^Guild Wars 2 - {re.escape(name)}$"], text=True).strip()
    except Exception:
        return None
    return res.splitlines()[0] if res else None

def parse_window_geometry(output):
    """Parse `xdotool getwindowgeometry --shell` output into
    {x, y, width, height}, or None when the output is incomplete."""
    geom = {}
    for line in output.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k in ("X", "Y", "WIDTH", "HEIGHT"):
            try:
                geom[k.lower()] = int(v)
            except ValueError:
                return None
    if set(geom) != {"x", "y", "width", "height"}:
        return None
    return {"x": geom["x"], "y": geom["y"],
            "width": geom["width"], "height": geom["height"]}

def window_geometry(wid):
    """Current geometry of window `wid`, or None when xdotool fails.
    Mirrors login_click._window_geometry (same logic, kept separate:
    the two modules' tests stub different check_output_cmd
    namespaces, so one shared helper would break the stubbing)."""
    try:
        out = check_output_cmd(["xdotool", "getwindowgeometry", "--shell",
                                str(wid)], text=True)
    except Exception:
        return None
    return parse_window_geometry(out)


def find_placement_collisions(settings, name, geom, tol=8):
    """Other accounts whose stored placement is within `tol` px of
    `geom` on x and y (width/height are not compared — the login
    window is fixed-size, so a shared x/y is a shared slot).

    Placements are captured one account at a time from the live
    window position, so two accounts at the same spot means they
    were captured while the windows were stacked — and every later
    launch then puts both windows on the same slot, where a failed
    account's login window covers the next accounts' 2FA buttons
    (the 2026-12-04 cascade: alt5 covered by alt3, croc/donkey/hare
    by chicken, all at +2566+1028). Returns the colliding account
    names, in settings order. Never raises on a malformed
    settings dict."""
    try:
        placements = settings.get("window_placements", {})
    except AttributeError:
        return []
    if not isinstance(placements, dict):
        return []
    if geom is None:
        return []
    colliding = []
    for other, stored in placements.items():
        if other == name or not isinstance(stored, dict):
            continue
        try:
            ox, oy = int(stored["x"]), int(stored["y"])
        except (KeyError, TypeError, ValueError):
            continue
        if abs(ox - geom["x"]) <= tol and abs(oy - geom["y"]) <= tol:
            colliding.append(other)
    return colliding


def capture_window_geometry(name):
    """Current geometry of the account's running game window, or None."""
    wid = find_account_window(name)
    if not wid:
        return None
    return window_geometry(wid)

def apply_window_placement(wid, geom):
    """Move/resize the window to the stored geometry."""
    run_cmd(["xdotool", "windowmove", wid, str(geom["x"]), str(geom["y"])])
    run_cmd(["xdotool", "windowsize", wid, str(geom["width"]), str(geom["height"])])

def apply_stored_placement(name, wid=None):
    """Apply the stored placement for the account once, if one exists.
    Returns True if applied. Reads settings.json fresh (the supervisor is
    a separate process, so the GUI's in-memory copy may be stale)."""
    settings = load_settings()
    geom = get_window_placement(settings, name)
    if not geom:
        return False
    if wid is None:
        wid = find_account_window(name)
    if not wid:
        return False
    try:
        apply_window_placement(wid, geom)
    except Exception as e:
        print(f"Warning: could not apply window placement for {name}: {e}")
        return False
    log_event(f"Applied stored window placement for {name}: "
              f"{geom['width']}x{geom['height']}+{geom['x']}+{geom['y']}")
    return True


# Drift correction (BoundsWatcher-style, after Gw2Launcher): the
# window manager can reposition a window after placement is applied,
# and a window that moved between the geometry read and the click is
# a refused attempt. After placement, poll the geometry for up to
# DRIFT_WATCH_SECS and re-apply the target when it drifted.
DRIFT_TOLERANCE_PX = 8
DRIFT_WATCH_SECS = 15
DRIFT_HOLD_CHECKS = 2


def _geoms_close(a, b, tol=DRIFT_TOLERANCE_PX):
    """True when two geometries agree on x/y/width/height within tol."""
    return all(abs(a[k] - b[k]) <= tol
               for k in ("x", "y", "width", "height"))


class PlacementDriftWatcher:
    """Re-apply a stored placement when the window drifts from it.

    Created when the supervisor applies placement; `poll()` is called
    once per hunt-loop iteration (every ~5 s) while the login phase
    is unresolved, and stops itself once the geometry holds for
    DRIFT_HOLD_CHECKS consecutive checks, the DRIFT_WATCH_SECS window
    passes, or the user clearly drags the window. Only runs during
    the login phase, so it never fights the user after login.

    A drifted reading that is STABLE (the same geometry as the last
    reading) is re-applied: the window manager moved it and left it
    there. A drifted reading that JUMPED since the last reading — a
    large unexplained move to somewhere that is neither the previous
    reading nor the target — is treated as the user dragging the
    window (or the game leaving the login size) and aborts the
    correction permanently; the watcher never fights the user. The
    first drifted reading has no previous reading to compare against,
    so it is re-applied once — a drag in the first seconds after
    placement costs one re-apply at most, and a drag after the first
    reading is caught by the jump rule.

    `read_geom` / `apply` are injectable for tests; the defaults are
    the real xdotool helpers. `poll()` returns "watching", "done",
    "aborted", or "expired".
    """

    def __init__(self, wid, target, deadline_secs=DRIFT_WATCH_SECS,
                 read_geom=None, apply=None, now=None):
        self.wid = wid
        self.target = dict(target)
        self.deadline = ((time.monotonic() if now is None else now)
                         + deadline_secs)
        self._read = read_geom if read_geom is not None else window_geometry
        self._apply = apply if apply is not None else apply_window_placement
        self.last_geom = None
        self.holds = 0
        self.outcome = "watching"

    @property
    def finished(self):
        return self.outcome != "watching"

    def poll(self, now=None):
        """One drift-correction step. Returns the outcome."""
        if self.finished:
            return self.outcome
        now = time.monotonic() if now is None else now
        if now >= self.deadline:
            self.outcome = "expired"
            return self.outcome
        geom = self._read(self.wid)
        if geom is None:
            # Unreadable geometry is not drift: keep watching until
            # the deadline.
            return self.outcome
        if _geoms_close(geom, self.target):
            self.holds += 1
            self.last_geom = geom
            if self.holds >= DRIFT_HOLD_CHECKS:
                self.outcome = "done"
            return self.outcome
        if (self.last_geom is not None
                and not _geoms_close(geom, self.last_geom)):
            # Jumped since the last reading to somewhere that is
            # neither the previous reading nor the target: the user
            # dragged the window (or the game left the login size).
            # Stop correcting — never fight the user.
            self.outcome = "aborted"
            return self.outcome
        # Drifted but stable (or the first reading): re-apply the
        # target. The last reading stays the observed geometry, so a
        # re-apply that does not stick reads as stable drift again
        # (re-applied, bounded by the deadline), not as a jump.
        try:
            self._apply(self.wid, self.target)
        except Exception:
            pass
        self.last_geom = geom
        self.holds = 0
        return self.outcome
