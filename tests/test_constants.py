"""XDG directory resolution (constants.py): empty-string XDG_* vars
must fall back to the HOME-based defaults, not Path('') == '.'.

The dirs are computed once at import time, so the test reloads the
module under a monkeypatched environment and reloads it back with
the original environment afterwards, so no state leaks into other
tests.
"""
import importlib
import os

import gw2_alt_gui.constants as constants

_XDG_VARS = ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME")


def test_empty_xdg_vars_fall_back_to_home_defaults(tmp_path, monkeypatch):
    orig_env = {key: os.environ.get(key) for key in ("HOME",) + _XDG_VARS}
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in _XDG_VARS:
        monkeypatch.setenv(var, "")
    importlib.reload(constants)
    try:
        assert constants.XDG_CACHE == tmp_path / ".cache"
        assert constants.XDG_DATA == tmp_path / ".local" / "share"
        assert constants.XDG_CONFIG == tmp_path / ".config"
        assert constants.DEFAULT_RUNTIME_DIR == tmp_path / ".cache" / "gw2alts"
        assert constants.DEFAULT_DATA_DIR == tmp_path / ".local" / "share" / "gw2alts"
        assert constants.DEFAULT_CONFIG_DIR == tmp_path / ".config" / "gw2alts"
        assert constants.CONFIG_FILE == (
            tmp_path / ".config" / "gw2alts" / "config.sh")
        assert constants.SETTINGS_FILE == (
            tmp_path / ".config" / "gw2alts" / "settings.json")
    finally:
        # Restore the original environment and reload the module back,
        # before monkeypatch undoes its own changes.
        for key, value in orig_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        importlib.reload(constants)
