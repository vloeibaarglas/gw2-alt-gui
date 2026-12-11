"""Entry point: ``gw2-alt-gui`` / ``python -m gw2_alt_gui``.

Two modes, dispatched before Qt is imported so the supervisor process
(one per running game instance) never pays for — or depends on — a GUI
toolkit:

* ``--supervisor <name>`` — run one game instance (see supervisor.py).
  ``--normal-launch`` after the name runs it WITHOUT -shareArchive,
  so the client can patch its own files.
* anything else — start the Qt GUI.

``--help`` / ``-h`` prints usage and exits 0 without touching a display.
"""
import sys

from .config import CONFIG_FILE, ensure_config_exists, load_config
from .proc import popen_cmd
from .supervisor import supervisor_main

USAGE = """Usage: gw2-alt-gui [--supervisor <account>] [--normal-launch] [--help]

  gw2-alt-gui                  Start the launcher GUI.
  gw2-alt-gui --supervisor X   Run one game instance for account X
                               (spawned by the GUI's launch queue).
  gw2-alt-gui --supervisor X --normal-launch
                               Run one game instance for account X
                               WITHOUT -shareArchive, so the client
                               can patch its own files (use after an
                               update, when a shared launch fails
                               with "Download failed!").
  gw2-alt-gui --help           Show this help.

Config lives in ~/.config/gw2alts/config.sh; account data in
~/.local/share/gw2alts; runtime state in ~/.cache/gw2alts.
"""


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)

    if args and args[0] in ("--help", "-h"):
        print(USAGE, end="")
        return 0

    # Supervisor mode: no Qt, no GUI — just run the game instance.
    if args and args[0] == "--supervisor":
        if len(args) < 2:
            print("Error: --supervisor needs an account name "
                  "(gw2-alt-gui --supervisor <account>).", file=sys.stderr)
            print(USAGE, end="", file=sys.stderr)
            return 2
        name = args[1]
        # --normal-launch may follow the name (and only there: it is
        # a supervisor-mode flag, not a GUI option).
        normal_launch = "--normal-launch" in args[2:]
        config = load_config()
        if not config:
            print(f"Error: could not load {CONFIG_FILE}.", file=sys.stderr)
            return 1
        return supervisor_main(name, config, normal_launch=normal_launch)

    # GUI mode from here on.
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    def ask_yes_no(title, message):
        return (
            QMessageBox.question(None, title, message,
                                 QMessageBox.Yes | QMessageBox.No)
            == QMessageBox.Yes
        )

    def notify(kind, title, message):
        if kind == "info":
            QMessageBox.information(None, title, message)
        else:
            QMessageBox.warning(None, title, message)

    if not ensure_config_exists(ask_yes_no=ask_yes_no, notify=notify):
        msg = (f"Created configuration file at {CONFIG_FILE}.\n"
               "Please edit it to set your WINEPREFIX path.")
        QMessageBox.warning(None, "First Run", msg)
        try:
            popen_cmd(["xdg-open", str(CONFIG_FILE)])
        except Exception:
            pass
        return 1

    config = load_config()
    if not config or not config["GW2_BASE_WINEPREFIX"]:
        msg = f"Please edit {CONFIG_FILE} and set GW2_BASE_WINEPREFIX."
        QMessageBox.critical(None, "Config Error", msg)
        try:
            popen_cmd(["xdg-open", str(CONFIG_FILE)])
        except Exception:
            pass
        return 1

    # Single-instance guard: one launcher window per user. This runs
    # after config is loaded (so the configured runtime dir is known)
    # and before any window is created. --supervisor / --help return
    # above, so they never take the lock. The
    # lock is kept alive for the process lifetime by the module-level
    # holder in single_instance.py; the kernel releases it if this
    # process dies, so there is no stale lock to clean up.
    from .single_instance import take_single_instance_lock

    try:
        lock = take_single_instance_lock(config["GW2_ALT_RUNTIME_DIR"])
    except OSError as e:
        # Best-effort guard: an unwritable runtime dir must not stop
        # the launcher from starting (it needs that dir for its core
        # work anyway and will fail loudly there if it is truly broken).
        print(f"Warning: could not set up the single-instance lock "
              f"({e}); continuing without it.", file=sys.stderr)
        lock = None
    if lock is None:
        print("Another copy of gw2-alt-gui is already running. "
              "Use the running launcher window.", file=sys.stderr)
        return 1

    from .gui.main_window import GW2Window

    window = GW2Window(config)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
