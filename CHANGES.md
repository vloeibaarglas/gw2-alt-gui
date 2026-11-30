# Fixed copy — change log vs upstream

Built 2026-11-25 from nunya83/gw2-alt-gui @ `d286f79` and
Iiridayn/gw2-linux-multibox-launcher (506-line `gw2-alt.sh`). Every item
below maps to the fix plan at
`~/workspace/goals/gw2-multi-alt-launcher-fixed-copy/files/fix-plan.md`
and the audit at `~/workspace/gw2-alt-gui-audit.md`.

## gw2-alt-gui/gw2-alt-gui.py

### 1. Account-name validation (plan GUI-1, audit §1)
- New `validate_account_name()` / `is_valid_account_name()`:
  `^[A-Za-z0-9_-]+$`, reject leading `-`, empty, `..`, `/`, whitespace.
- Enforced at every entry point: Add Account prompt (both Qt and Tk),
  `create_account_marker`, `rename_account`, `delete_account`,
  `setup_account`, `cleanup_account`, `close_account`, `kill_account`,
  `run_exclusive`, `supervisor_main`, `activate_window`,
  `launch_batch_worker`.
- `list_accounts()` skips on-disk `*.dat` stems that fail validation, so a
  planted bad name can never flow into path/xdotool operations.
- All `xdotool search --name "Guild Wars 2 - {name}"` calls now use
  `re.escape(name)`; the supervisor's window search already used `--pid`
  ancestry and keeps doing so.

### 2. Exclusive-mode lockfile (plan GUI-2, audit §2)
- New `ExclusiveLock` (`using_base_install.lock`, same name as upstream):
  created with `O_EXCL`, records the holder pid, reclaims a lock whose pid
  is dead, refuses a second concurrent Configure/Update, released only by
  its holder.
- `run_exclusive()` acquires the lock and refuses while the account is
  running in an overlay (pid file present or mountpoint live).

### 3. Supervisor guaranteed cleanup (plan GUI-3, audit §3)
- `supervisor_main` rewritten: SIGTERM/SIGINT handlers raising
  `_SupervisorShutdown`, `try/finally`, and an `atexit` backstop (guarded
  so cleanup runs exactly once).
- Cleanup order: terminate the game process if alive → `wineserver -k` →
  `cleanup_account()` (unmount, verified) → remove pid file.
- New `safe_unmount()`: normal `fusermount -u`, lazy `-uz` fallback,
  returns True only once the path is no longer a mountpoint.
- `cleanup_account()` now runs `wineserver -k` first, raises instead of
  silently deleting when the unmount fails, and deletes upper/work dirs
  only after a verified unmount (orphaned upper/work dirs without a
  mountpoint are still removed).
- A setup failure after a successful mount unmounts before `.err` is
  written (cleanup runs before the `.err` write in the exception path).

### 4. Safe `.bak` handling in `run_exclusive` (plan GUI-4, audit §4)
- `run_exclusive()` split into a locking wrapper + `_run_exclusive_locked()`.
- Stranded `Local.dat.bak` / `GFXSettings.*.bak` are moved to a
  timestamped backup via `backup_existing()` — never overwritten.
- Whole swap+run wrapped in `try/finally` (`_restore_exclusive_files`)
  so any failure restores the real files.
- Restore moves the real files back (`shutil.move`), never copies, so no
  stale `.bak` accumulates. Retry-once on nonzero game exit (upstream
  behaviour) added here too.

### 5. Startup checks (plan GUI-5, audit §5–6)
- `check_reqs()` is now actually called: at GUI startup (both Qt and Tk
  windows) and at supervisor startup. It also checks the wine binary and
  gives install hints in its error messages.
- Wayland: GUI warns at startup on a Wayland session; the supervisor warns
  if xdotool never sees a game window during the run, with the decisive
  pre-flight command. (Session type alone is not treated as decisive.)

### 6. Restored upstream features (plan GUI-6, audit §7)
- Per-account RAM caps: `load_config()` now reads `GW2_MEMORY_MAX` /
  `GW2_MEMORY_HIGH` / `GW2_MEMORY_SWAP` from `config.sh`;
  `build_memory_limit_cmd()` builds the `systemd-run --user --scope`
  prefix (with a clear warning when the cgroup memory controller is not
  delegated); the supervisor launches wine under it.
- `_addons` overlay support in `setup_account()`: `data_dir/_addons` is
  copied into the overlay's `.../Guild Wars 2/addons/`.
- Retry-once on nonzero game exit in both `run_exclusive()` and the
  supervisor launch loop.
- Launcher-vs-game window distinction: new `_is_game_window()` checks
  `WM_NORMAL_HINTS` via `xprop` (fixed-size min==max = launcher/patcher,
  skipped) in the supervisor's window hunt.

### 7. Smaller items (plan GUI-7, audit §8)
- `USER` env: new `current_username()` (getpass → `$USER`/`$LOGNAME` →
  home-dir name); all `os.environ['USER']` uses replaced.
- `save_settings()` is atomic (write temp + `os.replace`).
- `kill_account()` runs `wineserver -k` for the overlay after SIGTERM.
- `launch_batch_worker()` preserves the `--tk` flag when re-execing the
  supervisor.
- Clear error when the template GFX file is missing (instead of a bare
  `FileNotFoundError` from `shutil.copy`).
- Stale mountpoint dir treated as not-mounted: `setup_account()` moves a
  non-mounted runtime dir aside (timestamped) instead of copying files
  into a plain directory; `poll_status()` (both UIs) reports
  "Mounted (Idle)" only when the path is actually a mountpoint.
- Supervisor always writes the pid file once the game process exists
  (wine pid immediately, replaced by the real game pid when found), even
  if the window never appears.

## gw2-linux-multibox-launcher/gw2-alt.sh

### 1. Validate and quote `$1` (plan upstream-1, audit §1)
- New `validate_name()`: same character class as the GUI, plus the
  pre-existing "may not start with `_`" rule.
- Called in the main dispatch loop (replacing the old `_`-only check) and
  at the top of `setup()`, `runexclusive()`, `run()`, and `remove()`
  (defense in depth — `remove()` is also called from `run()`'s timeout
  path). All `$1` uses were already quoted; none are now unvalidated.

### 2. Drive mismatch refuses (plan upstream-2, audit §2)
- The `rm -r "$GW2_ALT_RUNTIME_DIR"` on drive mismatch is gone; the
  script now refuses with instructions and exits 1, leaving the runtime
  dir intact.

### 3. Trap in `run()` (plan upstream-3, audit §3)
- New `_run_interrupted()`: `wineserver -k`, drop the pid file, `remove()`
  the overlay. Installed as an INT/TERM trap at the top of `run()`,
  cleared on normal exit — matching `runexclusive`'s existing trap.

### 4. `.bak` timestamped-backup rule (plan upstream-4, audit §4)
- `runexclusive()` moves a pre-existing `Local.dat.bak` to a timestamped
  backup before staging, and restores with `mv` instead of `cp` so no
  stale `.bak` accumulates.

### 5. `setname` timeout (plan upstream-5, audit §5)
- `setname()` now gives up after 120 s (overridable via
  `GW2_ALT_SETNAME_TIMEOUT`, for tests) with a warning that names the
  Wayland-driver possibility, instead of looping forever.

### 6. `list()` handles names with spaces (plan upstream-6, audit §6)
- Rewritten without `xargs`: globs `*.dat` (nullglob + nocaseglob),
  one name per line through `sort | paste`.

### Also
- `GW2_WINE_USER` falls back to `id -un` when `$USER` is unset.
- Exclusive lockfile: a lock whose pid is dead is now reclaimed as stale
  instead of blocking forever (same rule as the GUI lock).

## Not changed
- READMEs, LICENSE, images, and upstream attribution are preserved as-is,
  except a short "fixed copy" note added to `gw2-alt-gui/README.md`.
- No behaviour change for valid account names on a working X11 setup other
  than the safety checks above; the GUI layout, Lutris import, and
  Configure/Run/Update flows are unchanged.

## Fork v2 — queued launching, event log, config flags

Built on the fixed copy above, pushed to vloeibaarglas/gw2-alt-gui.

- `GW2_MAX_CLIENTS` (config.sh, default 4): max game clients running at
  once. Read as an int in `load_config`, clamped to >= 1, default 4 when
  missing or invalid. Written into the default config and the Lutris
  import output.
- Queued multi-launch: Run appends the selected accounts to a shared
  queue served by a single worker thread; the worker starts the next
  supervisor only when fewer than `GW2_MAX_CLIENTS` supervisors are
  alive, keeping the launch delay between starts. A slot frees when a
  supervisor process exits (closed, crashed, or setup-failed). Run while
  a queue is draining appends to it; already-queued/running accounts are
  skipped. New "Stop Queue" button clears pending launches (running
  games are left alone). Queued accounts show "Queued" in the list.
  Queue applies to Run only; Configure stays exclusive, Update unchanged.
- `GW2_DISABLE_WAYLAND_WARNING` (config.sh, default "0"): set to "1" to
  hide the Wayland/xdotool warning at startup (both Qt and Tk).
- Event logger (replaces the transient-popup idea): a "Log" button in the
  toolbar opens a non-modal, scrollable, live-updating log window with
  timestamped events — launches, supervisor exits, close/kill/cleanup,
  configure, update, add/rename/delete, grid layout, queue events.
  In-memory session log.
- Help removed: Help button, both `show_help` methods, and `HELP_TEXT`.
- Delete confirmation: already present in both GUIs (Qt `QMessageBox`
  question, Tk `askyesno`) — verified, no change needed.

## Fork v3 — placement, last-launched, UI redesign, config-first

Everything after v2, 2026-11-29–30. The auto-login typer and all
keyring/credential functionality were built, then removed at the
maintainer's direction — the launcher stores no passwords and types no
credentials; first login is manual through Configure.

- Per-account window placement: Capture Placement saves the running
  game window's position/size; it is restored on the next launch.
  Placement lives in a per-item tooltip (Qt) / the status bar (Tk),
  not in the Status cell.
- Skip 0-byte `.dat` markers when staging `Local.dat`: a fresh
  account's 0-byte marker used to be copied over as a 0-byte
  `Local.dat`, which the game cannot open ("unable to open archive
  file"). Both staging sites (Configure and Run) now copy only when
  the `.dat` exists AND is non-empty, so a fresh account starts with
  no `Local.dat` and the typer-free manual login saves a real one back
  on close.
- Last-launched tracking: the supervisor writes
  `~/.cache/gw2alts/<name>.launched` (ISO-8601 UTC) only after the
  game window is renamed to `Guild Wars 2 - <name>` AND a follow-up
  search finds that window alive under the new name. Configure,
  spawn-only, and stuck-on-Initializing launches do not count.
  Displayed as relative time floored to the nearest unit ("just now",
  "N minute(s)/hour(s)/day(s) ago") plus "(MM/DD/YY, h:MM AM/PM)"
  local time, or "Never". Rename moves the stamp, delete removes it.
- Status: Configure runs show "Running (Configure)" instead of
  "Stopped" (module-level `_CONFIGURING` set + lock, cleared in
  `run_blocking`'s finally); Run still shows "Running", queued
  accounts "Queued".
- UI audit + redesign: 980x560 window (min 780x430) in both GUIs;
  toolbar grouped by task with separators and tooltips; action panel
  split into titled Launch / Maintenance groups; plain-language labels
  ("Configure (first login)", "Update game files", "Close window",
  "Force quit", "Unmount overlays", "Delay (s):"); Status 200px /
  Last Launched 250px columns; double-click hint under the list; live
  status bar ("N accounts · M running · K queued" + selected account's
  saved placement); log window monospace with Clear + Close.
- Button standardization: every button 30px high in both GUIs,
  uniform width per container (panel buttons full width, toolbar row
  shared equally).
- Grid Layout screen/aspect-ratio moved to config.sh:
  `GW2_GRID_SCREEN` (default 0) and `GW2_GRID_AR` (default "16:9");
  the controls were removed from both GUIs; Grid Layout reads config.
- Config auto-append: missing known `GW2_*` exports are appended
  with defaults under a "# Options added by the launcher" header at
  startup and on Lutris import. Existing values — even non-default —
  and comments are preserved byte-for-byte; commented-out lines count
  as present; a second run appends nothing.
- Settings dialog: one row per `config.sh` option (29 rows: Launcher
  / Grid layout / Memory limits / Wine environment /
  Lutris-GPU-optional), config.sh path shown in the header; checkbox
  for booleans, spinbox for integers, decimal spinbox for the launch
  delay, editable dropdown for the aspect ratio, text for
  paths/commands/flags. Save writes changed values to `config.sh` on
  disk (live line updated in place, commented line replaced in place,
  missing line appended, values shell-quoted so paths with spaces
  round-trip), reloads into the running launcher with no restart, and
  logs option names only, never values. Cancel discards. Validation:
  `GW2_MAX_CLIENTS` >= 1, `GW2_GRID_SCREEN` >= 0, aspect ratio must
  match N:M, flags reject `/` and newlines. Only
  `GW2_DISABLE_WAYLAND_WARNING` is labelled "takes effect on next
  restart". Both GUIs widened to 1080x560 (min 980x430). The Delay
  field is not in the dialog.
- Menu bar: the top toolbar row is replaced by a menu bar (Qt
  `QMenuBar` / Tk `Menu`) with dropdown groups Account (Add Account /
  Rename / Delete), Placement (Capture Placement / Clear Placement),
  Config (Settings / Edit Config), View (Refresh / Log). Every item
  calls the same handler its button called. No keyboard shortcuts.
- Launch delay moved to config.sh as `GW2_LAUNCH_DELAY` (default
  "5"). The Launch-panel Delay field stays as a per-batch override
  only (initializes from config, never writes `config.sh`);
  `settings.json` `launch_delay` persistence removed — config.sh is
  the single source of truth. The field re-syncs after a Settings
  save.
