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

## Refactor — UV project + modules

Branch `refactor/uv-project`, off main `88fdc5e`. No behaviour change for
valid accounts on a working setup; the entry point and the code layout
change, everything the launcher does does not.

### UV project

- `pyproject.toml` (declarative): `[project]` name `gw2-alt-gui`,
  `requires-python >=3.11`, dependency `PySide6`,
  `[project.scripts] gw2-alt-gui = "gw2_alt_gui.__main__:main"`,
  hatchling build, `[tool.ruff]` + `[tool.pytest.ini_options]`;
  `uv.lock` committed; `.python-version` pins 3.12; `.gitignore` covers
  `.venv/`, `__pycache__/`, `*.pyc`.
- Entry point migration: `python3 gw2-alt-gui.py` is gone. Run
  `uv sync && uv run gw2-alt-gui` (or `uv run python -m gw2_alt_gui`).
  The launch queue spawns supervisors as
  `python -m gw2_alt_gui --supervisor <name>` instead of re-execing a
  script path, so it works from the installed console script too.
- `__main__.py` dispatches `--supervisor` before importing Qt, so the
  supervisor process no longer imports a GUI toolkit at all (the old
  single file imported PySide6/tkinter in every supervisor). `--help`
  prints usage and exits 0 without touching a display.

### Modules (`src/gw2_alt_gui/`, src layout)

- `constants.py` — paths, `BUTTON_HEIGHT`, `DEBUG`.
- `events.py` — in-memory event log.
- `proc.py` — subprocess wrappers with DEBUG logging.
- `safety.py` — account-name validation, `ExclusiveLock`,
  `safe_unmount`, `backup_existing`, memory-limit command.
- `config.py` — config defaults, Settings option table, `load_config`,
  `settings.json` load/save, shell quoting, Lutris import. It never
  imports Qt: the Lutris prompt goes through `ensure_config_exists()`
  callbacks supplied by `__main__`, and the Settings-save reload moved
  to `GW2Window.reload_config()` (it builds a `GW2Launcher`, which
  `config.py` cannot import without a cycle).
- `launcher.py` — `GW2Launcher` + `get_drive` / `get_game_exe`.
- `supervisor.py` — `supervisor_main`, `_is_game_window`.
- `queue.py` — launch queue + worker, Configure markers, status helpers,
  `update_batch_worker`.
- `placement.py` — window placement capture/apply.
- `tracking.py` — last-launched record/read/format.
- `windows.py` — xdotool helpers, `get_monitors`, grid layout.
- `gui/dialog.py` — Qt `SettingsDialog` only.
- `gui/main_window.py` — Qt `GW2Window` only.
- `tests/` — pytest smoke tests that run with no display and no game
  (validation, shell-quote round-trip, defaults single-source, geometry
  parsing, last-launched formatting).

### Removed

- **Tkinter fallback removed** (one-line note per the README rule; the
  detail lives here): `GW2TkWindow`, `SettingsDialogTk`, `_ToolTip`,
  the `--tk` flag, `USE_PYSIDE` branching, and `import tkinter` are
  gone — about 600 lines of duplicated GUI (a second Settings dialog
  and a second main window). PySide6 is now the only GUI and a hard
  dependency. Jerry runs the Qt GUI; the fallback was untested dead
  weight that doubled every UI change. Deleted
  `images/user_interface_tk.png` with it; the README mentions Tkinter
  only in its one-line removal note, and `tests/test_no_tkinter.py`
  fails the build if any Tk reference creeps back.
- **Duplicated config defaults removed:** `CONFIG_TAIL_DEFAULTS` listed
  the same five options as `CONFIG_DEFAULTS` with a comment begging to
  keep them in sync. One list is now the source of truth;
  `CONFIG_TAIL_NAMES` holds only the tail option *names*, and
  `_config_tail_lines()` renders their values from `CONFIG_DEFAULTS`.
  Generated `config.sh` output is byte-identical.
- **`reload_launcher_config()` removed from `config.py`** (moved, not
  dropped): it built a `GW2Launcher`, which would have made `config.py`
  import `launcher.py` while `launcher.py` reads config paths — a cycle.
  The same code now lives as `GW2Window.reload_config()`.

### Kept, verified live (not dead code)

- `get_monitors()` — called by `perform_grid_layout()`; kept in
  `windows.py`.
- `update_batch_worker()` — called by both GUIs' Update action; kept in
  `queue.py`.
- `is_valid_account_name()` — called by `GW2Launcher.list_accounts()`
  to skip planted bad names; kept in `safety.py`.
- `check_reqs()` — called at GUI startup and supervisor startup; kept.
- Lutris auto-detect, all safety fixes, queued launching, placement,
  last-launched, event log, menu bar, Settings dialog, grid layout,
  config auto-append, memory limits, `_addons` support, retry-once.
- `settings.json` filename and `config.sh` format unchanged, so
  Jerry's existing placement data and config keep working.

### Known latent issue, deliberately not fixed here

- `format_option_value()` for `kind == "bool"` tests the truthiness of
  the dialog's `"1"`/`"0"` *string*, so `"0"` is truthy and unchecking a
  non-optional boolean (e.g. `WINEESYNC`) records no change. (Optional
  booleans are unaffected: unchecking clears them via `_plain`.)
  Pre-existing in the single-file version; fixing it changes Settings
  save behaviour, so it is left for a separate fix with its own test.
