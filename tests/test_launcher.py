"""GW2Launcher config parsing: the Run path passes launch_delay straight
to the queue, so this value is the only place the delay is set."""
from gw2_alt_gui.launcher import GW2Launcher


def _config(**overrides):
    config = {
        "GW2_BASE_WINEPREFIX": "/nonexistent/prefix",
        "GW2_ALT_RUNTIME_DIR": "/tmp/gw2alts-runtime",
        "GW2_ALT_DATA_DIR": "/tmp/gw2alts-data",
        "WINE": "wine",
        "GW2_FLAGS": [],
    }
    config.update(overrides)
    return config


def test_launch_delay_from_config():
    # Regression: the Launch-panel Delay field is gone, so Run uses this
    # value and nothing else — it must track GW2_LAUNCH_DELAY.
    assert GW2Launcher(_config(GW2_LAUNCH_DELAY=2.5)).launch_delay == 2.5


def test_launch_delay_default_and_clamp():
    assert GW2Launcher(_config()).launch_delay == 5.0
    assert GW2Launcher(_config(GW2_LAUNCH_DELAY=-3)).launch_delay == 0.0
    assert GW2Launcher(_config(GW2_LAUNCH_DELAY="bogus")).launch_delay == 5.0


def test_login_click_retry_secs_from_config():
    assert GW2Launcher(_config()).login_click_retry_secs == 10
    assert GW2Launcher(
        _config(GW2_LOGIN_CLICK_RETRY_SECS=5)).login_click_retry_secs == 5
    assert GW2Launcher(
        _config(GW2_LOGIN_CLICK_RETRY_SECS="bogus")).login_click_retry_secs == 10
    assert GW2Launcher(
        _config(GW2_LOGIN_CLICK_RETRY_SECS=0)).login_click_retry_secs == 10
    assert GW2Launcher(
        _config(GW2_LOGIN_CLICK_RETRY_SECS=-3)).login_click_retry_secs == 10
