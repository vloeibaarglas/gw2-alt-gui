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
