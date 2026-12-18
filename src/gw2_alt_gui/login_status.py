"""Login-phase status file: how the queue knows one account's login
is done before starting the next (the readiness gate).

Gw2Launcher launches strictly one client at a time and does not
start the next until the previous client's window reaches READY;
gw2-alt-gui used to start the next supervisor whenever a slot was
free, so up to GW2_MAX_CLIENTS clients raced through window
creation and login at once and fought for foreground (refused
activations, the attention-bell beep, missed clicks, and logins
tripping ArenaNet's per-IP throttle). The gate serializes starts
on login resolution instead of slot availability:

* The supervisor writes <runtime_dir>/<name>.login-status exactly
  once per run, when its login phase resolves — "launched" (the main
  window appeared after the login sequence), "failed" (the sequence
  ran out with no main window), "disabled" (auto-click off; the
  window was placed), "exited" (the game exited before the sequence
  resolved), "window-never-found" (the game exited without any
  window), "error" (setup failed before the game started), or
  "base-behind" (the copy-up tripwire stopped a writable launch
  that started patching Gw2.dat in its overlay; the reason names
  the remedy — run Update).
  "clicked" and "gave-up" are legacy outcomes from the old
  verify-and-retry click flow — nothing writes them anymore, but a
  stale file holding one still parses, so the gate is not wedged by
  it. The file carries an optional second line with the reason — why
  a sequence failed ("no main window after login sequence") or the
  game exit code ("game exited (rc=1)") — so the GUI log can say
  more than just the outcome. The queue reads the outcome from the
  first line and the reason from the second; a file with only the
  outcome (the old format) still parses.
* The queue worker waits for that file before starting the next
  supervisor, with a timeout (LOGIN_GATE_TIMEOUT_SECS) so a dead
  window can never wedge the queue; a supervisor process exiting
  also releases the gate. GW2_MAX_CLIENTS still caps concurrently
  RUNNING games, and GW2_LAUNCH_DELAY is still the minimum gap
  between starts — the gate is additional, not a replacement.

The write is atomic (temp file + rename) and never raises on I/O
failure: a failed write must not break the launch — the queue's
process-exit watch and timeout are the backstops. The queue clears
any stale file before spawning, so a leftover from an earlier run
cannot satisfy the gate early (the supervisor clears it at start too).
"""
import os
from pathlib import Path

from .safety import validate_account_name

LOGIN_STATUS_OUTCOMES = (
    "launched",
    "failed",
    "clicked",
    "gave-up",
    "disabled",
    "exited",
    "window-never-found",
    "error",
    "base-behind",
)


def _status_path(runtime_dir, name):
    validate_account_name(name)
    return Path(runtime_dir) / f"{name}.login-status"


def write_login_status(runtime_dir, name, outcome, reason=None):
    """Write the login-phase outcome for `name`. Atomic (temp file +
    rename) so the queue never reads a half-written file. Never
    raises on I/O failure — a failed write must not break the launch
    (the queue's process-exit watch and timeout are the backstops);
    an invalid name or outcome raises ValueError, like
    validate_account_name elsewhere. `reason` is an optional
    second line (one line only — newlines are collapsed and the
    text capped, so a long exception message cannot corrupt the
    file); it is what the GUI log shows after the outcome."""
    if outcome not in LOGIN_STATUS_OUTCOMES:
        raise ValueError(f"unknown login status outcome: {outcome!r}")
    target = _status_path(runtime_dir, name)  # validates the name
    text = outcome + "\n"
    if reason:
        clean = " ".join(str(reason).split())[:200]
        if clean:
            text += clean + "\n"
    try:
        tmp = Path(str(target) + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, target)
    except Exception as e:
        print(f"Warning: could not write login status for {name}: {e}")


def read_login_status_detail(runtime_dir, name):
    """(outcome, reason) for `name`, or (None, None) when there is
    no status yet (or the file is unreadable / its first line holds
    a value outside the known set — a corrupt file must not satisfy
    the gate). The reason is the second line, or "" when the file
    holds only the outcome (the old format)."""
    try:
        lines = _status_path(runtime_dir, name).read_text().splitlines()
    except Exception:
        return None, None
    if not lines:
        return None, None
    outcome = lines[0].strip()
    if outcome not in LOGIN_STATUS_OUTCOMES:
        return None, None
    reason = lines[1].strip() if len(lines) > 1 else None
    return outcome, reason or None


def read_login_status(runtime_dir, name):
    """The stored login-phase outcome for `name`, or None when there
    is none yet (or the file is unreadable / holds a value outside
    the known set — a corrupt file must not satisfy the gate)."""
    outcome, _reason = read_login_status_detail(runtime_dir, name)
    return outcome


def clear_login_status(runtime_dir, name):
    """Remove a stale status file, best-effort, never raises."""
    try:
        _status_path(runtime_dir, name).unlink()
    except FileNotFoundError:
        pass
    except Exception:
        pass
