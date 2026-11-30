#!/usr/bin/env python3
import os
import sys
import subprocess
import time
import json
import shutil
import threading
import signal
import math
import re
import atexit
import getpass
import datetime
from pathlib import Path


# GUI based on Iiridayn's launcher script
# https://github.com/Iiridayn/gw2-linux-multibox-launcher/
# Needs tkinter or PySide6
# tkinter is usually installed with most python distributions, but sometimes its not
# (for example I use bazzite and had to install it manually using rpm-ostree install python3-tkinter)
# if it's not installed and you just want to use pip for installing packages, you can use 
# pip install PySide6

# Check for --tk flag or PySide6 availability
USE_PYSIDE = True
if "--tk" in sys.argv:
    USE_PYSIDE = False

if USE_PYSIDE:
    try:
        from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                                       QHBoxLayout, QPushButton, QLabel, QTreeWidget,
                                       QTreeWidgetItem, QMessageBox, QInputDialog,
                                       QHeaderView, QSplitter, QFrame, QLineEdit,
                                       QAbstractItemView, QDialog, QTextEdit,
                                       QGroupBox, QSizePolicy, QScrollArea,
                                       QCheckBox, QSpinBox, QDoubleSpinBox, QComboBox)
        from PySide6.QtCore import Qt, QTimer
    except ImportError:
        USE_PYSIDE = False

if not USE_PYSIDE:
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog

# --- Constants and Defaults ---
DEBUG = False # True
# One shared button height for every button in both GUIs: the toolbar,
# panel, and dialog buttons all read exactly this tall, so no group
# looks larger than another. Widths are uniform per container (toolbar
# buttons share the row equally; panel buttons are full panel width).
BUTTON_HEIGHT = 30
HOME = Path.home()
XDG_CACHE = Path(os.environ.get('XDG_CACHE_HOME', HOME / '.cache'))
XDG_DATA = Path(os.environ.get('XDG_DATA_HOME', HOME / '.local/share'))
XDG_CONFIG = Path(os.environ.get('XDG_CONFIG_HOME', HOME / '.config'))

DEFAULT_RUNTIME_DIR = XDG_CACHE / 'gw2alts'
DEFAULT_DATA_DIR = XDG_DATA / 'gw2alts'
DEFAULT_CONFIG_DIR = XDG_CONFIG / 'gw2alts'
CONFIG_FILE = DEFAULT_CONFIG_DIR / 'config.sh'
SETTINGS_FILE = DEFAULT_CONFIG_DIR / 'settings.json'

# --- Event log (in-memory session log, shown in the Log window) ---

EVENT_LOG = []
EVENT_LOG_LOCK = threading.Lock()

def log_event(message):
    """Append a timestamped line to the in-memory event log."""
    line = f"{datetime.datetime.now().strftime('%H:%M:%S')}  {message}"
    with EVENT_LOG_LOCK:
        EVENT_LOG.append(line)
    if DEBUG:
        print(f"LOG: {line}")

def get_event_log_text():
    with EVENT_LOG_LOCK:
        return "\n".join(EVENT_LOG)

def clear_event_log():
    """Empty the in-memory event log (Log window Clear button)."""
    with EVENT_LOG_LOCK:
        EVENT_LOG.clear()

# --- Subprocess Wrappers ---

def log_cmd(cmd):
    if DEBUG:
        print(f"DEBUG: Executing {cmd}")

def run_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.run(cmd, **kwargs)

def check_output_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.check_output(cmd, **kwargs)

def check_call_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.check_call(cmd, **kwargs)

def popen_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.Popen(cmd, **kwargs)

# --- Fixed-copy helpers (see CHANGES.md) ---

ACCOUNT_NAME_RE = re.compile(r'^[A-Za-z0-9_-]+$')

def validate_account_name(name):
    """Reject any account name that is not a plain [A-Za-z0-9_-] token.

    Account names flow into filesystem paths (and, via xdotool, into regex
    searches), so anything with '/', '..', whitespace or a leading '-' is
    refused. Raises ValueError on the first problem found.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Account name must not be empty.")
    if name.startswith('-'):
        raise ValueError(f"Invalid account name {name!r}: must not start with '-'.")
    if not ACCOUNT_NAME_RE.match(name):
        raise ValueError(
            f"Invalid account name {name!r}: use only letters, digits, '_' and '-'."
        )
    return name

def is_valid_account_name(name):
    try:
        validate_account_name(name)
        return True
    except ValueError:
        return False

def current_username():
    """$USER is not guaranteed to exist; fall back to getpass / home dir."""
    try:
        return getpass.getuser()
    except Exception:
        pass
    user = os.environ.get('USER') or os.environ.get('LOGNAME')
    if user:
        return user
    return Path.home().name

def timestamp_suffix():
    return datetime.datetime.now().strftime('%Y%m%d-%H%M%S')

def backup_existing(path):
    """Move an existing file/dir aside to a timestamped backup; never overwrite."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return None
    dest = path.with_name(path.name + '.bak-' + timestamp_suffix())
    n = 0
    while dest.exists() or dest.is_symlink():
        n += 1
        dest = path.with_name(f"{path.name}.bak-{timestamp_suffix()}-{n}")
    shutil.move(str(path), str(dest))
    return dest

def is_mounted(path):
    """True only if path is currently a mountpoint (per /proc/mounts)."""
    try:
        return os.path.ismount(str(path))
    except Exception:
        return False

def safe_unmount(path):
    """Unmount an overlay, verifying the mount is really gone.

    Tries a normal unmount, then a lazy unmount; returns True only once
    the path is no longer a mountpoint. Returns False (and deletes nothing)
    if the mount survives.
    """
    path = str(path)
    if not is_mounted(path):
        return True
    for args in (["fusermount", "-u", path], ["fusermount", "-uz", path]):
        try:
            run_cmd(args, check=False)
        except Exception:
            pass
        time.sleep(0.5)
        if not is_mounted(path):
            return True
    return False

EXCLUSIVE_LOCK_NAME = "using_base_install.lock"

class ExclusiveLock:
    """O_EXCL lockfile for exclusive (base-prefix) operations.

    Records the holder pid; a lock whose pid is dead is stale and is
    reclaimed. Only the holder may release it.
    """
    def __init__(self, runtime_dir):
        self.path = Path(runtime_dir) / EXCLUSIVE_LOCK_NAME
        self.acquired = False

    def acquire(self):
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, str(os.getpid()).encode())
                finally:
                    os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                try:
                    holder = int(self.path.read_text().strip())
                except Exception:
                    holder = None
                if holder is not None:
                    try:
                        os.kill(holder, 0)
                    except ProcessLookupError:
                        pass  # stale lock: pid is dead, reclaim below
                    except PermissionError:
                        raise Exception(
                            f"An exclusive operation is already running (PID {holder}). "
                            "Refusing to run a second one."
                        )
                    else:
                        raise Exception(
                            f"An exclusive operation is already running (PID {holder}). "
                            "Refusing to run a second one."
                        )
                # Stale or unreadable lock: remove and retry once.
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
        raise Exception(f"Could not acquire exclusive lock at {self.path}")

    def release(self):
        if not self.acquired:
            return
        try:
            if self.path.exists() and self.path.read_text().strip() == str(os.getpid()):
                self.path.unlink()
        except Exception:
            pass
        self.acquired = False

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False

def build_memory_limit_cmd(config):
    """systemd-run scope capping RAM per account (upstream GW2_MEMORY_MAX)."""
    mem_max = config.get('GW2_MEMORY_MAX') or ''
    if not mem_max or not shutil.which("systemd-run"):
        return []
    uid_cgroup = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice")
    if not (uid_cgroup / "memory.max").exists():
        print("Warning: GW2_MEMORY_MAX set but cgroup memory controller is not "
              "delegated to the user scope; running without a memory limit.")
        return []
    cmd = ["systemd-run", "--user", "--scope", "--slice", "gw2-alts",
           "-p", f"MemoryMax={mem_max}"]
    if config.get('GW2_MEMORY_HIGH'):
        cmd += ["-p", f"MemoryHigh={config['GW2_MEMORY_HIGH']}"]
    if config.get('GW2_MEMORY_SWAP'):
        cmd += ["-p", f"MemorySwapMax={config['GW2_MEMORY_SWAP']}"]
    return cmd

# --- Config defaults (single source of truth) ---
# Every GW2_* option the launcher knows, with the value a fresh config
# gets. The generated templates render the tail block from these, the
# Settings dialog edits them, and ensure_config_complete() appends any
# that an old config.sh is missing. Values are the exact strings written
# after `export NAME=` (quotes included). Keep the templates' hardcoded
# lines for the same options in sync with this list.
CONFIG_DEFAULTS = [
    ("GW2_BASE_WINEPREFIX", '""'),
    ("GW2_FLAGS", "()"),
    ("GW2_ALT_DATA_DIR", f'"{DEFAULT_DATA_DIR}"'),
    ("GW2_ALT_RUNTIME_DIR", f'"{DEFAULT_RUNTIME_DIR}"'),
    ("GW2_MEMORY_MAX", '""'),
    ("GW2_MEMORY_HIGH", '""'),
    ("GW2_MEMORY_SWAP", '""'),
    ("GW2_MAX_CLIENTS", '"4"'),
    ("GW2_LAUNCH_DELAY", '"5"'),
    ("GW2_DISABLE_WAYLAND_WARNING", '"0"'),
    ("GW2_GRID_SCREEN", '"0"'),
    ("GW2_GRID_AR", '"16:9"'),
]
# The options rendered as the tail block of every generated config.sh.
CONFIG_TAIL_DEFAULTS = [
    ("GW2_MAX_CLIENTS", '"4"'),
    ("GW2_LAUNCH_DELAY", '"5"'),
    ("GW2_DISABLE_WAYLAND_WARNING", '"0"'),
    ("GW2_GRID_SCREEN", '"0"'),
    ("GW2_GRID_AR", '"16:9"'),
]
CONFIG_DEFAULT_COMMENTS = {
    "GW2_MAX_CLIENTS": "Max number of game clients to run at once (queued launches).",
    "GW2_LAUNCH_DELAY": "Seconds between queued launches (the Launch-panel Delay field overrides this for one batch).",
    "GW2_DISABLE_WAYLAND_WARNING": 'Set to "1" to hide the Wayland/xdotool warning at startup.',
    "GW2_GRID_SCREEN": "Screen index for Grid Layout (0 = first screen).",
    "GW2_GRID_AR": "Target aspect ratio for Grid Layout, e.g. 16:9.",
}

def _config_tail_lines():
    """The GW2_* option block appended to every generated config.sh."""
    lines = []
    for name, default in CONFIG_TAIL_DEFAULTS:
        comment = CONFIG_DEFAULT_COMMENTS.get(name)
        if comment:
            lines.append(f"# {comment}")
        lines.append(f"export {name}={default}")
    return "\n".join(lines)

# --- Configuration Loading ---

def ensure_config_exists():
    if not DEFAULT_CONFIG_DIR.exists():
        DEFAULT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    if CONFIG_FILE.exists():
        ensure_config_complete()
        return True

    # Check for Lutris installation and try to auto-configure
    lutris_info = None
    if shutil.which("lutris"):
        try:
            output = check_output_cmd(["lutris", "-l"], text=True, stderr=subprocess.STDOUT)
            for line in output.splitlines():
                parts = [p.strip() for p in line.split('|')]
                # Format: ID | Name | Identifier | Runner | Path
                if len(parts) >= 5 and "Guild Wars 2" in parts[1]:
                    path = parts[4]
                    identifier = parts[2]
                    msg = f"Found Guild Wars 2 installed via Lutris.\nPath: {path}\n\nDo you want to auto-configure?"
                    should_configure = False
                    
                    if USE_PYSIDE:
                        ans = QMessageBox.question(None, "Lutris Detected", msg, QMessageBox.Yes | QMessageBox.No)
                        if ans == QMessageBox.Yes: should_configure = True
                    else:
                        if messagebox.askyesno("Lutris Detected", msg): should_configure = True

                    if should_configure:
                        lutris_info = (identifier, path)
                    break
        except Exception as e:
            print(f"Lutris detection failed: {e}")

    if lutris_info:
        ident, path = lutris_info
        try:
            out_msg = check_output_cmd(["lutris", "--output-script", ident], text=True, stderr=subprocess.STDOUT)
            
            script_path = None
            for line in out_msg.splitlines():
                if "Wrote script to:" in line:
                    script_path = line.split("Wrote script to:", 1)[1].strip().strip("'")
                    break
            
            if not script_path or not os.path.exists(script_path):
                raise Exception(f"Could not parse script path from output: {out_msg}")
            
            with open(script_path, 'r') as f:
                script_content = f.read()
            os.remove(script_path)

            exports = []
            for line in script_content.splitlines():
                l = line.strip()
                if l.startswith("export "):
                    exports.append(l)
            
            content = f"""# Set this to the path to where the GW2 WINE prefix is located.
export GW2_BASE_WINEPREFIX="{path}"
# see https://wiki.guildwars2.com/wiki/Command_line_arguments for options
#export GW2_FLAGS=(-mapLoadinfo -nosound -windowed)
export GW2_FLAGS=()
# Optionally set where Local.dat and the graphics xml files will be stored
#export GW2_ALT_DATA_DIR="{DEFAULT_DATA_DIR}"
# Optionally set where the mountpoints and log files will be created
#export GW2_ALT_RUNTIME_DIR="{DEFAULT_RUNTIME_DIR}"

# Environment Variables from Lutris:
""" + "\n".join(exports) + "\n" + _config_tail_lines() + "\n"
            
            with open(CONFIG_FILE, 'w') as f:
                f.write(content)
            ensure_config_complete()

            success_msg = f"Configuration successfully imported from Lutris for {path}."
            if USE_PYSIDE:
                QMessageBox.information(None, "Success", success_msg)
            else:
                messagebox.showinfo("Success", success_msg)
            return True
        except Exception as e:
            err_msg = f"Failed to generate config from Lutris: {e}"
            if USE_PYSIDE: QMessageBox.warning(None, "Error", err_msg)
            else: messagebox.showwarning("Error", err_msg)
            # Fallback to default creation

    # Default config creation if auto-config declined or failed
    with open(CONFIG_FILE, 'w') as f:
        f.write(f"""# Set this to the path to where the GW2 WINE prefix is located.
export GW2_BASE_WINEPREFIX=""
# see https://wiki.guildwars2.com/wiki/Command_line_arguments for options
#export GW2_FLAGS=(-mapLoadinfo -nosound -windowed)
export GW2_FLAGS=()
# Optionally set where Local.dat and the graphics xml files will be stored
#export GW2_ALT_DATA_DIR="{DEFAULT_DATA_DIR}"
# Optionally set where the mountpoints and log files will be created
#export GW2_ALT_RUNTIME_DIR="{DEFAULT_RUNTIME_DIR}"

# From Iiridayn's github page
# For a system without a Lutris install, I was able to run the game with the following environment:

export WINEARCH="win64"

export WINEESYNC="1"
export WINEFSYNC="1"
export WINE_LARGE_ADDRESS_AWARE="1"

export __GL_SHADER_DISK_CACHE="1"
export __GL_SHADER_DISK_CACHE_PATH="$GW2_BASE_WINEPREFIX"
export __GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1

# Save RAM - too chatty
export DXVK_LOG_LEVEL="none"
export WINEDEBUG="-all"

{_config_tail_lines()}
""")
    return False

def ensure_config_complete():
    """Append any known GW2_* option missing from config.sh, with its
    default value from CONFIG_DEFAULTS. Existing lines count as present
    whether live or commented-out, so nothing is ever duplicated;
    everything else in the file is preserved byte-for-byte. Returns the
    names added (empty when the file is already complete). This is what
    migrates an old config — e.g. one predating GW2_MAX_CLIENTS or the
    Grid options — on the next launch. Never raises: a failure here
    must not stop the launcher from starting."""
    if not CONFIG_FILE.exists():
        return []
    try:
        text = CONFIG_FILE.read_text()
    except Exception as e:
        print(f"Warning: could not read {CONFIG_FILE} to complete it: {e}")
        return []
    missing = []
    for name, default in CONFIG_DEFAULTS:
        if not re.search(rf"(?m)^\s*#?\s*export\s+{re.escape(name)}\s*=", text):
            missing.append((name, default))
    if not missing:
        return []
    lines = ["", "# Options added by the launcher (were missing; defaults):"]
    lines += [f"export {name}={default}" for name, default in missing]
    new_text = text
    if new_text and not new_text.endswith("\n"):
        new_text += "\n"
    new_text += "\n".join(lines) + "\n"
    try:
        CONFIG_FILE.write_text(new_text)
    except Exception as e:
        print(f"Warning: could not update {CONFIG_FILE}: {e}")
        return []
    added = [name for name, _ in missing]
    print(f"Added missing config options to {CONFIG_FILE}: {', '.join(added)}")
    return added

def load_config():
    """
    Sources the shell config file and extracts environment variables.
    We do this via bash to correctly handle the shell syntax and arrays.
    """
    if not CONFIG_FILE.exists():
        return None

    # Script to dump variables in a parseable format
    dump_script = f"""
    source "{CONFIG_FILE}"
    echo "CONF_WINEPREFIX::$GW2_BASE_WINEPREFIX"
    echo "CONF_WINE::$WINE"
    echo "CONF_MEMMAX::$GW2_MEMORY_MAX"
    echo "CONF_MEMHIGH::$GW2_MEMORY_HIGH"
    echo "CONF_MEMSWAP::$GW2_MEMORY_SWAP"
    echo "CONF_DATA::$GW2_ALT_DATA_DIR"
    echo "CONF_RUNTIME::$GW2_ALT_RUNTIME_DIR"
    echo "CONF_MAXCLIENTS::$GW2_MAX_CLIENTS"
    echo "CONF_LAUNCHDELAY::$GW2_LAUNCH_DELAY"
    echo "CONF_NOWAYLANDWARN::$GW2_DISABLE_WAYLAND_WARNING"
    echo "CONF_GRIDSCREEN::$GW2_GRID_SCREEN"
    echo "CONF_GRIDAR::$GW2_GRID_AR"
    # Handle Flags Array
    if [[ ! "$(declare -p GW2_FLAGS 2>/dev/null)" =~ "declare -a" ]]; then
        read -ra GW2_FLAGS <<< "$GW2_FLAGS"
    fi
    for flag in "${{GW2_FLAGS[@]}}"; do
        echo "CONF_FLAG::$flag"
    done
    """

    try:
        result = check_output_cmd(['/bin/bash', '-c', dump_script], text=True)
    except subprocess.CalledProcessError as e:
        print(f"Error loading config: {e}")
        return None

    config = {
        'GW2_BASE_WINEPREFIX': '',
        'WINE': 'wine',
        'GW2_MEMORY_MAX': '',
        'GW2_MEMORY_HIGH': '',
        'GW2_MEMORY_SWAP': '',
        'GW2_ALT_DATA_DIR': str(DEFAULT_DATA_DIR),
        'GW2_ALT_RUNTIME_DIR': str(DEFAULT_RUNTIME_DIR),
        'GW2_MAX_CLIENTS': 4,
        'GW2_LAUNCH_DELAY': 5.0,
        'GW2_DISABLE_WAYLAND_WARNING': False,
        'GW2_GRID_SCREEN': 0,
        'GW2_GRID_AR': "16:9",
        'GW2_FLAGS': [],
    }

    for line in result.splitlines():
        if '::' not in line: continue
        key, val = line.split('::', 1)
        if key == 'CONF_WINEPREFIX': config['GW2_BASE_WINEPREFIX'] = val
        elif key == 'CONF_WINE' and val: config['WINE'] = val
        elif key == 'CONF_MEMMAX': config['GW2_MEMORY_MAX'] = val
        elif key == 'CONF_MEMHIGH': config['GW2_MEMORY_HIGH'] = val
        elif key == 'CONF_MEMSWAP': config['GW2_MEMORY_SWAP'] = val
        elif key == 'CONF_DATA' and val: config['GW2_ALT_DATA_DIR'] = val
        elif key == 'CONF_RUNTIME' and val: config['GW2_ALT_RUNTIME_DIR'] = val
        elif key == 'CONF_MAXCLIENTS' and val:
            try:
                config['GW2_MAX_CLIENTS'] = max(1, int(val))
            except ValueError:
                pass
        elif key == 'CONF_LAUNCHDELAY' and val:
            try:
                config['GW2_LAUNCH_DELAY'] = max(0.0, float(val))
            except ValueError:
                pass
        elif key == 'CONF_NOWAYLANDWARN':
            config['GW2_DISABLE_WAYLAND_WARNING'] = val.strip() == '1'
        elif key == 'CONF_GRIDSCREEN' and val:
            try:
                config['GW2_GRID_SCREEN'] = max(0, int(val))
            except ValueError:
                pass
        elif key == 'CONF_GRIDAR' and val:
            config['GW2_GRID_AR'] = val.strip()
        elif key == 'CONF_FLAG': config['GW2_FLAGS'].append(val)

    return config

def load_settings():
    # GUI state only. Screen/aspect-ratio used to live here; Grid Layout
    # now reads them from config.sh (GW2_GRID_SCREEN / GW2_GRID_AR), so
    # they are no longer defaults — an old settings.json may still carry
    # them, but nothing reads them anymore. Same for the launch delay:
    # it used to persist here as launch_delay, but the default now comes
    # from config.sh (GW2_LAUNCH_DELAY); the Launch-panel Delay field is
    # a per-batch override only and is never written back.
    defaults = {"window_placements": {}}
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, 'r') as f:
                data = json.load(f)
                defaults.update(data)
        except Exception:
            pass
    return defaults

def save_settings(settings):
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + '.tmp')
        with open(tmp, 'w') as f:
            json.dump(settings, f, indent=4)
        os.replace(tmp, SETTINGS_FILE)
    except Exception as e:
        print(f"Failed to save settings: {e}")

# --- Settings dialog: config.sh as a form ---
# One row per known config option. Each row maps to exactly one
# `export NAME=...` line in config.sh; Save writes the changed values
# back to the file on disk and reloads them into the running launcher,
# so the next launch uses them without a restart. Delay is NOT here —
# it lives in settings.json (GUI persistence), not in config.sh. The
# launch delay IS here now: GW2_LAUNCH_DELAY in config.sh is the
# default, and the Launch-panel Delay field overrides it for one batch.

AR_CHOICES = ["16:9", "16:10", "4:3", "21:9", "32:9"]

SETTINGS_OPTIONS = [
    # Launcher
    {"name": "GW2_BASE_WINEPREFIX", "kind": "path", "default": "",
     "label": "Wine prefix", "help": "Path to the GW2 WINE prefix.",
     "section": "Launcher"},
    {"name": "WINE", "kind": "text", "default": "wine",
     "label": "Wine command", "help": "Wine launcher command (wine, umu-run, ...).",
     "section": "Launcher"},
    {"name": "GW2_FLAGS", "kind": "flags", "default": "()",
     "label": "GW2 flags", "help": "Command-line flags for the game, space-separated.",
     "section": "Launcher"},
    {"name": "GW2_ALT_DATA_DIR", "kind": "path", "default": str(DEFAULT_DATA_DIR),
     "label": "Data dir", "help": "Where Local.dat and graphics files are stored.",
     "section": "Launcher"},
    {"name": "GW2_ALT_RUNTIME_DIR", "kind": "path", "default": str(DEFAULT_RUNTIME_DIR),
     "label": "Runtime dir", "help": "Where mountpoints and log files are created.",
     "section": "Launcher"},
    {"name": "GW2_MAX_CLIENTS", "kind": "int", "default": "4", "min": 1, "max": 64,
     "label": "Max clients", "help": "Max game clients to run at once (queued launches).",
     "section": "Launcher"},
    {"name": "GW2_LAUNCH_DELAY", "kind": "float", "default": "5", "min": 0,
     "label": "Launch delay (s)", "help": "Seconds between queued launches. The Launch-panel Delay field overrides this for one batch only.",
     "section": "Launcher"},
    {"name": "GW2_DISABLE_WAYLAND_WARNING", "kind": "bool", "default": "0",
     "label": "Hide Wayland warning", "help": "Hide the Wayland/xdotool warning at startup.",
     "section": "Launcher", "restart": True},
    # Grid layout
    {"name": "GW2_GRID_SCREEN", "kind": "int", "default": "0", "min": 0, "max": 16,
     "label": "Grid screen", "help": "Screen index for Grid Layout (0 = first screen).",
     "section": "Grid layout"},
    {"name": "GW2_GRID_AR", "kind": "ar", "default": "16:9",
     "label": "Grid aspect ratio", "help": "Target aspect ratio for Grid Layout.",
     "section": "Grid layout"},
    # Memory limits
    {"name": "GW2_MEMORY_MAX", "kind": "text", "default": "",
     "label": "Memory max", "help": "systemd-run MemoryMax, e.g. 8G (empty = no limit).",
     "section": "Memory limits"},
    {"name": "GW2_MEMORY_HIGH", "kind": "text", "default": "",
     "label": "Memory high", "help": "systemd-run MemoryHigh, e.g. 6G (empty = unset).",
     "section": "Memory limits"},
    {"name": "GW2_MEMORY_SWAP", "kind": "text", "default": "",
     "label": "Memory swap max", "help": "systemd-run MemorySwapMax, e.g. 2G (empty = unset).",
     "section": "Memory limits"},
    # Wine environment
    {"name": "WINEARCH", "kind": "text", "default": "win64",
     "label": "Wine arch", "help": "Wine architecture (win64).",
     "section": "Wine environment"},
    {"name": "WINEESYNC", "kind": "bool", "default": "1",
     "label": "Esync", "help": "WINEESYNC (eventfd-based sync).",
     "section": "Wine environment"},
    {"name": "WINEFSYNC", "kind": "bool", "default": "1",
     "label": "Fsync", "help": "WINEFSYNC (futex-based sync).",
     "section": "Wine environment"},
    {"name": "WINE_LARGE_ADDRESS_AWARE", "kind": "bool", "default": "1",
     "label": "Large address aware", "help": "WINE_LARGE_ADDRESS_AWARE.",
     "section": "Wine environment"},
    {"name": "__GL_SHADER_DISK_CACHE", "kind": "bool", "default": "1",
     "label": "GL shader disk cache", "help": "__GL_SHADER_DISK_CACHE.",
     "section": "Wine environment"},
    {"name": "__GL_SHADER_DISK_CACHE_PATH", "kind": "path", "default": "$GW2_BASE_WINEPREFIX",
     "label": "GL shader cache path", "help": "__GL_SHADER_DISK_CACHE_PATH.",
     "section": "Wine environment"},
    {"name": "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP", "kind": "bool", "default": "1",
     "label": "GL shader cache skip cleanup", "help": "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP.",
     "section": "Wine environment"},
    {"name": "DXVK_LOG_LEVEL", "kind": "text", "default": "none",
     "label": "DXVK log level", "help": "DXVK_LOG_LEVEL (none, error, warn, info, debug).",
     "section": "Wine environment"},
    {"name": "WINEDEBUG", "kind": "text", "default": "-all",
     "label": "Wine debug", "help": "WINEDEBUG channels (-all silences Wine output).",
     "section": "Wine environment"},
    # Lutris / GPU — optional: only written when set; clearing removes the line.
    {"name": "PROTONPATH", "kind": "text", "default": "",
     "label": "Proton path", "help": "PROTONPATH (Lutris/umu Proton build).",
     "section": "Lutris / GPU", "optional": True},
    {"name": "UMU_LOG", "kind": "bool", "default": "",
     "label": "umu log", "help": "UMU_LOG: log umu-run activity.",
     "section": "Lutris / GPU", "optional": True},
    {"name": "DRI_PRIME", "kind": "text", "default": "",
     "label": "DRI_PRIME", "help": "DRI_PRIME GPU selector, e.g. 1002:73bf.",
     "section": "Lutris / GPU", "optional": True},
    {"name": "VK_ICD_FILENAMES", "kind": "text", "default": "",
     "label": "VK ICD filenames", "help": "VK_ICD_FILENAMES (Vulkan driver JSON).",
     "section": "Lutris / GPU", "optional": True},
    {"name": "VK_DRIVER_FILES", "kind": "text", "default": "",
     "label": "VK driver files", "help": "VK_DRIVER_FILES (Vulkan driver JSON).",
     "section": "Lutris / GPU", "optional": True},
    {"name": "WINEDLLOVERRIDES", "kind": "text", "default": "",
     "label": "Wine DLL overrides", "help": "WINEDLLOVERRIDES, e.g. dxgi=n,b.",
     "section": "Lutris / GPU", "optional": True},
    {"name": "LD_LIBRARY_PATH", "kind": "text", "default": "",
     "label": "LD library path", "help": "LD_LIBRARY_PATH (Lutris runtime libs).",
     "section": "Lutris / GPU", "optional": True},
]

def _unquote_shell(raw):
    """Undo shell quoting on a config value: double quotes (with $VAR
    expansion preserved), single quotes, or a bare word (trailing
    comments stripped)."""
    raw = raw.strip()
    if raw.startswith('"'):
        out = []
        i = 1
        while i < len(raw):
            c = raw[i]
            if c == '\\' and i + 1 < len(raw):
                out.append(raw[i + 1])
                i += 2
                continue
            if c == '"':
                return ''.join(out)
            out.append(c)
            i += 1
        return ''.join(out)
    if raw.startswith("'"):
        end = raw.find("'", 1)
        return raw[1:end] if end != -1 else raw[1:]
    return raw.split('#', 1)[0].strip()

def shell_quote_value(value):
    """Double-quote a value for config.sh. Backslashes and double quotes
    are escaped; $VAR expansion is preserved, matching the template
    (e.g. __GL_SHADER_DISK_CACHE_PATH="$GW2_BASE_WINEPREFIX")."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

def read_config_file_values():
    """Current config.sh values as {name: unquoted value}, live export
    lines only (commented-out lines do not count)."""
    values = {}
    if not CONFIG_FILE.exists():
        return values
    try:
        text = CONFIG_FILE.read_text()
    except Exception:
        return values
    for line in text.splitlines():
        m = re.match(r'^\s*export\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$', line)
        if m:
            values[m.group(1)] = _unquote_shell(m.group(2))
    return values

def format_option_value(opt, value):
    """The exact string written after `export NAME=` for a dialog value.
    Returns "" to mean 'clear this option' (see update_config_file_values)."""
    kind = opt["kind"]
    if kind == "bool":
        return "1" if value else "0"
    if kind == "flags":
        inner = value.strip()
        if inner.startswith("(") and inner.endswith(")"):
            inner = inner[1:-1].strip()
        return f"({inner})" if inner else "()"
    if kind == "int":
        # Ints are quoted in config.sh like every other value
        # (the template writes export GW2_MAX_CLIENTS="4").
        return shell_quote_value(str(int(value)))
    if kind == "float":
        # Floats are quoted the same way (the template writes
        # export GW2_LAUNCH_DELAY="5"); str(float(...)) canonicalises
        # "5" to "5.0", which parses back to the same value.
        return shell_quote_value(str(float(value)))
    return shell_quote_value(str(value))

def _option_file_string(opt, plain_value):
    """The exact string written after `export NAME=` for a plain value,
    or "" to mean 'clear this option' (optional options only)."""
    if plain_value == "" and opt.get("optional"):
        return ""
    return format_option_value(opt, plain_value)

def update_config_file_values(changes):
    """Write option values to config.sh on disk. `changes` maps name ->
    the PLAIN value (unquoted; quoting/wrapping is done here per the
    option's kind — see format_option_value), or "" to clear the option.
    Clearing an optional option removes its line; clearing a template
    option writes an empty value (e.g. export GW2_MEMORY_MAX="").
    A live export line is updated in place; a commented-out line is
    replaced in place; a missing line is appended. Returns the names
    actually changed."""
    if not CONFIG_FILE.exists():
        return []
    try:
        lines = CONFIG_FILE.read_text().splitlines()
    except Exception as e:
        print(f"Warning: could not read {CONFIG_FILE}: {e}")
        return []
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    changed = []
    for name, plain_value in changes.items():
        opt = by_name.get(name, {})
        try:
            new_value = _option_file_string(opt, plain_value)
        except (TypeError, ValueError):
            print(f"Warning: skipping unformattable value for {name}")
            continue
        live_re = re.compile(rf"^\s*export\s+{re.escape(name)}\s*=.*$")
        com_re = re.compile(rf"^\s*#\s*export\s+{re.escape(name)}\s*=.*$")
        live_idx = next((i for i, l in enumerate(lines) if live_re.match(l)), None)
        com_idx = next((i for i, l in enumerate(lines) if com_re.match(l)), None)
        if new_value == "":
            if live_idx is not None:
                del lines[live_idx]
                changed.append(name)
            continue
        new_line = f"export {name}={new_value}"
        if live_idx is not None:
            if lines[live_idx] != new_line:
                lines[live_idx] = new_line
                changed.append(name)
        elif com_idx is not None:
            lines[com_idx] = new_line
            changed.append(name)
        else:
            lines.append(new_line)
            changed.append(name)
    if changed:
        try:
            CONFIG_FILE.write_text("\n".join(lines) + "\n")
        except Exception as e:
            print(f"Warning: could not write {CONFIG_FILE}: {e}")
            return []
    return changed

def reload_launcher_config(window):
    """Re-read config.sh and rebuild the window's launcher in place, so
    Settings changes apply to the next launch without a restart. The
    supervisor processes re-read config.sh themselves, so the file is
    the source of truth; if the new launcher cannot be built (e.g. the
    data dir moved to another device), the old one is kept and a
    warning is printed. Returns True when the in-memory launcher was
    rebuilt."""
    config = load_config()
    if not config:
        return False
    window.config = config
    try:
        launcher = GW2Launcher(config)
        launcher.setup_dirs()
    except Exception as e:
        print(f"Warning: settings saved, but the new launcher could not "
              f"be set up ({e}); next launch still uses the new config.")
        return False
    window.launcher = launcher
    return True

def get_drive(path):
    """Replicates df -P | awk ... to check filesystem boundaries."""
    try:
        res = check_output_cmd(['df', '-P', str(path)], text=True)
        return res.strip().splitlines()[-1].split()[0]
    except Exception:
        return "unknown"

def get_game_exe(wine_prefix):
    """Finds the GW2 exe in the prefix."""
    base = Path(wine_prefix) / "drive_c/Program Files/Guild Wars 2"
    try:
        exes = list(base.glob("*-64.exe"))
        if exes:
            return exes[0].name
    except Exception:
        pass
    return "Gw2-64.exe" # Fallback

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

# --- Logic Functions ---

class GW2Launcher:
    def __init__(self, config):
        self.config = config
        self.wine_prefix = Path(config['GW2_BASE_WINEPREFIX'])
        self.runtime_dir = Path(config['GW2_ALT_RUNTIME_DIR'])
        self.data_dir = Path(config['GW2_ALT_DATA_DIR'])
        self.wine_cmd = config['WINE']
        self.flags = config['GW2_FLAGS']
        try:
            self.max_clients = max(1, int(config.get('GW2_MAX_CLIENTS', 4)))
        except (TypeError, ValueError):
            self.max_clients = 4
        try:
            self.launch_delay = max(0.0, float(config.get('GW2_LAUNCH_DELAY', 5.0)))
        except (TypeError, ValueError):
            self.launch_delay = 5.0
        self.disable_wayland_warning = bool(config.get('GW2_DISABLE_WAYLAND_WARNING', False))
        try:
            self.grid_screen = max(0, int(config.get('GW2_GRID_SCREEN', 0)))
        except (TypeError, ValueError):
            self.grid_screen = 0
        self.grid_ar = str(config.get('GW2_GRID_AR') or "16:9")
        self.game_exe = get_game_exe(self.wine_prefix)
        self.gfx_file = f"GFXSettings.{self.game_exe}.xml"
        self.memory_limit_cmd = build_memory_limit_cmd(config)

    def check_reqs(self):
        if not shutil.which("fuse-overlayfs"):
            raise Exception("fuse-overlayfs is missing. Install it (e.g. sudo pacman -S fuse-overlayfs) and restart the launcher.")
        if not shutil.which("xdotool"):
            raise Exception("xdotool is missing. Install it (e.g. sudo pacman -S xdotool) and restart the launcher.")
        if not shutil.which(self.wine_cmd):
            raise Exception(f"Wine command {self.wine_cmd!r} not found. Check WINE in config.sh.")
        if not self.wine_prefix.exists():
            raise Exception(f"Wine prefix not found at {self.wine_prefix}")

    def list_accounts(self):
        if not self.data_dir.exists():
            return []
        # Skip any on-disk name that fails validation: it must never be
        # passed into path or xdotool operations.
        return sorted([f.stem for f in self.data_dir.glob("*.dat")
                       if is_valid_account_name(f.stem)])

    def rename_account(self, old_name, new_name):
        validate_account_name(old_name)
        validate_account_name(new_name)
        if not new_name: return
        if (self.runtime_dir / f"{old_name}.pid").exists() or (self.runtime_dir / old_name).exists():
            raise Exception("Account is currently running or mounted.")
            
        old_dat = self.data_dir / f"{old_name}.dat"
        new_dat = self.data_dir / f"{new_name}.dat"
        if new_dat.exists():
            raise Exception("New name already exists.")
            
        if old_dat.exists():
            shutil.move(old_dat, new_dat)
            
        old_gfx = self.data_dir / f"{old_name}.xml"
        new_gfx = self.data_dir / f"{new_name}.xml"
        if old_gfx.exists():
            shutil.move(old_gfx, new_gfx)

        old_launched = self.runtime_dir / f"{old_name}.launched"
        new_launched = self.runtime_dir / f"{new_name}.launched"
        if old_launched.exists():
            shutil.move(old_launched, new_launched)

    def delete_account(self, name):
        validate_account_name(name)
        if (self.runtime_dir / f"{name}.pid").exists() or (self.runtime_dir / name).exists():
            raise Exception(f"Account {name} is running or mounted.")
            
        dat = self.data_dir / f"{name}.dat"
        if dat.exists(): dat.unlink()

        gfx = self.data_dir / f"{name}.xml"
        if gfx.exists(): gfx.unlink()

        launched = self.runtime_dir / f"{name}.launched"
        if launched.exists(): launched.unlink()

    def setup_dirs(self):
        if not self.runtime_dir.exists():
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
        if not self.data_dir.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            # Initial Copy logic from shell script
            src_gfx = self.wine_prefix / f"drive_c/users/{current_username()}/AppData/Roaming/Guild Wars 2/{self.gfx_file}"
            if src_gfx.exists():
                shutil.copy(src_gfx, self.data_dir)

        # Drive check
        if get_drive(self.wine_prefix) != get_drive(self.runtime_dir):
            raise Exception("Runtime dir and Wine prefix are on different devices. This causes slow copies. Update config.sh.")

    def setup_account(self, name):
        """Prepares the overlay mount for an account."""
        validate_account_name(name)
        acc_runtime = self.runtime_dir / name
        upper = self.runtime_dir / f"upper-{name}"
        work = self.runtime_dir / f"work-{name}"

        if acc_runtime.exists() and not is_mounted(acc_runtime):
            # Stale mountpoint dir left by a crash: never copy files into a
            # plain directory and launch against it. Move it aside instead.
            stale = backup_existing(acc_runtime)
            print(f"Moved stale mountpoint dir {acc_runtime} aside to {stale}")

        if not acc_runtime.exists():
            acc_runtime.mkdir(parents=True, exist_ok=True)
            work.mkdir(parents=True, exist_ok=True)

            # Handle template upper dir
            template_upper = self.data_dir / "upper"
            if template_upper.exists():
                if upper.exists(): shutil.rmtree(upper)
                shutil.copytree(template_upper, upper)
            else:
                upper.mkdir(parents=True, exist_ok=True)

            cmd = [
                "fuse-overlayfs",
                "-o", f"lowerdir={self.wine_prefix}",
                "-o", f"upperdir={upper}",
                "-o", f"workdir={work}",
                str(acc_runtime)
            ]
            check_call_cmd(cmd)
            if not is_mounted(acc_runtime):
                raise Exception(
                    f"fuse-overlayfs returned success but {acc_runtime} is not "
                    "mounted. Check that fuse-overlayfs works on this system."
                )

        # Copy GFX and Local.dat
        dest_conf_dir = acc_runtime / f"drive_c/users/{current_username()}/AppData/Roaming/Guild Wars 2"
        dest_conf_dir.mkdir(parents=True, exist_ok=True)

        account_gfx = self.data_dir / f"{name}.xml"
        template_gfx = self.data_dir / self.gfx_file
        if account_gfx.exists():
            shutil.copy(account_gfx, dest_conf_dir / self.gfx_file)
        elif template_gfx.exists():
            shutil.copy(template_gfx, dest_conf_dir)
        else:
            raise Exception(
                f"Template graphics file {template_gfx} is missing. Run "
                "'Configure (first login)' once on the base prefix (or copy a "
                f"{self.gfx_file} into {self.data_dir}) before launching."
            )

        dat_file = self.data_dir / f"{name}.dat"
        # A 0-byte .dat is an unconfigured marker, not a saved login:
        # staging it as Local.dat makes the game fail with
        # "unable to open archive file". Skip it so the game starts fresh.
        if dat_file.exists() and dat_file.stat().st_size > 0:
            shutil.copy(dat_file, dest_conf_dir / "Local.dat")

        # Addon override files, if any (upstream _addons support)
        addons_src = self.data_dir / "_addons"
        if addons_src.is_dir():
            addons_dest = acc_runtime / "drive_c/Program Files/Guild Wars 2/addons"
            addons_dest.mkdir(parents=True, exist_ok=True)
            shutil.copytree(addons_src, addons_dest, dirs_exist_ok=True)

    def cleanup_account(self, name):
        validate_account_name(name)
        acc_runtime = self.runtime_dir / name
        upper = self.runtime_dir / f"upper-{name}"
        work = self.runtime_dir / f"work-{name}"
        if not acc_runtime.exists() and not upper.exists() and not work.exists():
            return
        # Kill this overlay's wineserver first so the mount is not busy.
        env = os.environ.copy()
        env["WINEPREFIX"] = str(acc_runtime)
        try:
            run_cmd(["wineserver", "-k"], env=env, check=False)
        except Exception:
            pass
        if acc_runtime.exists():
            if not safe_unmount(acc_runtime):
                raise Exception(
                    f"Could not unmount {acc_runtime}; upper/work dirs left in "
                    "place. Kill the hanging game processes and retry Cleanup."
                )
            # Only delete the upper/work dirs after the unmount is verified.
            try:
                if upper.exists():
                    shutil.rmtree(upper)
                if work.exists():
                    shutil.rmtree(work)
                acc_runtime.rmdir()
            except Exception as e:
                print(f"Cleanup warning: {e}")
        else:
            # No mountpoint: remove orphaned upper/work dirs.
            try:
                if upper.exists():
                    shutil.rmtree(upper)
                if work.exists():
                    shutil.rmtree(work)
            except Exception as e:
                print(f"Cleanup warning: {e}")

    def close_account(self, name):
        validate_account_name(name)
        pid_file = self.runtime_dir / f"{name}.pid"
        if pid_file.exists():
            try:
                pid = pid_file.read_text().strip()
                # Find the visible window for the given PID
                result = check_output_cmd(
                    ["xdotool", "search", "--onlyvisible", "--pid", pid],
                    text=True,
                    stderr=subprocess.DEVNULL
                ).strip()

                if result:
                    window_id = result.splitlines()[0]
                    run_cmd(["xdotool", "windowquit", window_id], check=False)
            except subprocess.CalledProcessError:
                # No window found, probably already closed.
                pass
            except Exception as e:
                print(f"Error closing {name}: {e}")

    def kill_account(self, name):
        validate_account_name(name)
        pid_file = self.runtime_dir / f"{name}.pid"
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text().strip())
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
            except Exception as e:
                print(f"Error killing {name}: {e}")
        # A hung wineserver keeps the overlay busy; kill it too.
        env = os.environ.copy()
        env["WINEPREFIX"] = str(self.runtime_dir / name)
        try:
            run_cmd(["wineserver", "-k"], env=env, check=False)
        except Exception as e:
            print(f"Error killing wineserver for {name}: {e}")

    def run_exclusive(self, name, args):
        """Runs game with base prefix for updates or config."""
        validate_account_name(name)
        # Refuse while the account is running in an overlay, and refuse a
        # second concurrent exclusive operation (lockfile).
        if (self.runtime_dir / f"{name}.pid").exists() or is_mounted(self.runtime_dir / name):
            raise Exception(f"Account {name} is currently running; finish or kill it first.")
        with ExclusiveLock(self.runtime_dir):
            self._run_exclusive_locked(name, args)

    def _run_exclusive_locked(self, name, args):
        env = os.environ.copy()
        env["WINEPREFIX"] = str(self.wine_prefix)

        user = current_username()
        gw2_appdata = self.wine_prefix / f"drive_c/users/{user}/AppData/Roaming/Guild Wars 2"
        local_dat = gw2_appdata / "Local.dat"
        dat_bak = gw2_appdata / "Local.dat.bak"
        account_dat = self.data_dir / f"{name}.dat"

        # GFX Settings paths
        gfx_xml = gw2_appdata / self.gfx_file
        gfx_bak = gw2_appdata / (self.gfx_file + ".bak")
        account_gfx = self.data_dir / f"{name}.xml"

        # Never overwrite a stranded .bak: move it to a timestamped backup.
        if dat_bak.exists():
            stale = backup_existing(dat_bak)
            print(f"Found stranded Local.dat.bak; moved it aside to {stale}")
        if gfx_bak.exists():
            stale = backup_existing(gfx_bak)
            print(f"Found stranded {self.gfx_file}.bak; moved it aside to {stale}")

        # Backup Local.dat
        if local_dat.exists():
            shutil.move(local_dat, dat_bak)

        # Backup GFX
        if gfx_xml.exists():
            shutil.move(gfx_xml, gfx_bak)

        # Stage Account Local.dat (skip a 0-byte marker: the game cannot
        # open a 0-byte archive, so a fresh account must start with no
        # Local.dat and create one on login).
        if account_dat.exists() and account_dat.stat().st_size > 0:
            shutil.copy(account_dat, local_dat)

        # Stage Account GFX
        if account_gfx.exists():
            shutil.copy(account_gfx, gfx_xml)
        elif (self.data_dir / self.gfx_file).exists():
            shutil.copy(self.data_dir / self.gfx_file, gfx_xml)
        elif gfx_bak.exists():
            shutil.copy(gfx_bak, gfx_xml)

        log_file = self.runtime_dir / f"{name}.log"

        print(f"Running exclusive command for {name}...")
        cmd = [self.wine_cmd, str(self.wine_prefix / f"drive_c/Program Files/Guild Wars 2/{self.game_exe}")] + args
        if DEBUG: print(f"DEBUG: Executing {cmd} with WINEPREFIX={env.get('WINEPREFIX', '')}")

        try:
            with open(log_file, "w") as log:
                result = run_cmd(cmd, env=env, stdout=log, stderr=log)
            if result.returncode != 0:
                # Retry once on a nonzero exit (upstream behaviour).
                print(f"Exclusive run for {name} exited with code {result.returncode}; retrying once...")
                with open(log_file, "a") as log:
                    result = run_cmd(cmd, env=env, stdout=log, stderr=log)
        finally:
            # Restore the real files no matter how the run ended.
            self._restore_exclusive_files(local_dat, dat_bak, account_dat,
                                          gfx_xml, gfx_bak, account_gfx)

        # Sync to runtime if exists
        acc_runtime_dat = self.runtime_dir / f"{name}/drive_c/users/{user}/AppData/Roaming/Guild Wars 2/Local.dat"
        acc_runtime_gfx = self.runtime_dir / f"{name}/drive_c/users/{user}/AppData/Roaming/Guild Wars 2/{self.gfx_file}"

        if (self.runtime_dir / name).exists():
             # Note: simple copy might fail if file in use, but run_exclusive assumes game closed
             if account_dat.exists(): shutil.copy(account_dat, acc_runtime_dat)
             if account_gfx.exists(): shutil.copy(account_gfx, acc_runtime_gfx)

    def _restore_exclusive_files(self, local_dat, dat_bak, account_dat,
                                 gfx_xml, gfx_bak, account_gfx):
        """Save the account files, then move the real files back (never copy)."""
        try:
            if local_dat.exists():
                shutil.move(local_dat, account_dat)
        except Exception as e:
            print(f"Warning: could not save Local.dat for account: {e}")
        if dat_bak.exists():
            shutil.move(dat_bak, local_dat)

        try:
            if gfx_xml.exists():
                shutil.move(gfx_xml, account_gfx)
        except Exception as e:
            print(f"Warning: could not save GFX settings for account: {e}")
        if gfx_bak.exists():
            shutil.move(gfx_bak, gfx_xml)

# --- Supervisor Process (Background) ---

class _SupervisorShutdown(Exception):
    """Raised by the supervisor's signal handler to unwind to cleanup."""
    pass


def _is_game_window(handle):
    """Launcher-vs-game check via WM_NORMAL_HINTS (upstream waitrun).

    The patcher/launcher window is fixed-size (min == max); the game client
    is resizable (no max, or min != max). Returns True for the game window.
    """
    try:
        hints = check_output_cmd(["xprop", "-id", handle, "WM_NORMAL_HINTS"],
                                 text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return True  # xprop missing/unreadable: do not block on the check
    min_size = max_size = None
    for line in hints.splitlines():
        if "minimum size" in line:
            m = re.search(r"(\d+) by (\d+)", line)
            if m:
                min_size = (int(m.group(1)), int(m.group(2)))
        elif "maximum size" in line:
            m = re.search(r"(\d+) by (\d+)", line)
            if m:
                max_size = (int(m.group(1)), int(m.group(2)))
    if min_size is not None and max_size is not None and min_size == max_size:
        return False
    return True


def supervisor_main(name, config_data):
    """
    This function runs in a separate process detached from the GUI.
    It handles the lifecycle of a single game instance:
    1. Setup/Mount
    2. Run Wine
    3. Monitor PID / Rename Window
    4. Cleanup on exit (guaranteed: signal handlers + try/finally + atexit)
    """
    validate_account_name(name)
    launcher = GW2Launcher(config_data)
    pid_file = launcher.runtime_dir / f"{name}.pid"
    proc = None
    cleaned_up = False

    def cleanup():
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        # Terminate the game process if it is still alive.
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
        except Exception:
            pass
        # wineserver -k first so the overlay is not busy, then unmount;
        # upper/work dirs are deleted only after a verified unmount.
        try:
            env = os.environ.copy()
            env["WINEPREFIX"] = str(launcher.runtime_dir / name)
            run_cmd(["wineserver", "-k"], env=env, check=False)
        except Exception:
            pass
        try:
            launcher.cleanup_account(name)
        except Exception as e:
            print(f"Supervisor cleanup warning for {name}: {e}")
        try:
            if pid_file.exists():
                pid_file.unlink()
        except Exception:
            pass

    def _shutdown(signum, frame):
        raise _SupervisorShutdown(f"supervisor received signal {signum}")

    old_handlers = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            old_handlers[sig] = signal.signal(sig, _shutdown)
        except Exception:
            pass
    atexit.register(cleanup)

    try:
        launcher.check_reqs()
        launcher.setup_dirs()
        launcher.setup_account(name)

        env = os.environ.copy()
        env["WINEPREFIX"] = str(launcher.runtime_dir / name)

        cmd = [launcher.wine_cmd,
               str(launcher.runtime_dir / name / f"drive_c/Program Files/Guild Wars 2/{launcher.game_exe}"),
               "-shareArchive"] + launcher.flags
        if launcher.memory_limit_cmd:
            cmd = launcher.memory_limit_cmd + ["--"] + cmd

        log_file = launcher.runtime_dir / f"{name}.log"

        saw_any_window = False
        for attempt in range(2):  # retry once on a nonzero game exit
            with open(log_file, "a" if attempt else "w") as log:
                # Start Wine
                if DEBUG: print(f"DEBUG: Executing {cmd} with WINEPREFIX={env.get('WINEPREFIX', '')}")
                proc = popen_cmd(cmd, env=env, stdout=log, stderr=log, start_new_session=True)

            # Always write the pid file once the game process exists, even
            # if its window never appears.
            pid_file.write_text(str(proc.pid))

            # PID and Window Hunting Loop
            target_pid = str(proc.pid)

            # Wait for window to appear (wait sleep_secs seconds between checks for at most 3 minutes)
            sleep_secs = 5
            attempts = 180 // sleep_secs
            placement_applied = False
            for _ in range(attempts):
                if proc.poll() is not None:
                    break

                game_pid = None
                win_id = None

                try:
                    # Reverse Search: Find Windows -> Check Session
                    # 1. Find all visible GW2 windows
                    try:
                        out = check_output_cmd(["xdotool", "search", "--onlyvisible", "--name", "^Guild Wars 2$"], text=True, stderr=subprocess.DEVNULL)
                        window_ids = out.strip().splitlines()
                    except subprocess.CalledProcessError:
                        window_ids = []

                    if window_ids:
                        saw_any_window = True

                    for wid in window_ids:
                        try:
                            # Skip the fixed-size launcher/patcher window.
                            if not _is_game_window(wid):
                                continue
                            # 2. Get PID of window
                            wpid = check_output_cmd(["xdotool", "getwindowpid", wid], text=True, stderr=subprocess.DEVNULL).strip()

                            # 3. Check ancestry (walk up the tree)
                            curr = wpid
                            found = False
                            for _ in range(5): # Check up to 5 levels deep
                                if curr == target_pid:
                                    found = True
                                    break
                                if curr in ('0', '1', ''):
                                    break
                                try:
                                    with open(f"/proc/{curr}/stat", 'r') as f:
                                        # Format: pid (comm) state ppid ...
                                        # Use rfind(')') to handle process names containing ')'
                                        data = f.read()
                                        ppid = data[data.rfind(')') + 1:].split()[1]
                                        curr = ppid
                                except (FileNotFoundError, IndexError):
                                    break

                            if found:
                                win_id = wid
                                game_pid = wpid
                                break
                        except Exception:
                            continue

                    if win_id and game_pid:
                        pid_file.write_text(game_pid)

                        # Rename Window
                        run_cmd(["xdotool", "set_window", "--name", f"Guild Wars 2 - {name}", win_id])

                        # "Launched" is confirmed only now: the renamed
                        # window must be found alive via xdotool search.
                        # A bare "Guild Wars 2" login-screen window, a
                        # spawned-but-windowless process, or a launch
                        # whose window never appears does NOT count.
                        try:
                            renamed = check_output_cmd(
                                ["xdotool", "search", "--name",
                                 f"Guild Wars 2 - {re.escape(name)}"],
                                text=True, stderr=subprocess.DEVNULL).strip()
                        except subprocess.CalledProcessError:
                            renamed = ""
                        except Exception:
                            renamed = ""
                        if win_id in renamed.splitlines():
                            record_last_launched(launcher.runtime_dir, name)

                        # Per-account placement, once per launch attempt:
                        # move/resize to the stored geometry. Windowed mode
                        # only — a fullscreen game ignores the move. Grid
                        # Layout later overrides this until the next launch,
                        # so the two never fight (no re-apply in this loop).
                        if not placement_applied:
                            placement_applied = True
                            apply_stored_placement(name, win_id)

                except _SupervisorShutdown:
                    raise
                except Exception:
                    pass

                time.sleep(sleep_secs)

            # Wait for Wine to finish
            rc = proc.wait()
            if rc == 0:
                break
            print(f"Game for {name} exited with code {rc}; retrying once...")
            proc = None

        if not saw_any_window:
            print(
                f"Warning: xdotool never saw a Guild Wars 2 window for {name}. "
                "If Wine is using its Wayland driver, xdotool is blind: window "
                "rename and grid layout will silently do nothing. Try an X11 "
                "session at login, or force Wine onto its X11 driver. Decisive "
                "check: run `xdotool search --onlyvisible --name \"^Guild Wars 2$\"` "
                "while the game is running; a window id back means it works."
            )

    except _SupervisorShutdown as e:
        print(f"Supervisor for {name} shutting down: {e}")
    except Exception as e:
        # A setup failure after a successful mount must unmount before
        # writing .err, so cleanup runs first.
        try:
            cleanup()
        except Exception:
            pass
        with open(launcher.runtime_dir / f"{name}.err", "w") as f:
            f.write(str(e))
    finally:
        cleanup()
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except Exception:
                pass


# --- GUI Application ---

# --- Shared UI Logic ---

def activate_window(name):
    validate_account_name(name)
    try:
        res = check_output_cmd(["xdotool", "search", "--name", f"Guild Wars 2 - {re.escape(name)}"], text=True).strip()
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

# --- Last-launched tracking ---
# The supervisor records a confirmed Run launch in
# <runtime_dir>/<name>.launched (one ISO-8601 UTC timestamp). "Launched"
# means the renamed game window "Guild Wars 2 - <name>" was found alive
# via xdotool search — not Configure (bare "Guild Wars 2" window), not
# merely spawning the process, not a launch whose window never appears.
# A per-account file (not settings.json) avoids a cross-process
# read-modify-write race with the GUI, which also writes settings.json.

def record_last_launched(runtime_dir, name):
    """Write the UTC timestamp of a confirmed Run launch. Atomic-ish
    (temp file + rename) so a crash cannot leave a half-written file.
    Never raises — a failed write must not break the launch."""
    try:
        validate_account_name(name)
        target = Path(runtime_dir) / f"{name}.launched"
        tmp = Path(str(target) + ".tmp")
        tmp.write_text(datetime.datetime.now(datetime.timezone.utc).isoformat() + "\n")
        os.replace(tmp, target)
    except Exception as e:
        print(f"Warning: could not record launch time for {name}: {e}")

def read_last_launched(runtime_dir, name):
    """Stored launch time as an aware UTC datetime, or None when the
    account has no confirmed Run launch yet (or the file is unreadable)."""
    try:
        validate_account_name(name)
        raw = (Path(runtime_dir) / f"{name}.launched").read_text().strip()
        if not raw:
            return None
        dt = datetime.datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except Exception:
        return None

def format_last_launched(runtime_dir, name):
    """Relative local-time display, e.g. "2 days ago (11/28/26, 3:45 PM)",
    or "Never" when there is no recorded launch. The relative part is
    floored to whole units (25 hours -> "1 day ago"); a future timestamp
    (clock skew) reads "just now", never a negative relative time. The
    parenthetical time is local MM/DD/YY + 12-hour clock, built with %I
    (portable across platforms) with its leading zero stripped."""
    dt = read_last_launched(runtime_dir, name)
    if dt is None:
        return "Never"
    now = datetime.datetime.now(datetime.timezone.utc)
    elapsed = (now - dt).total_seconds()
    if elapsed < 60:
        rel = "just now"
    elif elapsed < 3600:
        n = int(elapsed // 60)
        rel = f"{n} minute{'s' if n != 1 else ''} ago"
    elif elapsed < 86400:
        n = int(elapsed // 3600)
        rel = f"{n} hour{'s' if n != 1 else ''} ago"
    else:
        n = int(elapsed // 86400)
        rel = f"{n} day{'s' if n != 1 else ''} ago"
    local = dt.astimezone()
    # "%m/%d/%y, %I:%M %p" -> "11/28/26, 03:45 PM"; the only ", " in the
    # string precedes the hour, so stripping ", 0" drops %I's leading
    # zero without touching the date ("12:15 AM" is already unpadded).
    stamp = local.strftime("%m/%d/%y, %I:%M %p").replace(", 0", ", ")
    return f"{rel} ({stamp})"

# --- Queued multi-launch ---
# A shared queue + a single worker thread. Run appends names; the worker
# starts the next supervisor only when fewer than max_clients supervisors
# are alive. A slot frees when a supervisor process exits (game closed,
# crashed, or setup-failed). The worker never touches GUI widgets; the
# GUI reads queue state through get_queued_names() under the lock.

_LAUNCH_QUEUE = []          # pending account names, in order
_LAUNCH_RUNNING = {}        # name -> Popen of the live supervisor
_LAUNCH_LOCK = threading.Lock()
_LAUNCH_WORKER_ALIVE = False

_CONFIGURING = set()            # names with a Configure run in progress
_CONFIGURING_LOCK = threading.Lock()

def mark_configuring(name):
    """Note that a Configure run started for `name` (idempotent)."""
    with _CONFIGURING_LOCK:
        _CONFIGURING.add(name)

def unmark_configuring(name):
    """Note that a Configure run ended for `name` (idempotent)."""
    with _CONFIGURING_LOCK:
        _CONFIGURING.discard(name)

def is_configuring(name):
    with _CONFIGURING_LOCK:
        return name in _CONFIGURING

def account_status(launcher, name):
    """One account's list status. A Configure run shows
    "Running (Configure)": Configure runs in a thread with no supervisor
    .pid file, so without this it would read as "Stopped" while the game
    is open. Run launches keep "Running"; queued launches keep "Queued"."""
    if is_configuring(name):
        return "Running (Configure)"
    if is_queued(name):
        return "Queued"
    if (launcher.runtime_dir / f"{name}.pid").exists():
        return "Running"
    if is_mounted(launcher.runtime_dir / name):
        return "Mounted (Idle)"
    return "Stopped"

def status_summary(launcher):
    """One-line summary for the status bar, e.g.
    "20 accounts · 2 running · 1 queued"."""
    accounts = launcher.list_accounts()
    running = queued = 0
    for name in accounts:
        s = account_status(launcher, name)
        if s.startswith("Running"):
            running += 1
        elif s == "Queued":
            queued += 1
    parts = [f"{len(accounts)} account{'s' if len(accounts) != 1 else ''}"]
    if running:
        parts.append(f"{running} running")
    if queued:
        parts.append(f"{queued} queued")
    return " · ".join(parts)

def _launch_prune_locked():
    """Drop finished supervisors from _LAUNCH_RUNNING (call with lock held)."""
    done = [n for n, p in _LAUNCH_RUNNING.items() if p.poll() is not None]
    for n in done:
        del _LAUNCH_RUNNING[n]
        log_event(f"{n}: game/supervisor exited (slot freed)")

def get_queued_names():
    with _LAUNCH_LOCK:
        return list(_LAUNCH_QUEUE)

def is_queued(name):
    with _LAUNCH_LOCK:
        return name in _LAUNCH_QUEUE

def stop_launch_queue():
    """Clear pending launches; running games are left alone."""
    with _LAUNCH_LOCK:
        n = len(_LAUNCH_QUEUE)
        _LAUNCH_QUEUE.clear()
    if n:
        log_event(f"Queue stopped: cancelled {n} pending launch(es)")
    return n

def enqueue_launches(names, delay, max_clients):
    """Append names to the launch queue and start the worker if needed."""
    global _LAUNCH_WORKER_ALIVE
    added = []
    skipped = []
    with _LAUNCH_LOCK:
        for name in names:
            validate_account_name(name)
            if name in _LAUNCH_QUEUE or name in _LAUNCH_RUNNING:
                skipped.append(name)
            else:
                _LAUNCH_QUEUE.append(name)
                added.append(name)
    if added:
        log_event(f"Queued {len(added)} launch(es) (max {max_clients} clients): {', '.join(added)}")
    if skipped:
        log_event(f"Already queued/running, skipped: {', '.join(skipped)}")
    start_worker = False
    with _LAUNCH_LOCK:
        if added and not _LAUNCH_WORKER_ALIVE:
            _LAUNCH_WORKER_ALIVE = True
            start_worker = True
    if start_worker:
        threading.Thread(target=_launch_queue_worker, args=(delay, max_clients), daemon=True).start()

def _launch_queue_worker(delay, max_clients):
    global _LAUNCH_WORKER_ALIVE
    try:
        while True:
            with _LAUNCH_LOCK:
                _launch_prune_locked()
                if not _LAUNCH_QUEUE and not _LAUNCH_RUNNING:
                    _LAUNCH_WORKER_ALIVE = False
                    log_event("Launch queue drained")
                    return
                if _LAUNCH_QUEUE and len(_LAUNCH_RUNNING) < max_clients:
                    name = _LAUNCH_QUEUE.pop(0)
                    start = True
                else:
                    name = None
                    start = False
            if start:
                try:
                    cmd = [sys.executable, sys.argv[0]]
                    if "--tk" in sys.argv:
                        cmd.append("--tk")
                    cmd += ["--supervisor", name]
                    proc = popen_cmd(cmd, start_new_session=True)
                except Exception as e:
                    log_event(f"{name}: failed to start supervisor: {e}")
                    time.sleep(delay)
                    continue
                with _LAUNCH_LOCK:
                    _LAUNCH_RUNNING[name] = proc
                    running = len(_LAUNCH_RUNNING)
                log_event(f"Starting {name} ({running}/{max_clients} running)")
                time.sleep(delay)
            else:
                time.sleep(0.5)
    finally:
        with _LAUNCH_LOCK:
            _LAUNCH_WORKER_ALIVE = False

def update_batch_worker(launcher, names):
    for name in names:
        try:
            launcher.run_exclusive(name, ["-image"])
        except Exception as e:
            print(f"Error updating {name}: {e}")
            log_event(f"Update failed for {name}: {e}")
    print("Batch update completed.")
    log_event("Batch update completed.")

def perform_grid_layout(launcher, screen_idx, selected_names, ar_str="16:9"):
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
                res = check_output_cmd(["xdotool", "search", "--name", f"Guild Wars 2 - {re.escape(name)}"], text=True).strip()
                if res:
                    wids.extend(res.splitlines())
            except:
                pass
    except subprocess.CalledProcessError:
        pass 

    if not wids:
        return None 

    n = len(wids)
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    
    cell_w = monitor['width'] // cols
    cell_h = monitor['height'] // rows
    
    # Parse aspect ratio
    try:
        if ':' in ar_str:
            num, den = ar_str.split(':')
            target_ar = float(num) / float(den)
        else:
            target_ar = float(ar_str)
    except:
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
        
        win_x = cell_x + (cell_w - win_w) // 2
        win_y = cell_y + (cell_h - win_h) // 2
        
        run_cmd(["xdotool", "windowsize", wid, str(win_w), str(win_h)])
        run_cmd(["xdotool", "windowmove", wid, str(win_x), str(win_y)])
    
    return None

# --- Per-account window placement ---
# Stores one geometry (x, y, width, height) per account in settings.json
# under "window_placements". Presence of a stored placement is the opt-in:
# with no placement stored, behaviour is unchanged. The point is tiling —
# with GW2_MAX_CLIENTS=4, four accounts can each be placed as one tile
# of a 2x2 grid (capture each window once it is arranged, and every
# launch puts it back there). Grid Layout on demand still works and
# overrides placement until the next launch; placement applies at launch
# only, so the two never fight. Windowed mode only: a fullscreen game
# ignores windowmove/windowsize (the WM refuses them).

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
                                f"Guild Wars 2 - {re.escape(name)}"], text=True).strip()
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

if USE_PYSIDE:
    class SettingsDialog(QDialog):
        """One row per config.sh option; Save writes the file on disk
        and reloads it into the running launcher. Cancel discards all
        changes. Modal (setModal + show, so tests can drive it too)."""
        def __init__(self, parent, window):
            super().__init__(parent)
            self.window = window
            self.setWindowTitle("Settings")
            self.resize(640, 560)
            self.option_rows = {}
            layout = QVBoxLayout(self)
            header = QLabel(f"Settings are stored in {CONFIG_FILE}\n"
                            "Changes apply to the next launch. "
                            "Rows marked (restart) need the launcher restarted.")
            header.setWordWrap(True)
            layout.addWidget(header)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body = QWidget()
            form = QVBoxLayout(body)
            values = read_config_file_values()
            section = None
            for opt in SETTINGS_OPTIONS:
                if opt["section"] != section:
                    section = opt["section"]
                    sec = QLabel(section)
                    sec.setStyleSheet("font-weight: bold; padding-top: 8px;")
                    form.addWidget(sec)
                row = QHBoxLayout()
                label_text = opt["label"]
                if opt.get("restart"):
                    label_text += " (restart)"
                lbl = QLabel(label_text)
                lbl.setFixedWidth(180)
                lbl.setToolTip(opt["help"])
                row.addWidget(lbl)
                cur = values.get(opt["name"], opt["default"])
                kind = opt["kind"]
                if kind == "bool":
                    w = QCheckBox()
                    w.setChecked(cur == "1")
                elif kind == "int":
                    w = QSpinBox()
                    w.setMinimum(opt.get("min", 0))
                    w.setMaximum(opt.get("max", 64))
                    try:
                        w.setValue(int(cur))
                    except (TypeError, ValueError):
                        w.setValue(int(opt["default"]))
                elif kind == "float":
                    w = QDoubleSpinBox()
                    w.setMinimum(opt.get("min", 0))
                    w.setMaximum(3600)
                    w.setSingleStep(0.5)
                    try:
                        w.setValue(float(cur))
                    except (TypeError, ValueError):
                        w.setValue(float(opt["default"]))
                elif kind == "ar":
                    w = QComboBox()
                    w.setEditable(True)
                    w.addItems(AR_CHOICES)
                    w.setCurrentText(cur)
                else:
                    disp = cur
                    if kind == "flags" and disp.startswith("(") and disp.endswith(")"):
                        disp = disp[1:-1].strip()
                    w = QLineEdit(disp)
                w.setToolTip(opt["help"])
                row.addWidget(w, 1)
                form.addLayout(row)
                self.option_rows[opt["name"]] = {"widget": w, "opt": opt}
            form.addStretch(1)
            scroll.setWidget(body)
            layout.addWidget(scroll)
            btn_row = QHBoxLayout()
            btn_row.addStretch()
            btn_save = QPushButton("Save")
            btn_save.setFixedHeight(BUTTON_HEIGHT)
            btn_save.clicked.connect(self._save)
            btn_cancel = QPushButton("Cancel")
            btn_cancel.setFixedHeight(BUTTON_HEIGHT)
            btn_cancel.clicked.connect(self.reject)
            btn_row.addWidget(btn_save)
            btn_row.addWidget(btn_cancel)
            layout.addLayout(btn_row)

        def _read_row(self, opt):
            w = self.option_rows[opt["name"]]["widget"]
            kind = opt["kind"]
            if kind == "bool":
                return "1" if w.isChecked() else "0"
            if kind == "int":
                return str(w.value())
            if kind == "float":
                return str(w.value())
            if kind == "ar":
                return w.currentText().strip()
            return w.text()

        def _formatted(self, opt, value):
            """File string for a dialog value; "" means 'clear this
            option' (optional options only)."""
            return _option_file_string(opt, value)

        def _plain(self, opt, value):
            """Plain value to store for a dialog value: an unchecked
            optional checkbox means 'clear the option' (""), which
            update_config_file_values turns into removing its line."""
            if opt["kind"] == "bool" and opt.get("optional") and value == "0":
                return ""
            return value

        def _save(self):
            values = read_config_file_values()
            changes = {}
            errors = []
            for opt in SETTINGS_OPTIONS:
                new = self._read_row(opt)
                if opt["kind"] == "ar" and new and not re.match(r"^\d+:\d+$", new):
                    errors.append(f"{opt['label']}: aspect ratio must look like 16:9")
                    continue
                if opt["kind"] == "flags" and (";" in new or "\n" in new):
                    errors.append(f"{opt['label']}: flags must not contain ';' or newlines")
                    continue
                if opt["kind"] == "int":
                    new = str(max(opt.get("min", 0), int(new)))
                if opt["kind"] == "float":
                    try:
                        new = str(max(opt.get("min", 0.0), float(new)))
                    except (TypeError, ValueError):
                        errors.append(f"{opt['label']}: must be a number")
                        continue
                plain = self._plain(opt, new)
                formatted = self._formatted(opt, plain)
                cur_formatted = self._formatted(opt, values.get(opt["name"], opt["default"]))
                if formatted != cur_formatted:
                    changes[opt["name"]] = plain
            if errors:
                QMessageBox.warning(self, "Invalid Settings", "\n".join(errors))
                return
            if changes:
                changed = update_config_file_values(changes)
                if changed:
                    if reload_launcher_config(self.window):
                        # The Delay field shows the config default unless
                        # edited for one batch; re-sync it so the next
                        # Run uses the new value.
                        self.window.sync_delay_field()
                    # Names only — never values (paths can be personal).
                    log_event(f"Settings changed: {', '.join(changed)}")
            self.accept()

    class GW2Window(QMainWindow):
        def __init__(self, config):
            super().__init__()
            self.setWindowTitle("GW2 Multibox Launcher")
            self.resize(1080, 560)
            self.setMinimumSize(980, 430)
            self.config = config
            self.launcher = GW2Launcher(config)
            self.settings = load_settings()
            self.log_window = None
            self.log_text = None
            self.settings_dialog = None
            
            # Main Layout
            central_widget = QWidget()
            self.setCentralWidget(central_widget)
            main_layout = QVBoxLayout(central_widget)
            
            # --- Menu bar: the top buttons as dropdowns, grouped by
            #     function (Account | Placement | Config | View). Each
            #     menu item calls the same handler its toolbar button
            #     called — no behavior change, just re-homing. The
            #     Launch/Maintenance panels and the bottom status bar
            #     are untouched. No keyboard shortcuts.
            menubar = self.menuBar()
            menu_account = menubar.addMenu("Account")
            menu_account.addAction("Add Account",
                                   lambda: self.add_account())
            menu_account.addAction("Rename",
                                   lambda: self.rename_account())
            menu_account.addAction("Delete",
                                   lambda: self.delete_account())
            menu_place = menubar.addMenu("Placement")
            menu_place.addAction("Capture Placement",
                                 lambda: self.capture_placement())
            menu_place.addAction("Clear Placement",
                                 lambda: self.clear_placement())
            menu_config = menubar.addMenu("Config")
            menu_config.addAction("Settings",
                                  lambda: self.show_settings_dialog())
            menu_config.addAction("Edit Config",
                                  lambda: self.edit_config())
            menu_view = menubar.addMenu("View")
            menu_view.addAction("Refresh",
                                lambda: self.refresh_list())
            menu_view.addAction("Log",
                                lambda: self.show_log_window())
            
            # --- Splitter (List vs Actions) ---
            splitter = QSplitter(Qt.Horizontal)
            main_layout.addWidget(splitter)
            
            # Account List (with a hint: double-click brings a window forward)
            list_widget = QWidget()
            list_layout = QVBoxLayout(list_widget)
            list_layout.setContentsMargins(0, 0, 0, 0)
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(["Account Name", "Status", "Last Launched"])
            self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
            self.tree.setRootIsDecorated(False)
            self.tree.setAlternatingRowColors(True)
            self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
            self.tree.setColumnWidth(1, 200)
            self.tree.setColumnWidth(2, 250)
            self.tree.itemDoubleClicked.connect(self.on_double_click)
            list_layout.addWidget(self.tree)
            hint = QLabel("Double-click an account to bring its game window forward.")
            hint.setEnabled(False)
            list_layout.addWidget(hint)
            splitter.addWidget(list_widget)
            
            # Action Panel
            actions_widget = QWidget()
            actions_layout = QVBoxLayout(actions_widget)
            actions_layout.setContentsMargins(10, 0, 0, 0)
            splitter.addWidget(actions_widget)
            
            # Launch group — every panel button is full panel width at
            # BUTTON_HEIGHT, so no group looks larger than another. The
            # Delay control lives on its own row (it is a per-batch knob,
            # not part of the Run button); it defaults to the
            # GW2_LAUNCH_DELAY config value.
            grp_actions = QGroupBox("Launch")
            actions_grp_layout = QVBoxLayout(grp_actions)

            self.btn_run = QPushButton("Run (Launch)")
            self.btn_run.setFixedHeight(BUTTON_HEIGHT)
            self.btn_run.setStyleSheet("background-color: #0c9142; font-weight: bold; padding: 5px;")
            self.btn_run.setToolTip("Launch the selected accounts (queued, up to the max-clients limit).")
            self.btn_run.clicked.connect(lambda: self.do_action("run"))
            actions_grp_layout.addWidget(self.btn_run)

            h_delay = QHBoxLayout()
            h_delay.addWidget(QLabel("Delay (s):"))
            self.delay_input = QLineEdit(str(self.launcher.launch_delay))
            self.delay_input.setToolTip("Seconds between queued launches. Per-batch override — the default is GW2_LAUNCH_DELAY in config.sh (Settings).")
            self.delay_input.setFixedWidth(40)
            h_delay.addWidget(self.delay_input)
            h_delay.addStretch(1)
            actions_grp_layout.addLayout(h_delay)

            self.btn_stop_queue = QPushButton("Stop Queue")
            self.btn_stop_queue.setFixedHeight(BUTTON_HEIGHT)
            self.btn_stop_queue.setToolTip("Cancel pending queued launches. Running games are left alone.")
            self.btn_stop_queue.clicked.connect(self.stop_queue)
            actions_grp_layout.addWidget(self.btn_stop_queue)

            # Grid Layout reads its screen/aspect-ratio from config.sh
            # (GW2_GRID_SCREEN / GW2_GRID_AR) — no controls here anymore.
            self.btn_grid = QPushButton("Grid Layout")
            self.btn_grid.setFixedHeight(BUTTON_HEIGHT)
            self.btn_grid.setToolTip("Tile the selected running accounts' windows in a grid on the configured screen.")
            self.btn_grid.clicked.connect(self.arrange_grid)
            actions_grp_layout.addWidget(self.btn_grid)

            self.btn_configure = QPushButton("Configure (first login)")
            self.btn_configure.setFixedHeight(BUTTON_HEIGHT)
            self.btn_configure.setToolTip("Run one account on the base prefix to log in and save its Local.dat. Log in by hand in the game window, then close the game.")
            self.btn_configure.clicked.connect(lambda: self.do_action("config"))
            actions_grp_layout.addWidget(self.btn_configure)
            actions_layout.addWidget(grp_actions)
            
            # Maintenance group
            grp_maint = QGroupBox("Maintenance")
            maint_layout = QVBoxLayout(grp_maint)
            
            self.btn_update = QPushButton("Update game files")
            self.btn_update.setFixedHeight(BUTTON_HEIGHT)
            self.btn_update.setToolTip("Run the updater (-image) for the selected accounts.")
            self.btn_update.clicked.connect(lambda: self.do_action("update"))
            maint_layout.addWidget(self.btn_update)
            
            line = QFrame()
            line.setFrameShape(QFrame.HLine)
            line.setFrameShadow(QFrame.Sunken)
            maint_layout.addWidget(line)
            
            self.btn_close = QPushButton("Close window")
            self.btn_close.setFixedHeight(BUTTON_HEIGHT)
            self.btn_close.setToolTip("Ask the selected accounts' game windows to close.")
            self.btn_close.clicked.connect(lambda: self.do_action("close"))
            maint_layout.addWidget(self.btn_close)

            self.btn_kill = QPushButton("Force quit")
            self.btn_kill.setFixedHeight(BUTTON_HEIGHT)
            self.btn_kill.setToolTip("Terminate the selected accounts' game clients immediately.")
            self.btn_kill.clicked.connect(lambda: self.do_action("kill"))
            maint_layout.addWidget(self.btn_kill)
            
            self.btn_clean = QPushButton("Unmount overlays")
            self.btn_clean.setFixedHeight(BUTTON_HEIGHT)
            self.btn_clean.setToolTip("Kill the overlay wineserver and unmount the selected accounts.")
            self.btn_clean.clicked.connect(lambda: self.do_action("clean"))
            maint_layout.addWidget(self.btn_clean)
            actions_layout.addWidget(grp_maint)
            
            actions_layout.addStretch()
            splitter.setSizes([500, 300])

            try:
                self.launcher.setup_dirs()
            except Exception as e:
                QMessageBox.critical(self, "Setup Error", str(e))

            try:
                self.launcher.check_reqs()
            except Exception as e:
                QMessageBox.critical(self, "Missing Requirements", str(e))

            if os.environ.get("XDG_SESSION_TYPE") == "wayland" and not self.launcher.disable_wayland_warning:
                QMessageBox.warning(self, "Wayland Session",
                    "You are running a Wayland session. This launcher's window handling "
                    "uses xdotool (X11). If Wine uses its Wayland driver, xdotool cannot "
                    "see the game window and rename/grid layout will silently do nothing. "
                    "Decisive check after launching once: run "
                    "`xdotool search --onlyvisible --name \"^Guild Wars 2$\"` — a window id "
                    "back means it works; empty means use an X11 session at login or force "
                    "Wine onto its X11 driver.")
                
            self.refresh_list()
            
            self.timer = QTimer()
            self.timer.timeout.connect(self.poll_status)
            self.timer.start(2000)

        def sync_delay_field(self):
            """Reset the Launch-panel Delay field to the config default
            (GW2_LAUNCH_DELAY). Called after a Settings save so the
            next Run uses the new value; a per-batch edit is only ever
            typed in by hand."""
            self.delay_input.setText(str(self.launcher.launch_delay))

        def show_settings_dialog(self):
            if self.settings_dialog is not None:
                if self.settings_dialog.isVisible():
                    self.settings_dialog.raise_()
                    self.settings_dialog.activateWindow()
                else:
                    self.settings_dialog.show()
                return
            dlg = SettingsDialog(self, self)
            self.settings_dialog = dlg
            dlg.setModal(True)
            dlg.show()

        def show_log_window(self):
            if self.log_window is not None:
                if self.log_window.isVisible():
                    self.log_window.raise_()
                    self.log_window.activateWindow()
                else:
                    self.log_window.show()
                self.refresh_log_window()
                return
            dlg = QDialog(self)
            dlg.setWindowTitle("Event Log")
            dlg.resize(700, 400)
            layout = QVBoxLayout(dlg)
            self.log_text = QTextEdit()
            self.log_text.setReadOnly(True)
            self.log_text.setFontFamily("monospace")
            layout.addWidget(self.log_text)
            btn_row = QHBoxLayout()
            btn_clear = QPushButton("Clear")
            btn_clear.setFixedHeight(BUTTON_HEIGHT)
            btn_clear.setToolTip("Clear the event log.")
            btn_clear.clicked.connect(self.clear_log_window)
            btn_close = QPushButton("Close")
            btn_close.setFixedHeight(BUTTON_HEIGHT)
            btn_close.clicked.connect(dlg.close)
            btn_row.addStretch()
            btn_row.addWidget(btn_clear)
            btn_row.addWidget(btn_close)
            layout.addLayout(btn_row)
            self.log_window = dlg
            self.refresh_log_window()
            dlg.show()

        def refresh_log_window(self):
            if self.log_window is not None and self.log_window.isVisible():
                self.log_text.setPlainText(get_event_log_text())
                bar = self.log_text.verticalScrollBar()
                bar.setValue(bar.maximum())

        def clear_log_window(self):
            clear_event_log()
            self.refresh_log_window()

        def get_selected_names(self):
            return [item.text(0) for item in self.tree.selectedItems()]

        def on_double_click(self, item, column):
            name = item.text(0)
            activate_window(name)

        def refresh_list(self):
            accounts = self.launcher.list_accounts()
            
            current_selection = set(self.get_selected_names())
            self.tree.clear()
            
            for acc in accounts:
                item = QTreeWidgetItem([acc, "Unknown",
                                        format_last_launched(self.launcher.runtime_dir, acc)])
                self.tree.addTopLevelItem(item)
                if acc in current_selection:
                    item.setSelected(True)
                    
            self.poll_status()

        def poll_status(self):
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                acc = item.text(0)
                status = account_status(self.launcher, acc)
                placement = get_window_placement(self.settings, acc)
                if placement:
                    item.setToolTip(1, f"Window: {placement['width']}x{placement['height']}"
                                       f"+{placement['x']}+{placement['y']}")
                else:
                    item.setToolTip(1, "")
                item.setText(1, status)
                item.setText(2, format_last_launched(self.launcher.runtime_dir, acc))
            summary = status_summary(self.launcher)
            selected = self.get_selected_names()
            if len(selected) == 1:
                placement = get_window_placement(self.settings, selected[0])
                if placement:
                    summary += (f" · {selected[0]}: {placement['width']}x{placement['height']}"
                                f"+{placement['x']}+{placement['y']}")
            self.statusBar().showMessage(summary)
            self.refresh_log_window()

        def add_account(self):
            name, ok = QInputDialog.getText(self, "New Account", "Enter account name (alphanumeric, no spaces):")
            if ok and name:
                try:
                    validate_account_name(name)
                except ValueError as e:
                    QMessageBox.warning(self, "Invalid Name", str(e))
                    return
                if create_account_marker(self.launcher, name):
                    QMessageBox.information(self, "Info", f"Account {name} added. Run 'Configure' to log in and generate Local.dat.")
                    log_event(f"Added account {name}")
                    self.refresh_list()
                else:
                    QMessageBox.warning(self, "Exists", "Account already exists.")

        def rename_account(self):
            names = self.get_selected_names()
            if len(names) != 1:
                QMessageBox.warning(self, "Selection", "Please select exactly one account to rename.")
                return
            
            old_name = names[0]
            new_name, ok = QInputDialog.getText(self, "Rename Account", "Enter new name:", text=old_name)
            if ok and new_name and new_name != old_name:
                try:
                    self.launcher.rename_account(old_name, new_name)
                    log_event(f"Renamed account {old_name} -> {new_name}")
                    self.refresh_list()
                except Exception as e:
                    QMessageBox.warning(self, "Error", str(e))

        def delete_account(self):
            names = self.get_selected_names()
            if not names: return
            
            if QMessageBox.question(self, "Confirm Delete", f"Are you sure you want to delete {len(names)} account(s)?\nThis action cannot be undone.") == QMessageBox.Yes:
                for name in names:
                    try:
                        self.launcher.delete_account(name)
                    except Exception as e:
                        QMessageBox.warning(self, "Error", str(e))
                log_event(f"Deleted account(s): {', '.join(names)}")
                self.refresh_list()

        def capture_placement(self):
            """Store the selected RUNNING account's current window geometry,
            so every launch puts it back there (tiling)."""
            names = self.get_selected_names()
            if len(names) != 1:
                QMessageBox.warning(self, "Selection", "Please select exactly one running account.")
                return
            name = names[0]
            geom = capture_window_geometry(name)
            if not geom:
                QMessageBox.warning(self, "No Window",
                    f"No running game window found for {name}. Run the account first.")
                log_event(f"Capture placement failed for {name}: no running window")
                return
            set_window_placement(self.settings, name, geom)
            save_settings(self.settings)
            log_event(f"Captured window placement for {name}: "
                      f"{geom['width']}x{geom['height']}+{geom['x']}+{geom['y']}")
            self.poll_status()

        def clear_placement(self):
            names = self.get_selected_names()
            if len(names) != 1:
                QMessageBox.warning(self, "Selection", "Please select exactly one account.")
                return
            name = names[0]
            if clear_window_placement(self.settings, name):
                save_settings(self.settings)
                log_event(f"Cleared stored window placement for {name}")
            else:
                QMessageBox.information(self, "Nothing Stored",
                    f"No window placement is stored for {name}.")
                log_event(f"Clear placement: nothing stored for {name}")
            self.poll_status()

        def edit_config(self):
            try:
                open_config_file()
            except Exception as e:
                QMessageBox.critical(self, "Error", str(e))

        def stop_queue(self):
            n = stop_launch_queue()
            if not n:
                log_event("Stop queue: nothing pending")

        def do_action(self, action):
            names = self.get_selected_names()
            if not names: return

            if action == "run":
                # Per-batch override only: bad input falls back to the
                # config value, a negative delay is clamped to 0, and
                # nothing is written back anywhere — config.sh is the
                # only source of truth for the default.
                try:
                    delay = max(0.0, float(self.delay_input.text()))
                except ValueError:
                    delay = self.launcher.launch_delay

                enqueue_launches(names, delay, self.launcher.max_clients)

            elif action == "config":
                if len(names) > 1:
                    QMessageBox.warning(self, "Warning", "Select only one account to configure.")
                    return
                name = names[0]
                if QMessageBox.question(self, "Confirm", f"Run {name} in exclusive config mode?") == QMessageBox.Yes:
                    log_event(f"Configure started for {name}")
                    mark_configuring(name)
                    threading.Thread(target=self.run_blocking, args=(name, self.launcher.flags)).start()

            elif action == "update":
                if QMessageBox.question(self, "Confirm", f"Run updater (-image) for {len(names)} accounts?") != QMessageBox.Yes:
                    return

                log_event(f"Update started for {len(names)} account(s): {', '.join(names)}")
                threading.Thread(target=update_batch_worker, args=(self.launcher, names), daemon=True).start()

            elif action == "close":
                for name in names:
                    self.launcher.close_account(name)
                    log_event(f"Closed {name}")
                self.poll_status()

            elif action == "kill":
                for name in names:
                    self.launcher.kill_account(name)
                    log_event(f"Killed {name}")
                self.poll_status()

            elif action == "clean":
                for name in names:
                    self.launcher.cleanup_account(name)
                    log_event(f"Cleaned up {name}")
                self.poll_status()

        def arrange_grid(self):
            err = perform_grid_layout(self.launcher, self.launcher.grid_screen,
                                      self.get_selected_names(), self.launcher.grid_ar)
            if err:
                log_event(f"Grid layout failed: {err}")
                QMessageBox.critical(self, "Error", err)
            else:
                log_event(f"Grid layout arranged for {len(self.get_selected_names())} account(s)")

        def run_blocking(self, name, args):
            mark_configuring(name)
            try:
                self.launcher.run_exclusive(name, args)
                log_event(f"Configure finished for {name}")
            except Exception as e:
                log_event(f"Configure failed for {name}: {e}")
                print(f"Error: {e}")
            finally:
                unmark_configuring(name)

else:
    class _ToolTip:
        """Minimal tooltip for Tk widgets: a small label near the cursor."""
        def __init__(self, widget, text):
            self.widget = widget
            self.text = text
            self.tip = None
            widget.bind("<Enter>", self._show)
            widget.bind("<Leave>", self._hide)

        def _show(self, event=None):
            if self.tip is not None:
                return
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f"+{x}+{y}")
            tk.Label(self.tip, text=self.text, relief=tk.SOLID, borderwidth=1,
                     bg="#ffffe0", fg="black").pack()

        def _hide(self, event=None):
            if self.tip is not None:
                self.tip.destroy()
                self.tip = None

    class SettingsDialogTk(tk.Toplevel):
        """One row per config.sh option; Save writes the file on disk
        and reloads it into the running launcher. Cancel discards all
        changes. grab_set() makes it modal without wait_window(), so
        tests can drive it too."""
        def __init__(self, parent, window):
            super().__init__(parent)
            self.window = window
            self.title("Settings")
            self.geometry("640x560")
            self.option_rows = {}
            tk.Label(self, text=f"Settings are stored in {CONFIG_FILE}\n"
                                "Changes apply to the next launch. "
                                "Rows marked (restart) need the launcher restarted.",
                     justify=tk.LEFT).pack(anchor=tk.W, padx=8, pady=6)
            canvas = tk.Canvas(self)
            scrollbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=canvas.yview)
            body = tk.Frame(canvas)
            body.bind("<Configure>",
                      lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.create_window((0, 0), window=body, anchor=tk.NW)
            canvas.configure(yscrollcommand=scrollbar.set)
            canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            values = read_config_file_values()
            section = None
            for opt in SETTINGS_OPTIONS:
                if opt["section"] != section:
                    section = opt["section"]
                    tk.Label(body, text=section, font=("sans", 10, "bold")).pack(
                        anchor=tk.W, padx=4, pady=(8, 2))
                row = tk.Frame(body)
                row.pack(fill=tk.X, padx=4, pady=1)
                label_text = opt["label"]
                if opt.get("restart"):
                    label_text += " (restart)"
                tk.Label(row, text=label_text, width=22, anchor=tk.W).pack(side=tk.LEFT)
                cur = values.get(opt["name"], opt["default"])
                kind = opt["kind"]
                if kind == "bool":
                    var = tk.IntVar(value=1 if cur == "1" else 0)
                    w = ttk.Checkbutton(row, variable=var)
                    w.var = var
                elif kind == "int":
                    w = tk.Spinbox(row, from_=opt.get("min", 0),
                                   to=opt.get("max", 64), width=6)
                    try:
                        w.delete(0, tk.END)
                        w.insert(0, str(int(cur)))
                    except (TypeError, ValueError):
                        w.delete(0, tk.END)
                        w.insert(0, opt["default"])
                elif kind == "float":
                    w = tk.Spinbox(row, from_=opt.get("min", 0),
                                   to=3600, increment=0.5, width=6)
                    try:
                        w.delete(0, tk.END)
                        w.insert(0, str(float(cur)))
                    except (TypeError, ValueError):
                        w.delete(0, tk.END)
                        w.insert(0, opt["default"])
                elif kind == "ar":
                    w = ttk.Combobox(row, values=AR_CHOICES, width=8)
                    w.set(cur)
                else:
                    disp = cur
                    if kind == "flags" and disp.startswith("(") and disp.endswith(")"):
                        disp = disp[1:-1].strip()
                    w = ttk.Entry(row)
                    w.insert(0, disp)
                w.pack(side=tk.LEFT, fill=tk.X, expand=True)
                _ToolTip(w, opt["help"])
                self.option_rows[opt["name"]] = {"widget": w, "opt": opt}
            btn_row = tk.Frame(self)
            btn_row.pack(fill=tk.X, pady=6)
            tk.Button(btn_row, text="Save", command=self._save, height=1).pack(
                side=tk.RIGHT, padx=4)
            tk.Button(btn_row, text="Cancel", command=self._cancel, height=1).pack(
                side=tk.RIGHT, padx=4)
            self.grab_set()

        def _read_row(self, opt):
            w = self.option_rows[opt["name"]]["widget"]
            kind = opt["kind"]
            if kind == "bool":
                return "1" if w.var.get() else "0"
            if kind == "int":
                return w.get()
            if kind == "float":
                return w.get()
            if kind == "ar":
                return w.get().strip()
            return w.get()

        def _formatted(self, opt, value):
            """File string for a dialog value; "" means 'clear this
            option' (optional options only)."""
            return _option_file_string(opt, value)

        def _plain(self, opt, value):
            """Plain value to store for a dialog value: an unchecked
            optional checkbox means 'clear the option' (""), which
            update_config_file_values turns into removing its line."""
            if opt["kind"] == "bool" and opt.get("optional") and value == "0":
                return ""
            return value

        def _save(self):
            values = read_config_file_values()
            changes = {}
            errors = []
            for opt in SETTINGS_OPTIONS:
                new = self._read_row(opt)
                if opt["kind"] == "ar" and new and not re.match(r"^\d+:\d+$", new):
                    errors.append(f"{opt['label']}: aspect ratio must look like 16:9")
                    continue
                if opt["kind"] == "flags" and (";" in new or "\n" in new):
                    errors.append(f"{opt['label']}: flags must not contain ';' or newlines")
                    continue
                if opt["kind"] == "int":
                    try:
                        new = str(max(opt.get("min", 0), int(new)))
                    except (TypeError, ValueError):
                        errors.append(f"{opt['label']}: must be a number")
                        continue
                if opt["kind"] == "float":
                    try:
                        new = str(max(opt.get("min", 0.0), float(new)))
                    except (TypeError, ValueError):
                        errors.append(f"{opt['label']}: must be a number")
                        continue
                plain = self._plain(opt, new)
                formatted = self._formatted(opt, plain)
                cur_formatted = self._formatted(opt, values.get(opt["name"], opt["default"]))
                if formatted != cur_formatted:
                    changes[opt["name"]] = plain
            if errors:
                messagebox.showwarning("Invalid Settings", "\n".join(errors))
                return
            if changes:
                changed = update_config_file_values(changes)
                if changed:
                    if reload_launcher_config(self.window):
                        # The Delay field shows the config default unless
                        # edited for one batch; re-sync it so the next
                        # Run uses the new value.
                        self.window.sync_delay_field()
                    # Names only — never values (paths can be personal).
                    log_event(f"Settings changed: {', '.join(changed)}")
            self.destroy()

        def _cancel(self):
            self.destroy()

    class GW2TkWindow(tk.Tk):
        def __init__(self, config):
            super().__init__()
            self.title("GW2 Multibox Launcher")
            self.geometry("1080x560")
            self.minsize(980, 430)
            self.config = config
            self.launcher = GW2Launcher(config)
            self.settings = load_settings()
            self.log_window = None
            self.log_text = None
            self.settings_dialog = None
            
            try:
                self.launcher.setup_dirs()
            except Exception as e:
                messagebox.showerror("Setup Error", str(e))

            try:
                self.launcher.check_reqs()
            except Exception as e:
                messagebox.showerror("Missing Requirements", str(e))

            if os.environ.get("XDG_SESSION_TYPE") == "wayland" and not self.launcher.disable_wayland_warning:
                messagebox.showwarning("Wayland Session",
                    "You are running a Wayland session. This launcher's window handling "
                    "uses xdotool (X11). If Wine uses its Wayland driver, xdotool cannot "
                    "see the game window and rename/grid layout will silently do nothing. "
                    "Decisive check after launching once: run "
                    "`xdotool search --onlyvisible --name \"^Guild Wars 2$\"` — a window id "
                    "back means it works; empty means use an X11 session at login or force "
                    "Wine onto its X11 driver.")

            self.create_widgets()
            self.refresh_list()

        def create_widgets(self):
            # --- Menu bar: the top buttons as dropdowns, grouped by
            #     function (Account | Placement | Config | View). Each
            #     menu item calls the same handler its toolbar button
            #     called — no behavior change, just re-homing. The
            #     Launch/Maintenance panels and the bottom status bar
            #     are untouched. No keyboard shortcuts.
            menubar = tk.Menu(self, tearoff=0)
            self.configure(menu=menubar)
            menu_account = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="Account", menu=menu_account)
            menu_account.add_command(label="Add Account",
                                     command=self.add_account)
            menu_account.add_command(label="Rename",
                                     command=self.rename_account)
            menu_account.add_command(label="Delete",
                                     command=self.delete_account)
            menu_place = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="Placement", menu=menu_place)
            menu_place.add_command(label="Capture Placement",
                                   command=self.capture_placement)
            menu_place.add_command(label="Clear Placement",
                                   command=self.clear_placement)
            menu_config = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="Config", menu=menu_config)
            menu_config.add_command(label="Settings",
                                    command=self.show_settings_dialog)
            menu_config.add_command(label="Edit Config",
                                    command=self.edit_config)
            menu_view = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="View", menu=menu_view)
            menu_view.add_command(label="Refresh",
                                  command=self.refresh_list)
            menu_view.add_command(label="Log",
                                  command=self.show_log_window)
            
            # Main Area
            paned = tk.PanedWindow(self, orient=tk.HORIZONTAL)
            paned.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
            
            # Account List (with a hint: double-click brings a window forward)
            list_frame = tk.Frame(paned)
            self.tree = ttk.Treeview(list_frame, columns=("Status", "Last Launched"), selectmode="extended")
            self.tree.heading("#0", text="Account Name")
            self.tree.column("#0", width=220, minwidth=120, stretch=True)
            self.tree.heading("Status", text="Status")
            self.tree.column("Status", width=200, stretch=False)
            self.tree.heading("Last Launched", text="Last Launched")
            self.tree.column("Last Launched", width=250, stretch=False)
            self.tree.bind("<Double-1>", self.on_double_click)
            self.tree.pack(fill=tk.BOTH, expand=True)
            tk.Label(list_frame,
                     text="Double-click an account to bring its game window forward.",
                     fg="gray").pack(anchor=tk.W, padx=2)
            paned.add(list_frame)
            # Try to set initial sash position if possible, or weight
            
            # Action Panel
            actions = tk.Frame(paned)
            paned.add(actions)
            
            # Launch group — every panel button is full panel width at one
            # height, so no group looks larger than another. The Delay
            # control lives on its own row (a per-batch knob, not part of
            # the Run button); it defaults to the GW2_LAUNCH_DELAY
            # config value.
            grp_actions = tk.LabelFrame(actions, text="Launch", padx=5, pady=5)
            grp_actions.pack(fill=tk.X, padx=5, pady=5)

            # Green run button
            btn_run = tk.Button(grp_actions, text="Run (Launch)", command=lambda: self.do_action("run"),
                                bg="#0c9142", fg="white", activebackground="#0b803a", activeforeground="white",
                                font=("sans", 10, "bold"), height=1)
            btn_run.pack(fill=tk.X, pady=2)
            _ToolTip(btn_run, "Launch the selected accounts (queued, up to the max-clients limit).")

            h_delay = tk.Frame(grp_actions)
            h_delay.pack(fill=tk.X, pady=2)
            tk.Label(h_delay, text="Delay (s):").pack(side=tk.LEFT, padx=(5, 0))
            self.delay_var = tk.Entry(h_delay, width=4)
            _ToolTip(self.delay_var, "Seconds between queued launches. Per-batch override — the default is GW2_LAUNCH_DELAY in config.sh (Settings).")
            self.delay_var.insert(0, str(self.launcher.launch_delay))
            self.delay_var.pack(side=tk.LEFT)

            btn_stop = tk.Button(grp_actions, text="Stop Queue", command=self.stop_queue, height=1)
            btn_stop.pack(fill=tk.X, pady=2)
            _ToolTip(btn_stop, "Cancel pending queued launches. Running games are left alone.")

            # Grid Layout reads its screen/aspect-ratio from config.sh
            # (GW2_GRID_SCREEN / GW2_GRID_AR) — no controls here anymore.
            btn_grid = tk.Button(grp_actions, text="Grid Layout", command=self.arrange_grid, height=1)
            btn_grid.pack(fill=tk.X, pady=2)
            _ToolTip(btn_grid, "Tile the selected running accounts' windows in a grid on the configured screen.")

            btn_config = tk.Button(grp_actions, text="Configure (first login)", command=lambda: self.do_action("config"), height=1)
            btn_config.pack(fill=tk.X, pady=2)
            _ToolTip(btn_config, "Run one account on the base prefix to log in and save its Local.dat. Log in by hand in the game window, then close the game.")
            
            # --- Maintenance group ---
            grp_maint = tk.LabelFrame(actions, text="Maintenance", padx=5, pady=5)
            grp_maint.pack(fill=tk.X, padx=5, pady=5)
            
            btn_update = tk.Button(grp_maint, text="Update game files", command=lambda: self.do_action("update"), height=1)
            btn_update.pack(fill=tk.X, pady=2)
            _ToolTip(btn_update, "Run the updater (-image) for the selected accounts.")
            
            ttk.Separator(grp_maint, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=5)
            
            btn_close = tk.Button(grp_maint, text="Close window", command=lambda: self.do_action("close"), height=1)
            btn_close.pack(fill=tk.X, pady=2)
            _ToolTip(btn_close, "Ask the selected accounts' game windows to close.")
            btn_kill = tk.Button(grp_maint, text="Force quit", command=lambda: self.do_action("kill"), height=1)
            btn_kill.pack(fill=tk.X, pady=2)
            _ToolTip(btn_kill, "Terminate the selected accounts' game clients immediately.")
            btn_clean = tk.Button(grp_maint, text="Unmount overlays", command=lambda: self.do_action("clean"), height=1)
            btn_clean.pack(fill=tk.X, pady=2)
            _ToolTip(btn_clean, "Kill the overlay wineserver and unmount the selected accounts.")

            # Status bar: live summary (accounts / running / queued).
            self.status_label = tk.Label(self, bd=1, relief=tk.SUNKEN, anchor=tk.W)
            self.status_label.pack(side=tk.BOTTOM, fill=tk.X)

            # Poll for status updates
            self.after(2000, self.poll_status)
            
            # Set split ratio
            paned.update()
            paned.sash_place(0, 450, 0)

        def sync_delay_field(self):
            """Reset the Launch-panel Delay field to the config default
            (GW2_LAUNCH_DELAY). Called after a Settings save so the
            next Run uses the new value; a per-batch edit is only ever
            typed in by hand."""
            self.delay_var.delete(0, tk.END)
            self.delay_var.insert(0, str(self.launcher.launch_delay))

        def show_settings_dialog(self):
            if self.settings_dialog is not None and self.settings_dialog.winfo_exists():
                self.settings_dialog.lift()
                return
            dlg = SettingsDialogTk(self, self)
            self.settings_dialog = dlg

        def show_log_window(self):
            if self.log_window is not None and self.log_window.winfo_exists():
                self.log_window.lift()
                self.refresh_log_window()
                return
            win = tk.Toplevel(self)
            win.title("Event Log")
            win.geometry("700x400")
            self.log_text = tk.Text(win, state=tk.DISABLED, font="TkFixedFont")
            self.log_text.pack(fill=tk.BOTH, expand=True)
            btn_row = tk.Frame(win)
            btn_row.pack(fill=tk.X, pady=4)
            tk.Button(btn_row, text="Clear", command=self.clear_log_window, height=1).pack(side=tk.RIGHT, padx=4)
            tk.Button(btn_row, text="Close", command=win.destroy, height=1).pack(side=tk.RIGHT, padx=4)
            self.log_window = win
            self.refresh_log_window()

        def refresh_log_window(self):
            if self.log_window is not None and self.log_window.winfo_exists():
                self.log_text.config(state=tk.NORMAL)
                self.log_text.delete("1.0", tk.END)
                self.log_text.insert(tk.END, get_event_log_text())
                self.log_text.see(tk.END)
                self.log_text.config(state=tk.DISABLED)

        def clear_log_window(self):
            clear_event_log()
            self.refresh_log_window()

        def get_selected_list(self):
            return [self.tree.item(item)['text'] for item in self.tree.selection()]

        def on_double_click(self, event):
            item = self.tree.identify('item', event.x, event.y)
            if item:
                name = self.tree.item(item, "text")
                activate_window(name)

        def refresh_list(self):
            accounts = self.launcher.list_accounts()
            # Keep selection if possible
            selected = self.tree.selection()
            self.tree.delete(*self.tree.get_children())
            for acc in accounts:
                self.tree.insert("", "end", text=acc, iid=acc,
                                 values=("Unknown", format_last_launched(self.launcher.runtime_dir, acc)))
            
            to_select = [s for s in selected if s in accounts]
            if to_select:
                self.tree.selection_set(to_select)
            self.poll_status()

        def poll_status(self):
            for item in self.tree.get_children():
                acc = item
                status = account_status(self.launcher, acc)
                self.tree.set(acc, "Status", status)
                self.tree.set(acc, "Last Launched", format_last_launched(self.launcher.runtime_dir, acc))
            summary = status_summary(self.launcher)
            selected = self.get_selected_list()
            if len(selected) == 1:
                placement = get_window_placement(self.settings, selected[0])
                if placement:
                    summary += (f" · {selected[0]}: {placement['width']}x{placement['height']}"
                                f"+{placement['x']}+{placement['y']}")
            self.status_label.config(text=summary)
            self.refresh_log_window()
            self.after(2000, self.poll_status)

        def add_account(self):
            name = simpledialog.askstring("New Account", "Enter account name (alphanumeric, no spaces):")
            if name:
                try:
                    validate_account_name(name)
                except ValueError as e:
                    messagebox.showwarning("Invalid Name", str(e))
                    return
                if create_account_marker(self.launcher, name):
                    messagebox.showinfo("Info", f"Account {name} added. Run 'Configure' to log in and generate Local.dat.")
                    log_event(f"Added account {name}")
                    self.refresh_list()
                else:
                    messagebox.showwarning("Exists", "Account already exists.")

        def rename_account(self):
            names = self.get_selected_list()
            if len(names) != 1:
                messagebox.showwarning("Selection", "Please select exactly one account to rename.")
                return
            
            old_name = names[0]
            new_name = simpledialog.askstring("Rename Account", "Enter new name:", initialvalue=old_name)
            if new_name and new_name != old_name:
                try:
                    self.launcher.rename_account(old_name, new_name)
                    log_event(f"Renamed account {old_name} -> {new_name}")
                    self.refresh_list()
                except Exception as e:
                    messagebox.showerror("Error", str(e))

        def delete_account(self):
            names = self.get_selected_list()
            if not names: return
            
            if messagebox.askyesno("Confirm Delete", f"Are you sure you want to delete {len(names)} account(s)?\nThis action cannot be undone."):
                for name in names:
                    try:
                        self.launcher.delete_account(name)
                    except Exception as e:
                        messagebox.showerror("Error", str(e))
                log_event(f"Deleted account(s): {', '.join(names)}")
                self.refresh_list()

        def capture_placement(self):
            """Store the selected RUNNING account's current window geometry,
            so every launch puts it back there (tiling)."""
            names = self.get_selected_list()
            if len(names) != 1:
                messagebox.showwarning("Selection", "Please select exactly one running account.")
                return
            name = names[0]
            geom = capture_window_geometry(name)
            if not geom:
                messagebox.showwarning("No Window",
                    f"No running game window found for {name}. Run the account first.")
                log_event(f"Capture placement failed for {name}: no running window")
                return
            set_window_placement(self.settings, name, geom)
            save_settings(self.settings)
            log_event(f"Captured window placement for {name}: "
                      f"{geom['width']}x{geom['height']}+{geom['x']}+{geom['y']}")
            self.poll_status()

        def clear_placement(self):
            names = self.get_selected_list()
            if len(names) != 1:
                messagebox.showwarning("Selection", "Please select exactly one account.")
                return
            name = names[0]
            if clear_window_placement(self.settings, name):
                save_settings(self.settings)
                log_event(f"Cleared stored window placement for {name}")
            else:
                messagebox.showinfo("Nothing Stored",
                    f"No window placement is stored for {name}.")
                log_event(f"Clear placement: nothing stored for {name}")
            self.poll_status()

        def edit_config(self):
            try:
                open_config_file()
            except Exception as e:
                messagebox.showerror("Error", str(e))

        def stop_queue(self):
            n = stop_launch_queue()
            if not n:
                log_event("Stop queue: nothing pending")

        def do_action(self, action):
            names = self.get_selected_list()
            if not names: return

            if action == "run":
                # Per-batch override only: bad input falls back to the
                # config value, a negative delay is clamped to 0, and
                # nothing is written back anywhere — config.sh is the
                # only source of truth for the default.
                try:
                    delay = max(0.0, float(self.delay_var.get()))
                except ValueError:
                    delay = self.launcher.launch_delay

                enqueue_launches(names, delay, self.launcher.max_clients)
                self.after(1000, self.poll_status)

            elif action == "config":
                if len(names) > 1:
                    messagebox.showwarning("Warning", "Select only one account to configure.")
                    return
                name = names[0]
                if messagebox.askyesno("Confirm", f"Run {name} in exclusive config mode?"):
                    log_event(f"Configure started for {name}")
                    mark_configuring(name)
                    threading.Thread(target=self.run_blocking, args=(name, self.launcher.flags)).start()

            elif action == "update":
                if not messagebox.askyesno("Confirm", f"Run updater (-image) for {len(names)} accounts?"):
                    return

                log_event(f"Update started for {len(names)} account(s): {', '.join(names)}")
                threading.Thread(target=update_batch_worker, args=(self.launcher, names), daemon=True).start()

            elif action == "close":
                for name in names:
                    self.launcher.close_account(name)
                    log_event(f"Closed {name}")
                self.poll_status()

            elif action == "kill":
                for name in names:
                    self.launcher.kill_account(name)
                    log_event(f"Killed {name}")
                self.poll_status()

            elif action == "clean":
                for name in names:
                    self.launcher.cleanup_account(name)
                    log_event(f"Cleaned up {name}")
                self.poll_status()

        def arrange_grid(self):
            err = perform_grid_layout(self.launcher, self.launcher.grid_screen,
                                      self.get_selected_list(), self.launcher.grid_ar)
            if err:
                log_event(f"Grid layout failed: {err}")
                messagebox.showerror("Error", err)
            else:
                log_event(f"Grid layout arranged for {len(self.get_selected_list())} account(s)")

        def run_blocking(self, name, args):
            # Disable UI?
            mark_configuring(name)
            try:
                self.launcher.run_exclusive(name, args)
                log_event(f"Configure finished for {name}")
                messagebox.showinfo("Done", f"Finished {name}")
            except Exception as e:
                log_event(f"Configure failed for {name}: {e}")
                messagebox.showerror("Error", str(e))
            finally:
                unmark_configuring(name)

# --- Main Entry Point ---

if __name__ == "__main__":
    # Supervisor Mode check
    if len(sys.argv) > 2 and sys.argv[1] == '--supervisor':
        name = sys.argv[2]
        config = load_config()
        if config:
            supervisor_main(name, config)
        sys.exit(0)

    if USE_PYSIDE:
        app = QApplication(sys.argv)
        app.setStyle("Fusion")

    if not ensure_config_exists():
        msg = f"Created configuration file at {CONFIG_FILE}.\nPlease edit it to set your WINEPREFIX path."
        if USE_PYSIDE: QMessageBox.warning(None, "First Run", msg)
        else: messagebox.showwarning("First Run", msg) # Tk root handled implicitly or transient
        try:
            popen_cmd(["xdg-open", str(CONFIG_FILE)])
        except Exception:
            pass
        sys.exit(1)

    config = load_config()
    if not config or not config['GW2_BASE_WINEPREFIX']:
        msg = f"Please edit {CONFIG_FILE} and set GW2_BASE_WINEPREFIX."
        if USE_PYSIDE: QMessageBox.critical(None, "Config Error", msg)
        else: messagebox.showerror("Config Error", msg)
        try:
            popen_cmd(["xdg-open", str(CONFIG_FILE)])
        except Exception:
            pass
        sys.exit(1)

    if USE_PYSIDE:
        window = GW2Window(config)
        window.show()
        sys.exit(app.exec())
    else:
        window = GW2TkWindow(config)
        window.mainloop()