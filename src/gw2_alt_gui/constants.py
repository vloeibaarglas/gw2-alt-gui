"""Paths, shared constants, and the DEBUG flag.

XDG locations are resolved once at import; CONFIG_FILE / SETTINGS_FILE
are the files every other module reads and writes.
"""
import os
from pathlib import Path


DEBUG = False

BUTTON_HEIGHT = 30

# Colour scheme for the GUI (View → Theme; GW2_THEME in config.sh).
# Kept here (Qt-free) so config.py and the tests can use it without
# importing Qt.
THEME_SYSTEM = "system"
THEME_LIGHT = "light"
THEME_DARK = "dark"
THEME_SCHEMES = (THEME_SYSTEM, THEME_LIGHT, THEME_DARK)
THEME_LABELS = {THEME_SYSTEM: "System", THEME_LIGHT: "Light", THEME_DARK: "Dark"}


def normalize_theme_scheme(value):
    """Anything that is not a known scheme falls back to "system"."""
    if isinstance(value, str) and value.strip().lower() in THEME_SCHEMES:
        return value.strip().lower()
    return THEME_SYSTEM

HOME = Path.home()

XDG_CACHE = Path(os.environ.get('XDG_CACHE_HOME', HOME / '.cache'))

XDG_DATA = Path(os.environ.get('XDG_DATA_HOME', HOME / '.local/share'))

XDG_CONFIG = Path(os.environ.get('XDG_CONFIG_HOME', HOME / '.config'))

DEFAULT_RUNTIME_DIR = XDG_CACHE / 'gw2alts'

DEFAULT_DATA_DIR = XDG_DATA / 'gw2alts'

DEFAULT_CONFIG_DIR = XDG_CONFIG / 'gw2alts'

CONFIG_FILE = DEFAULT_CONFIG_DIR / 'config.sh'

SETTINGS_FILE = DEFAULT_CONFIG_DIR / 'settings.json'
