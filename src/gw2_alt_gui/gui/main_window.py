"""Qt main window: account list, Launch / Maintenance panels,
menu bar, status bar, log window, and the per-action handlers."""
import os
import threading

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyledItemDelegate,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import load_config, load_settings, save_settings
from ..constants import BUTTON_HEIGHT
from ..events import clear_event_log, get_event_log_text, log_event
from ..launcher import GW2Launcher
from ..placement import (
    capture_window_geometry,
    clear_window_placement,
    get_window_placement,
    set_window_placement,
)
from ..queue import (
    account_status,
    enqueue_launches,
    mark_configuring,
    status_summary,
    stop_launch_queue,
    unmark_configuring,
    update_batch_worker,
)
from ..safety import validate_account_name
from ..tracking import format_last_launched, format_last_launched_absolute
from ..windows import (
    activate_window,
    create_account_marker,
    open_config_file,
    perform_grid_layout,
)
from .dialog import SettingsDialog


# Layout scaling (see CHANGES.md, "Layout scaling fixes"):
# - ACTIONS_PANEL_MAX_WIDTH caps the right-side button panel so it
#   never stretches with the window. Derived from the widest button
#   label "Configure (first login)": ~139 px in DejaVu Sans 10pt (a
#   wide metric; Noto Sans measures narrower) + 5 px button padding
#   each side + ~4 px button frame + ~11 px group-box margin each
#   side + 10 px panel margin ≈ 185 px, rounded up to 240 px for
#   larger fonts / HiDPI rounding.
# - TREE_COLUMN_BUFFER_PX is the breathing room ResizeToContents
#   columns get beyond their longest text. It is applied through the
#   item delegate's size hint, so it survives the 2-second status
#   refresh and every content change with no widths re-applied by
#   hand anywhere.
ACTIONS_PANEL_MAX_WIDTH = 240
TREE_COLUMN_BUFFER_PX = 16


class _PaddedItemDelegate(QStyledItemDelegate):
    """Item delegate that widens every cell's size hint by
    TREE_COLUMN_BUFFER_PX, so ResizeToContents columns size to their
    content *plus* breathing room instead of hugging the text. The
    buffer lives in the size hint itself (which is what
    ResizeToContents measures), so it holds through refreshes; the
    header gets its own 8 px-per-side padding via stylesheet (see
    __init__), which feeds the header's section size hint the same
    way."""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width() + TREE_COLUMN_BUFFER_PX, size.height())


class GW2Window(QMainWindow):
        def __init__(self, config):
            super().__init__()
            self.setWindowTitle("GW2 Multibox Launcher")
            self.resize(1080, 560)
            self.setMinimumSize(980, 430)
            self.config = config
            self.launcher = GW2Launcher(config)
            self.settings = load_settings()
            self.log_window = None
            self.log_text = None
            self.settings_dialog = None

            # Main Layout
            central_widget = QWidget()
            self.setCentralWidget(central_widget)
            main_layout = QVBoxLayout(central_widget)

            # --- Menu bar: the top buttons as dropdowns, grouped by
            #     function (Account | Placement | Config | View). Each
            #     menu item calls the same handler its toolbar button
            #     called — no behavior change, just re-homing. The
            #     Launch/Maintenance panels and the bottom status bar
            #     are untouched. No keyboard shortcuts.
            menubar = self.menuBar()
            menu_account = menubar.addMenu("Account")
            menu_account.addAction("Add Account",
                                   lambda: self.add_account())
            menu_account.addAction("Rename",
                                   lambda: self.rename_account())
            menu_account.addAction("Delete",
                                   lambda: self.delete_account())
            menu_place = menubar.addMenu("Placement")
            menu_place.addAction("Capture Placement",
                                 lambda: self.capture_placement())
            menu_place.addAction("Clear Placement",
                                 lambda: self.clear_placement())
            menu_config = menubar.addMenu("Config")
            menu_config.addAction("Settings",
                                  lambda: self.show_settings_dialog())
            menu_config.addAction("Edit Config",
                                  lambda: self.edit_config())
            menu_view = menubar.addMenu("View")
            menu_view.addAction("Refresh",
                                lambda: self.refresh_list())
            menu_view.addAction("Log",
                                lambda: self.show_log_window())

            # --- Splitter (List vs Actions) ---
            # The divider is draggable: a 6 px handle (Qt's 1 px
            # default is near-impossible to grab), stretch factors
            # that send all extra window width to the tree, and no
            # collapsing — so neither panel can be dragged away to
            # nothing. The actions panel is capped (see
            # ACTIONS_PANEL_MAX_WIDTH) so it never grows with the
            # window; its floor is its content-derived minimum
            # (widest button + group-box chrome, ~190 px), which is
            # what the divider stops at on that side.
            splitter = QSplitter(Qt.Horizontal)
            splitter.setHandleWidth(6)
            splitter.setOpaqueResize(True)
            splitter.setChildrenCollapsible(False)
            splitter.setStretchFactor(0, 1)
            splitter.setStretchFactor(1, 0)
            main_layout.addWidget(splitter)

            # Account List (with a hint: double-click brings a window forward)
            list_widget = QWidget()
            list_layout = QVBoxLayout(list_widget)
            list_layout.setContentsMargins(0, 0, 0, 0)
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(["Account Name", "Status", "Last Launched"])
            self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
            self.tree.setRootIsDecorated(False)
            self.tree.setAlternatingRowColors(True)
            # All three columns size to content (+ the delegate's
            # buffer below) — none stretches, so leftover width sits
            # empty at the tree's right edge instead of inside the
            # Last Launched column.
            self.tree.setItemDelegate(_PaddedItemDelegate(self.tree))
            self.tree.header().setStyleSheet(
                "QHeaderView::section { padding-left: 8px; padding-right: 8px; }")
            self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
            self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
            self.tree.itemDoubleClicked.connect(self.on_double_click)
            list_layout.addWidget(self.tree)
            hint = QLabel("Double-click an account to bring its game window forward.")
            hint.setEnabled(False)
            list_layout.addWidget(hint)
            splitter.addWidget(list_widget)

            # Action Panel — capped width (ACTIONS_PANEL_MAX_WIDTH):
            # the buttons stay full panel width *within* the capped
            # panel, so they never stretch with the window.
            actions_widget = QWidget()
            actions_widget.setMaximumWidth(ACTIONS_PANEL_MAX_WIDTH)
            actions_layout = QVBoxLayout(actions_widget)
            actions_layout.setContentsMargins(10, 0, 0, 0)
            splitter.addWidget(actions_widget)

            # Launch group — every panel button is full panel width at
            # BUTTON_HEIGHT, so no group looks larger than another.
            grp_actions = QGroupBox("Launch")
            actions_grp_layout = QVBoxLayout(grp_actions)

            self.btn_run = QPushButton("Run (Launch)")
            self.btn_run.setFixedHeight(BUTTON_HEIGHT)
            self.btn_run.setStyleSheet("background-color: #0c9142; font-weight: bold; padding: 5px;")
            self.btn_run.setToolTip("Launch the selected accounts (queued, up to the max-clients limit).")
            self.btn_run.clicked.connect(lambda: self.do_action("run"))
            actions_grp_layout.addWidget(self.btn_run)

            self.btn_stop_queue = QPushButton("Stop Queue")
            self.btn_stop_queue.setFixedHeight(BUTTON_HEIGHT)
            self.btn_stop_queue.setToolTip("Cancel pending queued launches. Running games are left alone.")
            self.btn_stop_queue.clicked.connect(self.stop_queue)
            actions_grp_layout.addWidget(self.btn_stop_queue)

            # Grid Layout reads its screen/aspect-ratio from config.sh
            # (GW2_GRID_SCREEN / GW2_GRID_AR) — no controls here anymore.
            self.btn_grid = QPushButton("Grid Layout")
            self.btn_grid.setFixedHeight(BUTTON_HEIGHT)
            self.btn_grid.setToolTip("Tile the selected running accounts' windows in a grid on the configured screen.")
            self.btn_grid.clicked.connect(self.arrange_grid)
            actions_grp_layout.addWidget(self.btn_grid)

            self.btn_configure = QPushButton("Configure (first login)")
            self.btn_configure.setFixedHeight(BUTTON_HEIGHT)
            self.btn_configure.setToolTip("Run one account on the base prefix to log in and save its Local.dat. Log in by hand in the game window, then close the game.")
            self.btn_configure.clicked.connect(lambda: self.do_action("config"))
            actions_grp_layout.addWidget(self.btn_configure)
            actions_layout.addWidget(grp_actions)

            # Maintenance group
            grp_maint = QGroupBox("Maintenance")
            maint_layout = QVBoxLayout(grp_maint)

            self.btn_update = QPushButton("Update game files")
            self.btn_update.setFixedHeight(BUTTON_HEIGHT)
            self.btn_update.setToolTip("Run the updater (-image) for the selected accounts.")
            self.btn_update.clicked.connect(lambda: self.do_action("update"))
            maint_layout.addWidget(self.btn_update)

            line = QFrame()
            line.setFrameShape(QFrame.HLine)
            line.setFrameShadow(QFrame.Sunken)
            maint_layout.addWidget(line)

            self.btn_close = QPushButton("Close window")
            self.btn_close.setFixedHeight(BUTTON_HEIGHT)
            self.btn_close.setToolTip("Ask the selected accounts' game windows to close.")
            self.btn_close.clicked.connect(lambda: self.do_action("close"))
            maint_layout.addWidget(self.btn_close)

            self.btn_kill = QPushButton("Force quit")
            self.btn_kill.setFixedHeight(BUTTON_HEIGHT)
            self.btn_kill.setToolTip("Terminate the selected accounts' game clients immediately.")
            self.btn_kill.clicked.connect(lambda: self.do_action("kill"))
            maint_layout.addWidget(self.btn_kill)

            self.btn_clean = QPushButton("Unmount overlays")
            self.btn_clean.setFixedHeight(BUTTON_HEIGHT)
            self.btn_clean.setToolTip("Kill the overlay wineserver and unmount the selected accounts.")
            self.btn_clean.clicked.connect(lambda: self.do_action("clean"))
            maint_layout.addWidget(self.btn_clean)
            actions_layout.addWidget(grp_maint)

            actions_layout.addStretch()
            splitter.setSizes([800, ACTIONS_PANEL_MAX_WIDTH])

            try:
                self.launcher.setup_dirs()
            except Exception as e:
                QMessageBox.critical(self, "Setup Error", str(e))

            try:
                self.launcher.check_reqs()
            except Exception as e:
                QMessageBox.critical(self, "Missing Requirements", str(e))

            if os.environ.get("XDG_SESSION_TYPE") == "wayland" and not self.launcher.disable_wayland_warning:
                QMessageBox.warning(self, "Wayland Session",
                    "You are running a Wayland session. This launcher's window handling "
                    "uses xdotool (X11). If Wine uses its Wayland driver, xdotool cannot "
                    "see the game window and rename/grid layout will silently do nothing. "
                    "Decisive check after launching once: run "
                    "`xdotool search --onlyvisible --name \"^Guild Wars 2$\"` — a window id "
                    "back means it works; empty means use an X11 session at login or force "
                    "Wine onto its X11 driver.")

            self.refresh_list()

            self.timer = QTimer()
            self.timer.timeout.connect(self.poll_status)
            self.timer.start(2000)

        def reload_config(self):
            """Re-read config.sh and rebuild the launcher in place, so
            Settings changes apply to the next launch without a restart.
            The supervisor processes re-read config.sh themselves, so the
            file is the source of truth; if the new launcher cannot be
            built (e.g. the data dir moved to another device), the old
            one is kept and a warning is printed. Returns True when the
            in-memory launcher was rebuilt."""
            config = load_config()
            if not config:
                return False
            self.config = config
            try:
                launcher = GW2Launcher(config)
                launcher.setup_dirs()
            except Exception as e:
                print(f"Warning: settings saved, but the new launcher could not "
                      f"be set up ({e}); next launch still uses the new config.")
                return False
            self.launcher = launcher
            return True

        def show_settings_dialog(self):
            if self.settings_dialog is not None:
                if self.settings_dialog.isVisible():
                    self.settings_dialog.raise_()
                    self.settings_dialog.activateWindow()
                else:
                    self.settings_dialog.show()
                return
            dlg = SettingsDialog(self, self)
            self.settings_dialog = dlg
            dlg.setModal(True)
            dlg.show()

        def show_log_window(self):
            if self.log_window is not None:
                if self.log_window.isVisible():
                    self.log_window.raise_()
                    self.log_window.activateWindow()
                else:
                    self.log_window.show()
                self.refresh_log_window()
                return
            dlg = QDialog(self)
            dlg.setWindowTitle("Event Log")
            dlg.resize(700, 400)
            layout = QVBoxLayout(dlg)
            self.log_text = QTextEdit()
            self.log_text.setReadOnly(True)
            self.log_text.setFontFamily("monospace")
            layout.addWidget(self.log_text)
            btn_row = QHBoxLayout()
            btn_clear = QPushButton("Clear")
            btn_clear.setFixedHeight(BUTTON_HEIGHT)
            btn_clear.setToolTip("Clear the event log.")
            btn_clear.clicked.connect(self.clear_log_window)
            btn_close = QPushButton("Close")
            btn_close.setFixedHeight(BUTTON_HEIGHT)
            btn_close.clicked.connect(dlg.close)
            btn_row.addStretch()
            btn_row.addWidget(btn_clear)
            btn_row.addWidget(btn_close)
            layout.addLayout(btn_row)
            self.log_window = dlg
            self.refresh_log_window()
            dlg.show()

        def refresh_log_window(self):
            if self.log_window is not None and self.log_window.isVisible():
                self.log_text.setPlainText(get_event_log_text())
                bar = self.log_text.verticalScrollBar()
                bar.setValue(bar.maximum())

        def clear_log_window(self):
            clear_event_log()
            self.refresh_log_window()

        def get_selected_names(self):
            return [item.text(0) for item in self.tree.selectedItems()]

        def on_double_click(self, item, column):
            name = item.text(0)
            activate_window(name)

        def refresh_list(self):
            accounts = self.launcher.list_accounts()

            current_selection = set(self.get_selected_names())
            self.tree.clear()

            for acc in accounts:
                item = QTreeWidgetItem([acc, "Unknown",
                                        format_last_launched(self.launcher.runtime_dir, acc)])
                self.tree.addTopLevelItem(item)
                if acc in current_selection:
                    item.setSelected(True)

            self.poll_status()

        def poll_status(self):
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                acc = item.text(0)
                status = account_status(self.launcher, acc)
                placement = get_window_placement(self.settings, acc)
                stamp = format_last_launched_absolute(self.launcher.runtime_dir, acc)
                # Column 1 tooltip keeps the placement line and gains
                # the absolute launch time as a second line; the Last
                # Launched cell itself (column 2) shows the relative
                # time only, so the tooltip is where the exact time
                # lives now. Hovering column 2 shows it too.
                tips = []
                if placement:
                    tips.append(f"Window: {placement['width']}x{placement['height']}"
                                f"+{placement['x']}+{placement['y']}")
                if stamp:
                    tips.append(f"Last launched: {stamp}")
                item.setToolTip(1, "\n".join(tips))
                item.setToolTip(2, f"Last launched: {stamp}" if stamp else "")
                item.setText(1, status)
                item.setText(2, format_last_launched(self.launcher.runtime_dir, acc))
            summary = status_summary(self.launcher)
            selected = self.get_selected_names()
            if len(selected) == 1:
                placement = get_window_placement(self.settings, selected[0])
                if placement:
                    summary += (f" · {selected[0]}: {placement['width']}x{placement['height']}"
                                f"+{placement['x']}+{placement['y']}")
            self.statusBar().showMessage(summary)
            self.refresh_log_window()

        def add_account(self):
            name, ok = QInputDialog.getText(self, "New Account", "Enter account name (alphanumeric, no spaces):")
            if ok and name:
                try:
                    validate_account_name(name)
                except ValueError as e:
                    QMessageBox.warning(self, "Invalid Name", str(e))
                    return
                if create_account_marker(self.launcher, name):
                    QMessageBox.information(self, "Info", f"Account {name} added. Run 'Configure' to log in and generate Local.dat.")
                    log_event(f"Added account {name}")
                    self.refresh_list()
                else:
                    QMessageBox.warning(self, "Exists", "Account already exists.")

        def rename_account(self):
            names = self.get_selected_names()
            if len(names) != 1:
                QMessageBox.warning(self, "Selection", "Please select exactly one account to rename.")
                return

            old_name = names[0]
            new_name, ok = QInputDialog.getText(self, "Rename Account", "Enter new name:", text=old_name)
            if ok and new_name and new_name != old_name:
                try:
                    self.launcher.rename_account(old_name, new_name)
                    log_event(f"Renamed account {old_name} -> {new_name}")
                    self.refresh_list()
                except Exception as e:
                    QMessageBox.warning(self, "Error", str(e))

        def delete_account(self):
            names = self.get_selected_names()
            if not names: return

            if QMessageBox.question(self, "Confirm Delete", f"Are you sure you want to delete {len(names)} account(s)?\nThis action cannot be undone.") == QMessageBox.Yes:
                for name in names:
                    try:
                        self.launcher.delete_account(name)
                    except Exception as e:
                        QMessageBox.warning(self, "Error", str(e))
                log_event(f"Deleted account(s): {', '.join(names)}")
                self.refresh_list()

        def capture_placement(self):
            """Store the selected RUNNING account's current window geometry,
            so every launch puts it back there (tiling)."""
            names = self.get_selected_names()
            if len(names) != 1:
                QMessageBox.warning(self, "Selection", "Please select exactly one running account.")
                return
            name = names[0]
            geom = capture_window_geometry(name)
            if not geom:
                QMessageBox.warning(self, "No Window",
                    f"No running game window found for {name}. Run the account first.")
                log_event(f"Capture placement failed for {name}: no running window")
                return
            set_window_placement(self.settings, name, geom)
            save_settings(self.settings)
            log_event(f"Captured window placement for {name}: "
                      f"{geom['width']}x{geom['height']}+{geom['x']}+{geom['y']}")
            self.poll_status()

        def clear_placement(self):
            names = self.get_selected_names()
            if len(names) != 1:
                QMessageBox.warning(self, "Selection", "Please select exactly one account.")
                return
            name = names[0]
            if clear_window_placement(self.settings, name):
                save_settings(self.settings)
                log_event(f"Cleared stored window placement for {name}")
            else:
                QMessageBox.information(self, "Nothing Stored",
                    f"No window placement is stored for {name}.")
                log_event(f"Clear placement: nothing stored for {name}")
            self.poll_status()

        def edit_config(self):
            try:
                open_config_file()
            except Exception as e:
                QMessageBox.critical(self, "Error", str(e))

        def stop_queue(self):
            n = stop_launch_queue()
            if not n:
                log_event("Stop queue: nothing pending")

        def do_action(self, action):
            names = self.get_selected_names()
            if not names: return

            if action == "run":
                # The delay comes from config.sh (GW2_LAUNCH_DELAY),
                # clamped >= 0 in GW2Launcher; there is no per-batch
                # override anymore.
                enqueue_launches(names, self.launcher.launch_delay,
                                 self.launcher.max_clients)

            elif action == "config":
                if len(names) > 1:
                    QMessageBox.warning(self, "Warning", "Select only one account to configure.")
                    return
                name = names[0]
                if QMessageBox.question(self, "Confirm", f"Run {name} in exclusive config mode?") == QMessageBox.Yes:
                    log_event(f"Configure started for {name}")
                    mark_configuring(name)
                    threading.Thread(target=self.run_blocking, args=(name, self.launcher.flags)).start()

            elif action == "update":
                if QMessageBox.question(self, "Confirm", f"Run updater (-image) for {len(names)} accounts?") != QMessageBox.Yes:
                    return

                log_event(f"Update started for {len(names)} account(s): {', '.join(names)}")
                threading.Thread(target=update_batch_worker, args=(self.launcher, names), daemon=True).start()

            elif action == "close":
                for name in names:
                    self.launcher.close_account(name)
                    log_event(f"Closed {name}")
                self.poll_status()

            elif action == "kill":
                for name in names:
                    self.launcher.kill_account(name)
                    log_event(f"Killed {name}")
                self.poll_status()

            elif action == "clean":
                for name in names:
                    self.launcher.cleanup_account(name)
                    log_event(f"Cleaned up {name}")
                self.poll_status()

        def arrange_grid(self):
            err = perform_grid_layout(self.launcher, self.launcher.grid_screen,
                                      self.get_selected_names(), self.launcher.grid_ar)
            if err:
                log_event(f"Grid layout failed: {err}")
                QMessageBox.critical(self, "Error", err)
            else:
                log_event(f"Grid layout arranged for {len(self.get_selected_names())} account(s)")

        def run_blocking(self, name, args):
            mark_configuring(name)
            try:
                self.launcher.run_exclusive(name, args)
                log_event(f"Configure finished for {name}")
            except Exception as e:
                log_event(f"Configure failed for {name}: {e}")
                print(f"Error: {e}")
            finally:
                unmark_configuring(name)
