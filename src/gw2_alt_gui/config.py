"""config.sh handling: defaults (single source of truth), the
Settings-dialog option table, loading via bash, atomic settings.json
persistence, shell quoting, and the Lutris first-run import.

This module never imports Qt: GUI prompts go through the callbacks of
ensure_config_exists(), and reload lives on the Qt window object.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .constants import (
    CONFIG_FILE,
    DEFAULT_CONFIG_DIR,
    DEFAULT_DATA_DIR,
    DEFAULT_RUNTIME_DIR,
    SETTINGS_FILE,
    THEME_SCHEMES,
)
from .proc import check_output_cmd


# Config defaults — the single source of truth. Every GW2_* option the
# launcher knows, with the value a fresh config gets. The generated
# templates render the tail block from this list (CONFIG_TAIL_NAMES),
# the Settings dialog edits them, and ensure_config_complete() appends
# any that an old config.sh is missing. Values are the exact strings
# written after `export NAME=` (quotes included).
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
    ("GW2_AUTO_CLICK_LOGIN", '"0"'),
    ("GW2_HUNT_POLL_SECS", '"2"'),
    ("GW2_LOGIN_GATE_TIMEOUT_SECS", '"90"'),
    ("GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS", '"600"'),
    ("GW2_LOGIN_CLICK_SPACING_SECS", '"3"'),
    ("GW2_2FA_DISMISS_DELAY_SECS", '"3"'),
    ("GW2_2FA_AUTOPLAY_WAIT_SECS", '"5"'),
    ("GW2_LOGIN_FINAL_WAIT_SECS", '"10"'),
    ("GW2_2FA_BUTTON_OFFSET_FRAC", '"0.212,0.591"'),
    ("GW2_DISMISS_2FA_PROMPT", '"1"'),
    ("GW2_THEME", '"system"'),
]
CONFIG_TAIL_NAMES = (
    "GW2_MAX_CLIENTS",
    "GW2_LAUNCH_DELAY",
    "GW2_DISABLE_WAYLAND_WARNING",
    "GW2_GRID_SCREEN",
    "GW2_GRID_AR",
    "GW2_AUTO_CLICK_LOGIN",
    "GW2_HUNT_POLL_SECS",
    "GW2_LOGIN_GATE_TIMEOUT_SECS",
    "GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS",
    "GW2_LOGIN_CLICK_SPACING_SECS",
    "GW2_2FA_DISMISS_DELAY_SECS",
    "GW2_2FA_AUTOPLAY_WAIT_SECS",
    "GW2_LOGIN_FINAL_WAIT_SECS",
    "GW2_2FA_BUTTON_OFFSET_FRAC",
    "GW2_DISMISS_2FA_PROMPT",
    "GW2_THEME",
)
# The options rendered as the tail block of every generated config.sh.
# Their values come from CONFIG_DEFAULTS above — there is no second list.

CONFIG_DEFAULT_COMMENTS = {
    "GW2_MAX_CLIENTS": "Max number of game clients to run at once (queued launches).",
    "GW2_LAUNCH_DELAY": "Seconds between queued launches.",
    "GW2_DISABLE_WAYLAND_WARNING": 'Set to "1" to hide the Wayland/xdotool warning at startup.',
    "GW2_GRID_SCREEN": "Screen index for Grid Layout (0 = first screen).",
    "GW2_GRID_AR": "Target aspect ratio for Grid Layout, e.g. 16:9.",
    "GW2_AUTO_CLICK_LOGIN": 'Set to "1" to run the login sequence (one LOG IN click, then the 2FA dismiss clicks and the main-window check) after the login window appears. Off by default.',
    "GW2_HUNT_POLL_SECS": "Seconds between game-window searches while hunting for a window.",
    "GW2_LOGIN_GATE_TIMEOUT_SECS": "Longest the queue waits for one read-only account's login phase before starting the next launch.",
    "GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS": "Longest the queue waits for one writable refresh launch's login phase before starting the next launch. Longer than the read-only gate because a refresh may patch Local.dat first; the gate only serializes starts, while the tripwire and max-clients bound concurrency.",
    "GW2_LOGIN_CLICK_SPACING_SECS": "Minimum gap between LOG IN clicks across accounts.",
    "GW2_2FA_DISMISS_DELAY_SECS": "Seconds to wait after the LOG IN click before the first 2FA dismiss click. The login transition takes instant to 5 s, so the first click can land during it — the second 2FA click is the safety net for that. Range 0-5 s.",
    "GW2_2FA_AUTOPLAY_WAIT_SECS": "Seconds to wait after the first 2FA click for the window to disappear / the main window to appear (the READY screen's auto-play timer is ~5 s). If the window is still there, the 2FA button is clicked again. Range 0-60 s.",
    "GW2_LOGIN_FINAL_WAIT_SECS": "Seconds to wait after the second 2FA click for the main window before logging a failure. Range 0-60 s.",
    "GW2_2FA_BUTTON_OFFSET_FRAC": 'REMIND ME LATER button centre as "x,y" fractions of the 1204x584 reference capture (measured: 0.212,0.591). Applied with the height-scaling anchor rule, not as fractions of the live window. Empty = the 2FA dismiss is disabled.',
    "GW2_DISMISS_2FA_PROMPT": 'Set to "1" to click REMIND ME LATER on the two-factor signup prompt after sign-in (only when auto-click is on, and only when the button offset is set).',
    "GW2_THEME": 'Colour scheme: "system" follows the desktop, "light" / "dark" force it.',
}

def _config_tail_lines():
    """The GW2_* option block appended to every generated config.sh."""
    by_name = dict(CONFIG_DEFAULTS)
    lines = []
    for name in CONFIG_TAIL_NAMES:
        comment = CONFIG_DEFAULT_COMMENTS.get(name)
        if comment:
            lines.append(f"# {comment}")
        lines.append(f"export {name}={by_name[name]}")
    return "\n".join(lines)

def ensure_config_exists(ask_yes_no=None, notify=None):
    """Create config.sh on first run (Lutris import or a blank template).

    The GUI prompts go through callbacks so this module never imports
    Qt: ``ask_yes_no(title, message)`` returns True to auto-configure
    from Lutris, ``notify(kind, title, message)`` reports success /
    failure (kind is "info" or "warning"). With no callbacks the Lutris
    prompt is skipped and messages go to stdout. Returns True when a
    config already existed (or was imported); False when a blank
    template was written and the user still has to fill it in.
    """
    if not DEFAULT_CONFIG_DIR.exists():
        DEFAULT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    if CONFIG_FILE.exists():
        ensure_config_complete()
        return True

    def _notify(kind, title, message):
        if notify is not None:
            notify(kind, title, message)
        else:
            print(f"{title}: {message}")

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
                    msg = (f"Found Guild Wars 2 installed via Lutris.\n"
                           f"Path: {path}\n\nDo you want to auto-configure?")
                    should_configure = False
                    if ask_yes_no is not None:
                        should_configure = bool(ask_yes_no("Lutris Detected", msg))
                    if should_configure:
                        lutris_info = (identifier, path)
                    break
        except Exception as e:
            print(f"Lutris detection failed: {e}")

    if lutris_info:
        ident, path = lutris_info
        try:
            out_msg = check_output_cmd(
                ["lutris", "--output-script", ident],
                text=True, stderr=subprocess.STDOUT)

            script_path = None
            for line in out_msg.splitlines():
                if "Wrote script to:" in line:
                    script_path = line.split("Wrote script to:", 1)[1].strip().strip("'")
                    break

            if not script_path or not os.path.exists(script_path):
                raise Exception(f"Could not parse script path from output: {out_msg}")

            # The script path comes from Lutris output: only read (and
            # delete) it when it is inside the temp dir or the Lutris
            # cache dir. Anything else is refused — a crafted path
            # could point at an arbitrary file.
            allowed_roots = [Path(tempfile.gettempdir()).resolve(),
                             Path.home() / ".cache" / "lutris"]
            sp = Path(script_path).resolve()
            if not any(sp == root or root in sp.parents
                       for root in allowed_roots):
                raise Exception(
                    "Refusing Lutris script outside the temp dir: "
                    f"{script_path}")

            with open(script_path, 'r') as f:
                script_content = f.read()
            os.remove(script_path)

            exports = []
            for line in script_content.splitlines():
                l = line.strip()
                # Only plain double-quoted exports with no $, backtick,
                # or inner double quote: anything else could execute
                # when config.sh is sourced.
                if re.match(r'^export [A-Za-z_][A-Za-z0-9_]*="[^"$`]*"$', l):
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

            _notify("info", "Success",
                    f"Configuration successfully imported from Lutris for {path}.")
            return True
        except Exception as e:
            _notify("warning", "Error", f"Failed to generate config from Lutris: {e}")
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

# Wine-environment options: dialog-editable, written to config.sh, and
# applied to the game process (see load_config / GW2Launcher.wine_env).
# These are NOT GW2_* options, so they are not in CONFIG_DEFAULTS —
# but they must reach the game: a value set here and never injected
# into Wine's environment is a setting that silently does nothing.
WINE_ENV_NAMES = (
    "WINEARCH",
    "WINEESYNC",
    "WINEFSYNC",
    "WINE_LARGE_ADDRESS_AWARE",
    "__GL_SHADER_DISK_CACHE",
    "__GL_SHADER_DISK_CACHE_PATH",
    "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP",
    "DXVK_LOG_LEVEL",
    "WINEDEBUG",
    "PROTONPATH",
    "UMU_LOG",
    "DRI_PRIME",
    "VK_ICD_FILENAMES",
    "VK_DRIVER_FILES",
    "WINEDLLOVERRIDES",
    "LD_LIBRARY_PATH",
)

def _parse_offset_frac(raw):
    """Parse a "x,y" button-offset value into an (x, y) tuple of
    fractions in (0, 1), or None when the value is empty or invalid.
    An already-parsed pair (as load_config produces) passes through
    the same range check. None means "unconfigured" — the 2FA
    dismiss is disabled rather than clicking a guessed position."""
    if raw is None:
        return None
    if isinstance(raw, (tuple, list)):
        if len(raw) != 2:
            return None
        try:
            x, y = float(raw[0]), float(raw[1])
        except (TypeError, ValueError):
            return None
    else:
        parts = str(raw).strip().split(",")
        if len(parts) != 2:
            return None
        try:
            x, y = float(parts[0].strip()), float(parts[1].strip())
        except ValueError:
            return None
    if not (0 < x < 1 and 0 < y < 1):
        return None
    return (x, y)


def load_config():
    """
    Sources the shell config file and extracts environment variables.
    We do this via bash to correctly handle the shell syntax and arrays.
    """
    if not CONFIG_FILE.exists():
        return None

    # Wine-environment options, dumped as NAME=value pairs (bash expands
    # $VAR references, so e.g. __GL_SHADER_DISK_CACHE_PATH comes out as
    # the real path, not the literal "$GW2_BASE_WINEPREFIX").
    wine_env_dump = "\n".join(
        f'    echo "CONF_WINEENV::{name}=${name}"' for name in WINE_ENV_NAMES)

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
    echo "CONF_AUTOCLICK::$GW2_AUTO_CLICK_LOGIN"
    echo "CONF_HUNTPOLL::$GW2_HUNT_POLL_SECS"
    echo "CONF_GATETIMEOUT::$GW2_LOGIN_GATE_TIMEOUT_SECS"
    echo "CONF_REFRESHGATETIMEOUT::$GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS"
    echo "CONF_SPACING::$GW2_LOGIN_CLICK_SPACING_SECS"
    echo "CONF_2FADELAY::$GW2_2FA_DISMISS_DELAY_SECS"
    echo "CONF_2FAAUTOPLAY::$GW2_2FA_AUTOPLAY_WAIT_SECS"
    echo "CONF_FINALWAIT::$GW2_LOGIN_FINAL_WAIT_SECS"
    echo "CONF_2FAOFFSET::$GW2_2FA_BUTTON_OFFSET_FRAC"
    echo "CONF_DISMISS2FA::$GW2_DISMISS_2FA_PROMPT"
    echo "CONF_THEME::$GW2_THEME"
{wine_env_dump}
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
        'GW2_AUTO_CLICK_LOGIN': False,
        'GW2_HUNT_POLL_SECS': 2,
        'GW2_LOGIN_GATE_TIMEOUT_SECS': 90,
        'GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS': 600,
        'GW2_LOGIN_CLICK_SPACING_SECS': 3.0,
        'GW2_2FA_DISMISS_DELAY_SECS': 3,
        'GW2_2FA_AUTOPLAY_WAIT_SECS': 5,
        'GW2_LOGIN_FINAL_WAIT_SECS': 10,
        'GW2_2FA_BUTTON_OFFSET_FRAC': (0.212, 0.591),
        'GW2_DISMISS_2FA_PROMPT': True,
        'GW2_THEME': 'system',
        'GW2_FLAGS': [],
        # Wine-environment options from config.sh (WINE_ENV_NAMES),
        # only the ones actually set — unset options inject nothing.
        'WINE_ENV': {},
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
        elif key == 'CONF_AUTOCLICK':
            config['GW2_AUTO_CLICK_LOGIN'] = val.strip() == '1'
        elif key == 'CONF_HUNTPOLL' and val:
            # Seconds between window searches. Below 0.5 s the hunt
            # loop spins on xdotool — keep the 2 s default.
            try:
                secs = float(val)
                if secs >= 0.5:
                    config['GW2_HUNT_POLL_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_GATETIMEOUT' and val:
            # Longest the queue waits for one read-only login phase.
            # Below 1 s the gate would never hold — keep the 90 s
            # default.
            try:
                secs = float(val)
                if secs >= 1:
                    config['GW2_LOGIN_GATE_TIMEOUT_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_REFRESHGATETIMEOUT' and val:
            # Writable refresh gate: a patching Local.dat refresh
            # can take far longer than a read-only login, so the
            # default is 600 s. Below 1 s keep that default.
            try:
                secs = float(val)
                if secs >= 1:
                    config['GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_SPACING' and val:
            # Minimum gap between LOG IN clicks across accounts.
            # Negative makes no sense — keep the 3 s default.
            try:
                secs = float(val)
                if secs >= 0:
                    config['GW2_LOGIN_CLICK_SPACING_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_2FADELAY' and val:
            # Seconds to wait after the LOG IN click before the first
            # 2FA dismiss click. The login transition takes instant
            # to 5 s, so the first click can land during it — the
            # second 2FA click is the safety net. Range 0-5 s;
            # anything outside keeps the 3 s default.
            try:
                secs = float(val)
                if 0 <= secs <= 5:
                    config['GW2_2FA_DISMISS_DELAY_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_2FAAUTOPLAY' and val:
            # Seconds to wait after the first 2FA click for the main
            # window (the READY screen's auto-play timer is ~5 s).
            # Range 0-60 s; anything outside keeps the 5 s default.
            try:
                secs = float(val)
                if 0 <= secs <= 60:
                    config['GW2_2FA_AUTOPLAY_WAIT_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_FINALWAIT' and val:
            # Seconds to wait after the second 2FA click for the
            # main window before logging a failure. Range 0-60 s;
            # anything outside keeps the 10 s default.
            try:
                secs = float(val)
                if 0 <= secs <= 60:
                    config['GW2_LOGIN_FINAL_WAIT_SECS'] = secs
            except ValueError:
                pass
        elif key == 'CONF_2FAOFFSET' and val:
            # REMIND ME LATER button centre as "x,y" fractions; an
            # invalid value disables the dismiss (see
            # _parse_offset_frac) rather than clicking a guess.
            config['GW2_2FA_BUTTON_OFFSET_FRAC'] = (
                _parse_offset_frac(val))
        elif key == 'CONF_DISMISS2FA' and val:
            config['GW2_DISMISS_2FA_PROMPT'] = val.strip() == '1'
        elif key == 'CONF_THEME':
            # Anything that is not a known scheme falls back to
            # "system" (see normalize_theme_scheme in constants).
            config['GW2_THEME'] = (val.strip().lower()
                                   if val.strip().lower() in THEME_SCHEMES
                                   else "system")
        elif key == 'CONF_WINEENV' and '=' in val:
            # Wine-environment option, NAME=value. Only non-empty
            # values are kept: an unset option must not inject an
            # empty variable into the game's environment.
            wname, wval = val.split('=', 1)
            if wname in WINE_ENV_NAMES and wval:
                config['WINE_ENV'][wname] = wval
        elif key == 'CONF_FLAG': config['GW2_FLAGS'].append(val)

    return config

def load_settings():
    # GUI state only. Screen/aspect-ratio used to live here; Grid Layout
    # now reads them from config.sh (GW2_GRID_SCREEN / GW2_GRID_AR), so
    # they are no longer defaults — an old settings.json may still carry
    # them, but nothing reads them anymore. Same for the launch delay:
    # it used to persist here as launch_delay, but it now comes from
    # config.sh (GW2_LAUNCH_DELAY) and is never written back.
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
     "label": "Launch delay (s)", "help": "Seconds between queued launches. Change it here or in config.sh.",
     "section": "Launcher"},
    {"name": "GW2_DISABLE_WAYLAND_WARNING", "kind": "bool", "default": "0",
     "label": "Hide Wayland warning", "help": "Hide the Wayland/xdotool warning at startup.",
     "section": "Launcher", "restart": True},
    {"name": "GW2_THEME", "kind": "choice", "default": "system",
     "choices": ["system", "light", "dark"],
     "labels": {"system": "System", "light": "Light", "dark": "Dark"},
     "label": "Theme", "help": "Colour scheme: follow the desktop (System) or force Light / Dark. Applies immediately; same as View → Theme.",
     "section": "Launcher"},
    {"name": "GW2_AUTO_CLICK_LOGIN", "kind": "bool", "default": "0",
     "label": "Auto-click LOG IN", "help": "Run the login sequence after the login window appears: one LOG IN click, then the 2FA dismiss clicks and the main-window check (fixed offsets in the 1120x976 login window). The game remembers the login itself; nothing is typed or stored.",
     "section": "Launcher"},
    {"name": "GW2_HUNT_POLL_SECS", "kind": "float", "default": "2", "min": 0.5, "max": 60,
     "label": "Window hunt interval (s)", "help": "Seconds between game-window searches while hunting for a window. Shorter finds the window sooner.",
     "section": "Launcher"},
    {"name": "GW2_LOGIN_GATE_TIMEOUT_SECS", "kind": "int", "default": "90", "min": 1, "max": 600,
     "label": "Login gate timeout (s)", "help": "Longest the queue waits for one read-only account's login phase before starting the next launch.",
     "section": "Launcher"},
    {"name": "GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS", "kind": "int", "default": "600", "min": 1, "max": 3600,
     "label": "Refresh gate timeout (s)", "help": "Longest the queue waits for one writable refresh launch's login phase before starting the next launch. Longer because a refresh may patch Local.dat first; the gate only serializes starts, while the copy-up tripwire and max clients bound concurrency.",
     "section": "Launcher"},
    {"name": "GW2_LOGIN_CLICK_SPACING_SECS", "kind": "float", "default": "3", "min": 0, "max": 30,
     "label": "Click spacing (s)", "help": "Minimum gap between LOG IN clicks across accounts (per-IP login throttle backstop).",
     "section": "Launcher"},
    {"name": "GW2_2FA_DISMISS_DELAY_SECS", "kind": "float", "default": "3", "min": 0, "max": 5,
     "label": "2FA dismiss delay (s)", "help": "Seconds to wait after the LOG IN click before the first 2FA dismiss click. The login transition takes instant to 5 s, so the first click can land during it — the second 2FA click is the safety net. Range 0-5 s.",
     "section": "Launcher"},
    {"name": "GW2_2FA_AUTOPLAY_WAIT_SECS", "kind": "float", "default": "5", "min": 0, "max": 60,
     "label": "2FA autoplay wait (s)", "help": "Seconds to wait after the first 2FA click for the window to disappear / the main window to appear (the READY screen's auto-play timer is ~5 s). If the window is still there, the 2FA button is clicked again. Range 0-60 s.",
     "section": "Launcher"},
    {"name": "GW2_LOGIN_FINAL_WAIT_SECS", "kind": "float", "default": "10", "min": 0, "max": 60,
     "label": "Login final wait (s)", "help": "Seconds to wait after the second 2FA click for the main window before logging a failure. Range 0-60 s.",
     "section": "Launcher"},
    {"name": "GW2_2FA_BUTTON_OFFSET_FRAC", "kind": "offset", "default": "0.212,0.591",
     "label": "2FA button offset", "help": "REMIND ME LATER button centre as fractions of the 1204x584 reference capture, \"x,y\" (measured 0.212,0.591). Anchored to the window's top-left corner and scaled by height only — never a width fraction. Empty = dismiss disabled.",
     "section": "Launcher"},
    {"name": "GW2_DISMISS_2FA_PROMPT", "kind": "bool", "default": "1",
     "label": "Dismiss 2FA prompt", "help": "After the LOG IN click, click REMIND ME LATER on the two-factor signup prompt (twice if the window is still there after the autoplay wait). Only when auto-click is on, and only when the button offset is set.",
     "section": "Launcher"},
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
            # Inside double quotes a backslash is special only before
            # $, backtick, ", \ and newline; before anything else it
            # is a literal backslash (shell semantics) — collapsing
            # it turned "\n" into "n".
            if c == '\\' and i + 1 < len(raw) and raw[i + 1] in '$`"\\\n':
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
        # Plain values arrive as the strings "1"/"0" (dialog _read_row and
        # read_config_file_values both return strings), and "0" is truthy
        # in Python — a bare `if value` would format every bool as "1",
        # so unchecking a checkbox recorded no change. Interpret the
        # string explicitly; real bools still work via truthiness.
        if isinstance(value, str):
            return "1" if value.strip().lower() in ("1", "true", "yes", "on") else "0"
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
    replaced in place; a missing line is appended. When a name has
    several live lines (duplicates), ALL of them are updated and the
    extras removed — read_config_file_values and bash both use the
    LAST one, so leaving an old value behind would let the dialog
    and the runtime disagree. Returns the names actually changed."""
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
        live_idxs = [i for i, l in enumerate(lines) if live_re.match(l)]
        com_idx = next((i for i, l in enumerate(lines) if com_re.match(l)), None)
        if new_value == "":
            if live_idxs:
                for i in reversed(live_idxs):
                    del lines[i]
                changed.append(name)
            continue
        new_line = f"export {name}={new_value}"
        if live_idxs:
            # Update every live duplicate: read_config_file_values
            # and bash both use the LAST one, so leaving an old value
            # behind would let the dialog and the runtime disagree.
            # Extras are exact duplicates once updated, so removing
            # them is trivially safe.
            if any(lines[i] != new_line for i in live_idxs) or len(live_idxs) > 1:
                for i in live_idxs:
                    lines[i] = new_line
                for i in reversed(live_idxs[1:]):
                    del lines[i]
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
