"""Recovery after a hard-killed maintenance run (power loss, SIGKILL).

The stop-the-world Update design leans on "an interrupted update leaves
the marker set; re-run Update to finish". That re-run is the recovery
path, and it starts with a stranded ``Local.dat.bak`` — the base's
ORIGINAL (main login) — next to whatever the killed run left at
``Local.dat`` (a credential-less updater rewrite, or a staged account
login). The re-run must end with the original back in place, not the
leftover.
"""
import json
import subprocess
import sys

from gw2_alt_gui.safety import (
    BaseLock,
    base_lock_holders,
    describe_base_lock_holders,
)
from test_launcher import (
    _exclusive_run_setup,
    _fake_game,
    _snapshot_setup,
    launcher_mod,
)


def _strand(launcher, p, leftover_dat, leftover_gfx):
    """Simulate a run hard-killed after move-aside and before restore:
    the originals sit in .bak, junk sits at the live paths."""
    paths = launcher._base_identity_paths()
    launcher._move_base_identity_aside(paths)
    p["local_dat"].write_text(leftover_dat)
    p["gfx_xml"].write_text(leftover_gfx)
    assert p["dat_bak"].read_text() == "base-dat"
    assert p["gfx_bak"].read_text() == "base-gfx"


def _timestamped(directory, prefix):
    return sorted(directory.glob(prefix + ".bak-*"))


def test_update_after_interrupted_update_restores_original_login(
        tmp_path, monkeypatch):
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    _strand(launcher, p, "scrubbed-dat", "scrubbed-gfx")
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))

    launcher.run_update_image_locked()

    # The base ends exactly as it was before the FIRST (killed) run.
    assert p["local_dat"].read_text() == "base-dat"
    assert p["gfx_xml"].read_text() == "base-gfx"
    assert not p["dat_bak"].exists()
    assert not p["gfx_bak"].exists()
    # The leftover is kept for diagnosis, never silently destroyed.
    kept = _timestamped(p["local_dat"].parent, "Local.dat")
    assert [k.read_text() for k in kept] == ["scrubbed-dat"]


def test_configure_after_interrupted_configure_restores_original_login(
        tmp_path, monkeypatch):
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    # The killed Configure had staged another account's login and the
    # user may have typed a fresh one: the leftover is valuable, so it
    # must be preserved aside, and the base original must win.
    _strand(launcher, p, "half-typed-login", "staged-gfx")
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "login"))

    launcher.run_configure("acct", [])

    assert p["account_dat"].read_text() == "fresh-login"
    assert p["local_dat"].read_text() == "base-dat"
    assert p["gfx_xml"].read_text() == "base-gfx"
    assert not p["dat_bak"].exists()
    kept = _timestamped(p["local_dat"].parent, "Local.dat")
    assert [k.read_text() for k in kept] == ["half-typed-login"]


def test_stranded_bak_with_no_live_file_is_restored(tmp_path, monkeypatch):
    # Killed between "move Local.dat to .bak" and the updater creating
    # anything: only the .bak exists. It is still the original.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    paths = launcher._base_identity_paths()
    launcher._move_base_identity_aside(paths)
    assert not p["local_dat"].exists()
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))

    launcher.run_update_image_locked()

    assert p["local_dat"].read_text() == "base-dat"
    assert not p["dat_bak"].exists()
    assert _timestamped(p["local_dat"].parent, "Local.dat") == []


def test_clean_start_is_unchanged(tmp_path, monkeypatch):
    # No stranded .bak: behaviour is exactly the existing contract.
    launcher, p = _exclusive_run_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(launcher_mod, "run_cmd", _fake_game(p, "rewrite"))
    launcher.run_update_image_locked()
    assert p["local_dat"].read_text() == "base-dat"
    assert _timestamped(p["local_dat"].parent, "Local.dat") == []


# --- snapshot partial failure reporting -------------------------------
def test_snapshot_gfx_failure_does_not_hide_committed_login(
        tmp_path, monkeypatch):
    """Local.dat is committed (backup replaced, stamp advanced) before
    the GFX half runs. A GFX failure must not raise: the caller would
    report "Snapshot failed ... the previous saved login is kept",
    which is false, and would skip its epoch/log reporting."""
    launcher = _snapshot_setup(tmp_path, monkeypatch)
    real_copy = launcher_mod._atomic_copy

    def flaky(src, dest):
        if str(dest).endswith("acct.xml"):
            raise OSError("disk hiccup")
        return real_copy(src, dest)

    monkeypatch.setattr(launcher_mod, "_atomic_copy", flaky)
    result = launcher.snapshot_account_state("acct")

    assert (launcher.data_dir / "acct.dat").read_text() == "patched-login"
    assert result["dat_bytes"] == len("patched-login")
    assert result["epoch_stamped"] is True
    assert result["gfx_bytes"] is None
    assert "disk hiccup" in result["gfx_error"]
    # The old GFX backup is untouched.
    assert (launcher.data_dir / "acct.xml").read_text() == "<old-gfx/>"
    sidecar = json.loads(
        (launcher.data_dir / "acct.dat.snapshot.json").read_text())
    assert sidecar["epoch"] == 1


# --- lock holder diagnostics ------------------------------------------
def test_lock_holders_names_orphan_that_inherited_the_fd(tmp_path):
    sup = BaseLock(tmp_path, mode="shared").acquire()
    orphan = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        pass_fds=(sup.fd,), start_new_session=True)
    bystander = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        sup.release()  # supervisor gone; only the orphan holds it
        pids = [pid for pid, _ in base_lock_holders(tmp_path)]
        assert orphan.pid in pids
        assert bystander.pid not in pids
        assert f"pid {orphan.pid}" in describe_base_lock_holders(tmp_path)
    finally:
        orphan.kill()
        bystander.kill()
        orphan.wait()
        bystander.wait()
    assert base_lock_holders(tmp_path) == []
    assert describe_base_lock_holders(tmp_path) == ""


def test_lock_holders_never_raises_without_lockfile(tmp_path):
    assert base_lock_holders(tmp_path / "missing") == []
