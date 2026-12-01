"""Paths, shared constants, and the DEBUG flag.

XDG locations are resolved once at import; CONFIG_FILE / SETTINGS_FILE
are the files every other module reads and writes.
"""
import os
from pathlib import Path


DEBUG = False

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
