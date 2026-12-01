"""Per-account window placement, stored in settings.json under
"window_placements" and applied once per launch by the supervisor."""
import re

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

def capture_window_geometry(name):
    """Current geometry of the account's running game window, or None."""
    wid = find_account_window(name)
    if not wid:
        return None
    try:
        out = check_output_cmd(["xdotool", "getwindowgeometry", "--shell", wid],
                               text=True)
    except Exception:
        return None
    return parse_window_geometry(out)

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
