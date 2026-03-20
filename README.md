# GW2 Linux Multibox Launcher

A lightweight Python GUI for managing and running multiple instances of Guild Wars 2 on Linux. This tool utilizes `fuse-overlayfs` to create lightweight, writable snapshots of the game folder, allowing multiple accounts to run simultaneously with separate configuration files (`Local.dat`, `GFXSettings.xml`) without duplicating the huge game client.
It uses the approach Iiridayn used in their `gw2-linux-multibox-launcher` launcher script.
https://github.com/Iiridayn/gw2-linux-multibox-launcher/

![PySide6 User Interface](images/user_interface_pyside6.png)
![Tkinter User Interface](images/user_interface_tk.png)
![Grid Layout for Running Accounts](images/grid_layout.png)

## Features

*   **Account Management:** Create, rename, and delete separate profiles for your alt accounts.
*   **Disk Efficient:** Uses `fuse-overlayfs` so each instance only takes up a few MBs of space for config files, sharing the main game installation.
*   **Grid Layout:** Optionally resizes and arranges selected game windows into a grid on your selected monitor.
*   **Auto-Login Support:** Launch multiple accounts in batch with configurable delays.
*   **Dual Interface:** Runs with a modern **PySide6 (Qt)** interface if available, falling back to **Tkinter** otherwise.
*   **Lutris Friendly:** Can auto-detect and import environment variables from existing Lutris installations.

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
    If you use Lutris, it may auto-detect your installation. Otherwise, edit the generated `config.sh` to point to your `WINEPREFIX`.

3.  **Multiboxing:**
    *   **Add Account:** Click "Add Account" to name a new instance.
    *   **Configure:** Select the account and click "Configure" to launch the game in exclusive mode. Log in, check "Remember Password" and "Auto-play", set graphics to "Windowed", and close the game.
    *   **Launch:** Select multiple accounts and click "Run".

## Notes
I have only tested this on Bazzite.