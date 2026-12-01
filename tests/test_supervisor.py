"""Game-vs-patcher window check (supervisor.py): the owning process's
cmdline must name the game exe. No display, no game — the cmdline
parsing is fed fake bytes and the verdict is tested with a stubbed
process-exe lookup."""
import os
import re

import gw2_alt_gui.supervisor as sup
from gw2_alt_gui.supervisor import (
    _cmdline_exe_names,
    _is_game_window,
    _window_process_exes,
    _window_search_pattern,
)


def test_cmdline_exe_names_game():
    # Wine runs the Windows exe as an argument, not argv[0]; the exe
    # is a later field, Unix path.
    raw = (b"/usr/bin/wine\0"
           b"/home/vloblo/.cache/gw2alts/alt/pfx/drive_c/Program Files/"
           b"Guild Wars 2/Gw2-64.exe\0-shareArchive\0")
    assert _cmdline_exe_names(raw) == ["Gw2-64.exe"]


def test_cmdline_exe_names_windows_path():
    raw = b"C:\\Program Files\\Guild Wars 2\\Gw2.exe\0"
    assert _cmdline_exe_names(raw) == ["Gw2.exe"]


def test_cmdline_exe_names_none():
    assert _cmdline_exe_names(b"") == []
    # No .exe anywhere: a wineserver-style cmdline.
    assert _cmdline_exe_names(b"/usr/bin/wineserver\0-p\0") == []
    # Bare exe name with no path at all still counts.
    assert _cmdline_exe_names(b"wine\0Gw2-64.exe\0") == ["Gw2-64.exe"]


def test_window_process_exes_current_process():
    # The pytest process names no .exe: readable, empty result.
    assert _window_process_exes(os.getpid()) == []


def test_window_process_exes_unreadable(monkeypatch):
    def _boom(*args, **kwargs):
        raise FileNotFoundError("no such pid")

    monkeypatch.setattr(sup, "open", _boom, raising=False)
    assert _window_process_exes(999999) is None


def test_is_game_window_match(monkeypatch):
    monkeypatch.setattr(sup, "_window_process_exes",
                        lambda pid: ["Gw2-64.exe"])
    assert _is_game_window("12345", "Gw2-64.exe")


def test_is_game_window_case_insensitive(monkeypatch):
    monkeypatch.setattr(sup, "_window_process_exes",
                        lambda pid: ["gw2-64.exe"])
    assert _is_game_window("12345", "Gw2-64.exe")


def test_is_game_window_patcher(monkeypatch):
    # The patcher is a different wine process (Gw2.exe), not the game.
    monkeypatch.setattr(sup, "_window_process_exes",
                        lambda pid: ["Gw2.exe"])
    assert not _is_game_window("12345", "Gw2-64.exe")


def test_is_game_window_unreadable_cmdline(monkeypatch):
    # Unreadable cmdline — or one naming no .exe — never skips the
    # window: skipping a real game window is the failure we just saw;
    # accepting a patcher is cosmetic (a rename plus a failed match).
    monkeypatch.setattr(sup, "_window_process_exes", lambda pid: None)
    assert _is_game_window("12345", "Gw2-64.exe")
    monkeypatch.setattr(sup, "_window_process_exes", lambda pid: [])
    assert _is_game_window("12345", "Gw2-64.exe")


def test_window_search_pattern_matches_unrenamed():
    assert re.search(_window_search_pattern("alt3"), "Guild Wars 2")


def test_window_search_pattern_matches_own_renamed():
    # The hunt renames the window to "Guild Wars 2 - <name>" on first
    # sighting; a retry must find it again under the new name.
    assert re.search(_window_search_pattern("alt3"), "Guild Wars 2 - alt3")


def test_window_search_pattern_rejects_other_accounts():
    pat = _window_search_pattern("alt3")
    assert not re.search(pat, "Guild Wars 2 - alt")
    assert not re.search(pat, "Guild Wars 2 - alt34")
    assert not re.search(pat, "Guild Wars 2 - alt3 - extra")
    assert not re.search(pat, "Guild Wars 2 - alt2")


def test_window_search_pattern_escapes_name():
    # Names are validated to [A-Za-z0-9_-], but the pattern must not
    # treat a regex character in the name as a pattern operator.
    pat = _window_search_pattern("a.b")
    assert re.search(pat, "Guild Wars 2 - a.b")
    assert not re.search(pat, "Guild Wars 2 - aXb")


# --- supervisor_main retry / .err / no-relaunch marker (S13 + C4) ---
#
# Drive supervisor_main with a stubbed launcher and a fake game
# process whose poll() already reports a nonzero exit: the window
# hunt loop breaks on its first check, so no xdotool, window, or
# sleep is ever needed and the run exits promptly.

import subprocess
from pathlib import Path

from gw2_alt_gui.supervisor import supervisor_main


class _FakeProc:
    """Stand-in for the Wine child: already exited with rc."""

    def __init__(self, pid=123456, rc=1, on_poll=None):
        self.pid = pid
        self._rc = rc
        self._on_poll = on_poll

    def poll(self):
        if self._on_poll is not None:
            self._on_poll()
        return self._rc

    def wait(self, timeout=None):
        return self._rc

    def terminate(self):
        pass

    def kill(self):
        pass


class _FakeLauncher:
    """Stand-in for GW2Launcher: setup/cleanup are no-ops, the
    runtime dir is the test tmp dir."""

    def __init__(self, config):
        self.runtime_dir = Path(config["GW2_ALT_RUNTIME_DIR"])
        self.wine_cmd = "wine"
        self.game_exe = "Gw2-64.exe"
        self.flags = []
        self.memory_limit_cmd = []
        self.login_click_retry_secs = 10
        self.auto_click_login = False

    def check_reqs(self):
        pass

    def setup_dirs(self):
        pass

    def setup_account(self, name):
        pass

    def game_env(self, prefix):
        return {}

    def cleanup_account(self, name):
        pass


def _supervisor_config(tmp_path):
    return {
        "GW2_BASE_WINEPREFIX": str(tmp_path / "prefix"),
        "GW2_ALT_RUNTIME_DIR": str(tmp_path),
        "GW2_ALT_DATA_DIR": str(tmp_path / "data"),
        "WINE": "wine",
        "GW2_FLAGS": [],
    }


def _run_supervisor(monkeypatch, tmp_path, name="alt1", on_poll=None):
    """Run supervisor_main against the fakes; return (rc, popen_calls)."""
    popen_calls = []

    def _fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        return _FakeProc(on_poll=on_poll)

    monkeypatch.setattr(sup, "GW2Launcher",
                        lambda config: _FakeLauncher(config))
    monkeypatch.setattr(sup, "popen_cmd", _fake_popen)
    monkeypatch.setattr(sup, "run_cmd", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sup, "check_output_cmd",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, ["xdotool"])))
    rc = supervisor_main(name, _supervisor_config(tmp_path))
    return rc, popen_calls


def test_supervisor_retries_once_then_writes_err(tmp_path, monkeypatch):
    # Both launch attempts exit nonzero (rc 1): supervisor_main
    # retries once, then returns 1 and writes <name>.err.
    rc, popen_calls = _run_supervisor(monkeypatch, tmp_path)
    assert rc == 1
    assert len(popen_calls) == 2
    err = tmp_path / "alt1.err"
    assert err.exists()
    assert "Game exited with code 1" in err.read_text()


def test_supervisor_no_relaunch_marker_suppresses_retry(
        tmp_path, monkeypatch):
    # C4: a .no-relaunch marker appearing after the first attempt's
    # nonzero exit (here: created by the fake proc's first poll, i.e.
    # between launch and the exit check) suppresses the relaunch —
    # the game is launched exactly once. The marker is created only
    # on the first poll: cleanup() polls the proc again in its
    # finally, and must not recreate it.
    name = "alt1"
    marker = tmp_path / f"{name}.no-relaunch"
    created = []

    def _on_poll():
        if not created:
            created.append(True)
            marker.write_text("")

    rc, popen_calls = _run_supervisor(
        monkeypatch, tmp_path, name=name, on_poll=_on_poll)
    assert rc == 1
    assert len(popen_calls) == 1
    assert created == [True]
    # The supervisor consumes the marker when it sees it.
    assert not marker.exists()
    err = tmp_path / "alt1.err"
    assert err.exists()
    assert "Game exited with code 1" in err.read_text()
