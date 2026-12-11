"""GW2Launcher config parsing: the Run path passes launch_delay straight
to the queue, so this value is the only place the delay is set."""
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

import gw2_alt_gui.config as config_mod
import gw2_alt_gui.launcher as launcher_mod
from gw2_alt_gui.config import load_settings, save_settings
from gw2_alt_gui.launcher import GW2Launcher, get_game_exe
from gw2_alt_gui.placement import get_window_placement, set_window_placement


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


def _launcher(tmp_path, **overrides):
    """GW2Launcher pointed at fresh tmp runtime/data dirs (created)."""
    launcher = GW2Launcher(_config(
        GW2_ALT_RUNTIME_DIR=str(tmp_path / "runtime"),
        GW2_ALT_DATA_DIR=str(tmp_path / "data"),
        **overrides,
    ))
    (tmp_path / "runtime").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return launcher


def _spawn_supervisor_like_proc():
    """A live process whose cmdline passes _pid_is_game_or_supervisor:
    it contains both "--supervisor" and "gw2_alt_gui" (as extra args to
    `python -c`, so the sleep actually runs). NOTE: the argv form in the
    original brief — [sys.executable, "gw2-alt-gui", "--supervisor",
    "-c", ...] — does NOT work: python would try to open "gw2-alt-gui"
    as a script file and exit immediately."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)",
         "--supervisor", "gw2_alt_gui"],
        executable=sys.executable,
    )


def test_launch_delay_from_config():
    # Regression: the Launch-panel Delay field is gone, so Run uses this
    # value and nothing else — it must track GW2_LAUNCH_DELAY.
    assert GW2Launcher(_config(GW2_LAUNCH_DELAY=2.5)).launch_delay == 2.5


def test_launch_delay_default_and_clamp():
    assert GW2Launcher(_config()).launch_delay == 5.0
    assert GW2Launcher(_config(GW2_LAUNCH_DELAY=-3)).launch_delay == 0.0
    assert GW2Launcher(_config(GW2_LAUNCH_DELAY="bogus")).launch_delay == 5.0


def test_sequence_wait_secs_from_config():
    assert GW2Launcher(_config()).two_fa_autoplay_wait_secs == 5
    assert GW2Launcher(_config()).login_final_wait_secs == 10
    assert GW2Launcher(
        _config(GW2_2FA_AUTOPLAY_WAIT_SECS=7.5)).two_fa_autoplay_wait_secs == 7.5
    assert GW2Launcher(
        _config(GW2_LOGIN_FINAL_WAIT_SECS=12)).login_final_wait_secs == 12
    assert GW2Launcher(
        _config(GW2_2FA_AUTOPLAY_WAIT_SECS="bogus")).two_fa_autoplay_wait_secs == 5
    assert GW2Launcher(
        _config(GW2_2FA_AUTOPLAY_WAIT_SECS=61)).two_fa_autoplay_wait_secs == 5
    assert GW2Launcher(
        _config(GW2_2FA_AUTOPLAY_WAIT_SECS=-1)).two_fa_autoplay_wait_secs == 5
    assert GW2Launcher(
        _config(GW2_LOGIN_FINAL_WAIT_SECS="bogus")).login_final_wait_secs == 10
    assert GW2Launcher(
        _config(GW2_LOGIN_FINAL_WAIT_SECS=61)).login_final_wait_secs == 10
    assert GW2Launcher(
        _config(GW2_LOGIN_FINAL_WAIT_SECS=-1)).login_final_wait_secs == 10


# --- C1: game_env -----------------------------------------------------

def test_game_env_filters_empty_wine_env_and_prefix_wins():
    launcher = GW2Launcher(_config(WINE_ENV={
        "WINEESYNC": "1", "WINEDEBUG": "", "WINEPREFIX": "/other/prefix",
    }))
    # Empty values are dropped from wine_env at construction.
    assert launcher.wine_env == {"WINEESYNC": "1", "WINEPREFIX": "/other/prefix"}
    env = launcher.game_env("/some/prefix")
    assert env["WINEESYNC"] == "1"
    # WINEPREFIX in wine_env must not override the passed prefix.
    assert env["WINEPREFIX"] == "/some/prefix"
    assert "WINEDEBUG" not in env


def test_game_env_without_wine_env_injects_nothing(monkeypatch):
    for var in ("WINEESYNC", "WINEDEBUG", "WINEFSYNC"):
        monkeypatch.delenv(var, raising=False)
    launcher = GW2Launcher(_config())
    assert launcher.wine_env == {}
    env = launcher.game_env("/some/prefix")
    assert env["WINEPREFIX"] == "/some/prefix"
    for var in ("WINEESYNC", "WINEDEBUG", "WINEFSYNC"):
        assert var not in env


# --- S2: kill/close stale pids ----------------------------------------

def test_kill_account_stale_dead_pid_removes_pid_file(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    calls = []
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        lambda *a, **k: calls.append((a, k)))
    (launcher.runtime_dir / "acct.pid").write_text("999999")
    launcher.kill_account("acct")  # no signal sent; returns without error
    assert not (launcher.runtime_dir / "acct.pid").exists()
    # kill_account always runs wineserver -k, even for a stale pid.
    assert any(c[0][0] == ["wineserver", "-k"] for c in calls)


def test_kill_account_live_unrelated_pid_not_signalled(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    monkeypatch.setattr(launcher_mod, "run_cmd", lambda *a, **k: None)
    # The pytest process itself: live, but its cmdline names no game.
    (launcher.runtime_dir / "acct.pid").write_text(str(os.getpid()))
    launcher.kill_account("acct")
    os.kill(os.getpid(), 0)  # still alive afterwards
    assert not (launcher.runtime_dir / "acct.pid").exists()


def test_close_account_stale_dead_pid_removes_file_no_windowquit(
        tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    out_calls = []
    run_calls = []

    def fake_check_output(*args, **kwargs):
        out_calls.append((args, kwargs))
        return "12345"

    monkeypatch.setattr(launcher_mod, "check_output_cmd", fake_check_output)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        lambda *a, **k: run_calls.append((a, k)))
    (launcher.runtime_dir / "acct.pid").write_text("999999")
    launcher.close_account("acct")
    assert not (launcher.runtime_dir / "acct.pid").exists()
    assert out_calls == []  # no xdotool search issued
    assert run_calls == []  # no windowquit issued


def test_close_account_live_unrelated_pid_no_windowquit(
        tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    out_calls = []
    run_calls = []

    def fake_check_output(*args, **kwargs):
        out_calls.append((args, kwargs))
        return "12345"

    monkeypatch.setattr(launcher_mod, "check_output_cmd", fake_check_output)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        lambda *a, **k: run_calls.append((a, k)))
    (launcher.runtime_dir / "acct.pid").write_text(str(os.getpid()))
    launcher.close_account("acct")
    os.kill(os.getpid(), 0)  # still alive afterwards
    assert not (launcher.runtime_dir / "acct.pid").exists()
    assert out_calls == []
    assert run_calls == []


# --- S2/C4: kill/close validated pids ---------------------------------

def test_kill_account_validated_pid_writes_marker_kills_and_wineserver(
        tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    calls = []
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        lambda *a, **k: calls.append((a, k)))
    proc = _spawn_supervisor_like_proc()
    try:
        assert proc.poll() is None
        (launcher.runtime_dir / "acct.pid").write_text(str(proc.pid))
        launcher.kill_account("acct")
        # (a) no-relaunch marker written before the kill.
        assert (launcher.runtime_dir / "acct.no-relaunch").exists()
        # (b) the child is dead.
        proc.wait(timeout=5)
        assert proc.poll() is not None
        # (c) wineserver -k was still invoked, with this account's prefix.
        wineserver = [c for c in calls if c[0][0] == ["wineserver", "-k"]]
        assert wineserver
        assert wineserver[0][1]["env"]["WINEPREFIX"] == str(
            launcher.runtime_dir / "acct")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_close_account_validated_pid_windowquits_and_keeps_pid_file(
        tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    out_calls = []
    run_calls = []

    def fake_check_output(*args, **kwargs):
        out_calls.append((args, kwargs))
        return "12345"

    monkeypatch.setattr(launcher_mod, "check_output_cmd", fake_check_output)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        lambda *a, **k: run_calls.append((a, k)))
    proc = _spawn_supervisor_like_proc()
    try:
        assert proc.poll() is None
        (launcher.runtime_dir / "acct.pid").write_text(str(proc.pid))
        launcher.close_account("acct")
        assert out_calls
        assert out_calls[0][0][0] == [
            "xdotool", "search", "--onlyvisible", "--pid", str(proc.pid)]
        assert ["xdotool", "windowquit", "12345"] in [
            c[0][0] for c in run_calls]
        # Close does not kill: the pid file stays.
        assert (launcher.runtime_dir / "acct.pid").exists()
        assert proc.poll() is None
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


# --- S6: _restore_exclusive_files --------------------------------------

def _exclusive_files(tmp_path):
    d = tmp_path / "excl"
    d.mkdir()
    paths = {
        "local_dat": d / "Local.dat",
        "dat_bak": d / "Local.dat.bak",
        "account_dat": d / "acct.dat",
        "gfx_xml": d / "GFXSettings.Gw2-64.exe.xml",
        "gfx_bak": d / "GFXSettings.Gw2-64.exe.xml.bak",
        "account_gfx": d / "acct.xml",
    }
    paths["local_dat"].write_text("fresh-dat")
    paths["dat_bak"].write_text("old-dat")
    paths["gfx_xml"].write_text("fresh-gfx")
    paths["gfx_bak"].write_text("old-gfx")
    return paths


def test_restore_exclusive_files_happy_path(tmp_path):
    launcher = _launcher(tmp_path)
    p = _exclusive_files(tmp_path)
    launcher._restore_exclusive_files(
        p["local_dat"], p["dat_bak"], p["account_dat"],
        p["gfx_xml"], p["gfx_bak"], p["account_gfx"])
    # Fresh files saved into the account files; backups moved back.
    assert p["account_dat"].read_text() == "fresh-dat"
    assert p["local_dat"].read_text() == "old-dat"
    assert p["account_gfx"].read_text() == "fresh-gfx"
    assert p["gfx_xml"].read_text() == "old-gfx"
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()


def test_restore_exclusive_files_save_failure_leaves_fresh_and_backup(
        tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    p = _exclusive_files(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    # launcher.py does `import shutil`, so this patches shutil.move in
    # the launcher module namespace (same module object; reverted by
    # monkeypatch). Raising on every call: neither save succeeds, so
    # neither backup may be restored over the fresh file.
    monkeypatch.setattr(launcher_mod.shutil, "move", boom)
    launcher._restore_exclusive_files(
        p["local_dat"], p["dat_bak"], p["account_dat"],
        p["gfx_xml"], p["gfx_bak"], p["account_gfx"])
    assert p["local_dat"].read_text() == "fresh-dat"
    assert p["dat_bak"].read_text() == "old-dat"
    assert not p["account_dat"].exists()
    assert p["gfx_xml"].read_text() == "fresh-gfx"
    assert p["gfx_bak"].read_text() == "old-gfx"
    assert not p["account_gfx"].exists()


# --- S6b: -image runs preserve the account login -----------------------

def _exclusive_run_setup(tmp_path, monkeypatch):
    """Launcher on a tmp base prefix with a configured account, plus
    the paths the fake game mutates. The base prefix holds its own
    Local.dat / GFX (backed up to .bak during the run); the account
    files hold the saved login/settings."""
    prefix = tmp_path / "prefix"
    appdata = (prefix / "drive_c/users/testuser/AppData/Roaming"
               / "Guild Wars 2")
    (prefix / "drive_c/Program Files/Guild Wars 2").mkdir(parents=True)
    (prefix / "drive_c/Program Files/Guild Wars 2/Gw2-64.exe").write_text("")
    appdata.mkdir(parents=True)
    launcher = _launcher(tmp_path, GW2_BASE_WINEPREFIX=str(prefix))
    monkeypatch.setattr(launcher_mod, "current_username",
                        lambda: "testuser")
    paths = {
        "local_dat": appdata / "Local.dat",
        "dat_bak": appdata / "Local.dat.bak",
        "gfx_xml": appdata / launcher.gfx_file,
        "gfx_bak": appdata / (launcher.gfx_file + ".bak"),
        "account_dat": launcher.data_dir / "acct.dat",
        "account_gfx": launcher.data_dir / "acct.xml",
    }
    paths["local_dat"].write_text("base-dat")
    paths["gfx_xml"].write_text("base-gfx")
    paths["account_dat"].write_text("saved-login")
    paths["account_gfx"].write_text("saved-gfx")
    return launcher, paths


def _fake_game(paths, behaviour, exit_codes=(0,)):
    """run_cmd stand-in that mutates the staged files the way the
    real game would, then reports the given exit codes in order
    (extra calls report 0). Behaviours: "rewrite" (the -image updater
    leaves a credential-less Local.dat/GFX), "delete" (it removes
    them), "login" (a Configure login writes fresh credentials)."""
    calls = {"n": 0}

    def fake(cmd, **kwargs):
        n = calls["n"]
        calls["n"] += 1
        if behaviour == "rewrite":
            paths["local_dat"].write_text("scrubbed-dat")
            paths["gfx_xml"].write_text("scrubbed-gfx")
        elif behaviour == "delete":
            paths["local_dat"].unlink(missing_ok=True)
            paths["gfx_xml"].unlink(missing_ok=True)
        elif behaviour == "login":
            paths["local_dat"].write_text("fresh-login")
            paths["gfx_xml"].write_text("fresh-gfx")
        code = exit_codes[n] if n < len(exit_codes) else 0
        return SimpleNamespace(returncode=code)

    return fake


def _assert_account_preserved_and_base_restored(p):
    assert p["account_dat"].read_text() == "saved-login"
    assert p["account_gfx"].read_text() == "saved-gfx"
    assert p["local_dat"].read_text() == "base-dat"
    assert p["gfx_xml"].read_text() == "base-gfx"
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()


def test_update_image_rewrite_preserves_account_login(tmp_path, monkeypatch):
    # Regression: the -image updater rewrites the staged Local.dat
    # without credentials; the old restore moved that scrubbed file
    # over the account's good .dat, wiping the saved login.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_exclusive("acct", ["-image"])
    _assert_account_preserved_and_base_restored(p)


def test_update_image_delete_preserves_account_login(tmp_path, monkeypatch):
    # Same, but the updater deletes the staged files — and the first
    # run exits nonzero, so the retry runs too.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        _fake_game(p, "delete", exit_codes=(1, 0)))
    launcher.run_exclusive("acct", ["-image"])
    _assert_account_preserved_and_base_restored(p)


def test_configure_run_still_saves_fresh_login(tmp_path, monkeypatch):
    # The Configure path is unchanged: a fresh login written by the
    # game is still saved back over the account files.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "login"))
    launcher.run_exclusive("acct", [])
    assert p["account_dat"].read_text() == "fresh-login"
    assert p["account_gfx"].read_text() == "fresh-gfx"
    assert p["local_dat"].read_text() == "base-dat"
    assert p["gfx_xml"].read_text() == "base-gfx"
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()


def test_update_image_syncs_preserved_login_to_overlay(tmp_path, monkeypatch):
    # The post-run "Sync to runtime" copy must carry the preserved
    # account files into the overlay, not the scrubbed staged ones.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    overlay_appdata = (launcher.runtime_dir / "acct/drive_c/users/testuser"
                       / "AppData/Roaming/Guild Wars 2")
    overlay_appdata.mkdir(parents=True)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_exclusive("acct", ["-image"])
    assert (overlay_appdata / "Local.dat").read_text() == "saved-login"
    assert (overlay_appdata / launcher.gfx_file).read_text() == "saved-gfx"


# --- S6c: update drops shadowed game files ----------------------------

def _upper_game_dir(launcher, name):
    """A simulated overlay upper dir for `name`: shadowed game files
    in the game dir, per-account Local.dat / GFX in the AppData
    subtree (which the drop must never touch)."""
    game_dir = (launcher.runtime_dir / f"upper-{name}"
                / "drive_c/Program Files/Guild Wars 2")
    game_dir.mkdir(parents=True)
    (game_dir / "Gw2.dat").write_text("stale-dat")
    (game_dir / "Gw2-64.exe").write_text("stale-exe")
    (game_dir / "bin").mkdir()
    (game_dir / "bin" / "old.dll").write_text("stale-bin")
    (game_dir / "bin64").mkdir()
    (game_dir / "bin64" / "old64.dll").write_text("stale-bin64")
    appdata = (launcher.runtime_dir / f"upper-{name}"
               / "drive_c/users/testuser/AppData/Roaming/Guild Wars 2")
    appdata.mkdir(parents=True)
    (appdata / "Local.dat").write_text("account-login")
    (appdata / launcher.gfx_file).write_text("account-gfx")
    return game_dir, appdata


def test_drop_shadowed_game_files_removes_game_files_keeps_account_state(
        tmp_path):
    # An in-overlay patch copies the game files up into the upper
    # dir, where they shadow the base prefix forever — a later base
    # -image update is then invisible to that account. The drop
    # removes the game files and leaves the account state alone.
    launcher = _launcher(tmp_path)
    game_dir, appdata = _upper_game_dir(launcher, "acct")
    removed = launcher.drop_shadowed_game_files("acct")
    assert sorted(removed) == ["Gw2-64.exe", "Gw2.dat", "bin", "bin64"]
    assert not (game_dir / "Gw2.dat").exists()
    assert not (game_dir / "Gw2-64.exe").exists()
    assert not (game_dir / "bin").exists()
    assert not (game_dir / "bin64").exists()
    assert (appdata / "Local.dat").read_text() == "account-login"
    assert (appdata / launcher.gfx_file).read_text() == "account-gfx"


def test_drop_shadowed_game_files_no_upper_is_noop(tmp_path):
    launcher = _launcher(tmp_path)
    assert launcher.drop_shadowed_game_files("acct") == []


def test_drop_shadowed_game_files_skips_mounted_account(
        tmp_path, monkeypatch):
    # Mounted (or running): the upper dir is live — removing files
    # from under the running game is refused, and the drop reports
    # the skip instead of a removal list.
    launcher = _launcher(tmp_path)
    game_dir, _appdata = _upper_game_dir(launcher, "acct")
    monkeypatch.setattr(launcher_mod, "is_mounted", lambda *a, **k: True)
    assert launcher.drop_shadowed_game_files("acct") is None
    assert (game_dir / "Gw2.dat").exists()
    assert (game_dir / "Gw2-64.exe").exists()
    assert (game_dir / "bin" / "old.dll").exists()


# --- S6d: a failed -image run surfaces instead of passing silently ---

def test_update_image_double_failure_raises(tmp_path, monkeypatch):
    # Both -image runs exit nonzero: the run raises (after the
    # restore — the account files are still preserved), instead of
    # returning normally while the GUI prints "Batch update
    # completed."
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        _fake_game(p, "rewrite", exit_codes=(1, 1)))
    with pytest.raises(Exception, match="failed with exit code 1"):
        launcher.run_exclusive("acct", ["-image"])
    _assert_account_preserved_and_base_restored(p)


def test_configure_double_failure_does_not_raise(tmp_path, monkeypatch):
    # The raise is -image-only: a Configure run whose game exits
    # nonzero twice keeps the old return-normally behaviour (the
    # exit is the user closing the game, not an update failure).
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        _fake_game(p, "login", exit_codes=(1, 1)))
    launcher.run_exclusive("acct", [])
    assert p["account_dat"].read_text() == "fresh-login"


# --- S6e: update runs write their own log file ------------------------

def test_update_writes_own_log_file(tmp_path, monkeypatch):
    # The supervisor truncates <name>.log on every launch, so an
    # updater's record written there would be destroyed by the next
    # launch — -image runs write <name>.update.log instead.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_exclusive("acct", ["-image"])
    assert (launcher.runtime_dir / "acct.update.log").exists()
    assert not (launcher.runtime_dir / "acct.log").exists()


def test_configure_writes_normal_log_file(tmp_path, monkeypatch):
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "login"))
    launcher.run_exclusive("acct", [])
    assert (launcher.runtime_dir / "acct.log").exists()
    assert not (launcher.runtime_dir / "acct.update.log").exists()


# --- N3: get_game_exe ---------------------------------------------------

def test_get_game_exe_prefers_exact_gw2_exe(tmp_path):
    gw2_dir = tmp_path / "drive_c/Program Files/Guild Wars 2"
    gw2_dir.mkdir(parents=True)
    (gw2_dir / "Foo-64.exe").write_text("")
    (gw2_dir / "Gw2-64.exe").write_text("")
    # NOTE: get_game_exe takes a wine-prefix dir and returns the bare
    # exe NAME ("Gw2-64.exe"), not a path — the brief's "returns the
    # Gw2-64.exe path" is inaccurate (launcher.py get_game_exe).
    assert get_game_exe(tmp_path) == "Gw2-64.exe"


def test_get_game_exe_falls_back_to_other_64_exe(tmp_path):
    gw2_dir = tmp_path / "drive_c/Program Files/Guild Wars 2"
    gw2_dir.mkdir(parents=True)
    (gw2_dir / "Foo-64.exe").write_text("")
    assert get_game_exe(tmp_path) == "Foo-64.exe"


# --- N6: setup_dirs missing prefix --------------------------------------

def test_setup_dirs_missing_prefix_raises(tmp_path):
    launcher = GW2Launcher(_config(
        GW2_BASE_WINEPREFIX="/nonexistent/prefix-xyz",
        GW2_ALT_RUNTIME_DIR=str(tmp_path / "runtime"),
        GW2_ALT_DATA_DIR=str(tmp_path / "data")))
    with pytest.raises(Exception, match="Wine prefix not found"):
        launcher.setup_dirs()


# --- N7: rename/delete window placement ---------------------------------

def test_rename_account_moves_window_placement(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "SETTINGS_FILE",
                        tmp_path / "settings.json")
    launcher = _launcher(tmp_path)
    settings = load_settings()
    set_window_placement(settings, "old",
                         {"x": 10, "y": 20, "width": 800, "height": 600})
    save_settings(settings)
    (launcher.data_dir / "old.dat").write_text("dat")
    launcher.rename_account("old", "new")
    settings = load_settings()
    assert get_window_placement(settings, "new") == {
        "x": 10, "y": 20, "width": 800, "height": 600}
    assert get_window_placement(settings, "old") is None
    assert (launcher.data_dir / "new.dat").exists()
    assert not (launcher.data_dir / "old.dat").exists()


def test_delete_account_removes_placement_and_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "SETTINGS_FILE",
                        tmp_path / "settings.json")
    launcher = _launcher(tmp_path)
    settings = load_settings()
    set_window_placement(settings, "del",
                         {"x": 1, "y": 2, "width": 3, "height": 4})
    save_settings(settings)
    (launcher.runtime_dir / "del.log").write_text("")
    (launcher.runtime_dir / "del.update.log").write_text("")
    (launcher.runtime_dir / "del.err").write_text("")
    launcher.delete_account("del")
    assert get_window_placement(load_settings(), "del") is None
    assert not (launcher.runtime_dir / "del.log").exists()
    assert not (launcher.runtime_dir / "del.update.log").exists()
    assert not (launcher.runtime_dir / "del.err").exists()


# --- N9: setup_account ---------------------------------------------------

def _stub_mount(monkeypatch):
    """Stub the fuse-overlayfs mount: record check_call_cmd, is_mounted True."""
    calls = []
    monkeypatch.setattr(launcher_mod, "check_call_cmd",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(launcher_mod, "is_mounted", lambda *a, **k: True)
    return calls


def _prep_setup_account(launcher):
    """Prerequisites setup_account needs before the mount: a template
    upper dir in the data dir and the template GFX file. (Without a
    template upper dir, an upper-as-file would hit upper.mkdir() and
    fail instead of the unlink path; without the template GFX file,
    setup_account raises after the mount.)"""
    template_upper = launcher.data_dir / "upper"
    template_upper.mkdir(parents=True, exist_ok=True)
    (template_upper / "seed.txt").write_text("seed")
    (launcher.data_dir / launcher.gfx_file).write_text("<gfx/>")


def test_setup_account_upper_as_file_replaced_by_dir(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    _prep_setup_account(launcher)
    calls = _stub_mount(monkeypatch)
    upper = launcher.runtime_dir / "upper-acct"
    upper.write_text("not a dir")
    launcher.setup_account("acct")
    assert upper.is_dir()
    assert any(c[0][0][0] == "fuse-overlayfs" for c in calls)


def test_setup_account_addons_symlink_preserved(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    _prep_setup_account(launcher)
    _stub_mount(monkeypatch)
    addons = launcher.data_dir / "_addons"
    addons.mkdir()
    (addons / "target.txt").write_text("shared")
    os.symlink("target.txt", addons / "link.txt")
    launcher.setup_account("acct")
    dest = (launcher.runtime_dir / "acct"
            / "drive_c/Program Files/Guild Wars 2/addons" / "link.txt")
    assert os.path.islink(dest)


def test_setup_account_staging_failure_cleans_up(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    _prep_setup_account(launcher)
    _stub_mount(monkeypatch)

    def boom(*args, **kwargs):
        raise RuntimeError("copytree boom")

    # setup_account copies the template upper with shutil.copytree;
    # failing it must raise and remove the staged dirs.
    monkeypatch.setattr(launcher_mod.shutil, "copytree", boom)
    with pytest.raises(RuntimeError, match="copytree boom"):
        launcher.setup_account("acct")
    for d in ("acct", "upper-acct", "work-acct"):
        assert not (launcher.runtime_dir / d).exists()


# --- per-account TMP isolation (item 5) -------------------------------

def test_game_env_points_tmp_at_the_account_prefix(
        tmp_path, monkeypatch):
    # The ambient TMP (typically /tmp, shared by every client) must
    # not leak into the game: TMP/TEMP point at the Temp folder
    # inside this account's prefix, which the overlay makes
    # per-account.
    monkeypatch.setenv("TMP", "/tmp")
    monkeypatch.setenv("TEMP", "/tmp")
    launcher = _launcher(tmp_path)
    env = launcher.game_env(str(tmp_path / "runtime" / "alt1"))
    from gw2_alt_gui.safety import current_username
    expected = f"C:\\users\\{current_username()}\\Temp"
    assert env["TMP"] == expected
    assert env["TEMP"] == expected


def test_game_env_tmp_without_ambient_tmp(tmp_path, monkeypatch):
    # Even with no ambient TMP at all, the game gets an explicit
    # in-prefix TEMP (Wine would default here anyway; explicit is
    # immune to whatever the launcher was started with).
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.delenv("TEMP", raising=False)
    launcher = _launcher(tmp_path)
    env = launcher.game_env(str(tmp_path / "runtime" / "alt1"))
    assert env["TMP"].startswith("C:\\users\\")
    assert env["TMP"].endswith("\\Temp")
    assert env["TEMP"] == env["TMP"]


# --- configurable timings (click-logging-timing-2fa) ---

def test_timing_attrs_defaults():
    launcher = GW2Launcher(_config())
    assert launcher.hunt_poll_secs == 2
    assert launcher.login_gate_timeout_secs == 90
    assert launcher.login_click_spacing_secs == 3.0
    assert launcher.two_fa_dismiss_delay_secs == 3
    assert launcher.two_fa_autoplay_wait_secs == 5
    assert launcher.login_final_wait_secs == 10
    assert launcher.two_fa_button_offset_frac == (0.212, 0.591)
    assert launcher.dismiss_2fa_prompt is True


def test_timing_attrs_from_config():
    launcher = GW2Launcher(_config(
        GW2_HUNT_POLL_SECS=1.5,
        GW2_LOGIN_GATE_TIMEOUT_SECS=120,
        GW2_LOGIN_CLICK_SPACING_SECS=1.5,
        GW2_2FA_DISMISS_DELAY_SECS=2,
        GW2_2FA_AUTOPLAY_WAIT_SECS=7.5,
        GW2_LOGIN_FINAL_WAIT_SECS=12,
        GW2_2FA_BUTTON_OFFSET_FRAC="0.5,0.75",
        GW2_DISMISS_2FA_PROMPT="0",
    ))
    assert launcher.hunt_poll_secs == 1.5
    assert launcher.login_gate_timeout_secs == 120
    assert launcher.login_click_spacing_secs == 1.5
    assert launcher.two_fa_dismiss_delay_secs == 2
    assert launcher.two_fa_autoplay_wait_secs == 7.5
    assert launcher.login_final_wait_secs == 12
    assert launcher.two_fa_button_offset_frac == (0.5, 0.75)
    assert launcher.dismiss_2fa_prompt is False


def test_timing_attrs_fallbacks():
    launcher = GW2Launcher(_config(
        GW2_HUNT_POLL_SECS="bogus",
        GW2_LOGIN_GATE_TIMEOUT_SECS=-3,
        GW2_LOGIN_CLICK_SPACING_SECS=-1,
        GW2_2FA_DISMISS_DELAY_SECS="bogus",
        GW2_2FA_AUTOPLAY_WAIT_SECS="bogus",
        GW2_LOGIN_FINAL_WAIT_SECS=61,
        GW2_2FA_BUTTON_OFFSET_FRAC="not-a-pair",
    ))
    assert launcher.hunt_poll_secs == 2
    assert launcher.login_gate_timeout_secs == 90
    assert launcher.login_click_spacing_secs == 3.0
    assert launcher.two_fa_dismiss_delay_secs == 3
    assert launcher.two_fa_autoplay_wait_secs == 5
    assert launcher.login_final_wait_secs == 10
    assert launcher.two_fa_button_offset_frac is None


def test_2fa_delay_range_clamped():
    # Above the 5 s transition window falls back to 3 s; 0 is valid.
    assert GW2Launcher(
        _config(GW2_2FA_DISMISS_DELAY_SECS=8)).two_fa_dismiss_delay_secs == 3
    assert GW2Launcher(
        _config(GW2_2FA_DISMISS_DELAY_SECS=0)).two_fa_dismiss_delay_secs == 0
    assert GW2Launcher(
        _config(GW2_2FA_DISMISS_DELAY_SECS=-1)).two_fa_dismiss_delay_secs == 3
