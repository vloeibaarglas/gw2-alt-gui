"""xdotool helpers: window activation, config-file opening,
account markers, monitor detection, and grid layout."""
import math
import re
import subprocess

from .config import CONFIG_FILE
from .proc import check_output_cmd, popen_cmd, run_cmd
from .safety import validate_account_name


def get_monitors():
    monitors = []
    try:
        output = check_output_cmd(["xrandr"], text=True)
        for line in output.splitlines():
            if " connected" in line:
                # Example: HDMI-0 connected primary 1920x1080+0+0 ...
                parts = line.split()
                for part in parts:
                    if '+' in part and 'x' in part:
                        # 1920x1080+0+0
                        res, x, y = part.split('+', 2)
                        w, h = res.split('x')
                        monitors.append({'x': int(x), 'y': int(y), 'width': int(w), 'height': int(h)})
                        break
    except Exception:
        pass
    return monitors

def activate_window(name):
    validate_account_name(name)
    try:
        res = check_output_cmd(["xdotool", "search", "--name", f"^Guild Wars 2 - {re.escape(name)}$"], text=True).strip()
        if res:
            run_cmd(["xdotool", "windowactivate", res.splitlines()[0]])
    except Exception:
        pass

def open_config_file():
    try:
        popen_cmd(["xdg-open", str(CONFIG_FILE)])
    except Exception as e:
        raise Exception(f"Could not open config file: {e}")

def create_account_marker(launcher, name):
    validate_account_name(name)
    dat = launcher.data_dir / f"{name}.dat"
    if not dat.exists():
        dat.touch()
        return True
    return False

def perform_grid_layout(launcher, screen_idx, selected_names, ar_str="16:9"):
    """Tile the selected accounts' running windows in a grid. Returns
    the number of windows arranged, or an error string."""
    monitors = get_monitors()
    if not monitors:
        return "Could not detect monitors via xrandr."

    if screen_idx < 0 or screen_idx >= len(monitors):
        return f"Invalid screen index. Found {len(monitors)} monitors."

    monitor = monitors[screen_idx]
    
    if not selected_names:
        return "Select running accounts to arrange."

    try:
        wids = []
        for name in selected_names:
            try:
                res = check_output_cmd(["xdotool", "search", "--name", f"^Guild Wars 2 - {re.escape(name)}$"], text=True).strip()
                if res:
                    wids.extend(res.splitlines())
            except:
                pass
    except subprocess.CalledProcessError:
        pass 

    if not wids:
        return "No running game windows found for the selected accounts."

    n = len(wids)
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    
    cell_w = monitor['width'] // cols
    cell_h = monitor['height'] // rows
    if cell_w <= 0 or cell_h <= 0:
        return f"Monitor {screen_idx} has no usable size."
    
    # Parse aspect ratio
    try:
        if ':' in ar_str:
            num, den = ar_str.split(':')
            target_ar = float(num) / float(den)
        else:
            target_ar = float(ar_str)
    except:
        target_ar = 16/9

    # A zero, negative, infinite, or NaN ratio is not a shape:
    # fall back to 16:9 instead of sizing a degenerate window.
    if not (target_ar > 0) or not math.isfinite(target_ar):
        target_ar = 16/9
        
    for i, wid in enumerate(wids):
        r = i // cols
        c = i % cols
        
        cell_x = monitor['x'] + c * cell_w
        cell_y = monitor['y'] + r * cell_h
        
        # Calculate dimensions fitting in cell with AR
        if cell_w / cell_h > target_ar:
            # Cell is wider than target, constrain by height
            win_h = cell_h
            win_w = int(win_h * target_ar)
        else:
            # Cell is taller, constrain by width
            win_w = cell_w
            win_h = int(win_w / target_ar)

        # Clamp to the cell: rounding must never overflow it.
        win_w = max(1, min(win_w, cell_w))
        win_h = max(1, min(win_h, cell_h))
        
        win_x = cell_x + (cell_w - win_w) // 2
        win_y = cell_y + (cell_h - win_h) // 2
        
        run_cmd(["xdotool", "windowsize", wid, str(win_w), str(win_h)])
        run_cmd(["xdotool", "windowmove", wid, str(win_x), str(win_y)])
    
    return n
