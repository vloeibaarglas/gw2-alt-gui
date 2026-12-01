"""Theme scheme vocabulary (Qt-free: lives in constants.py so it can
be tested without importing Qt)."""
from gw2_alt_gui.constants import (
    THEME_DARK,
    THEME_LABELS,
    THEME_LIGHT,
    THEME_SCHEMES,
    THEME_SYSTEM,
    normalize_theme_scheme,
)


def test_schemes():
    assert THEME_SCHEMES == ("system", "light", "dark")
    assert THEME_LABELS == {
        THEME_SYSTEM: "System",
        THEME_LIGHT: "Light",
        THEME_DARK: "Dark",
    }


def test_normalize_theme_scheme():
    assert normalize_theme_scheme("system") == "system"
    assert normalize_theme_scheme("light") == "light"
    assert normalize_theme_scheme("dark") == "dark"
    assert normalize_theme_scheme("Dark") == "dark"
    assert normalize_theme_scheme("  LIGHT  ") == "light"
    # Anything unknown falls back to "system", never through raw.
    assert normalize_theme_scheme("blue") == "system"
    assert normalize_theme_scheme("") == "system"
    assert normalize_theme_scheme(None) == "system"
    assert normalize_theme_scheme(3) == "system"
