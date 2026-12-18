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
  safety.py        Account-name validation, shared/exclusive base flock,
                   verified unmounts, timestamped .bak backups,
                   memory limits; marker/halt wrappers over base state
  base_state.py    base-state.json (epoch, fingerprint, safety flags),
                   legacy flag folding, pure launch plan, pure
                   failure classification (Qt-free)
  tripwire.py      Copy-up tripwire for writable launches: overlay
                   game-file growth polling, budgets, disk floor
  config.py        config.sh defaults (single source of truth), Settings
                   option table, loading via bash, shell quoting, Lutris import
  launcher.py      GW2Launcher: overlays, exclusive runs, account lifecycle
  supervisor.py    Supervisor process: mount, launch Wine, hunt the
                   window, click LOG IN, write the login status,
                   guaranteed cleanup
  queue.py         Queued multi-launch worker (readiness-gated),
                   Configure markers, stop-the-world update worker, status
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
| `~/.local/share/gw2alts/` | One `<name>.dat` per account (its saved-login backup; 0-byte = not configured), `<name>.xml` graphics settings, snapshot rotation (`<name>.dat.bak` / `<name>.xml.bak`) and hash/epoch sidecar (`<name>.dat.snapshot.json`; its `epoch` field is the account stamp), an optional `upper/` template dir and `_addons/`. The backup files are the only per-account state that survives a session — overlay uppers are deleted at every supervisor exit. |
| `~/.cache/gw2alts/` | Runtime state: overlay mount dirs (`<name>/`, `upper-<name>/`, `work-<name>/`), `<name>.pid`, `<name>.log` / `<name>.err`, `update.log`, `<name>.launched` stamps, `<name>.login-status` (readiness-gate outcome), `.last-login-click` (shared click-spacing stamp), `launcher.lock`, `using_base_install.lock` (base flock), `base-state.json` + `base-state.lock` (epoch/fingerprint and the interrupted-update / base-behind safety flags). Mostly disposable; `base-state.json` is safety state and must not be deleted or edited by hand to bypass a failed update or a base-behind classification. Legacy `update_in_progress` / `base_behind` files are folded into it and removed. |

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
≥ 1 (else 90), `refresh_login_gate_timeout_secs` ≥ 1 (else 600),
`login_click_spacing_secs` ≥ 0 (else 3), and
`two_fa_dismiss_delay_secs` in 0-5 (else 3),
`two_fa_autoplay_wait_secs` in 0-60 (else 5), and
`login_final_wait_secs` in 0-60 (else 10). The 2FA button offset
parses to an (x, y) fraction tuple or None (unconfigured).

## Base state, epoch, stamps, and launch plan

`base_state.py` owns `<runtime>/base-state.json`:
`{version, epoch, fingerprint, update_in_progress, update_detail,
base_behind, base_behind_detail, updated_at}`. Writes are atomic
(temp file in the runtime dir + fsync + rename + directory fsync)
and serialized across GUI, queue, supervisors, Configure, and Update
by a short `base-state.lock` flock; callers that also hold the
base-install flock take that first, so lock order is consistent.
The legacy step-2 `update_in_progress` marker file and step-3
`base_behind` halt file fold in with OR semantics on first
read/write and are removed only after the merged JSON state is
durable, so a crash during migration cannot clear either flag.
Marker semantics do not weaken in the move: the flag is set before
`-image` starts and cleared only after `-image` and shadow-drop
both succeed, in the same transaction that records the final
fingerprint.

Missing state is a first run: it is created at an epoch one above
the highest known account stamp (at least 1), so existing accounts
with epoch-0 or missing sidecars plan as needs-refresh rather than
being assumed current. Corrupt state fails closed: ordinary reads
report both safety flags present, launches/Configure refuse with a
corrupt-state message, ordinary writes never overwrite the corrupt
record (Update writes the legacy marker file as a fallback before
`-image`), and only a fully successful Update replaces it —
preserving the corrupt bytes as `base-state.json.corrupt-<time>`
best-effort and initializing the epoch above known stamps.

The fingerprint is exactly `Gw2.dat` size + `mtime_ns` and exe
name + size + `mtime_ns` in the base game dir (missing files are
nulls; appearing/disappearing is a change). It is checked at GUI
startup, before each queue enqueue, in each supervisor before
setup, after Configure save-back, and recorded by successful
Update completion. A change bumps the epoch and logs which fields
changed; no change means no bump, so a no-op Update does not force
refreshes *if* `-image` leaves size/mtime unchanged — that mtime
behaviour is unverified live. While `update_in_progress` is set the
check is deferred (the base may be partial) and successful Update
records the final fingerprint atomically with clearing the flags.
The fingerprint is a hint, never a safety mechanism: a false bump
costs an unnecessary writable refresh, a missed change degrades to
an ambiguous-failure message, and neither can create disk danger —
the flock, identity guard, and copy-up tripwire remain the safety
mechanisms. Checking at startup/enqueue is what covers updates
done outside the launcher (e.g. Lutris).

Each account's stamp is the `epoch` field of its snapshot sidecar
(`<name>.dat.snapshot.json`, beside the backup — the one source of
truth): the base epoch at which its saved login was last refreshed.
Missing/corrupt sidecar, epoch 0, and invalid values read as
unknown. Snapshot stamps the epoch captured when the writable
launch started (an external change during the session bumps the
epoch at teardown check, so that snapshot correctly plans as
needs-refresh again), and only after the new backup is durable —
the pre-rename sidecar carries the previous stamp, so a crash
mid-snapshot never marks an old backup refreshed. Configure
save-back checks the fingerprint first (Configure may patch the
base) and stamps the configured account at the resulting epoch.
A writable launch that does not snapshot leaves the stamp behind,
so the next plan refreshes again. Seeding inherits the backup's
stamp and never advances it.

The launch plan is a pure Qt-free function
(`base_state.launch_plan`) of explicit disk state — backup
verified?, stamp, epoch, upper `Gw2.dat` presence (upper dir
directly; template/crash residue only, since uppers are ephemeral),
interrupted-update flag, base-behind halt, corrupt state — returning
state, mode, human "why", and recommended action. Precedence is
fail-closed first: blocked (corrupt / interrupted update) → refuse,
offer Update; not set up (missing/empty/unverified backup) →
refuse, offer Set up login; holds own game copy (upper `Gw2.dat`)
→ refuse, offer Update or Reset; needs refresh (stamp unknown,
behind, or mismatched) → writable tripwired, or refuse while the
base-behind halt is set; ready (stamp = epoch, no shadow) →
read-only, unaffected by the halt. The plan is logged with its why
at GUI startup (every account, with a clear first-run line), at
enqueue, and in each supervisor's log/trace. The plan drives the
single Launch button (see "One Launch action" below): it picks each
account's mode, so there is no pressed mode to mismatch.

Failure classification is likewise pure
(`base_state.classify_failure`) and wired into supervisor
login-status reasons, mirrored log lines, trace, and `.err`, plus
Update failure logs. Read-only exit before a window classifies
archive-behind → [Update]. Read-only login-sequence failure with a
current stamp is ambiguous (pending patch, 2FA, network, throttle)
→ [Update] / [Refresh login]. Stale/unknown stamp →
login-not-refreshed. Writable failure → refresh-failed, stamp stays
behind. Tripwire → base-behind (step 3). Update failure →
update-incomplete, flag stays (step 2). Nothing auto-escalates:
a network/2FA failure must not cause a second login by itself; the
message names the user's options (buttons for them are step 5).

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
("login phase resolved (failed: ambiguous login failure …)"), and
the gate also releases when the supervisor process exits or on a
per-mode timeout, so a dead window can never wedge the queue —
every wait has a timeout (Gw2Launcher's indefinite waits are the
bug, not the feature). Read-only launches gate for
`GW2_LOGIN_GATE_TIMEOUT_SECS` (default 90 s); writable refresh
launches gate for `GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS` (default
600 s), because a refresh may patch `Local.dat` before login can
resolve and the patch size/time is unknown — 90 s can expire
mid-patch and let the next start overlap the refresh's patch/click
phase. The gate only serializes starts; the copy-up tripwire, the
single-normal-launch limit, and `GW2_MAX_CLIENTS` bound actual
concurrency/disk risk if it expires. The worker knows each launch's
mode and selects the timeout at spawn; enqueue updates the timeouts
a running worker uses for its next spawn. `GW2_MAX_CLIENTS`
still caps concurrently RUNNING games and `GW2_LAUNCH_DELAY` is
still the minimum gap between starts; the gate is additional.
A stale status file is cleared before spawning, so a leftover from
an earlier run cannot satisfy the gate early. Accounts already
queued or running are skipped; Stop Queue clears pending launches
and leaves running games alone. The worker exits only when the
queue is empty AND no supervisors are running. The cost is
throughput: 21 accounts take longer wall-clock to all reach login,
but each one lands instead of fighting the others for foreground.

Before queueing, the GUI path checks the base fingerprint and logs
each account's launch plan (above); corrupt/unwritable base state
refuses fail-closed. Launches are refused at enqueue time while
stop-the-world update maintenance is active or an interrupted
update is flagged — never queued into the maintenance window. The
worker re-checks before spawning, and each supervisor re-checks
base state and the base lock itself, so bypassing the queue does
not bypass the gate.

**One Launch action** (`launch_batch.py`, `queue.prepare_launch_batch` /
`enqueue_batch`; the GUI's `launch_names`). The GUI has a single Launch
button; it never asks for a launch mode. Each selected account's
`launch_plan` is resolved into a `LaunchBatch`: `ready` accounts launch
read-only, `needs-refresh` accounts launch writable (no `-shareArchive`,
`--normal-launch` on the supervisor command) under the copy-up
tripwire, `not-set-up` and `holds-own-game-copy` are refused until
Configure / a confirmed overlay cleanup, and accounts already running or
queued are skipped. Refresh launches are enqueued before read-only ones,
so a stale base is discovered before any read-only client starts
against it. Any number of writable launches may be queued or running:
the protection against the ~94 GB archive being copied into overlays is
the tripwire plus the serialised login gate (one account in its
login/patch phase at a time, 600 s refresh gate), not a launch-count
limit. Anything that must happen to the SHARED base first (an
interrupted update, corrupt base state, or the tripwire's `base_behind`
halt) makes the batch `needs_update`: nothing is queued, the GUI asks
once, runs the single stop-the-world update, then re-resolves and
resumes the same selection (`_update_outcome`, consumed on the GUI
thread by `poll_status`). While `base_behind` is flagged every launch is
refused at enqueue and the worker cancels everything queued (a
read-only client against a stale archive crashes on startup); a
successful Update clears the halt. The button label is a short
`Launch N`; the plan sentence ("1 will refresh login first") sits on a
hint line under it. Refresh-login (force writable) is
Accounts → Refresh login; Update and Unmount overlays live in the
Maintenance menu.

**Supervisor** (`supervisor.py`, one process per account):

0. Fail-closed base gate: check the base fingerprint (capturing
   epoch/stamp for classification and snapshot stamping); corrupt
   state refuses, and if `update_in_progress` is flagged, refuse
   ("Launch refused … Update didn't finish …", mirrored to the GUI
   log, reason in the login status, game never starts, no overlay
   cleanup — this supervisor mounted nothing). Otherwise take the
   **shared** base-install flock (`safety.BaseLock`,
   `using_base_install.lock`) for the supervisor's whole life; if
   maintenance holds it exclusive, the shared attempt is refused
   the same way. The flag is checked first so its message wins;
   the lock then closes the race with an update starting after the
   check (the flag is written under the exclusive lock). The lock fd is passed to the game
   child (`pass_fds`), so an orphaned game keeps blocking
   maintenance after its supervisor dies — best effort through
   the umu/Proton tree, whose fd preservation cannot be
   guaranteed from here; the supervisor's own hold is primary.
   Release is close-only, never `LOCK_UN`: flock lives on the
   open file description, and an explicit unlock would drop it
   even while the inherited game fd still holds it. The lock is
   released last in cleanup, after unmount and upper deletion.
   A writable launch additionally refuses before setup while the
   `base_behind` halt is flagged (a previous writable
   launch tripped the copy-up tripwire; the remedy is a
   successful Update) or when free space on the runtime
   filesystem is below the writable floor (2 GiB backstop — the
   tripwire bounds copy-up, so the floor only covers patching,
   cache, and logs). Read-only launches skip both checks.
1. `check_reqs()` (fuse-overlayfs, xdotool, wine command, prefix
   exists), then `setup_dirs()` — including the drive check: the
   runtime dir and the Wine prefix must be on the same filesystem,
   or every launch copies the whole install.
2. `setup_account()`: identity first, then the mount. The
   account's saved login must verify before anything is mounted
   (`verify_account_backup`): `<name>.dat` exists, is non-empty
   (0-byte is the unconfigured marker), and — when a snapshot
   sidecar exists — its hash matches the sidecar's current or
   previous hash (either slot verifies, so a crash mid-snapshot
   still launches). Otherwise the launch is refused
   (`IdentityRefusalError`, logged as "Launch refused …" and
   carried in the login-status reason): launching an unconfigured
   account would show the base install's main login through the
   overlay's lower layer, silently presenting the wrong account.
   Then `fuse-overlayfs -o lowerdir=<prefix> -o
   upperdir=upper-<name> -o workdir=work-<name> <runtime>/<name>`,
   verified with `os.path.ismount` (a success return that leaves
   nothing mounted raises). A stale mountpoint dir left by a crash
   is moved aside to a timestamped backup, never launched against.
   Identity files are seeded from the verified backup (and the
   account's `<name>.xml`, else the template
   `GFXSettings.<exe>.xml`) into the overlay's
   `drive_c/.../AppData/Roaming/Guild Wars 2/`: presence is
   checked in the **upper dir directly**, never through the mount
   (through the mount the base's `Local.dat` shows through the
   lower layer, so a "missing" check would never fire), and the
   account files always win — a template-upper or crash-residue
   `Local.dat` is replaced unless already byte-identical, so it
   can never silently become the account's identity. Seeding
   writes into the upper before mounting (the normal path: uppers
   are fresh each launch), or through the mount when the overlay
   is already mounted (crash residue). An optional `data/_addons/`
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
   On a writable launch the supervisor also polls the copy-up
   tripwire (`tripwire.py`) every 0.5 s for the whole session —
   sliced sleeps inside the hunt loop, so archive growth is
   caught within one poll interval even while the loop idles
   after login resolves (a mid-session growth is still a patch
   download). It stat-walks the game-file subtree in BOTH
   `upper-<name>` and `work-<name>` plus the whole work dir:
   fuse-overlayfs may stage copy-up in the workdir and rename it
   into the upper at the end, and which staging location it uses
   could not be measured in the development sandbox (no
   fuse-overlayfs binary, no `/dev/fuse`), so both are watched
   regardless. Growth is baseline-relative (baseline measured
   after setup, before the game starts; template/crash-residue
   files do not false-trip, and a pre-existing upper `Gw2.dat`
   is classified in the log as "holds own game copy", kept, and
   only growth beyond it trips). Any `Gw2.dat` growth trips;
   other game files (exe/bin/temp, addons excluded) trip beyond
   a 128 MiB budget (a metadata touch copies the whole ~43 MB
   exe up, so the budget tolerates benign touches; a real patch
   trips on the archive anyway); whole-work growth trips beyond
   512 MiB (anonymous staging). Apparent size is the trip key,
   conservatively; allocated blocks are recorded alongside, so
   live telemetry settles whether copy-up reflinks on btrfs. On
   a trip the client is terminated through the normal teardown
   (verified unmount, upper deleted with the partial copy), the
   snapshot is forced off even if the terminated game's `wait()`
   returns 0, the `base_behind` halt is flagged in base-state.json,
   and the
   classification rides one GUI-mirrored log line ("Base behind
   … Run Update game files …"), the trace (`tripwire` events),
   the `.err` file, and — when login had not yet resolved — the
   login status (`base-behind` outcome). No retry. Read-only
   launches never poll: shared mode cannot write the archive.
5. **Cleanup is guaranteed**: signal handlers (`SIGTERM`, `SIGINT`)
   raise, and `try/finally` + `atexit` run `cleanup()`, which
   terminates the game (10 s grace, then kill), runs `wineserver -k`
   so the overlay is not busy, snapshots and measures the upper
   (below), unmounts, deletes the `upper-` / `work-` dirs only
   after a *verified* unmount, and removes the pid file. A killed
   supervisor still unmounts. A nonzero game exit is retried once.
   Because the upper is deleted here, the identity files are
   snapshotted back to the account backup first — but only when
   ALL of: the launch was writable (a read-only client's
   `Local.dat` is never saved back), the login resolved `launched`
   (a launch that never logged in may hold a credential-less
   `Local.dat`), and the teardown is clean, precisely: the game's
   final `wait()` returned 0, i.e. it exited on its own — not
   terminated by cleanup, not killed (signal exit code), not
   crashed (nonzero exit). The snapshot reads the upper dir
   directly, rotates `<name>.dat` to `<name>.dat.bak` (same for
   the GFX xml), writes the hash sidecar, then atomically replaces
   the backup (temp + fsync + rename); the sidecar is written
   before the backup rename and records both hashes, so a crash
   anywhere in the sequence leaves a backup that still verifies;
   the sidecar epoch stamp advances only after the new backup is
   durable (above). A missing/empty overlay `Local.dat` keeps the
   existing backup.
   Every skip is traced with its reason; a failure is logged
   distinctly ("Snapshot failed …") and never breaks cleanup.
   Teardown also records upper-growth telemetry — the game-file
   subtree size in the upper (apparent and allocated bytes) and
   whether `Gw2.dat` is present, plus the tripwire's peak values
   on a writable launch — in the per-account log and as a trace
   event, the running answer to whether writable launches write
   the archive (copy-up). Without the snapshot, a writable launch's patched
   `Local.dat` died with the upper and the next read-only launch
   re-seeded the stale backup and failed login ("Download
   failed!").

**Base-prefix maintenance** (`launcher.py` + `queue.py`: Configure
and Update). Both run the game writable on the shared base prefix,
so both take the **exclusive** base flock non-blocking
(`safety.BaseLock`); supervisors hold it shared, so maintenance is
refused while any client runs, and a supervisor starting during
maintenance is refused shared. The lock file is never unlinked on
release (unlinking would split the lock across inodes); the kernel
releases flock on holder death, so there is no stale-lock reclaim
and no PID-reuse race. The kind of run is the method called —
`run_configure` vs `run_update_image_locked` — never inferred from
`-image` appearing in args (a stray `-image` in `GW2_FLAGS` is
stripped from Configure's args with a warning).

*Configure* stages one account's `Local.dat` / graphics file onto
the base prefix (base originals moved to `.bak` first; a stranded
`.bak` is moved to a timestamped backup, never overwritten), runs
for a manual login, then saves the fresh files back — previous
backup rotated to `<name>.dat.bak` / `<name>.xml.bak`, snapshot
sidecar refreshed — and restores the base originals, even on a
crash. Staging failure discards the partial stage and restores the
base; the account backup is untouched. Configure is refused,
naming the accounts, while any account is running or mounted (it
does not close them), and while an interrupted update is flagged
or base state is corrupt (the base may be partial; the remedy is
Update). After save-back the fingerprint is checked and the
configured account stamped current (above). A nonzero
game exit does not raise — it is the user closing the game.

*Update* is stop-the-world and account-independent
(`queue.update_worker`). The GUI confirm lists running accounts
(to be closed), queued launches (cancelled), and mounted overlays
(unmounted and deleted); selection does not drive the count.
Maintenance is claimed synchronously on confirm, so launches are
refused from the click, not from thread start. The worker stops
the queue, closes clients through the graceful close path and
waits for supervisors to exit — graceful exit is what lets a
writable launch snapshot; nothing is force-killed, and a client
still running at the timeout aborts the update before anything
starts. Then every overlay is unmounted/deleted (changing the
lower layer under a mounted overlay is unsupported; any failure
aborts the same way), the exclusive lock is taken (unavailable —
orphaned game holding the inherited shared fd, external
maintenance — aborts), and only then is `update_in_progress` set
in base-state.json (atomic + fsynced; legacy marker fallback only
while the JSON state is corrupt). `-image` runs **once**, staging no
account file: the base's own `Local.dat` / GFX (the main login)
are moved aside first and restored after, discarding whatever
credential-less rewrite the updater left, so neither the main
login nor any account backup/sidecar is ever at risk on the base.
Output goes to `update.log` (one run, one log; per-account logs
are truncated by launches). One retry on a nonzero exit, as
before. Shadowed game files are then dropped from every
account's upper (`Gw2.dat`, `Gw2-64.exe`, `bin/`, `bin64/` —
never `Local.dat` / GFX; unmounted only, since deleting through
the mountpoint would whiteout the lower file; normally a no-op
after stop-the-world cleanup deleted the uppers, kept for
residue). Only after `-image` **and** the shadow-drop succeed does
successful-update completion record the final fingerprint (epoch
bump iff it changed), clear both safety flags, and replace corrupt
state if present — one base-state transaction. Failure,
interruption, or a failed shadow drop leaves the flag set across
GUI restarts: launches and Configure refuse with "Update didn't
finish" (or the corrupt-state message) until a successful Update
clears/replaces it, and the failure log carries the
update-incomplete classification. An abort before the flag is
written leaves no new flag; a pre-existing flag/corrupt state is
likewise only cleared/replaced by success.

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
  "Warning: stored placement…", "2FA dismiss…", "Launch refused…",
  "Snapshot…", "Upper telemetry…", "Base behind…", "Launch plan…",
  "Login classification…"), and re-reads from
  0 when the file shrinks (the supervisor restarts the log per
  launch attempt), so each line is mirrored exactly once and no
  game/Proton output ever reaches the GUI log. A failure carries
  its classification in the login-status file, so the Event log
  reads "failed: ambiguous login failure (stamp current): pending
  patch, 2FA, network, or throttle; choose [Update] or [Refresh
  login]; no auto-escalation" instead of just "failed".
* **Trace** (`trace.py`, `<runtime>/<name>.trace.jsonl`): one JSON
  object per line, appended across launches (the `launch` event,
  with the game pid, delimits launches), millisecond wall-clock
  timestamps (`ts`) plus a monotonic clock (`mono`), so a line
  correlates with the human log and with the other events in the
  same launch. Events: `base_state{message, epoch, bumped}`,
  `launch_plan{state, mode, why, action, stamp, epoch}`,
  `launch{pid, normal}`, `window_found{wid, geom}`,
  `renamed{wid}`, `placement_applied{target, actual_after}` (the
  target is the stored placement from settings.json — a shared
  slot is visible here), `click_attempt{kind, point, geom,
  pointer_before, pointer_after, coverer, outcome, reason,
  restore_skipped}`, `click_skipped{kind, reason, pointer_delta}`,
  `user_active{pointer_delta}`, `size_transition{from, to}`,
  `main_window{geom}`,
  `classification{classification, message, action, auto_escalate}`,
  `status{outcome, reason}`, `gate_released{outcome}`,
  `snapshot{taken, reason?, dat_bytes?, gfx_bytes?, epoch?,
  epoch_stamped?}` (the teardown identity-snapshot decision),
  `upper_telemetry{game_dir_present, game_dir_bytes,
  gw2_dat_present, gw2_dat_bytes}` (upper game-dir size at
  teardown — copy-up evidence). The trace never dedups: every skip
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
* **Base lock** (`safety.BaseLock`): shared/exclusive flock on
  `using_base_install.lock`. Supervisors hold shared for life
  (fd inherited by the game child as an orphan backstop);
  Update/Configure take exclusive non-blocking. Kernel-released
  on death; the file is never unlinked. The
  `update_in_progress` flag in `base-state.json` blocks launches
  and Configure after a failed/interrupted update (corrupt state
  blocks the same way) until a successful Update clears/replaces
  it.
* **Copy-up tripwire** (`tripwire.py` + `safety` base-behind
  state): writable launches poll overlay game-file growth and
  are stopped/classified base-behind on archive copy-up, bounding
  disk use to ~one poll interval of writes instead of a ~94 GB
  archive copy; later writable launches halt until a successful
  Update. See Launch flow step 4.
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
