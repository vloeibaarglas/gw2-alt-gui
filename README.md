# GW2 Linux Multibox Launcher

A PySide6 GUI for managing and running multiple instances of Guild Wars 2
on Linux. It uses `fuse-overlayfs` to create lightweight, writable snapshots
of the game folder, so each account runs with its own configuration files
(`Local.dat`, `GFXSettings.xml`) without duplicating the huge game client.

No credential storage of any kind: the optional LOG IN auto-click presses
one button and never sees a password. See [ARCHITECTURE.md](ARCHITECTURE.md)
for how the launcher works under the hood.

![PySide6 User Interface](images/user_interface_pyside6.png)
![Grid Layout for Running Accounts](images/grid_layout.png)

## Requirements

* Linux
* Python 3.11+ (3.12 pinned for development, see `.python-version`)
* PySide6 — the Qt GUI toolkit
* [uv](https://docs.astral.sh/uv/) (recommended) — manages the virtualenv and dependencies
* `fuse-overlayfs` — overlay mounts, one per running account
* `xdotool` — finding, renaming, moving, and resizing game windows
* `xprop` — reading the window stacking order and window state for the auto-click safety check.
* `xrandr` — monitor detection for Grid Layout
* A Wine setup that runs Guild Wars 2, e.g. `umu-run` + GE-Proton
  (in daily use on CachyOS this way; also tested on Bazzite).
  Set the launcher command with `WINE` in `config.sh` (default `wine`).
* `systemd-run` — only if you use the per-account RAM caps
  (`GW2_MEMORY_MAX`); without it the caps are skipped with a warning.

## Install

```bash
git clone https://github.com/vloeibaarglas/gw2-alt-gui.git
cd gw2-alt-gui
uv sync          # recommended: creates .venv, installs PySide6 + the launcher
uv run gw2-alt-gui
```

`uv` is the recommended way to run it, but any Python 3.11+ environment
with PySide6 installed works: install the package (`pip install -e .`)
and run the `gw2-alt-gui` command, or run `python -m gw2_alt_gui` from
a checkout.

## First run

On first launch the launcher creates `~/.config/gw2alts/config.sh`.

* **Lutris detected?** If `lutris` is installed and lists a Guild Wars 2
  game, the launcher asks whether to auto-configure from it: it imports
  the Lutris-exported environment into `config.sh` and points
  `GW2_BASE_WINEPREFIX` at the Lutris prefix.
* **Otherwise** it writes a blank template and opens it for editing. Set
  `GW2_BASE_WINEPREFIX` to the Wine prefix containing the Guild Wars 2
  install, then relaunch. (Or use Settings → Settings… — see below.)

`config.sh` is the single source of truth for settings. Missing known
options are appended with their defaults on startup (under an
"# Options added by the launcher" header), so an old `config.sh` keeps
working; existing values — even non-default ones — are never overwritten.

## Configuration

All settings live in `config.sh`. The Settings dialog (Settings → Settings…)
edits the same file — one row per option — and applies changes to the
running launcher without a restart.

| Option | Default | Meaning |
|---|---|---|
| `GW2_BASE_WINEPREFIX` | `""` | Wine prefix containing the Guild Wars 2 install. |
| `WINE` | `wine` | Wine launcher command (`wine`, `umu-run`, …). |
| `GW2_FLAGS` | `()` | Extra flags passed to the game. |
| `GW2_ALT_DATA_DIR` | `~/.local/share/gw2alts` | Where account `.dat` markers and graphics files live. |
| `GW2_ALT_RUNTIME_DIR` | `~/.cache/gw2alts` | Where overlay runtime dirs, logs, and `.launched` stamps live. |
| `GW2_MAX_CLIENTS` | `"4"` | Max game clients running at once (queued launches). |
| `GW2_LAUNCH_DELAY` | `"5"` | Seconds between queued launches. |
| `GW2_DISABLE_WAYLAND_WARNING` | `"0"` | Set to `"1"` to hide the Wayland/xdotool warning at startup (takes effect on next restart). |
| `GW2_THEME` | `"system"` | Colour scheme: "system" follows the desktop, "light" / "dark" force it. |
| `GW2_AUTO_CLICK_LOGIN` | `"0"` | Set to `"1"` to click the LOG IN button up to 3 clicks per launch. Off by default. |
| `GW2_LOGIN_CLICK_RETRY_SECS` | `"5"` | Seconds between LOG IN auto-click attempts. |
| `GW2_HUNT_POLL_SECS` | `"2"` | Seconds between game-window searches while hunting for a window. |
| `GW2_ACTIVATION_RETRY_SECS` | `"15"` | Seconds between `windowactivate` requests when the game window will not come forward. |
| `GW2_LOGIN_GATE_TIMEOUT_SECS` | `"90"` | Longest the queue waits for one account's login phase before starting the next launch. |
| `GW2_LOGIN_CLICK_SPACING_SECS` | `"3"` | Minimum gap between LOG IN clicks across accounts. |
| `GW2_2FA_DISMISS_DELAY_SECS` | `"1"` | Seconds to wait after a verified LOG IN click before dismissing the two-factor signup prompt. Short on purpose: the prompt sits on the READY screen, whose auto-play fires ~5 s after the screen appears. Range 0-5 s. |
| `GW2_2FA_BUTTON_OFFSET_FRAC` | `"0.212,0.591"` | REMIND ME LATER button centre as `"x,y"` fractions of the 1204x584 reference capture (measured); anchored to the window's top-left corner and scaled by height only — never a width fraction. Empty = the dismiss is disabled. |
| `GW2_DISMISS_2FA_PROMPT` | `"1"` | Dismiss the two-factor signup prompt after sign-in (only when auto-click is on and the button offset is set). |
| `GW2_GRID_SCREEN` | `"0"` | Screen index for Grid Layout (0 = first screen). |
| `GW2_GRID_AR` | `"16:9"` | Target aspect ratio for Grid Layout, e.g. `16:9`. |
| `GW2_MEMORY_MAX` | `""` | Per-account RAM cap (`systemd-run` scope), e.g. `8G`. Empty = no limit. |
| `GW2_MEMORY_HIGH` | `""` | Per-account soft RAM cap, e.g. `6G`. |
| `GW2_MEMORY_SWAP` | `""` | Per-account swap cap, e.g. `1G`. |
| `WINEARCH` | `win64` | Wine architecture. |
| `WINEESYNC` | `1` | `WINEESYNC` (eventfd-based sync). |
| `WINEFSYNC` | `1` | `WINEFSYNC` (futex-based sync). |
| `WINE_LARGE_ADDRESS_AWARE` | `1` | `WINE_LARGE_ADDRESS_AWARE`. |
| `__GL_SHADER_DISK_CACHE` | `1` | `__GL_SHADER_DISK_CACHE`. |
| `__GL_SHADER_DISK_CACHE_PATH` | `$GW2_BASE_WINEPREFIX` | `__GL_SHADER_DISK_CACHE_PATH`. |
| `__GL_SHADER_DISK_CACHE_SKIP_CLEANUP` | `1` | `__GL_SHADER_DISK_CACHE_SKIP_CLEANUP`. |
| `DXVK_LOG_LEVEL` | `none` | `DXVK_LOG_LEVEL` (`none`, `error`, `warn`, `info`, `debug`). |
| `WINEDEBUG` | `-all` | `WINEDEBUG` channels (`-all` silences Wine output). |
| `PROTONPATH` | *(unset)* | `PROTONPATH` (Lutris/umu Proton build). Optional — only written when set. |
| `UMU_LOG` | *(unset)* | `UMU_LOG`: log umu-run activity. Optional. |
| `DRI_PRIME` | *(unset)* | `DRI_PRIME` GPU selector, e.g. `1002:73bf`. Optional. |
| `VK_ICD_FILENAMES` | *(unset)* | `VK_ICD_FILENAMES` (Vulkan driver JSON). Optional. |
| `VK_DRIVER_FILES` | *(unset)* | `VK_DRIVER_FILES` (Vulkan driver JSON). Optional. |
| `WINEDLLOVERRIDES` | *(unset)* | `WINEDLLOVERRIDES`, e.g. `dxgi=n,b`. Optional. |
| `LD_LIBRARY_PATH` | *(unset)* | `LD_LIBRARY_PATH` (Lutris runtime libs). Optional. |

Account state lives in two more places: `settings.json` next to `config.sh`
holds per-account window placements only; the runtime dir holds overlay
mounts, per-account `<name>.log` / `<name>.err` files, pid files, and
`<name>.launched` stamps.

## First login (per account)

1. **Add Account:** Account → Add Account. Names must be plain tokens —
   letters, digits, `_`, `-` only (no spaces, `/`, `..`, or leading `-`).
   An account is a `<name>.dat` marker; a real (non-empty) `.dat` means the
   account has been configured, a 0-byte one means it has not.
2. **Configure:** Select the account and click **Configure (first login)**.
   This runs the game once on the base prefix in exclusive mode: log in,
   check "Remember Password" and "Auto-play", set graphics to "Windowed",
   and close the game. Your login is saved back into the account's
   `.dat` / `.xml` files. While one Configure runs, no other exclusive
   operation can start (lockfile `using_base_install.lock`).

## Multiboxing

* **Run:** Select multiple accounts and click **Launch selected**
  (labelled **Launch N accounts** when several are selected). Launches
  are queued and strictly sequential: at most `GW2_MAX_CLIENTS` game
  clients run at once, with `GW2_LAUNCH_DELAY` seconds between starts
  (set it in `config.sh` or via Settings → Settings…) — and the next
  launch does not START until the previous account's login phase has
  resolved (its LOG IN click was verified, it gave up, or its game
  exited), so queued clients never fight for foreground. Each
  supervisor records the outcome in `<runtime>/<name>.login-status`
  (`clicked` / `gave-up` / `disabled` / `exited` /
  `window-never-found` / `error`); if a login never resolves, the
  queue proceeds after ~90 s rather than waiting forever. Accounts
  already queued or running are skipped; **Stop Queue** clears pending
  launches and leaves running games alone. Queued accounts show "Queued"
  in the list.
* **Grid Layout:** Select running accounts and click **Grid Layout** to tile
  their windows in a grid on the configured screen (`GW2_GRID_SCREEN` /
  `GW2_GRID_AR`).
* **Per-account placement:** With an account's game window arranged where
  you want it, select it and use Layout → Save window position. Every later
  launch restores that position/size (Windowed mode only). Layout →
  Reset window position removes it.
* **Last Launched:** The account list shows when each account was last
  launched ("1 hour ago", "2 days ago", or "Never"). Hover the row for
  the exact date and time. Only a confirmed running game window
  counts — Configure and spawn-only launches do not.
* **Event Log:** View → Event log opens a live, scrollable log window with
  timestamped events — launches, supervisor exits, close/kill/cleanup,
  configure, update, add/rename/delete, grid layout, queue events.
  In-memory only; it clears when the launcher closes.
* **Status:** Each account shows Stopped, Running, Running (Configure),
  Queued, or Mounted (Idle) — the last only when the overlay really is
  mounted. The header label shows "N accounts · M running · K queued"
  and the footer label shows the selected account's saved placement.
  Double-click an account to bring its game window forward.
* **Theme:** View → Theme switches the colour scheme between System
  (follow the desktop), Light, and Dark. It applies immediately and is
  stored as `GW2_THEME` in `config.sh`; the same choice is in
  Settings → Settings… under Theme.
* **Single instance:** Only one launcher window runs at a time. Starting
  a second copy prints "Another copy of gw2-alt-gui is already running.
  Use the running launcher window." and exits instead of opening another window.
* **Maintenance:** Update game files runs the updater (`-image`) per
  account; Close window asks the game windows to close; Force quit kills
  the clients; Unmount overlays kills the overlay wineserver and unmounts.

## No stored credentials

This launcher deliberately stores no passwords and types no credentials.
There is no keyring integration: first login for each account is
manual, through Configure (see above). Configure stages the account's
`Local.dat` so the game opens with your saved login; closing the game
saves it back. The game itself remembers the login — the launcher
never sees a password.

## Auto-click LOG IN (optional, off by default)

With `GW2_AUTO_CLICK_LOGIN="1"`, the supervisor presses the LOG IN
button up to 3 times per launch, after the game window appears. The game's own
5-second auto-play then takes over. That is all it does: no typing, no
stored credentials, one real mouse click. The click is purely
geometric — window measurement plus a fixed offset in the fixed-size
1120x976 login window. No screenshot and no image matching, so there
is nothing to calibrate and no matching step to fail on a multi-account
launch. Retries are at most 3 clicks per launch,
`GW2_LOGIN_CLICK_RETRY_SECS` apart (default 5 s). Supervisor messages
— including every auto-click attempt — go to the terminal, are appended
to the per-account log `~/.cache/gw2alts/<account>.log`, and are
mirrored into the GUI Event log (View → Event log) by the status poll,
so the log shows the attempts, not just "Starting" and "login phase
resolved". A give-up names its reason there (click budget spent, or
the 120 s deadline expired), and a game that exits before its login
resolves names its exit code. How it works, in full, is in
[ARCHITECTURE.md](ARCHITECTURE.md#auto-click-log-in).

After a verified LOG IN click, the game shows a two-factor signup
prompt; with `GW2_DISMISS_2FA_PROMPT="1"` (the default) the
supervisor waits `GW2_2FA_DISMISS_DELAY_SECS` (default 1 s) and clicks
its REMIND ME LATER button once, the same way as the LOG IN click
(real mouse click, fresh geometry, stacking check). The button's
position is `GW2_2FA_BUTTON_OFFSET_FRAC` — its centre as `"x,y"`
fractions of the 1204x584 reference capture it was measured from
(0.212,0.591; the button centre is (255, 345) px in that capture).
The click is anchored to the window's top-left corner and scaled by
height only — never a width fraction of the live window — because
the capture's right edge is unclear (transparency), so a wider live
window must not push the button right. An empty offset means no
dismiss, never a guessed click. The delay is short on purpose: the
prompt sits on the READY screen, whose auto-play fires ~5 s after
the screen appears — and the verified LOG IN click IS that screen
appearing — so waiting the full 5 s would miss it. The dismiss runs
after the "clicked" status is written, so it never holds the next
launch.

## Wayland / xdotool

All window handling is `xdotool` (X11). On a Wayland session, `xdotool`
only sees XWayland clients: whether it sees the game depends on Wine's
driver, not the session type. Wine on its X11 driver runs the game as an
XWayland window (works); Wine on its Wayland driver makes it a native
Wayland window (`xdotool` blind — rename and grid layout silently do
nothing). The launcher warns at startup on a Wayland session, and the
supervisor warns if `xdotool` never sees a game window during a run.

Decisive pre-flight — launch one GW2 instance, then run:

```bash
xdotool search --onlyvisible --name "^Guild Wars 2( - .*)?$"
```

A window id back means the launcher's window handling works under your
setup; empty means you need an X11 session at login or Wine forced onto
its X11 driver. The warning can be silenced with
`GW2_DISABLE_WAYLAND_WARNING=1`.

## Development

The canonical dev commands live in [ARCHITECTURE.md](ARCHITECTURE.md#testing):

```bash
uv sync --dev     # dev dependencies: pytest, ruff
uv run ruff check src tests
uv run pytest -q
uv run python -m gw2_alt_gui --help
```

To try the GUI headless (no display server), Qt's offscreen platform works
for a smoke test:

```bash
QT_QPA_PLATFORM=offscreen uv run python -m gw2_alt_gui
```

Note this still needs a `config.sh` with `GW2_BASE_WINEPREFIX` set, and it
will show the first-run / config dialogs instead of the main window if the
config is missing — that is the expected behaviour, not a failure.

## Troubleshooting

* **"Mounted (Idle)" that won't clear / stale mount:** select the account
  and use **Unmount overlays**. If that fails, the mount is still busy —
  kill the hanging game processes, then retry. As a last resort:
  `fusermount -uz ~/.cache/gw2alts/<name>` (lazy unmount), then clean up.
  Never delete an `upper-<name>` / `work-<name>` dir under a live mount;
  the launcher refuses to do so and raises instead.
* **A launch failed:** check `~/.cache/gw2alts/<name>.err` (setup errors)
  and `~/.cache/gw2alts/<name>.log` (game output). A supervisor that is
  killed (crash, shutdown, OOM) still unmounts via its cleanup path; a
  leftover `<name>.pid` with no live process is stale and is ignored once
  the mount is gone.
* **"Runtime dir and Wine prefix are on different devices":** the overlay
  and the prefix must live on the same filesystem, or every launch copies
  the whole install. Move `GW2_ALT_RUNTIME_DIR` onto the prefix's device.
* **"An exclusive operation is already running (PID …). Refusing to run a second one.":** a Configure/Update is already
  running (the lock names its pid). If that pid is dead the lock is stale
  and the next attempt reclaims it.
* **Configure left your main login alone:** exclusive runs never overwrite
  a stranded `Local.dat.bak` — it is moved to a timestamped backup first,
  and the real files are restored even if the game crashes.
* **Grid Layout does nothing:** check `xrandr` sees the monitor and the
  game window is visible to `xdotool` (see Wayland above).

## Acknowledgements

This launcher originated from [nunya83/gw2-alt-gui](https://github.com/nunya83/gw2-alt-gui),
by nunya83 — the launcher it grew out of — and builds on the approach in
Iiridayn's [gw2-linux-multibox-launcher](https://github.com/Iiridayn/gw2-linux-multibox-launcher),
the script that underlies the multibox mechanism. See
[CHANGES.md](CHANGES.md) for what changed along the way.

## License

MIT — see [LICENSE](LICENSE). It builds on code by
[nunya83](https://github.com/nunya83/gw2-alt-gui) and
[Iiridayn](https://github.com/Iiridayn/gw2-linux-multibox-launcher/);
the project's own changes are documented in [CHANGES.md](CHANGES.md).
