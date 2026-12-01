"""config.sh handling: shell quoting round-trips, and the defaults are
a single source of truth (no duplicated tail list)."""
import gw2_alt_gui.config as config_mod
from gw2_alt_gui.config import (
    CONFIG_DEFAULTS,
    _config_tail_lines,
    _unquote_shell,
    ensure_config_complete,
    format_option_value,
    shell_quote_value,
)


def test_shell_quote_round_trip_spaces():
    value = "/home/user/My Games/Guild Wars 2"
    assert _unquote_shell(shell_quote_value(value)) == value


def test_shell_quote_preserves_dollar_var():
    # Template values like "$GW2_BASE_WINEPREFIX" must survive quoting.
    assert _unquote_shell(shell_quote_value("$GW2_BASE_WINEPREFIX")) == (
        "$GW2_BASE_WINEPREFIX"
    )


def test_unquote_bare_word_strips_comment():
    assert _unquote_shell("win64  # trailing comment") == "win64"


def test_unquote_single_quotes():
    assert _unquote_shell("'a b'") == "a b"


def test_format_option_value_int_float_quoted():
    int_opt = {"kind": "int"}
    float_opt = {"kind": "float"}
    assert format_option_value(int_opt, "4") == '"4"'
    assert format_option_value(float_opt, "5") == '"5.0"'


def test_format_option_value_bool_string_zero_is_falsy():
    # Regression: the dialog passes plain values as the strings "1"/"0",
    # and "0" is truthy in Python, so unchecking a non-optional bool
    # (e.g. WINEESYNC) used to format as "1" and record no change.
    bool_opt = {"kind": "bool"}
    assert format_option_value(bool_opt, "0") == "0"
    assert format_option_value(bool_opt, "1") == "1"
    assert format_option_value(bool_opt, "0") != format_option_value(bool_opt, "1")
    assert format_option_value(bool_opt, False) == "0"
    assert format_option_value(bool_opt, True) == "1"
    assert format_option_value(bool_opt, "true") == "1"
    assert format_option_value(bool_opt, "false") == "0"


def test_defaults_single_source():
    # The old CONFIG_TAIL_DEFAULTS list is gone: the tail renders from
    # CONFIG_DEFAULTS, and the tail names are a subset of its names.
    assert not hasattr(config_mod, "CONFIG_TAIL_DEFAULTS")
    names = [name for name, _ in CONFIG_DEFAULTS]
    assert set(config_mod.CONFIG_TAIL_NAMES) <= set(names)
    tail = _config_tail_lines()
    by_name = dict(CONFIG_DEFAULTS)
    for name in config_mod.CONFIG_TAIL_NAMES:
        assert f"export {name}={by_name[name]}" in tail
    # Nothing outside the tail set is rendered in the tail block.
    for name, _ in CONFIG_DEFAULTS:
        if name not in config_mod.CONFIG_TAIL_NAMES:
            assert f"export {name}=" not in tail


def test_ensure_config_complete_appends_missing(tmp_path, monkeypatch):
    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    added = ensure_config_complete()
    assert "GW2_MAX_CLIENTS" in added
    assert "GW2_LAUNCH_DELAY" in added
    text = cfg.read_text()
    assert 'export GW2_MAX_CLIENTS="4"' in text
    assert 'export GW2_BASE_WINEPREFIX="/some/prefix"' in text
    # Second run appends nothing.
    assert ensure_config_complete() == []


def test_ensure_config_complete_keeps_existing_values(tmp_path, monkeypatch):
    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_MAX_CLIENTS="2"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    ensure_config_complete()
    assert 'export GW2_MAX_CLIENTS="2"' in cfg.read_text()


def test_login_click_retry_option_present(tmp_path, monkeypatch):
    # GW2_LOGIN_CLICK_RETRY_SECS is a known option: it gets
    # auto-appended to an old config.sh and appears in the Settings
    # dialog as an int (seconds between auto-click attempts).
    from gw2_alt_gui.config import SETTINGS_OPTIONS

    names = [name for name, _ in CONFIG_DEFAULTS]
    assert "GW2_LOGIN_CLICK_RETRY_SECS" in names
    assert "GW2_LOGIN_CLICK_RETRY_SECS" in config_mod.CONFIG_TAIL_NAMES
    assert 'export GW2_LOGIN_CLICK_RETRY_SECS="10"' in _config_tail_lines()
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    opt = by_name["GW2_LOGIN_CLICK_RETRY_SECS"]
    assert opt["kind"] == "int"
    assert opt["default"] == "10"
    assert opt["min"] == 1
    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    added = ensure_config_complete()
    assert "GW2_LOGIN_CLICK_RETRY_SECS" in added
    assert 'export GW2_LOGIN_CLICK_RETRY_SECS="10"' in cfg.read_text()


def test_load_config_parses_retry(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    def _write(value_line):
        cfg = tmp_path / "config.sh"
        cfg.write_text(
            'export GW2_BASE_WINEPREFIX="/some/prefix"\n' + value_line)
        monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
        return load_config()["GW2_LOGIN_CLICK_RETRY_SECS"]

    assert _write('export GW2_LOGIN_CLICK_RETRY_SECS="5"\n') == 5
    # Unparsable, zero, and negative values all fall back to 10 s.
    assert _write('export GW2_LOGIN_CLICK_RETRY_SECS="bogus"\n') == 10
    assert _write('export GW2_LOGIN_CLICK_RETRY_SECS="0"\n') == 10
    assert _write('export GW2_LOGIN_CLICK_RETRY_SECS="-3"\n') == 10
    # Absent entirely: the default.
    assert _write('') == 10


def test_auto_click_login_options_present(tmp_path, monkeypatch):
    # The auto-click flag is a known option: it gets auto-appended
    # to an old config.sh and appears in the Settings dialog (bool
    # flag). There is no template option anymore — the click is
    # geometric (fixed offset in the 1120x976 login window).
    from gw2_alt_gui.config import SETTINGS_OPTIONS

    names = [name for name, _ in CONFIG_DEFAULTS]
    assert "GW2_AUTO_CLICK_LOGIN" in names
    assert "GW2_LOGIN_BUTTON_TEMPLATE" not in names
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    assert by_name["GW2_AUTO_CLICK_LOGIN"]["kind"] == "bool"
    assert by_name["GW2_AUTO_CLICK_LOGIN"]["default"] == "0"
    assert "GW2_LOGIN_BUTTON_TEMPLATE" not in by_name
    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    added = ensure_config_complete()
    assert "GW2_AUTO_CLICK_LOGIN" in added
    assert "GW2_LOGIN_BUTTON_TEMPLATE" not in added
    assert 'export GW2_AUTO_CLICK_LOGIN="0"' in cfg.read_text()
    assert "GW2_LOGIN_BUTTON_TEMPLATE" not in cfg.read_text()


def test_load_config_parses_auto_click(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_AUTO_CLICK_LOGIN="1"\n'
        # A stale template line from an older config: never read,
        # harmless — load_config only parses keys it knows.
        'export GW2_LOGIN_BUTTON_TEMPLATE="/home/user/login-button.png"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    config = load_config()
    assert config["GW2_AUTO_CLICK_LOGIN"] is True
    assert "GW2_LOGIN_BUTTON_TEMPLATE" not in config


def test_theme_option_present(tmp_path, monkeypatch):
    # GW2_THEME is a known option: auto-appended to an old config.sh,
    # rendered in the tail block, and shown in the Settings dialog as
    # a choice (System / Light / Dark).
    from gw2_alt_gui.config import SETTINGS_OPTIONS

    names = [name for name, _ in CONFIG_DEFAULTS]
    assert "GW2_THEME" in names
    assert "GW2_THEME" in config_mod.CONFIG_TAIL_NAMES
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    opt = by_name["GW2_THEME"]
    assert opt["kind"] == "choice"
    assert opt["default"] == "system"
    assert opt["choices"] == ["system", "light", "dark"]
    assert opt["labels"] == {"system": "System", "light": "Light", "dark": "Dark"}
    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    added = ensure_config_complete()
    assert "GW2_THEME" in added
    assert 'export GW2_THEME="system"' in cfg.read_text()


def test_load_config_parses_theme(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_THEME="dark"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    assert load_config()["GW2_THEME"] == "dark"

    # An unknown value falls back to "system", never through raw.
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_THEME="blue"\n')
    assert load_config()["GW2_THEME"] == "system"

    # Absent entirely: the default.
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    assert load_config()["GW2_THEME"] == "system"


def test_format_option_value_choice():
    # A choice formats like any other quoted string value.
    assert format_option_value({"kind": "choice"}, "dark") == '"dark"'
    assert format_option_value({"kind": "choice"}, "system") == '"system"'
