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


# --- Configure restore helpers --------------------------------------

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


def test_restore_configure_files_happy_path(tmp_path):
    launcher = _launcher(tmp_path)
    p = _exclusive_files(tmp_path)
    launcher._restore_configure_files(
        p["local_dat"], p["dat_bak"], p["account_dat"],
        p["gfx_xml"], p["gfx_bak"], p["account_gfx"])
    # Fresh files saved into the account files; backups moved back.
    assert p["account_dat"].read_text() == "fresh-dat"
    assert p["local_dat"].read_text() == "old-dat"
    assert p["account_gfx"].read_text() == "fresh-gfx"
    assert p["gfx_xml"].read_text() == "old-gfx"
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()


def test_restore_configure_files_save_failure_leaves_fresh_and_backup(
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
    launcher._restore_configure_files(
        p["local_dat"], p["dat_bak"], p["account_dat"],
        p["gfx_xml"], p["gfx_bak"], p["account_gfx"])
    assert p["local_dat"].read_text() == "fresh-dat"
    assert p["dat_bak"].read_text() == "old-dat"
    assert not p["account_dat"].exists()
    assert p["gfx_xml"].read_text() == "fresh-gfx"
    assert p["gfx_bak"].read_text() == "old-gfx"
    assert not p["account_gfx"].exists()


# --- single -image run preserves account + base logins -----------------------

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
    launcher.run_update_image_locked()
    _assert_account_preserved_and_base_restored(p)


def test_update_image_delete_preserves_account_login(tmp_path, monkeypatch):
    # Same, but the updater deletes the staged files — and the first
    # run exits nonzero, so the retry runs too.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        _fake_game(p, "delete", exit_codes=(1, 0)))
    launcher.run_update_image_locked()
    _assert_account_preserved_and_base_restored(p)


def test_configure_run_still_saves_fresh_login(tmp_path, monkeypatch):
    # The Configure path is unchanged: a fresh login written by the
    # game is still saved back over the account files.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "login"))
    launcher.run_configure("acct", [])
    assert p["account_dat"].read_text() == "fresh-login"
    assert p["account_gfx"].read_text() == "fresh-gfx"
    assert p["local_dat"].read_text() == "base-dat"
    assert p["gfx_xml"].read_text() == "base-gfx"
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()


def test_update_image_never_stages_or_syncs_account_files(
        tmp_path, monkeypatch):
    # The single account-independent -image run stages nothing and
    # syncs nothing: account backup, rotation, and sidecar are
    # byte-identical afterwards, an existing overlay copy is not
    # overwritten from the backup, and the base main login is
    # restored exactly.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    overlay_appdata = (launcher.runtime_dir / "acct/drive_c/users/testuser"
                       / "AppData/Roaming/Guild Wars 2")
    overlay_appdata.mkdir(parents=True)
    (overlay_appdata / "Local.dat").write_text("overlay-login")
    (launcher.data_dir / "acct.dat.bak").write_text("previous-login")
    (launcher.data_dir / "acct.xml.bak").write_text("previous-gfx")
    sidecar = launcher.data_dir / "acct.dat.snapshot.json"
    sidecar.write_text('{"sha256": "x"}')
    before = {path: path.read_bytes() for path in (
        p["account_dat"], p["account_gfx"],
        launcher.data_dir / "acct.dat.bak",
        launcher.data_dir / "acct.xml.bak", sidecar)}
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_update_image_locked()
    for path, content in before.items():
        assert path.read_bytes() == content
    assert (overlay_appdata / "Local.dat").read_text() == "overlay-login"
    assert p["local_dat"].read_text() == "base-dat"
    assert p["gfx_xml"].read_text() == "base-gfx"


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
    # dir, where they shadow the base prefix for that upper's life
    # (one session, longer for crash residue) — a later base
    # -image update is invisible to that account until the shadow
    # is dropped. The drop removes the game files and leaves the
    # account state alone.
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


# --- a failed -image run surfaces instead of passing silently ---

def test_update_image_double_failure_raises(tmp_path, monkeypatch):
    # Both -image runs exit nonzero: the run raises (after the
    # restore — the account files are still preserved), instead of
    # returning normally while the GUI prints "Batch update
    # completed."
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        _fake_game(p, "rewrite", exit_codes=(1, 1)))
    with pytest.raises(Exception, match="failed with exit code 1"):
        launcher.run_update_image_locked()
    _assert_account_preserved_and_base_restored(p)


def test_configure_double_failure_does_not_raise(tmp_path, monkeypatch):
    # The raise is -image-only: a Configure run whose game exits
    # nonzero twice keeps the old return-normally behaviour (the
    # exit is the user closing the game, not an update failure).
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd",
                        _fake_game(p, "login", exit_codes=(1, 1)))
    launcher.run_configure("acct", [])
    assert p["account_dat"].read_text() == "fresh-login"


# --- update writes its own log file ------------------------

def test_update_writes_own_log_file(tmp_path, monkeypatch):
    # The supervisor truncates <name>.log on every launch, so an
    # updater's record written there would be destroyed by the next
    # launch — -image runs write <name>.update.log instead.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_update_image_locked()
    # One account-independent run, one clearly named log.
    assert (launcher.runtime_dir / "update.log").exists()
    assert not (launcher.runtime_dir / "acct.update.log").exists()
    assert not (launcher.runtime_dir / "acct.log").exists()


def test_configure_writes_normal_log_file(tmp_path, monkeypatch):
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "login"))
    launcher.run_configure("acct", [])
    assert (launcher.runtime_dir / "acct.log").exists()
    assert not (launcher.runtime_dir / "update.log").exists()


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
    upper dir in the data dir, the template GFX file, and a
    configured account backup (the identity guard refuses a launch
    with no verified saved login). (Without a template upper dir,
    an upper-as-file would hit upper.mkdir() and fail instead of
    the unlink path; without the template GFX file, setup_account
    raises after the mount.)"""
    template_upper = launcher.data_dir / "upper"
    template_upper.mkdir(parents=True, exist_ok=True)
    (template_upper / "seed.txt").write_text("seed")
    (launcher.data_dir / launcher.gfx_file).write_text("<gfx/>")
    (launcher.data_dir / "acct.dat").write_text("saved-login")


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


# --- identity guard + upper-direct seeding (snapshot step 1) ----------
#
# Uppers are deleted at every supervisor exit, so the account backup
# is the truth: setup seeds the overlay from the verified backup,
# checking the upper dir directly (through the mount, the base
# install's main login shows through the lower layer), and refuses
# to launch an account with no verified saved login at all.

import hashlib
import json


def _upper_conf(launcher, name="acct"):
    return (launcher.runtime_dir / f"upper-{name}"
            / "drive_c/users/testuser/AppData/Roaming/Guild Wars 2")


def _identity_setup(tmp_path, monkeypatch, backup="saved-login"):
    """Launcher + stubbed mount + template GFX, username pinned.
    `backup=None` leaves the account unconfigured (no .dat)."""
    launcher = _launcher(tmp_path)
    monkeypatch.setattr(launcher_mod, "current_username",
                        lambda: "testuser")
    (launcher.data_dir / launcher.gfx_file).write_text("<template-gfx/>")
    if backup is not None:
        (launcher.data_dir / "acct.dat").write_text(backup)
    calls = _stub_mount(monkeypatch)
    return launcher, calls


def test_setup_account_seeds_backup_into_fresh_upper(tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    (launcher.data_dir / "acct.xml").write_text("<account-gfx/>")
    launcher.setup_account("acct")
    upper_conf = _upper_conf(launcher)
    assert (upper_conf / "Local.dat").read_text() == "saved-login"
    # The account's own GFX wins over the template.
    assert (upper_conf / launcher.gfx_file).read_text() == "<account-gfx/>"


def test_setup_account_template_local_dat_never_becomes_identity(
        tmp_path, monkeypatch):
    # A template upper carrying someone's Local.dat (and GFX) must
    # not become this account's identity: the verified backup wins.
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    template_conf = (launcher.data_dir / "upper"
                     / "drive_c/users/testuser/AppData/Roaming"
                     / "Guild Wars 2")
    template_conf.mkdir(parents=True)
    (template_conf / "Local.dat").write_text("template-login")
    (template_conf / launcher.gfx_file).write_text("<template-upper-gfx/>")
    launcher.setup_account("acct")
    upper_conf = _upper_conf(launcher)
    assert (upper_conf / "Local.dat").read_text() == "saved-login"
    assert (upper_conf / launcher.gfx_file).read_text() == "<template-gfx/>"


def test_setup_account_missing_backup_refused_before_mount(
        tmp_path, monkeypatch):
    # No saved login: launching would present the base install's
    # main login through the lower layer. Refuse, before mounting.
    launcher, calls = _identity_setup(tmp_path, monkeypatch, backup=None)
    with pytest.raises(launcher_mod.IdentityRefusalError,
                       match="no saved login"):
        launcher.setup_account("acct")
    assert calls == []  # fuse-overlayfs never invoked
    assert not (launcher.runtime_dir / "acct").exists()


def test_setup_account_empty_backup_refused(tmp_path, monkeypatch):
    # A 0-byte .dat is the unconfigured marker, not a saved login.
    launcher, calls = _identity_setup(tmp_path, monkeypatch, backup="")
    with pytest.raises(launcher_mod.IdentityRefusalError,
                       match="no saved login"):
        launcher.setup_account("acct")
    assert calls == []


def test_setup_account_hash_mismatch_refused(tmp_path, monkeypatch):
    # The backup changed outside the launcher (sidecar hash no
    # longer matches): fail closed instead of launching an
    # unverified identity.
    launcher, calls = _identity_setup(tmp_path, monkeypatch)
    sidecar = launcher.data_dir / "acct.dat.snapshot.json"
    sidecar.write_text(json.dumps({
        "sha256": hashlib.sha256(b"someone-else").hexdigest(),
        "previous_sha256": None, "epoch": 0}))
    with pytest.raises(launcher_mod.IdentityRefusalError,
                       match="does not match its snapshot hash"):
        launcher.setup_account("acct")
    assert calls == []


def test_setup_account_previous_hash_still_verifies(tmp_path, monkeypatch):
    # Crash mid-snapshot: the sidecar names the new hash, the backup
    # on disk is still the previous one. Either slot verifies.
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    sidecar = launcher.data_dir / "acct.dat.snapshot.json"
    sidecar.write_text(json.dumps({
        "sha256": hashlib.sha256(b"patched-login").hexdigest(),
        "previous_sha256": hashlib.sha256(b"saved-login").hexdigest(),
        "epoch": 0}))
    launcher.setup_account("acct")  # does not raise
    assert (_upper_conf(launcher) / "Local.dat").read_text() == "saved-login"


def test_setup_account_already_mounted_seeds_through_mount(
        tmp_path, monkeypatch):
    # Crash residue: the overlay is still mounted and its upper
    # holds a stale Local.dat. Seeding overwrites it through the
    # mount (here a plain dir standing in for the mountpoint).
    launcher, calls = _identity_setup(tmp_path, monkeypatch)
    upper_conf = _upper_conf(launcher)
    upper_conf.mkdir(parents=True)
    (upper_conf / "Local.dat").write_text("stale-residue-login")
    mount_conf = (launcher.runtime_dir / "acct"
                  / "drive_c/users/testuser/AppData/Roaming"
                  / "Guild Wars 2")
    mount_conf.mkdir(parents=True)
    launcher.setup_account("acct")
    assert calls == []  # already mounted: no second mount
    assert (mount_conf / "Local.dat").read_text() == "saved-login"


# --- atomic snapshot mechanics -----------------------------------------

def _snapshot_setup(tmp_path, monkeypatch):
    """Configured account + an upper holding patched identity files,
    as a writable launch leaves them at teardown."""
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    (launcher.data_dir / "acct.xml").write_text("<old-gfx/>")
    upper_conf = _upper_conf(launcher)
    upper_conf.mkdir(parents=True)
    (upper_conf / "Local.dat").write_text("patched-login")
    (upper_conf / launcher.gfx_file).write_text("<new-gfx/>")
    return launcher


def test_snapshot_writes_backup_rotation_and_sidecar(tmp_path, monkeypatch):
    launcher = _snapshot_setup(tmp_path, monkeypatch)
    result = launcher.snapshot_account_state("acct")
    assert result == {"dat_bytes": len("patched-login"),
                      "gfx_bytes": len("<new-gfx/>"),
                      "epoch": 1, "epoch_stamped": True,
                      "fingerprint_bumped": False}
    assert (launcher.data_dir / "acct.dat").read_text() == "patched-login"
    # Two-slot rotation: the previous backup survives as .bak.
    assert (launcher.data_dir / "acct.dat.bak").read_text() == "saved-login"
    assert (launcher.data_dir / "acct.xml").read_text() == "<new-gfx/>"
    assert (launcher.data_dir / "acct.xml.bak").read_text() == "<old-gfx/>"
    sidecar = json.loads(
        (launcher.data_dir / "acct.dat.snapshot.json").read_text())
    assert sidecar["sha256"] == hashlib.sha256(
        b"patched-login").hexdigest()
    assert sidecar["previous_sha256"] == hashlib.sha256(
        b"saved-login").hexdigest()
    # Step 4: snapshot stamps the current base epoch (first-run
    # state initializes at epoch 1 above the legacy stamp).
    assert sidecar["epoch"] == 1
    # And the snapshotted backup verifies for the next launch.
    assert launcher.verify_account_backup("acct") == (
        launcher.data_dir / "acct.dat")


def test_snapshot_missing_upper_local_dat_keeps_backup(
        tmp_path, monkeypatch):
    # Never overwrite a good saved login with nothing.
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    with pytest.raises(Exception, match="missing or empty"):
        launcher.snapshot_account_state("acct")
    assert (launcher.data_dir / "acct.dat").read_text() == "saved-login"
    assert not (launcher.data_dir / "acct.dat.bak").exists()


def test_snapshot_without_upper_gfx_still_snapshots_dat(
        tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    upper_conf = _upper_conf(launcher)
    upper_conf.mkdir(parents=True)
    (upper_conf / "Local.dat").write_text("patched-login")
    result = launcher.snapshot_account_state("acct")
    assert result["dat_bytes"] == len("patched-login")
    assert result["gfx_bytes"] is None
    assert (launcher.data_dir / "acct.dat").read_text() == "patched-login"


# --- upper-growth telemetry ---------------------------------------------

def test_upper_game_telemetry_measures_game_dir(tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    game_dir = (launcher.runtime_dir / "upper-acct"
                / "drive_c/Program Files/Guild Wars 2")
    (game_dir / "bin64").mkdir(parents=True)
    (game_dir / "Gw2.dat").write_bytes(b"x" * 1000)
    (game_dir / "Gw2-64.exe").write_bytes(b"y" * 100)
    (game_dir / "bin64" / "a.dll").write_bytes(b"z" * 10)
    telemetry = launcher.upper_game_telemetry("acct")
    assert telemetry["game_dir_present"] is True
    assert telemetry["game_dir_bytes"] == 1110
    assert telemetry["gw2_dat_present"] is True
    assert telemetry["gw2_dat_bytes"] == 1000
    # Allocated blocks are recorded alongside apparent size (the
    # reflink question): present, non-negative, block-rounded.
    assert telemetry["game_dir_allocated_bytes"] >= 0
    assert telemetry["game_dir_allocated_bytes"] % 512 == 0
    assert telemetry["gw2_dat_allocated_bytes"] % 512 == 0


def test_upper_game_telemetry_absent_dir_is_zero(tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    assert launcher.upper_game_telemetry("acct") == {
        "game_dir_present": False, "game_dir_bytes": 0,
        "game_dir_allocated_bytes": 0,
        "gw2_dat_present": False, "gw2_dat_bytes": 0,
        "gw2_dat_allocated_bytes": 0}


# --- Configure rotation + sidecar refresh -------------------------------

def test_configure_rotates_previous_login_and_refreshes_sidecar(
        tmp_path, monkeypatch):
    # Configure saves a fresh login over the backup: the previous
    # login rotates to .bak (not overwritten outright), and the
    # sidecar is refreshed so the next launch's identity check
    # accepts the login Configure just set up.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "login"))
    launcher.run_configure("acct", [])
    assert p["account_dat"].read_text() == "fresh-login"
    assert (launcher.data_dir / "acct.dat.bak").read_text() == "saved-login"
    assert (launcher.data_dir / "acct.xml.bak").read_text() == "saved-gfx"
    sidecar = json.loads(
        (launcher.data_dir / "acct.dat.snapshot.json").read_text())
    assert sidecar["sha256"] == hashlib.sha256(
        b"fresh-login").hexdigest()
    assert sidecar["previous_sha256"] == hashlib.sha256(
        b"saved-login").hexdigest()
    assert sidecar["epoch"] == 1
    assert launcher.verify_account_backup("acct") == p["account_dat"]


def test_update_leaves_sidecar_untouched(tmp_path, monkeypatch):
    # An -image run preserves the account files, so the sidecar
    # describing them stays valid and unwritten.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    sidecar = launcher.data_dir / "acct.dat.snapshot.json"
    sidecar.write_text(json.dumps({
        "sha256": hashlib.sha256(b"saved-login").hexdigest(),
        "previous_sha256": None, "epoch": 0}))
    before = sidecar.read_text()
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_update_image_locked()
    assert sidecar.read_text() == before
    assert launcher.verify_account_backup("acct") == p["account_dat"]


# --- rename/delete carry the snapshot files -----------------------------

def test_rename_and_delete_carry_snapshot_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "SETTINGS_FILE",
                        tmp_path / "settings.json")
    launcher = _launcher(tmp_path)
    for suffix in (".dat", ".xml", ".dat.bak", ".xml.bak",
                   ".dat.snapshot.json"):
        (launcher.data_dir / f"old{suffix}").write_text("x")
    launcher.rename_account("old", "new")
    for suffix in (".dat", ".xml", ".dat.bak", ".xml.bak",
                   ".dat.snapshot.json"):
        assert (launcher.data_dir / f"new{suffix}").exists()
        assert not (launcher.data_dir / f"old{suffix}").exists()
    launcher.delete_account("new")
    for suffix in (".dat", ".xml", ".dat.bak", ".xml.bak",
                   ".dat.snapshot.json"):
        assert not (launcher.data_dir / f"new{suffix}").exists()


# --- step 2: marker, maintenance refusal, base preservation -----------

def test_configure_blocked_by_update_marker(tmp_path, monkeypatch):
    # Interrupted update: Configure is refused (base may be
    # partial; remedy is Update) and the game never runs.
    from gw2_alt_gui.safety import (
        UpdateInProgressError, write_update_marker)
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    write_update_marker(launcher.runtime_dir)
    calls = []
    monkeypatch.setattr(
        launcher_mod, "run_cmd",
        lambda *a, **k: calls.append((a, k)))
    with pytest.raises(UpdateInProgressError,
                       match="Update didn't finish"):
        launcher.run_configure("acct", [])
    assert calls == []
    assert p["account_dat"].read_text() == "saved-login"
    assert p["local_dat"].read_text() == "base-dat"


def test_configure_refusal_names_running_and_mounted(
        tmp_path, monkeypatch):
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    (launcher.data_dir / "other.dat").write_text("other-login")
    (launcher.runtime_dir / "other.pid").write_text(str(os.getpid()))
    (launcher.data_dir / "mounted.dat").write_text("mounted-login")
    (launcher.runtime_dir / "mounted").mkdir()
    monkeypatch.setattr(
        launcher_mod, "is_mounted",
        lambda path: str(path).endswith("/mounted"))
    calls = []
    monkeypatch.setattr(
        launcher_mod, "run_cmd",
        lambda *a, **k: calls.append((a, k)))
    with pytest.raises(Exception, match="mounted, other"):
        launcher.run_configure("acct", [])
    assert calls == []


def test_configure_strips_image_flag(tmp_path, monkeypatch):
    # Explicit Configure method, not "-image in args": a stray
    # -image in GW2_FLAGS is stripped, never flips the run into an
    # updater run whose scrubbed output gets saved as the login.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    fake = _fake_game(p, "login")
    commands = []

    def recording(cmd, **kwargs):
        commands.append(cmd)
        return fake(cmd, **kwargs)

    monkeypatch.setattr(launcher_mod, "run_cmd", recording)
    launcher.run_configure("acct", ["-image", "-foo"])
    assert commands and "-image" not in commands[0]
    assert "-foo" in commands[0]
    assert p["account_dat"].read_text() == "fresh-login"


def test_update_image_base_files_absent_stay_absent(
        tmp_path, monkeypatch):
    # No main login on the base: whatever -image creates at the
    # base Local.dat/GFX paths is discarded, not left behind as a
    # credential-less "main login" for overlays to present.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    p["local_dat"].unlink()
    p["gfx_xml"].unlink()
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_update_image_locked()
    assert not p["local_dat"].exists()
    assert not p["gfx_xml"].exists()
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()
    assert p["account_dat"].read_text() == "saved-login"


def test_running_mounted_and_overlay_scans(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    (launcher.data_dir / "acct.dat").write_text("login")
    (launcher.data_dir / "other.dat").write_text("login")
    (launcher.runtime_dir / "acct.pid").write_text(str(os.getpid()))
    (launcher.runtime_dir / "other.pid").write_text("999999")
    (launcher.runtime_dir / "other").mkdir()
    (launcher.runtime_dir / "upper-gone").mkdir()
    (launcher.runtime_dir / "work-gone").mkdir()
    monkeypatch.setattr(
        launcher_mod, "is_mounted",
        lambda path: str(path).endswith("/other"))
    assert launcher.running_accounts() == ["acct"]
    assert launcher.mounted_accounts() == ["other"]
    assert launcher.running_or_mounted_accounts() == ["acct", "other"]
    # Overlay residue is found even without an account file.
    assert "gone" in launcher.overlay_account_names()
    # A stray plain directory is not overlay residue.
    (launcher.runtime_dir / "logs").mkdir()
    assert "logs" not in launcher.overlay_account_names()


def test_cleanup_all_overlays_reports_failures(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    for name in ("acct", "other"):
        (launcher.runtime_dir / name).mkdir()
        (launcher.runtime_dir / f"upper-{name}").mkdir()
    cleaned = []

    def fake_cleanup(name):
        cleaned.append(name)
        if name == "other":
            raise Exception("could not unmount")

    monkeypatch.setattr(launcher, "cleanup_account", fake_cleanup)
    failures = launcher.cleanup_all_overlays()
    assert cleaned == ["acct", "other"]
    assert failures == [("other", "could not unmount")]


# --- step 4: epoch stamps, first-run migration, launch plan ----------

def test_refresh_gate_timeout_from_config():
    assert GW2Launcher(_config()).refresh_login_gate_timeout_secs == 600
    assert GW2Launcher(_config(
        GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS=900)
    ).refresh_login_gate_timeout_secs == 900
    assert GW2Launcher(_config(
        GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS="bogus")
    ).refresh_login_gate_timeout_secs == 600
    assert GW2Launcher(_config(
        GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS=0)
    ).refresh_login_gate_timeout_secs == 600


def test_first_run_unknown_stamp_needs_refresh_then_snapshot_ready(
        tmp_path, monkeypatch):
    # Existing account, no sidecar: unknown stamp plans as
    # needs-refresh at first-run epoch 1.  One writable snapshot
    # stamps epoch 1 and the next plan is ready.
    launcher = _snapshot_setup(tmp_path, monkeypatch)
    check = launcher.check_base_fingerprint()
    assert check.created is True
    assert check.state.epoch == 1
    plan = launcher.launch_plan("acct", state=check.state)
    assert plan.state == "needs-refresh"
    assert plan.mode == "writable-tripwired"
    assert "stamp is unknown" in plan.why
    result = launcher.snapshot_account_state("acct", epoch=1)
    assert result["epoch_stamped"] is True
    assert launcher.account_epoch_stamp("acct") == 1
    plan = launcher.launch_plan("acct")
    assert plan.state == "ready"
    assert plan.mode == "read-only"


def test_legacy_epoch_zero_stamp_needs_refresh(tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    sidecar = launcher.data_dir / "acct.dat.snapshot.json"
    sidecar.write_text(json.dumps({
        "sha256": hashlib.sha256(b"saved-login").hexdigest(),
        "previous_sha256": None, "epoch": 0}))
    assert launcher.account_epoch_stamp("acct") is None
    plan = launcher.launch_plan("acct")
    assert plan.state == "needs-refresh"
    assert plan.epoch == 1


def test_seeding_inherits_backup_stamp(tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    sidecar = launcher.data_dir / "acct.dat.snapshot.json"
    sidecar.write_text(json.dumps({
        "sha256": hashlib.sha256(b"saved-login").hexdigest(),
        "previous_sha256": None, "epoch": 4}))
    before = sidecar.read_text()
    seeded = launcher.setup_account("acct")
    assert seeded == 4
    assert launcher._seeded_epoch_stamps["acct"] == 4
    # Seeding itself never advances the stamp.
    assert sidecar.read_text() == before


def test_snapshot_stamps_launch_epoch_not_external_bump(
        tmp_path, monkeypatch):
    # Base changes externally during the writable session: the
    # teardown fingerprint check bumps the epoch, but the snapshot
    # stamps the launch epoch it refreshed against, so the next
    # plan refreshes again instead of falsely reading ready.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    game_dir = launcher.base_game_dir()
    (game_dir / "Gw2.dat").write_bytes(b"x" * 10)
    check = launcher.check_base_fingerprint()
    assert check.state.epoch == 1
    upper_conf = _upper_conf(launcher)
    upper_conf.mkdir(parents=True)
    (upper_conf / "Local.dat").write_text("patched-login")
    (game_dir / "Gw2.dat").write_bytes(b"x" * 11)
    result = launcher.snapshot_account_state("acct", epoch=1)
    assert result["fingerprint_bumped"] is True
    assert result["epoch"] == 1
    assert launcher.load_base_state().epoch == 2
    plan = launcher.launch_plan("acct")
    assert plan.state == "needs-refresh"
    assert plan.stamp == 1
    assert plan.epoch == 2


def test_configure_patching_base_bumps_and_stamps_current(
        tmp_path, monkeypatch):
    # Configure may patch the base: fingerprint check after
    # save-back bumps the epoch and stamps the configured account
    # current; another account stamped at the old epoch is behind.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    game_dir = launcher.base_game_dir()
    (game_dir / "Gw2.dat").write_bytes(b"x" * 10)
    assert launcher.check_base_fingerprint().state.epoch == 1
    (launcher.data_dir / "other.dat").write_text("other-login")
    (launcher.data_dir / "other.dat.snapshot.json").write_text(
        json.dumps({
            "sha256": hashlib.sha256(b"other-login").hexdigest(),
            "previous_sha256": None, "epoch": 1}))
    fake_login = _fake_game(p, "login")

    def _patching_login(cmd, **kwargs):
        (game_dir / "Gw2.dat").write_bytes(b"x" * 11)
        return fake_login(cmd, **kwargs)

    monkeypatch.setattr(launcher_mod, "run_cmd", _patching_login)
    launcher.run_configure("acct", [])
    assert launcher.load_base_state().epoch == 2
    assert launcher.account_epoch_stamp("acct") == 2
    assert launcher.launch_plan("acct").state == "ready"
    other_plan = launcher.launch_plan("other")
    assert other_plan.state == "needs-refresh"
    assert other_plan.stamp == 1
    assert other_plan.epoch == 2


def test_launcher_launch_plan_disk_states(tmp_path, monkeypatch):
    launcher, _calls = _identity_setup(tmp_path, monkeypatch)
    # Not set up: 0-byte backup.
    (launcher.data_dir / "new.dat").write_text("")
    assert launcher.launch_plan("new").state == "not-set-up"
    # Holds own game copy: Gw2.dat in the upper.
    game_dir = (launcher.runtime_dir / "upper-acct"
                / "drive_c/Program Files/Guild Wars 2")
    game_dir.mkdir(parents=True)
    (game_dir / "Gw2.dat").write_bytes(b"x")
    plan = launcher.launch_plan("acct")
    assert plan.state == "holds-own-game-copy"
    assert "[Reset]" in plan.action
    # Blocked: interrupted-update flag beats holds-copy.
    from gw2_alt_gui.safety import write_update_marker
    write_update_marker(launcher.runtime_dir)
    plan = launcher.launch_plan("acct")
    assert plan.state == "blocked"
    assert plan.mode == "refuse"


def test_corrupt_base_state_blocks_configure_and_plan(
        tmp_path, monkeypatch):
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    (launcher.runtime_dir / "base-state.json").write_text("corrupt!")
    assert launcher.update_in_progress() is True
    assert "Base state is corrupt" in launcher.update_block_message()
    plan = launcher.launch_plan("acct")
    assert plan.state == "blocked"
    assert "corrupt" in plan.why
    with pytest.raises(launcher_mod.UpdateInProgressError,
                       match="Base state is corrupt"):
        launcher.run_configure("acct", [])
