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
