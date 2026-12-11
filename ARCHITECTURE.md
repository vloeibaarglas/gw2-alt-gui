# Architecture

How the GW2 Linux Multibox Launcher works under the hood. The
[README](README.md) is the user guide; this file is the mechanism.
Everything here matches the code in `src/gw2_alt_gui/` — no
aspirational design, no removed history.

## Origins

This launcher originated from [nunya83/gw2-alt-gui](https://github.com/nunya83/gw2-alt-gui),
by nunya83 — the launcher it grew out of — and builds on the approach
in Iiridayn's [gw2-linux-multibox-launcher](https://github.com/Iiridayn/gw2-linux-multibox-launcher),
the script that underlies the multibox mechanism: one Wine prefix,
per-account `fuse-overlayfs` snapshots, one game process per account.
It is its own project now; see [CHANGES.md](CHANGES.md) for what
changed along the way.

## Layout

```
src/gw2_alt_gui/
  __main__.py      Entry point: --supervisor dispatch + GUI startup
  __init__.py      Package version
  constants.py     Paths (XDG dirs, config.sh, settings.json), theme schemes
  events.py        In-memory event log (Log window)
  proc.py          Subprocess wrappers with DEBUG logging
  safety.py        Account-name validation, exclusive lockfile, verified
                   unmounts, timestamped .bak backups, memory limits
  config.py        config.sh defaults (single source of truth), Settings
                   option table, loading via bash, shell quoting, Lutris import
  launcher.py      GW2Launcher: overlays, exclusive runs, account lifecycle
  supervisor.py    Supervisor process: mount, launch Wine, hunt the
                   window, click LOG IN, write the login status,
                   guaranteed cleanup
  queue.py         Queued multi-launch worker (readiness-gated),
                   Configure markers, status
  login_status.py  Login-phase status file (<name>.login-status):
                   the readiness gate's signal
  placement.py     Per-account window placement (capture/apply) +
                   drift correction + duplicate-placement scan
  tracking.py      Last-launched timestamps + relative-time display
  windows.py       xdotool helpers: activate, grid layout, monitors
  login_click.py   LOG IN auto-click: geometric click + stacking check
                   + cross-account click spacing + mouse-activity
                   deferral + one LOG IN retry + failed-window parking
  trace.py         Per-account JSONL trace of one launch (never raises)
  single_instance.py  Non-blocking flock guard (one launcher window)
  gui/
    dialog.py      Qt Settings dialog (one row per config.sh option)
    main_window.py Qt main window: list, panels, menu bar, log window
    theme.py       Palette-derived colour sets + stylesheet
tests/             pytest smoke tests (no display, no game needed)
```

Qt is imported only on the GUI path. Every other module is Qt-free,
so the supervisor and the config/placement/tracking logic are
unit-testable headlessly.

## Processes

Two kinds of process, dispatched in `__main__.py` before Qt is
imported, so the supervisor never pays for — or depends on — a GUI
toolkit:

* **GUI process** — `gw2-alt-gui`. Owns the window, the launch queue,
  and the Settings dialog. Takes the single-instance lock (see below)
  after config is loaded and before any window is created.
* **Supervisor processes** — one per running game instance, spawned by
  the queue worker as `[sys.executable, "-m", "gw2_alt_gui",
  "--supervisor", name]` in a new session. Each one mounts its
  account's overlay, launches Wine, watches its game window, and
  unmounts on exit. `--supervisor` and `--help` never take the
  single-instance lock.

`--help` / `-h` prints usage and exits 0 without touching a display.

## Data on disk

| Path | Contents |
|---|---|
| `~/.config/gw2alts/config.sh` | All settings (see below). |
| `~/.config/gw2alts/settings.json` | GUI state only: per-account window placements. |
| `~/.local/share/gw2alts/` | One `<name>.dat` per account (its `Local.dat`; 0-byte = not configured), `<name>.xml` graphics settings, an optional `upper/` template dir and `_addons/`. |
| `~/.cache/gw2alts/` | Runtime state: overlay mount dirs (`<name>/`, `upper-<name>/`, `work-<name>/`), `<name>.pid`, `<name>.log` / `<name>.err`, `<name>.launched` stamps, `<name>.login-status` (readiness-gate outcome), `.last-login-click` (shared click-spacing stamp), `launcher.lock`. Disposable. |

Data and runtime dirs are movable via `GW2_ALT_DATA_DIR` /
`GW2_ALT_RUNTIME_DIR`. No passwords or credential-like data are
stored anywhere: each account's login lives inside its `Local.dat`,
saved by the game at Configure.

## Config system

`CONFIG_DEFAULTS` in `config.py` is the single source of truth: every
`GW2_*` option the launcher knows, with the value a fresh config
gets. Two things render from it, and nothing duplicates it:

* the tail block of every generated `config.sh` (`CONFIG_TAIL_NAMES`
  is the subset rendered there, with per-option comments from
  `CONFIG_DEFAULT_COMMENTS`);
* `ensure_config_complete()`, which appends any option an old
  `config.sh` is missing, with its default — existing lines count as
  present whether live or commented-out, so nothing is ever
  duplicated and existing values are never overwritten.

The Settings dialog's option table (`SETTINGS_OPTIONS`) is a separate
hand-written list that must mirror `CONFIG_DEFAULTS`: one dict per
option with a `kind` (`path`, `text`, `flags`, `int`, `float`,
`bool`, `choice`, `ar`), a `label`, `help`, and a `section`. A test
asserts the two lists agree on every overlapping default.

`load_config()` sources `config.sh` through bash (so shell syntax
and arrays parse correctly) and dumps the values as `CONF_*::`
lines; numeric options are parsed with a fallback to their default
on unparsable input, and `GW2_THEME` falls back to `"system"` on an
unknown scheme. The dialog writes back through
`format_option_value()` (per-kind quoting; booleans interpret the
`"0"` / `"1"` strings explicitly, since `"0"` is truthy in Python)
and `update_config_file_values()` (live lines updated in place,
commented-out lines replaced, missing lines appended).

`GW2Launcher` (launcher.py) turns the parsed config into attributes
with the same guards: `max_clients` ≥ 1, `launch_delay` ≥ 0,
`hunt_poll_secs` ≥ 0.5 (else 2), `login_gate_timeout_secs`
≥ 1 (else 90), `login_click_spacing_secs` ≥ 0 (else 3), and
`two_fa_dismiss_delay_secs` in 0-5 (else 3),
`two_fa_autoplay_wait_secs` in 0-60 (else 5), and
`login_final_wait_secs` in 0-60 (else 10). The 2FA button offset
parses to an (x, y) fraction tuple or None (unconfigured).

## Launch flow

**Queue** (`queue.py`). Run enqueues names; the worker is a daemon
thread that starts supervisors strictly one at a time, serialized on
*readiness*, not just slot availability — Gw2Launcher's discipline,
ported (see `login_status.py`). After starting a supervisor, the
worker waits for that account's login phase to resolve before
starting the next launch: the supervisor writes
`<runtime>/<name>.login-status` (`launched` / `failed` / `disabled`
/ `exited` / `window-never-found` / `error`) when its login phase
resolves, with an optional second line naming the reason — why a
login sequence failed, or the game exit code — which the worker logs
("login phase resolved (failed: no main window after login
sequence)"), and the gate also releases when the supervisor process
exits or after `GW2_LOGIN_GATE_TIMEOUT_SECS` (default 90 s), so a
dead window can never wedge the queue — every wait has a timeout
(Gw2Launcher's indefinite waits are the bug, not the feature). `GW2_MAX_CLIENTS`
still caps concurrently RUNNING games and `GW2_LAUNCH_DELAY` is
still the minimum gap between starts; the gate is additional.
A stale status file is cleared before spawning, so a leftover from
an earlier run cannot satisfy the gate early. Accounts already
queued or running are skipped; Stop Queue clears pending launches
and leaves running games alone. The worker exits only when the
queue is empty AND no supervisors are running. The cost is
throughput: 21 accounts take longer wall-clock to all reach login,
but each one lands instead of fighting the others for foreground.

A normal launch (no `-shareArchive`) goes through the same queue
with a flag (`--normal-launch` on the supervisor command): it is
single-account (more than one name raises) and at most one normal
launch may be queued or running — a further request is refused and
logged. The readiness gate still applies, so a normal launch's
login phase gates the next start like any other.

**Supervisor** (`supervisor.py`, one process per account):

1. `check_reqs()` (fuse-overlayfs, xdotool, wine command, prefix
   exists), then `setup_dirs()` — including the drive check: the
   runtime dir and the Wine prefix must be on the same filesystem,
   or every launch copies the whole install.
2. `setup_account()`: `fuse-overlayfs -o lowerdir=<prefix> -o
   upperdir=upper-<name> -o workdir=work-<name> <runtime>/<name>`,
   verified with `os.path.ismount` (a success return that leaves
   nothing mounted raises). A stale mountpoint dir left by a crash
   is moved aside to a timestamped backup, never launched against.
   Then the account's graphics file (`<name>.xml`, else the template
   `GFXSettings.<exe>.xml`) and `Local.dat` are staged into the
   overlay's `drive_c/.../AppData/Roaming/Guild Wars 2/` — a 0-byte
   `.dat` marker is skipped, since staging it makes the game fail
   with "unable to open archive file". An optional `data/_addons/`
   dir is copied into the game's `addons/` dir.
3. Wine is launched as `[<wine_cmd>, <runtime>/<name>/drive_c/
   Program Files/Guild Wars 2/<game_exe>, "-shareArchive"] + flags`,
   optionally wrapped in the `systemd-run` memory-limit command.
   A normal launch omits `"-shareArchive"` (see `--normal-launch`):
   the client runs writable, so it can patch its own files — the
   launch to use after an update, when a shared launch fails with
   "Download failed!". The launch mode is recorded in the trace
   (`launch{normal}`) and, on the first attempt, in the per-account
   log. Output goes to `<name>.log` (truncated on the first attempt,
   appended on the retry); the pid file is written once the process
   exists. The game's environment (`game_env()`) is the ambient
   environment plus the configured Wine options, with `WINEPREFIX`
   set to the account's overlay — and `TMP`/`TEMP` pointed at the
   `Temp` folder inside that prefix (created in step 2), so the
   ambient `/tmp` never leaks into the game and two clients never
   share temp files.
4. **Window hunt**, every `GW2_HUNT_POLL_SECS` (default 2 s) for the
   life of the game (no time cap):
   `xdotool search --onlyvisible --name "^Guild Wars 2( -
   <name>)?$"` — the pattern matches the window before and after
   the supervisor renames it (see the retry fix in CHANGES.md). A
   window is accepted as this account's game window only when the
   window PID's own `/proc/<pid>/cmdline` names the game exe
   (`Gw2-64.exe`, case-insensitive) — the patcher is a different
   wine process (`Gw2.exe`) — and its PID ancestry reaches the
   supervisor's game pid (up to 5 levels). Unreadable cmdline
   accepts the window; skipping a real game window is the failure,
   accepting a patcher is only a cosmetic rename. On first sighting
   the window is only logged and the auto-click sequence is created —
   the window is NOT renamed or placed yet (launch-behind, below).
   The rename to `Guild Wars 2 - <name>`, the stored placement,
   and "Launched" confirmation (only when the renamed window is
   found alive) happen only when the LOG IN click is due, inside
   the sequence's first step; the window is never touched just because
   it appeared, so a launch cannot yank focus while the user is busy
   or other accounts are still launching. (Auto-click off is the
   exception: the window is prepared on sighting and the login
   phase resolves immediately as `disabled`.) After placement, a
   `PlacementDriftWatcher` re-applies the target geometry for up to
   15 s when the window drifts from it, until it holds for 2
   consecutive checks — and aborts permanently when the window
   jumps somewhere that is neither the previous reading nor the
   target (the user dragged it, or the game left the login size),
   so the correction never fights the user. Once the sequence
   resolves, the loop idles until the game exits. The login
   phase writes `<name>.login-status` exactly once per run:
   `launched` / `failed` on sequence resolution, `disabled` when the
   feature is off, `exited` / `window-never-found` when the game
   exits first, `error` on setup failure — the queue's readiness
   gate reads it (see Queue above).
5. **Cleanup is guaranteed**: signal handlers (`SIGTERM`, `SIGINT`)
   raise, and `try/finally` + `atexit` run `cleanup()`, which
   terminates the game (10 s grace, then kill), runs `wineserver -k`
   so the overlay is not busy, unmounts, deletes the `upper-` /
   `work-` dirs only after a *verified* unmount, and removes the pid
   file. A killed supervisor still unmounts. A nonzero game exit is
   retried once.

**Exclusive runs** (`launcher.py`: Configure / Update). One at a time,
guarded by the `using_base_install.lock` lockfile (O_EXCL + PID;
a dead pid's lock is stale and reclaimable). The run stages the
account's `Local.dat` / graphics file onto the base prefix, runs the
game there, and restores the real files on exit — even on a crash.
A stranded `.bak` is never overwritten: it is moved to a timestamped
backup first. Refused while the account is running in an overlay.
The two run kinds differ at restore time: a Configure run saves the
fresh login/settings back over the account files (that is the
point), but an update run (`-image` in the args) never logs in, so
it preserves them — the staged files are discarded and the base
prefix's `.bak` is moved back, leaving the account's `.dat` /
`.xml` untouched. (Before this, the restore moved whatever the
updater left in the staged `Local.dat` — a credential-less rewrite
— over the account file, wiping the saved login, and the post-run
sync then copied the wiped file into the overlay prefix too.)
Update runs write to `<name>.update.log`, not `<name>.log`: the
supervisor truncates `<name>.log` on every launch, so the update
record used to be destroyed by the next launch. A failed `-image`
run now raises (after the restore) instead of returning normally,
so the batch summary names the failures instead of a blanket "Batch
update completed." — a Configure run whose game exits nonzero twice
keeps the old return-normally behaviour. After a successful batch,
the shadowed game files are dropped from every account's overlay
upper dir (`Gw2.dat`, `Gw2-64.exe`, `bin/`, `bin64/` — never
`Local.dat` / GFX): an in-overlay patch copies the game files up
into `upper-<name>`, where they shadow the base prefix forever, so
a base `-image` update would otherwise be invisible to that
account. The drop edits the upper dir while unmounted only
(deleting through the mountpoint would whiteout the lower file)
and skips mounted/running accounts, which keep their shadows until
their next update; it runs only when at least one `-image` run
succeeded, since with no success the base files may be partial.

**Window handling** (`windows.py`, `placement.py`). Everything is
`xdotool`: `activate_window` (double-click brings the game window
forward), `perform_grid_layout` (monitors from `xrandr`; `cols =
ceil(sqrt(n))`, `rows = ceil(n / cols)`; each cell is fitted to the
target aspect ratio and centred), placement capture/apply
(`settings.json` `window_placements`, validated `{x, y, width,
height}`, applied once per launch by the supervisor, which re-reads
`settings.json` fresh since the GUI's copy may be stale) plus
`PlacementDriftWatcher` drift correction for up to 15 s after
placement (see step 4 above).
`tracking.py` records a confirmed launch as an ISO-8601 UTC
timestamp in `<name>.launched` (temp file + rename) and renders it
as relative time ("2 days ago") with the absolute time in the
tooltip. Only a confirmed running game window counts.

## Auto-click LOG IN

`login_click.py`. No passwords, no typing, no keyring. The game
itself remembers each account's login (`Local.dat`, saved at
Configure); the only missing step is pressing LOG IN, after which
the game's own 5-second auto-play takes over.

The click is purely geometric — window measurement plus a fixed
offset. No screenshot and no image matching. That is deliberate,
and the login window makes it sound:

* The login window is ALWAYS fixed-size 1120x976 (min == max,
  confirmed live with `xprop`), and the login form has not changed
  in a decade. The LOG IN button sits at the same place in that
  window every time.
* The offset is MEASURED from real captures, not guessed, and
  expressed as fractions of the window size: the white "LOG IN"
  text centre is (122, 584) in 1120x976, i.e. x = 122/1120,
  y = 584/976. The orange button face maps to (129.5, 585) in the
  same coordinates, so the two measurements agree within 8 px; the
  fractions reproduce (122, 584) exactly at the gated size, in the
  middle of a ~137 px wide clickable face. The earlier stripped
  fraction (0.105w/0.634h, y=619) is NOT reused: its y is ~35 px
  below the measured button. The fractions are for robustness of
  the click math, not a licence to click other-sized windows: the
  1120x976 size gate still applies.

The sequence (`LoginSequence`, one per launch attempt, stepped by
the hunt loop) is straight-line — no budget, no deadline — with
exactly one LOG IN retry, because login and the two-factor prompt
are the same window at the same 1120x976 size, so size can never
verify the LOG IN click and there is nothing to re-verify:

1. **LOG IN click**: when the hunt first sees the account's window
   at the login size, the supervisor renames and places it
   (launch-behind, once per attempt — see step 4 above), then clicks
   LOG IN once: size gate (1120x976 within the 8 px tolerance
   xdotool geometry has always carried), fresh geometry re-read
   immediately before the click (a move of more than 8 px since the
   check means no click from stale coordinates), stacking check on
   the exact point (`_find_coverer`, see below), `windowraise`,
   then a real mouse click — one `xdotool` invocation,
   `mousemove --sync X Y click 1` (not a synthetic window event,
   not Enter), at window origin + the fractional offset (122/1120,
   584/976). The move and the click are one invocation because two
   separate invocations left a process-spawn gap in which the user's
   own mouse could interpose and steal the click while the log still
   claimed the intended point. The pointer position is saved first
   and restored after — but only when it is still at the click
   point: a pointer the user moved during the click is left where
   they put it. The click never activates the window: a real-pointer
   click lands on whatever window is under the pointer whether it
   is focused or not, and focuses it as a side effect, so
   `windowraise` (restack only, no focus request, no attention
   bell) is all the preparation a click needs — and KWin refuses
   `windowactivate` while the user is busy, which was the
   dozens-of-seconds wait the old flow spent on activation. The
   shared cross-account spacing stamp applies before this click
   (see below). If the window is already past the login size when
   first seen, the sequence resolves as `launched` with no click.
2. **First 2FA click**: at `GW2_2FA_DISMISS_DELAY_SECS` (default
   3 s) after the LOG IN click, click the two-factor prompt's
   REMIND ME LATER button once, unconditionally — no verify, no
   probe gating — through the same shared click primitive
   (`_click_at`): `windowraise`, stacking check, real mouse click,
   pointer save/restore. No login-size gate (the window is the
   same 1120x976 window, or already past it). The position is
   `two_fa_click_point` (window origin + offset, scaled by live
   height / 584 on both axes — never a width fraction of the live
   window, because the capture's right edge is unclear from
   transparency and the button is anchored to the left side).
   `GW2_DISMISS_2FA_PROMPT` off, or an unconfigured offset, skips
   both 2FA clicks (logged once) and the sequence proceeds to the
   main-window check.
3. **Autoplay wait**: for `GW2_2FA_AUTOPLAY_WAIT_SECS` (default
   5 s) after the first 2FA click, watch for the main window — a
   window for this account (same hunt pattern + cmdline ancestry)
   whose size is NOT the login size. If it appears, the sequence
   resolves as `launched`. The login transition can take up to 5 s,
   so the first 2FA click may land during it; the second click is
   the safety net for that.
4. **Second 2FA click**: if the main window has not appeared, click
   the two-factor button once more (same primitive, same offset),
   then wait up to `GW2_LOGIN_FINAL_WAIT_SECS` (default 10 s) for
   the main window.
5. **LOG IN retry**: if the final wait expires with no main window,
   the sequence does ONE more LOG IN click (fresh geometry + size
   gate + stacking check + deferral, as in step 1) and runs the
   timing a second time — post-login delay, 2FA click, autoplay
   wait, final wait. A first click can be swallowed by the window
   manager for focusing, or stolen by the user's mouse, and there
   is no signal distinguishing the login screen from the two-factor
   screen, so the two-factor clicks of the first cycle may have
   fired at empty login-screen background; the retry is the only
   way to find out. A deferred retry does not consume it. If the
   retry click itself is refused (covered, moved, unreadable), the
   sequence fails immediately, naming the refusal. Two cycles are
   ~36 s plus hunt time with defaults, inside the queue's 90 s
   gate timeout.
6. **Resolution**: main window detected → `launched`; no main
   window after the second cycle → `failed: no main window after
   login sequence (retried LOG IN once)`, logged as a failure. On
   failure the login window is parked — best-effort `xdotool
   windowlower` on the last-seen window id, so a failed login
   window drops below the next accounts' windows instead of
   covering their two-factor buttons (the 2026-12-04 cascade: one
   failure bred the next three). A failed lower never fails the
   resolve. Either way the status file is written exactly once and
   the queue gate releases. A click whose target is covered by
   another window is skipped, not forced — the sequence continues
   and the final check decides.

The shared click primitive (`_click_at`, in `login_click.py`,
used by both `click_login_button` and `click_2fa_button`):
fresh geometry, size gate where applicable (login-size gate ONLY
for the LOG IN click), `windowraise`, stacking check, one
invocation (`mousemove --sync X Y click 1`), pointer
save/restore. After the click the pointer is read once: a pointer
far from the click point (more than `MOUSE_MOVE_TOLERANCE_PX`,
5 px, on either axis) means the click may have been stolen, and
the reason says so. The restore is conditional: the pointer is
moved back to where it was before the click ONLY when it is still
at the click point — if the user moved it during the click,
restoring would yank their cursor back, so the restore is skipped
and the reason says so. The stacking check (`_find_coverer`)
reads the root window's `_NET_CLIENT_LIST_STACKING` (EWMH,
bottom-to-top) immediately before the click and walks down from
the top to the game window; the first window above the game window
whose rectangle contains the point is the coverer: no click
happens, and the log names it. Minimized windows
(`_NET_WM_STATE_HIDDEN`) and windows on another virtual desktop
cannot cover the point and are skipped; sticky windows
(`_NET_WM_DESKTOP` 0xFFFFFFFF, on all desktops) count. The check
fails open by design — an unreadable stacking list, a game window
absent from it, or unreadable per-window state all mean "no coverer
found" and the click proceeds as before, with nothing extra logged.
**Limit**: native Wayland windows do not appear in X11's stacking
list, so a Wayland window covering the button cannot be detected
this way; the raise and the later clicks still bound that case.

* **Cross-account spacing**: a cheap backstop against ArenaNet's
  per-IP login throttle. The serialized queue already spaces clicks
  by the launch duration; in addition, each supervisor waits until
  `GW2_LOGIN_CLICK_SPACING_SECS` (default 3 s) have passed since
  the last recorded LOG IN click across accounts (shared stamp
  `<runtime>/.last-login-click`, wall clock) before clicking, and
  records its own click afterwards.
* **Mouse-activity deferral**: before every click the sequence
  samples the pointer (`get_mouse_location`) and keeps the last
  sample. If the pointer moved more than `MOUSE_MOVE_TOLERANCE_PX`
  (5 px) on either axis since the last sample, the click is skipped
  this step — the human log gets a deduped "not yet" line, the
  trace gets the raw signal — and retried on the next hunt
  iteration, once the pointer is still again. The existing phase
  structure already handles deferred two-factor clicks; a deferred
  LOG IN click shifts the schedule (the 3 s / 5 s / 10 s waits
  anchor to the LOG IN click), and a deferred retry does not
  consume the retry. The first sample has no baseline and counts
  as idle, so the very first LOG IN click cannot be deferred; an
  unreadable pointer fails open (idle). **Known residual**:
  pointer-motion detection cannot see a user who moves the mouse
  and stops exactly between samples — the post-click pointer check
  above is the backstop for that.
* **Logging**: every click is logged; "not yet" reasons log only
  when the reason changes, so the per-account log stays terse.
  Supervisor messages — including the auto-click lines — go to the
  terminal AND are appended to `<name>.log`, and the GUI's status
  poll mirrors them into the Event log (see `supervisor_log.py`):
  it tails each running account's log file from a stored byte
  offset, matches supervisor lines by prefix ("Auto-click…",
  "Found game window…", "Skipped window…", "Window placement…",
  "Warning: stored placement…", "2FA dismiss…"), and re-reads from
  0 when the file shrinks (the supervisor restarts the log per
  launch attempt), so each line is mirrored exactly once and no
  game/Proton output ever reaches the GUI log. A failure carries
  its reason in the login-status file, so the Event log reads
  "failed: no main window after login sequence (retried LOG IN
  once)" instead of just "failed".
* **Trace** (`trace.py`, `<runtime>/<name>.trace.jsonl`): one JSON
  object per line, appended across launches (the `launch` event,
  with the game pid, delimits launches), millisecond wall-clock
  timestamps (`ts`) plus a monotonic clock (`mono`), so a line
  correlates with the human log and with the other events in the
  same launch. Events: `launch{pid}`, `window_found{wid, geom}`,
  `renamed{wid}`, `placement_applied{target, actual_after}` (the
  target is the stored placement from settings.json — a shared
  slot is visible here), `click_attempt{kind, point, geom,
  pointer_before, pointer_after, coverer, outcome, reason,
  restore_skipped}`, `click_skipped{kind, reason, pointer_delta}`,
  `user_active{pointer_delta}`, `size_transition{from, to}`,
  `main_window{geom}`, `status{outcome, reason}`,
  `gate_released{outcome}`. The trace never dedups: every skip
  attempt is recorded with its reason and timestamp, which is
  what the human log's dedup hides. The writer opens lazily and
  never raises — a failed append must not take down a launch.
  The trace is additional to the human log, never a replacement.
* **Duplicate-placement warning**: at prepare time, after reading
  this account's stored placement, the supervisor scans
  `settings.json`'s `window_placements` for other accounts whose
  stored placement is within 8 px (x/y) and logs a warning naming
  them ("Warning: stored placement for <name> collides with
  <other>'s stored placement"). Placements are captured one
  account at a time from the live window position, so two accounts
  at the same spot were captured while the windows were stacked —
  and every later launch then puts both windows on the same slot.
  The warning surfaces that data bug in the log itself; it does
  not change the placement (re-capturing at distinct grid cells is
  the fix).


## Single instance

`single_instance.py`. The GUI takes a non-blocking exclusive
`fcntl.flock` on `<runtime dir>/launcher.lock` and holds it for the
process lifetime (module-level holder, so it cannot be
garbage-collected mid-run). A second copy sees the lock held, prints
"Another copy of gw2-alt-gui is already running. Use the running
launcher window." to stderr, and exits 1. Deliberately NOT a PID
file: the kernel releases the flock the moment the holder dies, so
there is no stale lock to reclaim and no PID-reuse race (the PID
written into the file is diagnostics only). The fd is `O_CLOEXEC`,
so supervisor children cannot inherit it. `--supervisor` and
`--help` bypass it (they return before the lock is taken). An
unwritable runtime dir warns and starts unguarded. There is no
attempt to raise the running window.

## GUI

`gui/main_window.py` (`GW2Window`): a horizontal `QSplitter` (account
tree left, action panel right, capped at 300 px), a filter box over
the tree, and a summary label above it plus a footer label below.
The account list shows Account Name, Status, and Last Launched
(relative time; absolute time in the tooltip). Columns are
auto-sized with a padding buffer; the splitter handle is 12 px
with opaque resize. The 2 s status poll (`poll_status`) also tails
each running account's `<name>.log` and mirrors the supervisor's
lines into the Event log (see the auto-click logging note above),
so a launch's click attempts are visible in the GUI.

Menus: **Accounts** (Add account… · Rename… · Delete… · separator ·
Select all · Select running · Clear selection), **Layout** (Save
window position · Reset window position · separator · Grid layout),
**Settings** (Settings… · Open config.sh), **View** (Refresh ·
Event log · Filter accounts · separator · Theme ▸ System / Light /
Dark). The footer keeps quick-select buttons.

`gui/dialog.py`: the Settings dialog renders one row per option in
`SETTINGS_OPTIONS` (see the config system above), grouped by
section, and writes back to `config.sh` through
`update_config_file_values()`; a dialog save applies the theme live
too. The filter deselects hidden rows, and clearing the filter does
not restore the selection — bulk actions cannot hit hidden rows.

`gui/theme.py`: one palette-derived colour set and one stylesheet.
`Theme(scheme=...)` bases its neutrals on the desktop palette for
"system", or on a fixed light (`#eff0f1` / `#232627`) or dark
(`#31363b` / `#fcfcfc`) palette when forced. The stylesheet sets the
theme text colour on `QMainWindow`, `QDialog`, `QLabel`,
`QMenuBar`/`QMenu`, and `QTextEdit#log`, and gives `QLineEdit` a
scheme-driven `input_bg` (white when not dark, card surface when
dark); combo boxes and spin boxes stay native to keep their arrows.
`GW2_THEME` persists in `config.sh` and applies live, with no
restart.

`events.py`: the event log is an in-memory, thread-safe list of
timestamped lines, shown in the Log window; it clears when the
launcher closes. The GUI's status poll also mirrors supervisor
lines into it from each running account's log file (see the
auto-click logging note above), so it is no longer GUI-process
events only.

## Safety

* **Account names** (`safety.py`): `[A-Za-z0-9_-]+` only, no leading
  `-`. Names flow into filesystem paths and xdotool regex searches,
  so anything with `/`, `..`, or whitespace is refused.
* **Exclusive lock** (`safety.ExclusiveLock`): O_EXCL + PID for
  Configure/Update; a dead pid's lock is stale and reclaimable.
* **Unmounts are verified**: `safe_unmount` tries a normal unmount,
  then a lazy one, and returns True only once the path is no longer
  a mountpoint; `upper-` / `work-` dirs are deleted only after a
  verified unmount, and never under a live mount.
* **Backups, not overwrites**: `backup_existing` moves a file aside
  to a timestamped `.bak-<timestamp>` name.
* **Memory limits**: `build_memory_limit_cmd` wraps the Wine command
  in `systemd-run` scopes from `GW2_MEMORY_MAX` / `GW2_MEMORY_HIGH`
  / `GW2_MEMORY_SWAP`; without `systemd-run` the caps are skipped
  with a warning.
* **No credentials**: no keyring, no stored passwords, no typing.
  The launcher never sees a password (see the auto-click section).

## Wayland / xdotool

All window handling is `xdotool` (X11). On a Wayland session,
`xdotool` only sees XWayland clients: whether it sees the game
depends on Wine's driver, not the session type. Wine on its X11
driver runs the game as an XWayland window (works); Wine on its
Wayland driver makes it a native Wayland window (`xdotool` blind —
rename and grid layout silently do nothing). The same blindness
applies to the stacking check (see above). Decisive pre-flight:
see the README's Wayland section — it keeps the full command
(`xdotool search --onlyvisible --name "^Guild Wars 2( - .*)?$"`).

## Testing

```bash
uv sync --dev     # dev dependencies: pytest, ruff
uv run ruff check src tests
uv run pytest -q
```

Tests are Qt-free smoke tests (no display, no game): config
round-trips and defaults, the login-click state machine (with stub
X11 worlds for the stacking check), the supervisor's cmdline /
ancestry window checks, placement parsing, theme stylesheets, and
the single-instance flock. Ruff is configured for correctness only
(`E9`, `F`) — the moved code keeps its original style.
