# GW2 Linux Multibox Launcher

A lightweight Python GUI for managing and running multiple instances of Guild Wars 2 on Linux. This tool utilizes `fuse-overlayfs` to create lightweight, writable snapshots of the game folder, allowing multiple accounts to run simultaneously with separate configuration files (`Local.dat`, `GFXSettings.xml`) without duplicating the huge game client.
It uses the approach Iiridayn used in their `gw2-linux-multibox-launcher` launcher script.
https://github.com/Iiridayn/gw2-linux-multibox-launcher/

![PySide6 User Interface](images/user_interface_pyside6.png)
![Tkinter User Interface](images/user_interface_tk.png)
![Grid Layout for Running Accounts](images/grid_layout.png)

This is a fork of [nunya83/gw2-alt-gui](https://github.com/nunya83/gw2-alt-gui) (base `d286f79`). See [CHANGES.md](CHANGES.md) for everything the fork changes relative to upstream. The short version: safety fixes to the account/supervisor code, queued launching, an event log, per-account window placement, last-launched tracking, a menu bar, and a Settings dialog that edits `config.sh` — and no credential storage or auto-login of any kind.

## Features

*   **Account Management:** Create, rename, and delete separate profiles for your alt accounts. An account is a `<name>.dat` marker; a real (non-empty) `.dat` means the account has been configured, a 0-byte one means it has not.
*   **Disk Efficient:** Uses `fuse-overlayfs` so each instance only takes up a few MBs of space for config files, sharing the main game installation.
*   **Queued Launching:** Run appends accounts to a queue served by a single worker. At most `GW2_MAX_CLIENTS` game clients run at once, with `GW2_LAUNCH_DELAY` seconds between starts. Accounts already queued or running are skipped; Stop Queue clears pending launches (running games are left alone).
*   **Grid Layout:** Optionally resizes and arranges selected game windows into a grid on your selected monitor (screen and aspect ratio come from `config.sh`).
*   **Per-Account Placement:** Capture a running account's window position and size; it is restored on the next launch.
*   **Last Launched:** The account list shows when each account was last launched ("1 hour ago", "2 days ago (11/29/26, 10:04 PM)", or "Never"). Only a confirmed running game window counts — Configure and spawn-only launches do not.
*   **Event Log:** A Log window shows timestamped events — launches, supervisor exits, close/kill/cleanup, configure, update, add/rename/delete, grid layout, queue events.
*   **Menu Bar:** Account / Placement / Config / View dropdowns replace the old toolbar. Config opens the Settings dialog or the raw `config.sh` editor.
*   **Settings Dialog:** One row per `config.sh` option with type-appropriate editors. Saving writes `config.sh` on disk and applies the change to the running launcher without a restart.
*   **Status:** Each account shows Stopped, Running, Running (Configure), or Queued.
*   **Dual Interface:** Runs with a modern **PySide6 (Qt)** interface if available, falling back to **Tkinter** otherwise.
*   **Lutris Friendly:** Can auto-detect and import environment variables from existing Lutris installations.

## No auto-login, no stored credentials

This fork deliberately stores no passwords and types no credentials. There is no keyring integration and no auto-login: first login for each account is manual, through Configure (see Usage). Configure stages the account's `Local.dat` so the game opens with your saved login; closing the game saves it back.

## Requirements

*   Linux
*   Python 3
*   `fuse-overlayfs`
*   `xdotool`
*   `PySide6` (Recommended) or `tkinter`

## Usage

1.  **Installation:**
    Ensure you have the requirements installed.
    ```bash
    pip install PySide6  # Optional, for better GUI
    # Install fuse-overlayfs and xdotool via your package manager
    ```

2.  **Setup:**
    Run the script. It will generate a configuration file.
    ```bash
    python3 gw2-alt-gui.py
    ```
    If you use Lutris, it may auto-detect your installation. Otherwise, edit the generated `config.sh` to point to your `WINEPREFIX` (or use Config → Settings).

3.  **First login (per account):**
    *   **Add Account:** Click "Add Account" to name a new instance.
    *   **Configure:** Select the account and click "Configure (first login)" to launch the game in exclusive mode. Log in, check "Remember Password" and "Auto-play", set graphics to "Windowed", and close the game.

4.  **Multiboxing:**
    *   **Run:** Select multiple accounts and click "Run". They start in a queue (see above); the Delay (s) field overrides `GW2_LAUNCH_DELAY` for that batch only.
    *   **Grid Layout:** Select running accounts and click "Grid Layout" to arrange their windows.

## Configuration

All settings live in `config.sh` and are read at startup. The Settings dialog (Config → Settings) edits the same file. Missing options are appended with their defaults on startup, so an old `config.sh` keeps working.

| Option | Default | Meaning |
|---|---|---|
| `GW2_BASE_WINEPREFIX` | `""` | Wine prefix containing the Guild Wars 2 install. |
| `GW2_FLAGS` | `()` | Extra flags passed to the game. |
| `GW2_ALT_DATA_DIR` | `~/.local/share/gw2alts` | Where account `.dat` markers live. |
| `GW2_ALT_RUNTIME_DIR` | `~/.cache/gw2alts` | Where overlay runtime dirs, logs, and `.launched` stamps live. |
| `GW2_MEMORY_MAX` | `""` | Per-account RAM cap (systemd-run scope), e.g. `8G`. |
| `GW2_MEMORY_HIGH` | `""` | Per-account soft RAM cap, e.g. `6G`. |
| `GW2_MEMORY_SWAP` | `""` | Per-account swap cap, e.g. `1G`. |
| `GW2_MAX_CLIENTS` | `"4"` | Max game clients running at once (queued launches). |
| `GW2_LAUNCH_DELAY` | `"5"` | Seconds between queued launches. |
| `GW2_DISABLE_WAYLAND_WARNING` | `"0"` | Set to `"1"` to hide the Wayland/xdotool warning at startup. |
| `GW2_GRID_SCREEN` | `"0"` | Screen index for Grid Layout (0 = first screen). |
| `GW2_GRID_AR` | `"16:9"` | Target aspect ratio for Grid Layout, e.g. `16:9`. |

## Notes

Upstream was tested on Bazzite only. This fork is in daily use on CachyOS (umu-run + GE-Proton). On Wayland, `xdotool` window search works for the game window, so rename/grid handling works; the Wayland warning can be silenced with `GW2_DISABLE_WAYLAND_WARNING`.
