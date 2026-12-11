"""Single-instance guard (single_instance.py): flock-based, one
launcher window per user. Qt-free, so these run headlessly.

The entry-point tests drive main() with --help / --supervisor
and assert neither takes the lock; the GUI path itself cannot run
headlessly (it needs Qt), so it is covered by the grep proof in the
commit message, not here.
"""
import gw2_alt_gui.__main__ as main_mod
import gw2_alt_gui.single_instance as si
import pytest
from gw2_alt_gui.single_instance import SingleInstanceLock, take_single_instance_lock


def test_acquire_second_fails_release_allows_reacquire(tmp_path):
    first = SingleInstanceLock(tmp_path)
    assert first.acquire() is True
    assert first.held is True
    assert first.path.exists()
    # PID is diagnostics only, but it should be this process.
    assert first.path.read_text().strip().isdigit()

    second = SingleInstanceLock(tmp_path)
    assert second.acquire() is False
    assert second.held is False

    first.release()
    assert first.held is False
    # The lock file stays on disk (the kernel releases the lock, not
    # the file); a new lock on it succeeds.
    assert SingleInstanceLock(tmp_path).acquire() is True


def test_context_manager_releases(tmp_path):
    with SingleInstanceLock(tmp_path) as lock:
        assert lock.held is True
        assert SingleInstanceLock(tmp_path).acquire() is False
    assert lock.held is False
    assert SingleInstanceLock(tmp_path).acquire() is True


def test_take_lock_second_call_returns_none(tmp_path, monkeypatch):
    first = take_single_instance_lock(tmp_path)
    assert first is not None
    try:
        assert take_single_instance_lock(tmp_path) is None
    finally:
        first.release()
        monkeypatch.setattr(si, "_ACTIVE_LOCK", None)


def test_acquire_raises_when_runtime_dir_unusable(tmp_path):
    # The runtime "dir" is a file: mkdir cannot create the lock path.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    lock = SingleInstanceLock(blocker)
    try:
        lock.acquire()
    except OSError:
        pass
    else:
        raise AssertionError("acquire should raise OSError on an unusable dir")


def test_context_manager_raises_when_lock_held(tmp_path):
    # __enter__ must not silently hand back a lock it never got:
    # a second copy entering the context manager while the first
    # holds the lock must fail loudly, not start a second window.
    first = SingleInstanceLock(tmp_path)
    assert first.acquire() is True
    try:
        with pytest.raises(RuntimeError, match="already running"):
            with SingleInstanceLock(tmp_path):
                pass
    finally:
        first.release()


def test_supervisor_no_name_exits_2(capsys):
    # Bare --supervisor must not fall through to GUI mode.
    assert main_mod.main(["--supervisor"]) == 2
    err = capsys.readouterr().err
    assert "--supervisor needs an account name" in err
    assert "Usage:" in err


def test_supervisor_config_load_failure_exits_1(monkeypatch, capsys):
    # A supervisor that cannot load the config must not exit 0.
    monkeypatch.setattr(main_mod, "load_config", lambda: None)
    calls = []
    monkeypatch.setattr(
        main_mod, "supervisor_main",
        lambda name, config: calls.append(name),
    )
    assert main_mod.main(["--supervisor", "alt"]) == 1
    assert calls == []
    assert "could not load" in capsys.readouterr().err


def test_supervisor_returns_supervisor_exit_code(monkeypatch):
    # main() returns supervisor_main's code, not a blanket 0.
    monkeypatch.setattr(
        main_mod, "load_config",
        lambda: {"GW2_ALT_RUNTIME_DIR": "/tmp"},
    )
    monkeypatch.setattr(main_mod, "supervisor_main", lambda name, config, normal_launch=False: 3)
    assert main_mod.main(["--supervisor", "alt"]) == 3


def test_help_takes_no_lock(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(si, "_ACTIVE_LOCK", None)
    assert main_mod.main(["--help"]) == 0
    assert "Usage:" in capsys.readouterr().out
    assert not (tmp_path / "launcher.lock").exists()
    assert si._ACTIVE_LOCK is None


def test_supervisor_bypasses_lock(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        main_mod, "load_config",
        lambda: {"GW2_ALT_RUNTIME_DIR": str(tmp_path)},
    )
    monkeypatch.setattr(
        main_mod, "supervisor_main",
        lambda name, config, normal_launch=False: calls.append(name) or 0,
    )
    monkeypatch.setattr(si, "_ACTIVE_LOCK", None)
    assert main_mod.main(["--supervisor", "alt"]) == 0
    assert calls == ["alt"]
    assert not (tmp_path / "launcher.lock").exists()
    assert si._ACTIVE_LOCK is None


def test_supervisor_normal_launch_flag_reaches_supervisor_main(
        tmp_path, monkeypatch):
    # --normal-launch after the name reaches supervisor_main as
    # normal_launch=True; without it, False. The flag is a
    # supervisor-mode flag, not a GUI option.
    seen = []
    monkeypatch.setattr(
        main_mod, "load_config",
        lambda: {"GW2_ALT_RUNTIME_DIR": str(tmp_path)},
    )
    monkeypatch.setattr(
        main_mod, "supervisor_main",
        lambda name, config, normal_launch=False: (
            seen.append(normal_launch) or 0),
    )
    monkeypatch.setattr(si, "_ACTIVE_LOCK", None)
    assert main_mod.main(["--supervisor", "alt", "--normal-launch"]) == 0
    assert main_mod.main(["--supervisor", "alt"]) == 0
    assert seen == [True, False]


def test_supervisor_help_mentions_normal_launch(capsys):
    assert main_mod.main(["--help"]) == 0
    assert "--normal-launch" in capsys.readouterr().out

