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
                                       QAbstractItemView)
        from PySide6.QtCore import Qt, QTimer
    except ImportError:
        USE_PYSIDE = False

if not USE_PYSIDE:
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog

# --- Constants and Defaults ---
DEBUG = False # True
HOME = Path.home()
XDG_CACHE = Path(os.environ.get('XDG_CACHE_HOME', HOME / '.cache'))
XDG_DATA = Path(os.environ.get('XDG_DATA_HOME', HOME / '.local/share'))
XDG_CONFIG = Path(os.environ.get('XDG_CONFIG_HOME', HOME / '.config'))

DEFAULT_RUNTIME_DIR = XDG_CACHE / 'gw2alts'
DEFAULT_DATA_DIR = XDG_DATA / 'gw2alts'
DEFAULT_CONFIG_DIR = XDG_CONFIG / 'gw2alts'
CONFIG_FILE = DEFAULT_CONFIG_DIR / 'config.sh'
SETTINGS_FILE = DEFAULT_CONFIG_DIR / 'settings.json'

HELP_TEXT = """GW2 Multibox Launcher Guide

1. Setup:
   - Ensure 'config.sh' has the correct WINEPREFIX path.
   - Use 'Edit Config' to modify settings.

2. Account Management:
   - 'Add Account': Create a new instance name.
   - 'Rename': Renames the account and moves associated data files.
   - 'Delete': Permanently deletes the account and its data.

3. First Run (Configuration):
   - Select the new account.
   - Click 'Configure (-exclusive)'.
   - Log in, check 'Remember Password' and 'Auto-play'.
   - Set Graphics options.
   - Close the game to save settings (Local.dat).

4. Launching:
   - Select accounts, click 'Run (Launch)'.
   - 'Delay' sets seconds between launches.

5. Grid Layout:
   - Arrange windows on 'Screen' index (0 = primary).

6. Maintenance:
   - 'Update': Runs game updater.
   - 'Cleanup': Unmounts stuck folders.
"""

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

# --- Configuration Loading ---

def ensure_config_exists():
    if not DEFAULT_CONFIG_DIR.exists():
        DEFAULT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    if CONFIG_FILE.exists():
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
#export GW2_FLAGS=(-autologin -mapLoadinfo -nosound -windowed)
export GW2_FLAGS=()
# Optionally set where Local.dat and the graphics xml files will be stored
#export GW2_ALT_DATA_DIR="{DEFAULT_DATA_DIR}"
# Optionally set where the mountpoints and log files will be created
#export GW2_ALT_RUNTIME_DIR="{DEFAULT_RUNTIME_DIR}"

# Environment Variables from Lutris:
""" + "\n".join(exports) + "\n"
            
            with open(CONFIG_FILE, 'w') as f:
                f.write(content)
            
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
#export GW2_FLAGS=(-autologin -mapLoadinfo -nosound -windowed)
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
""")
    return False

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
    echo "CONF_DATA::$GW2_ALT_DATA_DIR"
    echo "CONF_RUNTIME::$GW2_ALT_RUNTIME_DIR"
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
        'GW2_ALT_DATA_DIR': str(DEFAULT_DATA_DIR),
        'GW2_ALT_RUNTIME_DIR': str(DEFAULT_RUNTIME_DIR),
        'GW2_FLAGS': [],
    }

    for line in result.splitlines():
        if '::' not in line: continue
        key, val = line.split('::', 1)
        if key == 'CONF_WINEPREFIX': config['GW2_BASE_WINEPREFIX'] = val
        elif key == 'CONF_WINE' and val: config['WINE'] = val
        elif key == 'CONF_DATA' and val: config['GW2_ALT_DATA_DIR'] = val
        elif key == 'CONF_RUNTIME' and val: config['GW2_ALT_RUNTIME_DIR'] = val
        elif key == 'CONF_FLAG': config['GW2_FLAGS'].append(val)

    return config

def load_settings():
    defaults = {"aspect_ratio": "16:9", "screen_index": 0, "launch_delay": 5.0}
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
        with open(SETTINGS_FILE, 'w') as f:
            json.dump(settings, f, indent=4)
    except Exception as e:
        print(f"Failed to save settings: {e}")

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
        self.game_exe = get_game_exe(self.wine_prefix)
        self.gfx_file = f"GFXSettings.{self.game_exe}.xml"

    def check_reqs(self):
        if not shutil.which("fuse-overlayfs"):
            raise Exception("fuse-overlayfs is missing.")
        if not shutil.which("xdotool"):
            raise Exception("xdotool is missing.")
        if not self.wine_prefix.exists():
            raise Exception(f"Wine prefix not found at {self.wine_prefix}")

    def list_accounts(self):
        if not self.data_dir.exists():
            return []
        return sorted([f.stem for f in self.data_dir.glob("*.dat")])

    def rename_account(self, old_name, new_name):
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

    def delete_account(self, name):
        if (self.runtime_dir / f"{name}.pid").exists() or (self.runtime_dir / name).exists():
            raise Exception(f"Account {name} is running or mounted.")
            
        dat = self.data_dir / f"{name}.dat"
        if dat.exists(): dat.unlink()
        
        gfx = self.data_dir / f"{name}.xml"
        if gfx.exists(): gfx.unlink()

    def setup_dirs(self):
        if not self.runtime_dir.exists():
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
        if not self.data_dir.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            # Initial Copy logic from shell script
            src_gfx = self.wine_prefix / f"drive_c/users/{os.environ['USER']}/AppData/Roaming/Guild Wars 2/{self.gfx_file}"
            if src_gfx.exists():
                shutil.copy(src_gfx, self.data_dir)

        # Drive check
        if get_drive(self.wine_prefix) != get_drive(self.runtime_dir):
            raise Exception("Runtime dir and Wine prefix are on different devices. This causes slow copies. Update config.sh.")

    def setup_account(self, name):
        """Prepares the overlay mount for an account."""
        acc_runtime = self.runtime_dir / name
        upper = self.runtime_dir / f"upper-{name}"
        work = self.runtime_dir / f"work-{name}"
        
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

        # Copy GFX and Local.dat
        dest_conf_dir = acc_runtime / f"drive_c/users/{os.environ['USER']}/AppData/Roaming/Guild Wars 2"
        dest_conf_dir.mkdir(parents=True, exist_ok=True)

        account_gfx = self.data_dir / f"{name}.xml"
        if account_gfx.exists():
            shutil.copy(account_gfx, dest_conf_dir / self.gfx_file)
        else:
            shutil.copy(self.data_dir / self.gfx_file, dest_conf_dir)
        
        dat_file = self.data_dir / f"{name}.dat"
        if dat_file.exists():
            shutil.copy(dat_file, dest_conf_dir / "Local.dat")

    def cleanup_account(self, name):
        acc_runtime = self.runtime_dir / name
        if acc_runtime.exists():
            try:
                run_cmd(["fusermount", "-u", str(acc_runtime)], check=False)
            except Exception:
                pass
            # Remove dirs
            try:
                shutil.rmtree(self.runtime_dir / f"upper-{name}", ignore_errors=True)
                shutil.rmtree(self.runtime_dir / f"work-{name}", ignore_errors=True)
                acc_runtime.rmdir()
            except Exception as e:
                print(f"Cleanup warning: {e}")

    def close_account(self, name):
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
        pid_file = self.runtime_dir / f"{name}.pid"
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text().strip())
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
            except Exception as e:
                print(f"Error killing {name}: {e}")

    def run_exclusive(self, name, args):
        """Runs game with base prefix for updates or config."""
        env = os.environ.copy()
        env["WINEPREFIX"] = str(self.wine_prefix)
        
        gw2_appdata = self.wine_prefix / f"drive_c/users/{os.environ['USER']}/AppData/Roaming/Guild Wars 2"
        local_dat = gw2_appdata / "Local.dat"
        dat_bak = gw2_appdata / "Local.dat.bak"
        account_dat = self.data_dir / f"{name}.dat"
        
        # GFX Settings paths
        gfx_xml = gw2_appdata / self.gfx_file
        gfx_bak = gw2_appdata / (self.gfx_file + ".bak")
        account_gfx = self.data_dir / f"{name}.xml"

        # Backup Local.dat
        if local_dat.exists():
            shutil.move(local_dat, dat_bak)
        
        # Backup GFX
        if gfx_xml.exists():
            shutil.move(gfx_xml, gfx_bak)
        
        # Stage Account Local.dat
        if account_dat.exists():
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
        
        with open(log_file, "w") as log:
            run_cmd(cmd, env=env, stdout=log, stderr=log)

        # Restore / Save Local.dat
        if local_dat.exists():
            shutil.move(local_dat, account_dat)
        
        if dat_bak.exists():
            shutil.move(dat_bak, local_dat)
            
        # Restore / Save GFX
        if gfx_xml.exists():
            shutil.move(gfx_xml, account_gfx)
            
        if gfx_bak.exists():
            shutil.move(gfx_bak, gfx_xml)

        # Sync to runtime if exists
        acc_runtime_dat = self.runtime_dir / f"{name}/drive_c/users/{os.environ['USER']}/AppData/Roaming/Guild Wars 2/Local.dat"
        acc_runtime_gfx = self.runtime_dir / f"{name}/drive_c/users/{os.environ['USER']}/AppData/Roaming/Guild Wars 2/{self.gfx_file}"
        
        if (self.runtime_dir / name).exists():
             # Note: simple copy might fail if file in use, but run_exclusive assumes game closed
             if account_dat.exists(): shutil.copy(account_dat, acc_runtime_dat)
             if account_gfx.exists(): shutil.copy(account_gfx, acc_runtime_gfx)

# --- Supervisor Process (Background) ---

def supervisor_main(name, config_data):
    """
    This function runs in a separate process detached from the GUI.
    It handles the lifecycle of a single game instance:
    1. Setup/Mount
    2. Run Wine
    3. Monitor PID / Rename Window
    4. Cleanup on exit
    """
    launcher = GW2Launcher(config_data)
    pid_file = launcher.runtime_dir / f"{name}.pid"
    
    try:
        launcher.setup_dirs()
        launcher.setup_account(name)
        
        env = os.environ.copy()
        env["WINEPREFIX"] = str(launcher.runtime_dir / name)
        
        cmd = [launcher.wine_cmd, 
               str(launcher.runtime_dir / name / f"drive_c/Program Files/Guild Wars 2/{launcher.game_exe}"), 
               "-shareArchive"] + launcher.flags
        
        log_file = launcher.runtime_dir / f"{name}.log"
        
        with open(log_file, "w") as log:
            # Start Wine
            if DEBUG: print(f"DEBUG: Executing {cmd} with WINEPREFIX={env.get('WINEPREFIX', '')}")
            proc = popen_cmd(cmd, env=env, stdout=log, stderr=log, start_new_session=True)
        
        # PID and Window Hunting Loop
        target_pid = str(proc.pid)
        
        # Wait for window to appear (wait sleep_secs seconds between checks for at most 3 minutes)
        sleep_secs = 5
        attempts = 180 // sleep_secs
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

                for wid in window_ids:
                    try:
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

            except Exception:
                pass
            
            time.sleep(sleep_secs)

        # Wait for Wine to finish
        proc.wait()
        
        if pid_file.exists():
            pid_file.unlink()
            
        time.sleep(1) # Brief pause before cleanup
        launcher.cleanup_account(name)

    except Exception as e:
        with open(launcher.runtime_dir / f"{name}.err", "w") as f:
            f.write(str(e))

# --- GUI Application ---

# --- Shared UI Logic ---

def activate_window(name):
    try:
        res = check_output_cmd(["xdotool", "search", "--name", f"Guild Wars 2 - {name}"], text=True).strip()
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
    dat = launcher.data_dir / f"{name}.dat"
    if not dat.exists():
        dat.touch()
        return True
    return False

def launch_batch_worker(names, delay):
    for i, name in enumerate(names):
        if i > 0: time.sleep(delay)
        cmd = [sys.executable, sys.argv[0], "--supervisor", name]
        popen_cmd(cmd, start_new_session=True)

def update_batch_worker(launcher, names):
    for name in names:
        try:
            launcher.run_exclusive(name, ["-image"])
        except Exception as e:
            print(f"Error updating {name}: {e}")
    print("Batch update completed.")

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
                res = check_output_cmd(["xdotool", "search", "--name", f"Guild Wars 2 - {name}"], text=True).strip()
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

if USE_PYSIDE:
    class GW2Window(QMainWindow):
        def __init__(self, config):
            super().__init__()
            self.setWindowTitle("GW2 Multibox Launcher")
            self.resize(750, 450)
            self.config = config
            self.launcher = GW2Launcher(config)
            self.settings = load_settings()
            
            # Main Layout
            central_widget = QWidget()
            self.setCentralWidget(central_widget)
            main_layout = QVBoxLayout(central_widget)
            
            # --- Toolbar ---
            toolbar = QHBoxLayout()
            
            self.btn_add = QPushButton("Add Account")
            self.btn_add.clicked.connect(self.add_account)
            
            self.btn_rename = QPushButton("Rename")
            self.btn_rename.clicked.connect(self.rename_account)
            
            self.btn_delete = QPushButton("Delete")
            self.btn_delete.clicked.connect(self.delete_account)
            
            self.btn_config = QPushButton("Edit Config")
            self.btn_config.clicked.connect(self.edit_config)
            
            self.btn_refresh = QPushButton("Refresh")
            self.btn_refresh.clicked.connect(self.refresh_list)
            
            self.btn_help = QPushButton("Help")
            self.btn_help.clicked.connect(self.show_help)
            
            toolbar.addWidget(self.btn_add)
            toolbar.addWidget(self.btn_rename)
            toolbar.addWidget(self.btn_delete)
            toolbar.addWidget(self.btn_config)
            toolbar.addWidget(self.btn_refresh)
            toolbar.addWidget(self.btn_help)
            toolbar.addStretch()
            main_layout.addLayout(toolbar)
            
            # --- Splitter (List vs Actions) ---
            splitter = QSplitter(Qt.Horizontal)
            main_layout.addWidget(splitter)
            
            # Account List
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(["Account Name", "Status"])
            self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
            self.tree.setRootIsDecorated(False)
            self.tree.setAlternatingRowColors(True)
            self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
            self.tree.itemDoubleClicked.connect(self.on_double_click)
            splitter.addWidget(self.tree)
            
            # Action Panel
            actions_widget = QWidget()
            actions_layout = QVBoxLayout(actions_widget)
            actions_layout.setContentsMargins(10, 0, 0, 0)
            splitter.addWidget(actions_widget)
            
            # Launch and Grid Group
            grp_actions = QFrame()
            grp_actions.setFrameStyle(QFrame.StyledPanel | QFrame.Raised)
            actions_grp_layout = QVBoxLayout(grp_actions)

            # Launch row
            h_run = QHBoxLayout()
            self.btn_run = QPushButton("Run (Launch)")
            self.btn_run.setFixedWidth(140)
            self.btn_run.setStyleSheet("background-color: #0c9142; font-weight: bold; padding: 5px;")
            self.btn_run.clicked.connect(lambda: self.do_action("run"))
            h_run.addWidget(self.btn_run)
            h_run.addStretch(1)
            h_run.addWidget(QLabel("Delay(s):"))
            self.delay_input = QLineEdit(str(self.settings.get("launch_delay", 5.0)))
            self.delay_input.setFixedWidth(40)
            h_run.addWidget(self.delay_input)
            actions_grp_layout.addLayout(h_run)

            # Grid row
            h_grid = QHBoxLayout()
            self.btn_grid = QPushButton("Grid Layout")
            self.btn_grid.setFixedWidth(140)
            self.btn_grid.clicked.connect(self.arrange_grid)
            h_grid.addWidget(self.btn_grid)
            h_grid.addStretch(1)
            h_grid.addWidget(QLabel("Screen:"))
            self.screen_input = QLineEdit(str(self.settings.get("screen_index", 0)))
            self.screen_input.setFixedWidth(40)
            h_grid.addWidget(self.screen_input)
            h_grid.addWidget(QLabel("AR:"))
            self.ar_input = QLineEdit(str(self.settings.get("aspect_ratio", "16:9")))
            self.ar_input.setFixedWidth(50)
            h_grid.addWidget(self.ar_input)
            actions_grp_layout.addLayout(h_grid)

            self.btn_configure = QPushButton("Configure (-exclusive)")
            self.btn_configure.clicked.connect(lambda: self.do_action("config"))
            actions_grp_layout.addWidget(self.btn_configure)
            actions_layout.addWidget(grp_actions)
            
            # Maintenance Group
            grp_maint = QFrame()
            grp_maint.setFrameStyle(QFrame.StyledPanel | QFrame.Raised)
            maint_layout = QVBoxLayout(grp_maint)
            
            self.btn_update = QPushButton("Update (-image)")
            self.btn_update.clicked.connect(lambda: self.do_action("update"))
            maint_layout.addWidget(self.btn_update)
            
            line = QFrame()
            line.setFrameShape(QFrame.HLine)
            line.setFrameShadow(QFrame.Sunken)
            maint_layout.addWidget(line)
            
            self.btn_close = QPushButton("Close (Window)")
            self.btn_close.clicked.connect(lambda: self.do_action("close"))
            maint_layout.addWidget(self.btn_close)

            self.btn_kill = QPushButton("Kill (Force)")
            self.btn_kill.clicked.connect(lambda: self.do_action("kill"))
            maint_layout.addWidget(self.btn_kill)
            
            self.btn_clean = QPushButton("Cleanup (Unmount)")
            self.btn_clean.clicked.connect(lambda: self.do_action("clean"))
            maint_layout.addWidget(self.btn_clean)
            actions_layout.addWidget(grp_maint)
            
            actions_layout.addStretch()
            splitter.setSizes([450, 250])

            try:
                self.launcher.setup_dirs()
            except Exception as e:
                QMessageBox.critical(self, "Setup Error", str(e))
                
            self.refresh_list()
            
            self.timer = QTimer()
            self.timer.timeout.connect(self.poll_status)
            self.timer.start(2000)

        def show_help(self):
            QMessageBox.information(self, "Help", HELP_TEXT)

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
                item = QTreeWidgetItem([acc, "Unknown"])
                self.tree.addTopLevelItem(item)
                if acc in current_selection:
                    item.setSelected(True)
                    
            self.poll_status()

        def poll_status(self):
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                acc = item.text(0)
                status = "Stopped"
                if (self.launcher.runtime_dir / f"{acc}.pid").exists():
                    status = "Running"
                elif (self.launcher.runtime_dir / acc).exists():
                    status = "Mounted (Idle)"
                item.setText(1, status)

        def add_account(self):
            name, ok = QInputDialog.getText(self, "New Account", "Enter account name (alphanumeric):")
            if ok and name:
                if create_account_marker(self.launcher, name):
                    QMessageBox.information(self, "Info", f"Account {name} added. Run 'Configure' to log in and generate Local.dat.")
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
                self.refresh_list()

        def edit_config(self):
            try:
                open_config_file()
            except Exception as e:
                QMessageBox.critical(self, "Error", str(e))

        def do_action(self, action):
            names = self.get_selected_names()
            if not names: return

            if action == "run":
                try:
                    delay = float(self.delay_input.text())
                except ValueError:
                    delay = 5.0 
                
                self.settings['launch_delay'] = delay
                save_settings(self.settings)

                threading.Thread(target=launch_batch_worker, args=(names, delay), daemon=True).start()

            elif action == "config":
                if len(names) > 1:
                    QMessageBox.warning(self, "Warning", "Select only one account to configure.")
                    return
                name = names[0]
                if QMessageBox.question(self, "Confirm", f"Run {name} in exclusive config mode?") == QMessageBox.Yes:
                    threading.Thread(target=self.run_blocking, args=(name, self.launcher.flags)).start()

            elif action == "update":
                if QMessageBox.question(self, "Confirm", f"Run updater (-image) for {len(names)} accounts?") != QMessageBox.Yes:
                    return
                
                threading.Thread(target=update_batch_worker, args=(self.launcher, names), daemon=True).start()

            elif action == "close":
                for name in names: self.launcher.close_account(name)
                self.poll_status()

            elif action == "kill":
                for name in names: self.launcher.kill_account(name)
                self.poll_status()

            elif action == "clean":
                for name in names: self.launcher.cleanup_account(name)
                self.poll_status()

        def arrange_grid(self):
            try:
                screen_idx = int(self.screen_input.text())
                ar_str = self.ar_input.text()
            except ValueError:
                screen_idx = 0
                ar_str = "16:9"
            
            self.settings['screen_index'] = screen_idx
            self.settings['aspect_ratio'] = ar_str
            save_settings(self.settings)

            err = perform_grid_layout(self.launcher, screen_idx, self.get_selected_names(), ar_str)
            if err:
                QMessageBox.critical(self, "Error", err)

        def run_blocking(self, name, args):
            try:
                self.launcher.run_exclusive(name, args)
                # Finished
            except Exception as e:
                print(f"Error: {e}")

else:
    class GW2TkWindow(tk.Tk):
        def __init__(self, config):
            super().__init__()
            self.title("GW2 Multibox Launcher")
            self.geometry("750x450")
            self.config = config
            self.launcher = GW2Launcher(config)
            self.settings = load_settings()
            
            try:
                self.launcher.setup_dirs()
            except Exception as e:
                messagebox.showerror("Setup Error", str(e))

            self.create_widgets()
            self.refresh_list()

        def create_widgets(self):
            # Toolbar / Menu
            toolbar = tk.Frame(self, bd=1, relief=tk.RAISED)
            toolbar.pack(side=tk.TOP, fill=tk.X)
            
            tk.Button(toolbar, text="Add Account", command=self.add_account).pack(side=tk.LEFT, padx=2, pady=2)
            tk.Button(toolbar, text="Rename", command=self.rename_account).pack(side=tk.LEFT, padx=2, pady=2)
            tk.Button(toolbar, text="Delete", command=self.delete_account).pack(side=tk.LEFT, padx=2, pady=2)
            tk.Button(toolbar, text="Edit Config", command=self.edit_config).pack(side=tk.LEFT, padx=2, pady=2)
            tk.Button(toolbar, text="Refresh", command=self.refresh_list).pack(side=tk.LEFT, padx=2, pady=2)
            tk.Button(toolbar, text="Help", command=self.show_help).pack(side=tk.LEFT, padx=2, pady=2)
            
            # Main Area
            paned = tk.PanedWindow(self, orient=tk.HORIZONTAL)
            paned.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
            
            # Account List
            self.tree = ttk.Treeview(paned, columns=("Status"), selectmode="extended")
            self.tree.heading("#0", text="Account Name")
            self.tree.heading("Status", text="Status")
            self.tree.column("Status", width=100)
            self.tree.bind("<Double-1>", self.on_double_click)
            paned.add(self.tree)
            # Try to set initial sash position if possible, or weight
            
            # Action Panel
            actions = tk.Frame(paned)
            paned.add(actions)
            
            # --- Launch and Grid Group ---
            # Using LabelFrame for grouping visuals similar to QFrame.StyledPanel
            grp_actions = tk.LabelFrame(actions, padx=5, pady=5)
            grp_actions.pack(fill=tk.X, padx=5, pady=5)
            
            # Launch row
            h_run = tk.Frame(grp_actions)
            h_run.pack(fill=tk.X, pady=2)
            
            # Green run button
            btn_run = tk.Button(h_run, text="Run (Launch)", command=lambda: self.do_action("run"), 
                                bg="#0c9142", fg="white", activebackground="#0b803a", activeforeground="white",
                                font=("sans", 10, "bold"))
            btn_run.pack(side=tk.LEFT, fill=tk.X, expand=True)
            
            tk.Label(h_run, text="Delay(s):").pack(side=tk.LEFT, padx=(5, 0))
            self.delay_var = tk.Entry(h_run, width=4)
            self.delay_var.insert(0, str(self.settings.get("launch_delay", 5.0)))
            self.delay_var.pack(side=tk.LEFT)
            
            # Grid row
            h_grid = tk.Frame(grp_actions)
            h_grid.pack(fill=tk.X, pady=2)
            
            btn_grid = tk.Button(h_grid, text="Grid Layout", command=self.arrange_grid)
            btn_grid.pack(side=tk.LEFT, fill=tk.X, expand=True)
            
            tk.Label(h_grid, text="Screen:").pack(side=tk.LEFT, padx=(5, 0))
            self.screen_idx_var = tk.Entry(h_grid, width=3)
            self.screen_idx_var.insert(0, str(self.settings.get("screen_index", 0)))
            self.screen_idx_var.pack(side=tk.LEFT)
            
            tk.Label(h_grid, text="AR:").pack(side=tk.LEFT, padx=(5, 0))
            self.ar_var = tk.Entry(h_grid, width=5)
            self.ar_var.insert(0, str(self.settings.get("aspect_ratio", "16:9")))
            self.ar_var.pack(side=tk.LEFT)
            
            tk.Button(grp_actions, text="Configure (-exclusive)", command=lambda: self.do_action("config")).pack(fill=tk.X, pady=2)
            
            # --- Maintenance Group ---
            grp_maint = tk.LabelFrame(actions, padx=5, pady=5)
            grp_maint.pack(fill=tk.X, padx=5, pady=5)
            
            tk.Button(grp_maint, text="Update (-image)", command=lambda: self.do_action("update")).pack(fill=tk.X, pady=2)
            
            ttk.Separator(grp_maint, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=5)
            
            tk.Button(grp_maint, text="Close (Window)", command=lambda: self.do_action("close")).pack(fill=tk.X, pady=2)
            tk.Button(grp_maint, text="Kill (Force)", command=lambda: self.do_action("kill")).pack(fill=tk.X, pady=2)
            tk.Button(grp_maint, text="Cleanup (Unmount)", command=lambda: self.do_action("clean")).pack(fill=tk.X, pady=2)

            # Poll for status updates
            self.after(2000, self.poll_status)
            
            # Set split ratio
            paned.update()
            paned.sash_place(0, 450, 0)

        def show_help(self):
            messagebox.showinfo("Help", HELP_TEXT)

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
                self.tree.insert("", "end", text=acc, iid=acc, values=("Unknown",))
            
            to_select = [s for s in selected if s in accounts]
            if to_select:
                self.tree.selection_set(to_select)
            self.poll_status()

        def poll_status(self):
            for item in self.tree.get_children():
                acc = item
                status = "Stopped"
                if (self.launcher.runtime_dir / f"{acc}.pid").exists():
                    status = "Running"
                elif (self.launcher.runtime_dir / acc).exists():
                    status = "Mounted (Idle)"
                self.tree.set(acc, "Status", status)
            self.after(2000, self.poll_status)

        def add_account(self):
            name = simpledialog.askstring("New Account", "Enter account name (alphanumeric):")
            if name:
                if create_account_marker(self.launcher, name):
                    messagebox.showinfo("Info", f"Account {name} added. Run 'Configure' to log in and generate Local.dat.")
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
                self.refresh_list()

        def edit_config(self):
            try:
                open_config_file()
            except Exception as e:
                messagebox.showerror("Error", str(e))

        def do_action(self, action):
            names = self.get_selected_list()
            if not names: return

            if action == "run":
                try:
                    delay = float(self.delay_var.get())
                except ValueError:
                    delay = 5.0

                self.settings['launch_delay'] = delay
                save_settings(self.settings)

                threading.Thread(target=launch_batch_worker, args=(names, delay), daemon=True).start()
                self.after(1000, self.poll_status)

            elif action == "config":
                if len(names) > 1:
                    messagebox.showwarning("Warning", "Select only one account to configure.")
                    return
                name = names[0]
                if messagebox.askyesno("Confirm", f"Run {name} in exclusive config mode?"):
                    threading.Thread(target=self.run_blocking, args=(name, self.launcher.flags)).start()

            elif action == "update":
                if not messagebox.askyesno("Confirm", f"Run updater (-image) for {len(names)} accounts?"):
                    return

                threading.Thread(target=update_batch_worker, args=(self.launcher, names), daemon=True).start()

            elif action == "close":
                for name in names: self.launcher.close_account(name)
                self.poll_status()

            elif action == "kill":
                for name in names: self.launcher.kill_account(name)
                self.poll_status()

            elif action == "clean":
                for name in names: self.launcher.cleanup_account(name)
                self.poll_status()

        def arrange_grid(self):
            try:
                screen_idx = int(self.screen_idx_var.get())
                ar_str = self.ar_var.get()
            except ValueError:
                screen_idx = 0
                ar_str = "16:9"
            
            self.settings['screen_index'] = screen_idx
            self.settings['aspect_ratio'] = ar_str
            save_settings(self.settings)

            err = perform_grid_layout(self.launcher, screen_idx, self.get_selected_list(), ar_str)
            if err:
                messagebox.showerror("Error", err)

        def run_blocking(self, name, args):
            # Disable UI?
            try:
                self.launcher.run_exclusive(name, args)
                messagebox.showinfo("Done", f"Finished {name}")
            except Exception as e:
                messagebox.showerror("Error", str(e))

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