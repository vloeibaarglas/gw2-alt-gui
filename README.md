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
| `GW2_AUTO_CLICK_LOGIN` | `"0"` | Set to `"1"` to run the auto-click sequence: click LOG IN, click the two-factor button, wait for the main window. Off by default. |
| `GW2_HUNT_POLL_SECS` | `"2"` | Seconds between game-window searches while hunting for a window. |
| `GW2_LOGIN_GATE_TIMEOUT_SECS` | `"90"` | Longest the queue waits for one read-only account's login phase before starting the next launch. |
| `GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS` | `"600"` | Longest the queue waits for one writable refresh (normal) launch's login phase before starting the next launch. Longer because a refresh may patch `Local.dat` first. |
| `GW2_LOGIN_CLICK_SPACING_SECS` | `"3"` | Minimum gap between LOG IN clicks across accounts. |
| `GW2_2FA_DISMISS_DELAY_SECS` | `"3"` | Seconds to wait after the LOG IN click before the first two-factor click. Range 0-5 s. The login transition can take up to 5 s, so a slow transition may make the first click land early; the second click is the safety net. |
| `GW2_2FA_AUTOPLAY_WAIT_SECS` | `"5"` | Seconds to wait after the first two-factor click for the main game window before clicking the two-factor button again. |
| `GW2_LOGIN_FINAL_WAIT_SECS` | `"10"` | Seconds to wait after the second two-factor click for the main game window before logging a failure. |
| `GW2_2FA_BUTTON_OFFSET_FRAC` | `"0.212,0.591"` | REMIND ME LATER button centre as `"x,y"` fractions of the 1204x584 reference capture (measured); anchored to the window's top-left corner and scaled by height only — never a width fraction. Empty = no two-factor clicks. |
| `GW2_DISMISS_2FA_PROMPT` | `"1"` | Click the two-factor prompt's REMIND ME LATER button during the auto-click sequence (only when auto-click is on and the button offset is set). |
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
   `.dat` / `.xml` files. Configure runs writable on the base
   install, so it is refused — naming the accounts — while any
   account is running or mounted, and while an interrupted-update
   marker is present. Close/unmount everything first.

## Multiboxing

* **Launch:** Select accounts and click **Launch** (the sidebar has
  only Launch and Configure). You never pick a launch mode: each
  account is started the right way from its saved state, and the
  line under the button says what will happen ("1 will refresh login
  first; 1 not set up"). A current account launches **read-only**
  (`-shareArchive`: no disk growth, any number of accounts). An
  account whose login is behind the game (after a patch) launches
  **writable under the copy-up tripwire** so the client can refresh
  its own `Local.dat`; that client stays up as your session and
  snapshots the refreshed login on a clean exit, so there is no
  separate refresh pass. Refresh launches start first. An
  unconfigured account is explained, never launched (use
  **Configure**). Launches are queued and strictly sequential: at
  most `GW2_MAX_CLIENTS` game
  clients run at once, with `GW2_LAUNCH_DELAY` seconds between starts
  (set it in `config.sh` or via Settings → Settings…) — and the next
  launch does not START until the previous account's login phase has
  resolved (its main window appeared, the sequence failed, or its game
  exited), so queued clients never fight for foreground. Each
  supervisor records the outcome in `<runtime>/<name>.login-status`
  (`launched` / `failed` / `disabled` / `exited` /
  `window-never-found` / `error` / `base-behind`); if a read-only
  login never resolves, the queue proceeds after
  `GW2_LOGIN_GATE_TIMEOUT_SECS` (default 90 s) rather than waiting
  forever. Accounts already queued or running are skipped; **Stop
  Queue** (shown only while launches are pending) clears pending
  launches and leaves running games alone. Queued accounts show
  "Queued" in the list.
* **Launch plans in the log:** the launcher tracks a base-install
  epoch (a fingerprint of `Gw2.dat` + the exe, checked at startup
  and before queueing, so updates done outside the launcher — e.g.
  Lutris — are noticed) and a per-account stamp for when its saved
  login was last refreshed. The Event log shows each account's plan
  at startup and when queued: **ready** (read-only),
  **needs-refresh** (writable refresh recommended), **not-set-up**,
  **holds-own-game-copy**, or **blocked**, with the reason. After
  upgrading, existing accounts start as needs-refresh until one
  writable refresh per account snapshots it current. The plan now
  drives the Launch button (see above), and a failure
  message classifies what happened (archive behind → run Update;
  ambiguous login failure → choose Update or Refresh login) and
  never retries a login by itself.
* **When the game is patched:** just click **Launch**. Only
  per-account login files are patched per account; the ~94 GB
  `Gw2.dat` archive is never copied into an account's overlay. A
  copy-up tripwire watches every refresh launch: if a client starts
  patching the archive inside its overlay (the base install is
  behind), it is stopped within about half a second, disk use stays
  bounded, every queued launch is cancelled, and Launch asks **once**
  to update the shared install (it lists the accounts that will be
  closed). After the single `-image` update succeeds the same
  selection launches automatically. If the same halt
  comes straight back after a successful update, Launch does **not**
  offer the update again (it would loop): it shows the recorded reason
  and how to continue — **Maintenance → Clear base-behind halt**
  (safe; every writable launch is still tripwire-bounded) or
  **Configure**, which refreshes an account's login directly on the
  base. The recorded reason says which limit fired: `Gw2.dat grew`
  (archive copy-up), `game files other than Gw2.dat grew` (128 MiB
  budget), or `overlay work dir grew` (512 MiB staging budget). All
  three budgets measure **divergent** bytes (apparent size minus
  shared/reflinked extents): on btrfs the client opening `Gw2.dat`
  read-write reflink-copies the whole archive into every writable
  launch's overlay at zero exclusive disk cost, and that alone must
  not trip — only a client actually writing patch data (diverging
  extents past the budget) is stopped. A refresh launch gates the queue
  for `GW2_REFRESH_LOGIN_GATE_TIMEOUT_SECS` (default 600 s), since it
  may patch `Local.dat` before login resolves.
* **Refresh login:** *Accounts → Refresh login (writable launch)*
  forces a writable launch of the selected accounts, for a login that
  failed with "Download failed!" although Launch thought it was
  current.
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
* **Maintenance menu:** **Maintenance → Update game files…** (also
  offered automatically by Launch when needed) is stop-the-world and
  account-independent (selection does not matter): the confirm
  lists running accounts, which are closed gracefully; queued
  launches are cancelled; overlays are unmounted and deleted;
  then the updater (`-image`) runs **once** on the base install.
  Launches are blocked until it finishes. Output goes to
  `~/.cache/gw2alts/update.log`. If the update fails or is
  interrupted, launches and Configure stay blocked with "Update
  didn't finish" until you run Update again and it succeeds —
  the base may be incomplete, so do not delete or edit
  `base-state.json` by hand to bypass it. No account file is staged on the base during
  an update, and the base install's main login is backed up and
  restored around it. Close window asks the game windows to
  close; Force quit kills the clients; **Maintenance → Unmount
  overlays** kills the overlay wineserver and unmounts the
  selected accounts (crash recovery).

## No stored credentials

This launcher deliberately stores no passwords and types no credentials.
There is no keyring integration: first login for each account is
manual, through Configure (see above). Configure stages the account's
`Local.dat` so the game opens with your saved login; closing the game
saves it back. The game itself remembers the login — the launcher
never sees a password.

## Auto-click LOG IN (optional, off by default)

With `GW2_AUTO_CLICK_LOGIN="1"`, the supervisor runs a short
straight-line sequence after the game window appears at the login
size (1120x976): click LOG IN, wait `GW2_2FA_DISMISS_DELAY_SECS`
(default 3 s), click the two-factor prompt's REMIND ME LATER button,
wait `GW2_2FA_AUTOPLAY_WAIT_SECS` (default 5 s) for the main game
window, and if it has not appeared, click the two-factor button once
more and wait up to `GW2_LOGIN_FINAL_WAIT_SECS` (default 10 s). If
the main window still has not appeared, the sequence makes ONE more
LOG IN click and runs the timing a second time — a first click can
be swallowed by the window manager for focusing, or stolen by the
user's own mouse, and size can never tell the login screen from the
two-factor screen, so a second attempt is the only way to find out.
That is all it does: no typing, no stored credentials, real mouse
clicks only. The clicks are purely geometric — window measurement
plus a fixed offset. No screenshot and no image matching, so there
is nothing to calibrate and no matching step to fail on a
multi-account launch. Before every click the supervisor samples the
pointer: if it moved since the last sample, the click is skipped
this step and retried on the next hunt iteration, so using the mouse
while accounts launch does not steal clicks. Supervisor messages —
including every auto-click step — go to the terminal, are appended
to the per-account log `~/.cache/gw2alts/<account>.log`, and are
mirrored into the GUI Event log (View → Event log) by the status
poll, so the log shows the steps, not just "Starting" and "login
phase resolved". A failure names its reason there, and a game that
exits before its login resolves names its exit code. Every click
decision is also written, with millisecond timestamps, to a
per-account trace `~/.cache/gw2alts/<account>.trace.jsonl` — the
human log dedupes repeated skip lines, the trace records every
attempt. How it works, in full, is in
[ARCHITECTURE.md](ARCHITECTURE.md#auto-click-log-in).

The login and the two-factor prompt are the same window, at the same
1120x976 size, so size can never verify the LOG IN click — the
sequence never tries. It clicks LOG IN once, then clicks the
two-factor button unconditionally (its position is
`GW2_2FA_BUTTON_OFFSET_FRAC` — the REMIND ME LATER centre as `"x,y"`
fractions of the 1204x584 reference capture it was measured from
(0.212,0.591; the button centre is (255, 345) px in that capture).
The click is anchored to the window's top-left corner and scaled by
height only — never a width fraction of the live window — because
the capture's right edge is unclear (transparency), so a wider live
window must not push the button right. An empty offset means no
two-factor clicks, never a guessed click; `GW2_DISMISS_2FA_PROMPT`
(default on) is the kill-switch. The first two-factor click is
scheduled 3 s after the LOG IN click because the login transition
can take up to 5 s; if it lands during the transition, the second
click is the safety net. The clicks never activate the window
(`windowraise` only) — a real mouse click lands on the window under
the pointer whether it is focused or not, and the click focuses it
as a side effect. If a click's target is covered by another window,
that click is skipped and the sequence continues to the final check.
If the user is moving the mouse when a click is due, the click is
deferred to the next hunt iteration instead — the move and the click
are a single `xdotool` invocation, so there is no gap for the user's
mouse to interpose in, and after the click the pointer is read back:
a pointer far from the click point is logged as a possibly stolen
click, and the pointer is only restored to where it was before the
click when it is still at the click point (a moved pointer is left
where the user put it). A failed login window is lowered
(`windowlower`) so it cannot cover the next account's two-factor
button, and a stored placement that collides with another account's
— the windows were captured while stacked — is warned about by name
in the log, so the shared-slot data bug surfaces where the launch
is prepared.
The login phase resolves when the sequence ends: `launched` when a
main window appears, `failed` when it does not — the status is
written exactly once, and the queue gate releases either way.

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
  and use **Maintenance → Unmount overlays**. If that fails, the mount is still busy —
  kill the hanging game processes, then retry. As a last resort:
  `fusermount -uz ~/.cache/gw2alts/<name>` (lazy unmount), then clean up.
  Never delete an `upper-<name>` / `work-<name>` dir under a live mount;
  the launcher refuses to do so and raises instead.
* **"Launch refused … has no saved login":** the account was never
  configured (or its saved login changed outside the launcher and
  no longer matches its snapshot hash). Run **Configure** for that
  account to set up its login, then launch. The refusal is
  deliberate: launching anyway would show the base install's main
  login instead of this account's.
* **A launch failed:** check `~/.cache/gw2alts/<name>.err` (setup errors)
  and `~/.cache/gw2alts/<name>.log` (game output). A supervisor that is
  killed (crash, shutdown, OOM) still unmounts via its cleanup path; a
  leftover `<name>.pid` with no live process is stale and is ignored once
  the mount is gone.
* **"Runtime dir and Wine prefix are on different devices":** the overlay
  and the prefix must live on the same filesystem, or every launch copies
  the whole install. Move `GW2_ALT_RUNTIME_DIR` onto the prefix's device.
* **"Base install is behind" / launch stopped:** a refresh launch
  started patching `Gw2.dat` inside its overlay — the base install
  needs the patch first. The copy-up tripwire stopped that client to
  bound disk use and cancelled the queued launches. Launch offers the
  update once; confirm it and the batch resumes by itself (or run
  **Maintenance → Update game files…**).
* **"Update didn't finish":** a previous game-file update failed
  or was interrupted, so the base install may be incomplete.
  Configure is blocked, and Launch offers to re-run the update, until
  an update succeeds.
* **"Base state is corrupt":** `base-state.json` in the runtime dir
  could not be read, so launches and Configure are blocked
  fail-closed. Launch offers the update; let it succeed; a
  successful update replaces the corrupt state (keeping a
  `base-state.json.corrupt-*` copy) and accounts then plan as
  needs-refresh until refreshed.
* **Login failed / archive behind / ambiguous:** read the
  classification in the Event log. "Archive behind" means run
  **Update game files**. "Ambiguous login failure" (stamp current)
  can be a pending patch, 2FA, network, or throttle — choose
  Update or **Accounts → Refresh login**; the
  launcher does not retry the login by itself. "Needs-refresh" in
  the launch plan means one writable launch + clean exit stamps
  the account current.
* **Configure/Update refused while accounts run:** both run
  writable on the base install under an exclusive flock
  (`using_base_install.lock`); supervisors hold it shared, so
  maintenance cannot start under live clients, and a launch
  cannot start during maintenance. The kernel releases the lock
  when a holder dies — there is no stale lock to delete.
* **Configure left your main login alone:** maintenance never
  overwrites a stranded `Local.dat.bak` — it is moved to a
  timestamped backup first, and the real files are restored even
  if the game crashes. Update stages no account file at all and
  restores the base main login around the updater's
  credential-less rewrite.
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
