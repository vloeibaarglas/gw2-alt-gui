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


def test_removed_click_options_are_gone(tmp_path, monkeypatch):
    # GW2_LOGIN_CLICK_RETRY_SECS and GW2_ACTIVATION_RETRY_SECS
    # belonged to the old activation + retry flow, which the
    # straight-line sequence replaced: they are in no list anymore,
    # so an old config.sh carrying them is inert (load_config never
    # reads them, the dialog never shows them).
    from gw2_alt_gui.config import SETTINGS_OPTIONS

    names = [name for name, _ in CONFIG_DEFAULTS]
    assert "GW2_LOGIN_CLICK_RETRY_SECS" not in names
    assert "GW2_ACTIVATION_RETRY_SECS" not in names
    assert "GW2_LOGIN_CLICK_RETRY_SECS" not in config_mod.CONFIG_TAIL_NAMES
    assert "GW2_ACTIVATION_RETRY_SECS" not in config_mod.CONFIG_TAIL_NAMES
    assert "GW2_LOGIN_CLICK_RETRY_SECS" not in _config_tail_lines()
    assert "GW2_ACTIVATION_RETRY_SECS" not in _config_tail_lines()
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    assert "GW2_LOGIN_CLICK_RETRY_SECS" not in by_name
    assert "GW2_ACTIVATION_RETRY_SECS" not in by_name


def test_sequence_wait_options_present(tmp_path, monkeypatch):
    # GW2_2FA_AUTOPLAY_WAIT_SECS and GW2_LOGIN_FINAL_WAIT_SECS are
    # known options: they get auto-appended to an old config.sh and
    # appear in the Settings dialog as floats.
    from gw2_alt_gui.config import SETTINGS_OPTIONS

    names = [name for name, _ in CONFIG_DEFAULTS]
    assert "GW2_2FA_AUTOPLAY_WAIT_SECS" in names
    assert "GW2_LOGIN_FINAL_WAIT_SECS" in names
    assert "GW2_2FA_AUTOPLAY_WAIT_SECS" in config_mod.CONFIG_TAIL_NAMES
    assert "GW2_LOGIN_FINAL_WAIT_SECS" in config_mod.CONFIG_TAIL_NAMES
    assert 'export GW2_2FA_AUTOPLAY_WAIT_SECS="5"' in _config_tail_lines()
    assert 'export GW2_LOGIN_FINAL_WAIT_SECS="10"' in _config_tail_lines()
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    for opt_name, default in (("GW2_2FA_AUTOPLAY_WAIT_SECS", "5"),
                              ("GW2_LOGIN_FINAL_WAIT_SECS", "10")):
        opt = by_name[opt_name]
        assert opt["kind"] == "float"
        assert opt["default"] == default
        assert opt["min"] == 0
    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    added = ensure_config_complete()
    assert "GW2_2FA_AUTOPLAY_WAIT_SECS" in added
    assert "GW2_LOGIN_FINAL_WAIT_SECS" in added
    assert 'export GW2_2FA_AUTOPLAY_WAIT_SECS="5"' in cfg.read_text()
    assert 'export GW2_LOGIN_FINAL_WAIT_SECS="10"' in cfg.read_text()


def test_load_config_parses_sequence_waits(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    def _write(value_line):
        cfg = tmp_path / "config.sh"
        cfg.write_text(
            'export GW2_BASE_WINEPREFIX="/some/prefix"\n' + value_line)
        monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
        return load_config()

    config = _write('export GW2_2FA_AUTOPLAY_WAIT_SECS="7.5"\n'
                    'export GW2_LOGIN_FINAL_WAIT_SECS="12"\n')
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 7.5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 12
    # Unparsable and out-of-range values fall back to the defaults.
    config = _write('export GW2_2FA_AUTOPLAY_WAIT_SECS="bogus"\n'
                    'export GW2_LOGIN_FINAL_WAIT_SECS="61"\n')
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 10
    config = _write('export GW2_2FA_AUTOPLAY_WAIT_SECS="-1"\n'
                    'export GW2_LOGIN_FINAL_WAIT_SECS="bogus"\n')
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 10
    # Absent entirely: the defaults.
    config = _write('')
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 10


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


# ---------------------------------------------------------------------------
# N1 — _unquote_shell backslash semantics (audit cleanup)
# ---------------------------------------------------------------------------

def test_unquote_shell_backslash_before_n_preserved():
    # Inside double quotes a backslash is special only before $, `, ", \
    # and newline; before 'n' it is a literal backslash.
    assert _unquote_shell('"a\\nb"') == "a\\nb"


def test_unquote_shell_backslash_before_quote_consumed():
    assert _unquote_shell('"a\\"b"') == 'a"b'


def test_unquote_shell_double_backslash_collapses():
    assert _unquote_shell('"a\\\\b"') == "a\\b"


def test_unquote_shell_backslash_before_dollar_consumed():
    assert _unquote_shell('"a\\$b"') == "a$b"


def test_unquote_shell_backslash_before_backtick_consumed():
    assert _unquote_shell('"a\\`b"') == "a`b"


# ---------------------------------------------------------------------------
# N11 — duplicate live lines in config.sh (audit cleanup)
# ---------------------------------------------------------------------------

def test_update_config_file_values_dedups_live_lines(tmp_path, monkeypatch):
    from gw2_alt_gui.config import update_config_file_values

    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_MAX_CLIENTS="2"\n'
        'export GW2_MAX_CLIENTS="4"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    changed = update_config_file_values({"GW2_MAX_CLIENTS": "5"})
    assert changed == ["GW2_MAX_CLIENTS"]
    lines = [l for l in cfg.read_text().splitlines()
             if "GW2_MAX_CLIENTS" in l and l.strip().startswith("export")]
    assert lines == ['export GW2_MAX_CLIENTS="5"']


def test_update_config_file_values_clear_optional_removes_all_live_lines(
        tmp_path, monkeypatch):
    from gw2_alt_gui.config import SETTINGS_OPTIONS, update_config_file_values

    # GW2_MEMORY_MAX is NOT optional in SETTINGS_OPTIONS (clearing it
    # writes an empty value instead of removing the line), so the
    # clear-removes-all case uses PROTONPATH, which is optional.
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    assert by_name["PROTONPATH"].get("optional") is True
    assert by_name["GW2_MEMORY_MAX"].get("optional") is not True
    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export PROTONPATH="/opt/proton-a"\n'
        'export PROTONPATH="/opt/proton-b"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    changed = update_config_file_values({"PROTONPATH": ""})
    assert changed == ["PROTONPATH"]
    assert "PROTONPATH" not in cfg.read_text()


def test_update_config_file_values_no_change_when_already_equal(
        tmp_path, monkeypatch):
    from gw2_alt_gui.config import update_config_file_values

    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_MAX_CLIENTS="5"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    assert update_config_file_values({"GW2_MAX_CLIENTS": "5"}) == []
    assert cfg.read_text() == (
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_MAX_CLIENTS="5"\n')


# ---------------------------------------------------------------------------
# C5 — CONFIG_DEFAULTS vs SETTINGS_OPTIONS agreement (test only)
# ---------------------------------------------------------------------------

def test_config_defaults_agree_with_settings_options():
    from gw2_alt_gui.config import SETTINGS_OPTIONS

    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    compared = []
    for name, default in CONFIG_DEFAULTS:
        if name not in by_name:
            continue
        compared.append(name)
        opt_default = by_name[name]["default"]
        if by_name[name]["kind"] == "flags":
            # GW2_FLAGS represents its default as a parenthesised flag
            # list ("()") in both lists; compare the flag list inside
            # the parens rather than the raw representation.
            def _flags(s):
                s = s.strip()
                if s.startswith("(") and s.endswith(")"):
                    s = s[1:-1].strip()
                return s.split() if s else []
            assert _flags(_unquote_shell(default)) == _flags(opt_default), name
        else:
            assert _unquote_shell(default) == opt_default, name
    # Every CONFIG_DEFAULTS name that also appears in SETTINGS_OPTIONS
    # was compared; WINE and the WINE_ENV_NAMES options live only in
    # SETTINGS_OPTIONS and are out of scope for this check.
    assert compared == [name for name, _ in CONFIG_DEFAULTS
                        if name in by_name]


# ---------------------------------------------------------------------------
# S11 — Lutris import validation in ensure_config_exists (audit cleanup)
# ---------------------------------------------------------------------------

def _fake_lutris(monkeypatch, tmp_path, script_path):
    """Fake `lutris -l` and `lutris --output-script gw2` via
    config_mod.check_output_cmd, and pretend lutris is installed."""
    def fake_check_output_cmd(args, **kwargs):
        if args[:2] == ["lutris", "-l"]:
            return "1 | Guild Wars 2 | gw2 | wine | /some/path\n"
        if args[:2] == ["lutris", "--output-script"]:
            return f"Wrote script to: '{script_path}'\n"
        raise AssertionError(f"unexpected command: {args}")
    monkeypatch.setattr(config_mod, "check_output_cmd", fake_check_output_cmd)
    monkeypatch.setattr(config_mod.shutil, "which",
                        lambda name: "/usr/bin/lutris")


def test_ensure_config_exists_lutris_import_filters_malicious_lines(
        tmp_path, monkeypatch):
    from gw2_alt_gui.config import ensure_config_exists

    script = tmp_path / "lutris-script.sh"
    script.write_text(
        'export WINEARCH="win64"\n'
        'export WINEESYNC="1"\n'
        'export EVIL="$(rm -rf /)"\n'
        'export EVIL2=`id`\n'
        'export EVIL3="$HOME/x"\n'
        'export EVIL4=unquoted\n'
        'export EVIL5="a"b"\n')
    cfg = tmp_path / "config.sh"
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    monkeypatch.setattr(config_mod.tempfile, "gettempdir",
                        lambda: str(tmp_path))
    _fake_lutris(monkeypatch, tmp_path, script)
    assert ensure_config_exists(ask_yes_no=lambda *a: True) is True
    text = cfg.read_text()
    assert 'export WINEARCH="win64"' in text
    assert 'export WINEESYNC="1"' in text
    for bad in ("EVIL", "EVIL2", "EVIL3", "EVIL4", "EVIL5"):
        assert bad not in text
    assert "rm -rf" not in text
    # The imported script is consumed (deleted) after a good import.
    assert not script.exists()


def test_ensure_config_exists_lutris_script_outside_allowed_roots_refused(
        tmp_path, monkeypatch):
    from gw2_alt_gui.config import ensure_config_exists

    # The script lives under tmp_path, but gettempdir() is faked to a
    # DIFFERENT dir and the script is not under ~/.cache/lutris either,
    # so the path check must refuse it.
    other_tmp = tmp_path / "other-tmp"
    other_tmp.mkdir()
    script_dir = tmp_path / "scripts"
    script_dir.mkdir()
    script = script_dir / "lutris-script.sh"
    script.write_text(
        'export WINEARCH="win64"\n'
        'export DXVK_LOG_LEVEL="info"\n')
    cfg = tmp_path / "config.sh"
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    monkeypatch.setattr(config_mod.tempfile, "gettempdir",
                        lambda: str(other_tmp))
    _fake_lutris(monkeypatch, tmp_path, script)
    # Falls back to a blank template (returns False) and does not copy
    # the script's exports: the Lutris import marker is absent, and
    # the script-only value ("info") never appears — the blank
    # template's own DXVK_LOG_LEVEL="none" is what lands instead.
    assert ensure_config_exists(ask_yes_no=lambda *a: True) is False
    text = cfg.read_text()
    assert "# Environment Variables from Lutris:" not in text
    assert 'export DXVK_LOG_LEVEL="info"' not in text
    assert 'export DXVK_LOG_LEVEL="none"' in text
    # A refused script is NOT deleted.
    assert script.exists()


# ---------------------------------------------------------------------------
# C1 (config side) — load_config Wine env parsing (audit cleanup)
# ---------------------------------------------------------------------------

def test_load_config_wine_env_parsing(tmp_path, monkeypatch):
    from gw2_alt_gui.config import WINE_ENV_NAMES, load_config

    assert len(WINE_ENV_NAMES) == 16
    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export WINEESYNC="1"\n'
        'export WINEDEBUG="fixme-all"\n'
        'export DXVK_LOG_LEVEL="info"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    config = load_config()
    assert config["WINE_ENV"] == {
        "WINEESYNC": "1",
        "WINEDEBUG": "fixme-all",
        "DXVK_LOG_LEVEL": "info",
    }


def test_load_config_wine_env_empty_and_unset_absent(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export WINEDEBUG=""\n'
        'export WINEESYNC="1"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    config = load_config()
    assert config["WINE_ENV"] == {"WINEESYNC": "1"}
    assert "WINEDEBUG" not in config["WINE_ENV"]


def test_load_config_wine_env_dollar_expansion(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export __GL_SHADER_DISK_CACHE_PATH="$GW2_BASE_WINEPREFIX"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    config = load_config()
    assert config["WINE_ENV"]["__GL_SHADER_DISK_CACHE_PATH"] == "/some/prefix"


def test_load_config_wine_env_empty_when_none_set(tmp_path, monkeypatch):
    from gw2_alt_gui.config import load_config

    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    assert load_config()["WINE_ENV"] == {}


# --- new timing + 2FA options (click-logging-timing-2fa) ---

from gw2_alt_gui.config import _parse_offset_frac


def test_new_timing_defaults_in_config_defaults():
    by_name = dict(CONFIG_DEFAULTS)
    assert by_name["GW2_HUNT_POLL_SECS"] == '"2"'
    assert by_name["GW2_LOGIN_GATE_TIMEOUT_SECS"] == '"90"'
    assert by_name["GW2_LOGIN_CLICK_SPACING_SECS"] == '"3"'
    assert by_name["GW2_2FA_DISMISS_DELAY_SECS"] == '"3"'
    assert by_name["GW2_2FA_AUTOPLAY_WAIT_SECS"] == '"5"'
    assert by_name["GW2_LOGIN_FINAL_WAIT_SECS"] == '"10"'
    # Measured from Jerry's full READY screenshot (1204x584).
    assert by_name["GW2_2FA_BUTTON_OFFSET_FRAC"] == '"0.212,0.591"'
    assert by_name["GW2_DISMISS_2FA_PROMPT"] == '"1"'


def _load_config_with(tmp_path, monkeypatch, lines):
    from gw2_alt_gui.config import load_config

    cfg = tmp_path / "config.sh"
    cfg.write_text('export GW2_BASE_WINEPREFIX="/some/prefix"\n' + lines)
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    return load_config()


def test_load_config_new_timing_defaults(tmp_path, monkeypatch):
    config = _load_config_with(tmp_path, monkeypatch, "")
    assert config["GW2_HUNT_POLL_SECS"] == 2
    assert config["GW2_LOGIN_GATE_TIMEOUT_SECS"] == 90
    assert config["GW2_LOGIN_CLICK_SPACING_SECS"] == 3.0
    assert config["GW2_2FA_DISMISS_DELAY_SECS"] == 3
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 10
    assert config["GW2_2FA_BUTTON_OFFSET_FRAC"] == (0.212, 0.591)
    assert config["GW2_DISMISS_2FA_PROMPT"] is True


def test_load_config_new_timing_values(tmp_path, monkeypatch):
    config = _load_config_with(tmp_path, monkeypatch,
        'export GW2_HUNT_POLL_SECS="1.5"\n'
        'export GW2_LOGIN_GATE_TIMEOUT_SECS="120"\n'
        'export GW2_LOGIN_CLICK_SPACING_SECS="1.5"\n'
        'export GW2_2FA_DISMISS_DELAY_SECS="2"\n'
        'export GW2_2FA_AUTOPLAY_WAIT_SECS="7.5"\n'
        'export GW2_LOGIN_FINAL_WAIT_SECS="12"\n'
        'export GW2_2FA_BUTTON_OFFSET_FRAC="0.5,0.75"\n'
        'export GW2_DISMISS_2FA_PROMPT="0"\n')
    assert config["GW2_HUNT_POLL_SECS"] == 1.5
    assert config["GW2_LOGIN_GATE_TIMEOUT_SECS"] == 120
    assert config["GW2_LOGIN_CLICK_SPACING_SECS"] == 1.5
    assert config["GW2_2FA_DISMISS_DELAY_SECS"] == 2
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 7.5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 12
    assert config["GW2_2FA_BUTTON_OFFSET_FRAC"] == (0.5, 0.75)
    assert config["GW2_DISMISS_2FA_PROMPT"] is False


def test_load_config_new_timing_fallbacks(tmp_path, monkeypatch):
    config = _load_config_with(tmp_path, monkeypatch,
        'export GW2_HUNT_POLL_SECS="bogus"\n'
        'export GW2_LOGIN_GATE_TIMEOUT_SECS="-3"\n'
        'export GW2_LOGIN_CLICK_SPACING_SECS="-1"\n'
        'export GW2_2FA_DISMISS_DELAY_SECS="bogus"\n'
        'export GW2_2FA_AUTOPLAY_WAIT_SECS="bogus"\n'
        'export GW2_LOGIN_FINAL_WAIT_SECS="61"\n'
        'export GW2_2FA_BUTTON_OFFSET_FRAC="not-a-pair"\n')
    assert config["GW2_HUNT_POLL_SECS"] == 2
    assert config["GW2_LOGIN_GATE_TIMEOUT_SECS"] == 90
    assert config["GW2_LOGIN_CLICK_SPACING_SECS"] == 3.0
    assert config["GW2_2FA_DISMISS_DELAY_SECS"] == 3
    assert config["GW2_2FA_AUTOPLAY_WAIT_SECS"] == 5
    assert config["GW2_LOGIN_FINAL_WAIT_SECS"] == 10
    # A bogus offset disables the dismiss rather than clicking a guess.
    assert config["GW2_2FA_BUTTON_OFFSET_FRAC"] is None


def test_load_config_hunt_poll_floor(tmp_path, monkeypatch):
    # Below 0.5 s the hunt loop would spin on xdotool.
    config = _load_config_with(tmp_path, monkeypatch,
        'export GW2_HUNT_POLL_SECS="0.1"\n')
    assert config["GW2_HUNT_POLL_SECS"] == 2


def test_parse_offset_frac():
    assert _parse_offset_frac("0.5,0.75") == (0.5, 0.75)
    assert _parse_offset_frac(" 0.1 , 0.9 ") == (0.1, 0.9)
    assert _parse_offset_frac("") is None
    assert _parse_offset_frac(None) is None
    assert _parse_offset_frac("0.5") is None
    assert _parse_offset_frac("0.5,0.75,0.1") is None
    assert _parse_offset_frac("abc,0.5") is None
    # Fractions must be strictly inside (0, 1): edges are not a
    # button centre.
    assert _parse_offset_frac("0,0.5") is None
    assert _parse_offset_frac("1,0.5") is None
    assert _parse_offset_frac("0.5,1.5") is None
    assert _parse_offset_frac("-0.1,0.5") is None


def test_load_config_2fa_delay_range(tmp_path, monkeypatch):
    # The delay must stay inside the login transition's 0-5 s window:
    # above 5 s or below 0 falls back to the 3 s default, while 0
    # itself is a valid (no-wait) value.
    config = _load_config_with(tmp_path, monkeypatch,
        'export GW2_2FA_DISMISS_DELAY_SECS="8"\n')
    assert config["GW2_2FA_DISMISS_DELAY_SECS"] == 3
    config = _load_config_with(tmp_path, monkeypatch,
        'export GW2_2FA_DISMISS_DELAY_SECS="0"\n')
    assert config["GW2_2FA_DISMISS_DELAY_SECS"] == 0
    config = _load_config_with(tmp_path, monkeypatch,
        'export GW2_2FA_DISMISS_DELAY_SECS="5"\n')
    assert config["GW2_2FA_DISMISS_DELAY_SECS"] == 5


def test_refresh_gate_timeout_option_present_and_parsed(
        tmp_path, monkeypatch):
    # Step 4: writable refresh launches gate longer than read-only.
    from gw2_alt_gui.config import SETTINGS_OPTIONS, load_config
    names = [name for name, _ in CONFIG_DEFAULTS]
    assert "GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS" in names
    assert "GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS" in (
        config_mod.CONFIG_TAIL_NAMES)
    assert 'export GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS="600"' in (
        _config_tail_lines())
    by_name = {o["name"]: o for o in SETTINGS_OPTIONS}
    opt = by_name["GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS"]
    assert opt["kind"] == "int"
    assert opt["default"] == "600"
    assert opt["min"] == 1
    assert opt["max"] == 3600
    cfg = tmp_path / "config.sh"
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_LOGIN_GATE_TIMEOUT_SECS="45"\n'
        'export GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS="900"\n')
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg)
    config = load_config()
    assert config["GW2_LOGIN_GATE_TIMEOUT_SECS"] == 45
    assert config["GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS"] == 900
    cfg.write_text(
        'export GW2_BASE_WINEPREFIX="/some/prefix"\n'
        'export GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS="bogus"\n')
    assert load_config()["GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS"] == 600
