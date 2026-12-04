"""login_status (login_status.py): the readiness-gate status file.

The supervisor writes <name>.login-status exactly once per run
when its login phase resolves; the queue worker reads it before
starting the next launch.
"""
import pytest

from gw2_alt_gui.login_status import (
    LOGIN_STATUS_OUTCOMES,
    clear_login_status,
    read_login_status,
    write_login_status,
)


def test_write_read_round_trip_all_outcomes(tmp_path):
    for outcome in LOGIN_STATUS_OUTCOMES:
        write_login_status(tmp_path, "alt", outcome)
        assert read_login_status(tmp_path, "alt") == outcome


def test_read_missing_is_none(tmp_path):
    assert read_login_status(tmp_path, "alt") is None


def test_clear_removes_and_is_idempotent(tmp_path):
    write_login_status(tmp_path, "alt", "clicked")
    clear_login_status(tmp_path, "alt")
    assert read_login_status(tmp_path, "alt") is None
    clear_login_status(tmp_path, "alt")  # missing file: no raise


def test_overwrite_replaces(tmp_path):
    write_login_status(tmp_path, "alt", "exited")
    write_login_status(tmp_path, "alt", "clicked")
    assert read_login_status(tmp_path, "alt") == "clicked"


def test_unknown_outcome_rejected(tmp_path):
    with pytest.raises(ValueError):
        write_login_status(tmp_path, "alt", "done")


def test_corrupt_file_reads_as_none(tmp_path):
    (tmp_path / "alt.login-status").write_text("nonsense\n")
    assert read_login_status(tmp_path, "alt") is None
    (tmp_path / "alt.login-status").write_text("")
    assert read_login_status(tmp_path, "alt") is None


def test_invalid_name_rejected(tmp_path):
    with pytest.raises(ValueError):
        write_login_status(tmp_path, "../evil", "clicked")
    assert read_login_status(tmp_path, "../evil") is None


def test_write_never_raises_on_unwritable_dir(tmp_path, monkeypatch):
    # A status write that cannot complete must not break the launch:
    # the queue's process-exit watch and timeout are the backstops.
    def _boom(*args, **kwargs):
        raise OSError("disk gone")

    monkeypatch.setattr("gw2_alt_gui.login_status.Path.write_text", _boom)
    write_login_status(tmp_path, "alt", "clicked")  # no raise


# --- reason line (second line of the file) ---

from gw2_alt_gui.login_status import read_login_status_detail


def test_reason_round_trip(tmp_path):
    write_login_status(tmp_path, "alt", "gave-up",
                       "click budget spent, 3 missed clicks")
    assert read_login_status_detail(tmp_path, "alt") == (
        "gave-up", "click budget spent, 3 missed clicks")
    # read_login_status still returns just the outcome.
    assert read_login_status(tmp_path, "alt") == "gave-up"


def test_reason_none_when_absent(tmp_path):
    write_login_status(tmp_path, "alt", "clicked")
    assert read_login_status_detail(tmp_path, "alt") == ("clicked", None)


def test_old_format_file_parses(tmp_path):
    (tmp_path / "alt.login-status").write_text("exited\n")
    assert read_login_status_detail(tmp_path, "alt") == ("exited", None)
    assert read_login_status(tmp_path, "alt") == "exited"


def test_reason_newlines_collapsed_and_capped(tmp_path):
    write_login_status(tmp_path, "alt", "error",
                       "line1\nline2\n" + "x" * 300)
    outcome, reason = read_login_status_detail(tmp_path, "alt")
    assert outcome == "error"
    assert "\n" not in reason
    assert len(reason) <= 200


def test_corrupt_first_line_is_none(tmp_path):
    (tmp_path / "alt.login-status").write_text("bogus\nsome reason\n")
    assert read_login_status_detail(tmp_path, "alt") == (None, None)
    assert read_login_status(tmp_path, "alt") is None


def test_missing_file_detail_is_none(tmp_path):
    assert read_login_status_detail(tmp_path, "alt") == (None, None)
