"""Qt main window: account list, action sidebar, menu bar, log window,
and the per-action handlers.

Layout (see theme.py for colours and the stylesheet):

    ┌ menu bar ───────────────────────────────────────────────┐
    │ Accounts                       [ filter ]  [Add account] │ ┌ Launch ─────┐
    │ 21 accounts · 2 running        ┌─────────────────────┐   │ │ Launch  n   │
    │                                │ Account  Status  …  │   │ │ Stop queue  │
    │                                │ rows (38 px each)   │   │ │ Configure   │
    │                                └─────────────────────┘   │ │ Windows …   │
    │ hint / selection info          Select all  Running  Clear│ │ Maintenance │
    └──────────────────────────────────────────────────────────┘ └─────────────┘
"""
import os
import threading

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    load_config,
    load_settings,
    save_settings,
    update_config_file_values,
)
from ..constants import (
    THEME_LABELS,
    THEME_SCHEMES,
    normalize_theme_scheme,
)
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
    stop_launch_queue,
    unmark_configuring,
    update_batch_worker,
)
from ..supervisor_log import tail_supervisor_log
from ..safety import pid_file_is_live, validate_account_name
from ..tracking import format_last_launched, format_last_launched_absolute
from ..windows import (
    activate_window,
    create_account_marker,
    open_config_file,
    perform_grid_layout,
)
from .dialog import SettingsDialog
from .theme import STATE_RUNNING, Theme, state_key


# Layout constants. Nothing here is a hard-coded column width: the
# Status / Last Launched columns are sized from the font (see
# _fit_columns) and the Account column takes all remaining width, so
# the table always fills its panel.
SIDEBAR_MIN_WIDTH = 232
SIDEBAR_MAX_WIDTH = 300
ROW_HEIGHT = 38
CELL_PAD = 14           # left/right padding inside a table cell
STATE_ROLE = Qt.UserRole + 1


class _AccountDelegate(QStyledItemDelegate):
    """Paints every cell itself so padding, the status dot and the muted
    Last Launched text are consistent and survive the 2-second status
    refresh. Row background (hover / selection) still comes from the
    stylesheet via the style's own CE_ItemViewItem."""

    def __init__(self, parent, theme):
        super().__init__(parent)
        self.theme = theme

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width(), max(size.height(), ROW_HEIGHT))

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        opt.icon = QIcon()
        opt.state &= ~QStyle.State_HasFocus
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)

        theme = self.theme
        rect = option.rect.adjusted(CELL_PAD, 0, -CELL_PAD, 0)
        col = index.column()
        color = theme.text
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if col == 1:
            state = index.data(STATE_ROLE) or "stopped"
            dot = theme.state_color(state)
            d = 8.0
            cy = option.rect.center().y() + 0.5
            if state == STATE_RUNNING:       # soft halo for live accounts
                halo = QColor(dot)
                halo.setAlpha(60)
                painter.setPen(Qt.NoPen)
                painter.setBrush(halo)
                painter.drawEllipse(QRectF(rect.left() - 3, cy - d / 2 - 3, d + 6, d + 6))
            painter.setPen(Qt.NoPen)
            painter.setBrush(dot)
            painter.drawEllipse(QRectF(rect.left(), cy - d / 2, d, d))
            rect = rect.adjusted(int(d) + 10, 0, 0, 0)
            color = theme.text if state != "stopped" else theme.muted
        elif col == 2:
            color = theme.muted
        painter.setPen(color)
        painter.setFont(option.font)
        elided = option.fontMetrics.elidedText(text, Qt.ElideRight, rect.width())
        painter.drawText(rect, int(Qt.AlignVCenter | Qt.AlignLeft), elided)
        painter.restore()


def _label(text, role=None, bold=False, size_delta=0):
    lbl = QLabel(text)
    if role:
        lbl.setObjectName(role)
    if bold or size_delta:
        f = lbl.font()
        f.setBold(bold)
        if size_delta:
            f.setPointSizeF(f.pointSizeF() + size_delta)
        lbl.setFont(f)
    return lbl


def _section_label(text):
    lbl = _label(text.upper(), "section")
    f = lbl.font()
    f.setPointSizeF(max(f.pointSizeF() - 1.5, 7))
    f.setLetterSpacing(QFont.AbsoluteSpacing, 0.8)
    lbl.setFont(f)
    return lbl


def _button(text, tooltip=None, role=None, slot=None):
    btn = QPushButton(text)
    if role:
        btn.setProperty("role", role)
    if tooltip:
        btn.setToolTip(tooltip)
    if slot:
        btn.clicked.connect(slot)
    btn.setCursor(Qt.PointingHandCursor)
    return btn


class GW2Window(QMainWindow):
    def __init__(self, config):
        super().__init__()
        self.setWindowTitle("GW2 Multibox Launcher")
        self.resize(1000, 640)
        self.setMinimumSize(780, 560)
        self.config = config
        self.launcher = GW2Launcher(config)
        self.settings = load_settings()
        self.log_window = None
        self.log_text = None
        self.settings_dialog = None
        # Per-account byte offsets into <runtime>/<name>.log for the
        # supervisor-line mirroring in poll_status (see
        # supervisor_log.py): only running accounts hold an offset,
        # so a stopped account restarts clean on its next launch.
        self._sup_log_offsets = {}

        self.theme_scheme = normalize_theme_scheme(
            config.get("GW2_THEME", "system"))
        self.theme = Theme(scheme=self.theme_scheme)
        self.setStyleSheet(self.theme.stylesheet())

        self._build_menu()

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 8, 20, 20)

        # The divider stays draggable (an invisible 12 px gutter that
        # doubles as the gap between the panels); neither side can be
        # collapsed away, and extra window width goes to the list.
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(12)
        splitter.setOpaqueResize(True)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter)

        splitter.addWidget(self._build_list_panel())
        splitter.addWidget(self._build_sidebar())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([740, 252])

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
                "`xdotool search --onlyvisible --name \"^Guild Wars 2( - .*)?$\"` — a window id "
                "back means it works; empty means use an X11 session at login or force "
                "Wine onto its X11 driver.")

        self.refresh_list()
        self.tree.setFocus()

        self.timer = QTimer()
        self.timer.timeout.connect(self.poll_status)
        self.timer.start(2000)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_menu(self):
        # Accounts | Layout | Settings | View. No keyboard shortcuts.
        # Every item calls an existing handler (or a footer quick-select
        # slot); nothing from the old menus was dropped, only moved:
        #   Account: Add/Rename/Delete      -> Accounts
        #   Placement: Capture/Clear        -> Layout (Save/Reset window position)
        #   Config: Settings/Edit Config    -> Settings (Settings… / Open config.sh)
        #   View: Refresh/Log               -> View (Refresh / Event log)
        # New here: Accounts select-all/running/clear (same slots as the
        # footer quick-selects), Layout > Grid layout (sidebar button),
        # View > Filter accounts (focuses the header filter box) and
        # View > Theme (colour scheme, radio group).
        menubar = self.menuBar()

        menu_accounts = menubar.addMenu("Accounts")
        menu_accounts.addAction("Add account…", lambda: self.add_account())
        menu_accounts.addAction("Rename…", lambda: self.rename_account())
        menu_accounts.addAction("Delete…", lambda: self.delete_account())
        menu_accounts.addSeparator()
        menu_accounts.addAction("Select all", self.select_all)
        menu_accounts.addAction("Select running", self.select_running)
        menu_accounts.addAction("Clear selection", self.tree_clear_selection)

        menu_layout = menubar.addMenu("Layout")
        menu_layout.addAction("Save window position", lambda: self.capture_placement())
        menu_layout.addAction("Reset window position", lambda: self.clear_placement())
        menu_layout.addSeparator()
        menu_layout.addAction("Grid layout", self.arrange_grid)

        menu_settings = menubar.addMenu("Settings")
        menu_settings.addAction("Settings…", lambda: self.show_settings_dialog())
        menu_settings.addAction("Open config.sh", lambda: self.edit_config())

        menu_view = menubar.addMenu("View")
        menu_view.addAction("Refresh", lambda: self.refresh_list())
        menu_view.addAction("Event log", lambda: self.show_log_window())
        menu_view.addAction("Filter accounts", self.focus_filter)
        menu_view.addSeparator()
        self.theme_menu = menu_view.addMenu("Theme")
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_actions = {}
        for scheme in THEME_SCHEMES:
            action = QAction(THEME_LABELS[scheme], self.theme_group)
            action.setCheckable(True)
            action.setChecked(scheme == self.theme_scheme)
            action.triggered.connect(
                lambda checked, s=scheme: self.set_theme(s))
            self.theme_menu.addAction(action)
            self.theme_actions[scheme] = action

    def focus_filter(self):
        """Put keyboard focus in the header filter box and select its
        text, so typing replaces it."""
        self.filter_edit.setFocus()
        self.filter_edit.selectAll()

    def set_theme(self, scheme):
        """Persist the colour scheme and apply it live. Selecting the
        already-active scheme is a no-op."""
        scheme = normalize_theme_scheme(scheme)
        if scheme == self.theme_scheme:
            self._sync_theme_menu()
            return
        changed = update_config_file_values({"GW2_THEME": scheme})
        if changed:
            self.config["GW2_THEME"] = scheme
            log_event(f"Theme changed: {scheme}")
        self.apply_theme(scheme)
        self._sync_theme_menu()

    def apply_theme(self, scheme):
        """Rebuild the theme for `scheme` and re-apply it to the window,
        the list delegate, and any open dialogs, then re-render."""
        self.theme_scheme = scheme
        self.theme = Theme(scheme=scheme)
        sheet = self.theme.stylesheet()
        self.setStyleSheet(sheet)
        delegate = self.tree.itemDelegate()
        if delegate is not None:
            delegate.theme = self.theme
        if self.settings_dialog is not None:
            self.settings_dialog.setStyleSheet(sheet)
        if self.log_window is not None:
            self.log_window.setStyleSheet(sheet)
        self.tree.viewport().update()
        self.poll_status()

    def _sync_theme_menu(self):
        """Exactly one Theme action checked: the current scheme."""
        for scheme, action in self.theme_actions.items():
            action.setChecked(scheme == self.theme_scheme)

    def _build_list_panel(self):
        panel = QWidget()
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        # Header: title + live summary on the left, filter + add on the right.
        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(_label("Accounts", bold=True, size_delta=4))
        self.summary_label = _label("", "muted")
        self.summary_label.setTextFormat(Qt.RichText)
        titles.addWidget(self.summary_label)
        head.addLayout(titles, 1)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter accounts…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumHeight(34)
        self.filter_edit.setFixedWidth(210)
        self.filter_edit.textChanged.connect(self.apply_filter)
        head.addWidget(self.filter_edit, 0, Qt.AlignBottom)
        self.btn_add = _button("Add account", "Create a new account entry.",
                               slot=lambda: self.add_account())
        head.addWidget(self.btn_add, 0, Qt.AlignBottom)
        col.addLayout(head)

        # The list. Account stretches; the other two are sized from the
        # font so "Running (Configure)" and "59 minutes ago" always fit.
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Account", "Status", "Last launched"])
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setUniformRowHeights(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setMouseTracking(True)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setItemDelegate(_AccountDelegate(self.tree, self.theme))
        header = self.tree.header()
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self._fit_columns()
        self.tree.itemDoubleClicked.connect(self.on_double_click)
        self.tree.itemSelectionChanged.connect(self.update_selection_ui)
        col.addWidget(self.tree, 1)

        # Footer: hint / selection info on the left, quick-select on the right.
        foot = QHBoxLayout()
        foot.setSpacing(2)
        self.footer_label = _label("", "hint")
        self.footer_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        foot.addWidget(self.footer_label, 1)
        foot.addWidget(_button("Select all", "Select every visible account.",
                               "link", self.select_all))
        foot.addWidget(_button("Running", "Select every visible running account.",
                               "link", self.select_running))
        foot.addWidget(_button("Clear", "Clear the selection.",
                               "link", self.tree_clear_selection))
        col.addLayout(foot)
        return panel

    def _build_sidebar(self):
        card = QFrame()
        card.setObjectName("card")
        card.setMinimumWidth(SIDEBAR_MIN_WIDTH)
        card.setMaximumWidth(SIDEBAR_MAX_WIDTH)
        col = QVBoxLayout(card)
        col.setContentsMargins(16, 16, 16, 16)
        col.setSpacing(8)

        col.addWidget(_section_label("Launch"))
        self.btn_run = _button(
            "Launch selected",
            "Launch the selected accounts (queued, up to the max-clients limit).",
            "primary", lambda: self.do_action("run"))
        col.addWidget(self.btn_run)
        self.btn_stop_queue = _button(
            "Stop queue",
            "Cancel pending queued launches. Running games are left alone.",
            slot=self.stop_queue)
        col.addWidget(self.btn_stop_queue)
        self.btn_configure = _button(
            "Configure (first login)",
            "Run one account on the base prefix to log in and save its Local.dat. "
            "Log in by hand in the game window, then close the game.",
            slot=lambda: self.do_action("config"))
        col.addWidget(self.btn_configure)
        self.btn_normal = _button(
            "Launch normally (no -shareArchive)",
            "Run one account WITHOUT -shareArchive, so the client can patch its own files. "
            "Use after an update, when a shared launch fails with 'Download failed!'.",
            slot=lambda: self.do_action("normal"))
        col.addWidget(self.btn_normal)

        col.addSpacing(10)
        col.addWidget(_section_label("Windows"))
        # Grid Layout reads its screen / aspect ratio from config.sh
        # (GW2_GRID_SCREEN / GW2_GRID_AR) — no controls here.
        self.btn_grid = _button(
            "Grid layout",
            "Tile the selected running accounts' windows in a grid on the configured screen.",
            slot=self.arrange_grid)
        col.addWidget(self.btn_grid)
        self.btn_close = _button(
            "Close window", "Ask the selected accounts' game windows to close.",
            slot=lambda: self.do_action("close"))
        col.addWidget(self.btn_close)
        self.btn_kill = _button(
            "Force quit", "Terminate the selected accounts' game clients immediately.",
            "danger", lambda: self.do_action("kill"))
        col.addWidget(self.btn_kill)

        col.addSpacing(10)
        col.addWidget(_section_label("Maintenance"))
        self.btn_update = _button(
            "Update game files", "Run the updater (-image) for the selected accounts.",
            slot=lambda: self.do_action("update"))
        col.addWidget(self.btn_update)
        self.btn_clean = _button(
            "Unmount overlays",
            "Kill the overlay wineserver and unmount the selected accounts.",
            slot=lambda: self.do_action("clean"))
        col.addWidget(self.btn_clean)

        col.addStretch(1)
        return card

    def _fit_columns(self):
        """Size Status / Last launched from the font, so they scale with
        the user's font and DPI instead of a hard-coded pixel width."""
        fm = self.tree.fontMetrics()
        pad = CELL_PAD * 2
        status_w = fm.horizontalAdvance("Running (Configure)") + 18 + pad + 16
        launched_w = fm.horizontalAdvance("59 minutes ago") + pad + 8
        header = self.tree.header()
        header.resizeSection(1, status_w)
        header.resizeSection(2, launched_w)

    # ------------------------------------------------------------------
    # Settings / log windows
    # ------------------------------------------------------------------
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
        dlg.resize(760, 460)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        self.log_text = QTextEdit()
        self.log_text.setObjectName("log")
        self.log_text.setReadOnly(True)
        self.log_text.setFontFamily("monospace")
        layout.addWidget(self.log_text, 1)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_clear = _button("Clear", "Clear the event log.", slot=self.clear_log_window)
        btn_close = _button("Close", slot=dlg.close)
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

    # ------------------------------------------------------------------
    # List state
    # ------------------------------------------------------------------
    def get_selected_names(self):
        return [item.text(0) for item in self.tree.selectedItems()]

    def _items(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def select_all(self):
        for item in self._items():
            item.setSelected(not item.isHidden())

    def select_running(self):
        for item in self._items():
            item.setSelected(not item.isHidden()
                             and item.data(1, STATE_ROLE) == STATE_RUNNING)

    def tree_clear_selection(self):
        self.tree.clearSelection()

    def apply_filter(self):
        """Hide non-matching rows. Hidden rows are also deselected, so a
        bulk action (Force quit, Unmount...) can never hit an account the
        user cannot see."""
        query = self.filter_edit.text().strip().lower()
        for item in self._items():
            hide = bool(query) and query not in item.text(0).lower()
            item.setHidden(hide)
            if hide and item.isSelected():
                item.setSelected(False)
        self.update_selection_ui()

    def update_selection_ui(self):
        names = self.get_selected_names()
        n = len(names)
        self.btn_run.setText(
            f"Launch {n} account{'s' if n != 1 else ''}" if n else "Launch selected")
        for btn in (self.btn_run, self.btn_configure, self.btn_normal, self.btn_grid, self.btn_close,
                    self.btn_kill, self.btn_update, self.btn_clean):
            btn.setEnabled(n > 0)

        if n == 0:
            if self.tree.topLevelItemCount() == 0:
                self.footer_label.setText("No accounts yet. Use “Add account” to create one.")
            else:
                self.footer_label.setText(
                    "Double-click an account to bring its game window forward.")
            return
        text = f"{n} selected"
        if n == 1:
            placement = get_window_placement(self.settings, names[0])
            if placement:
                text += (f" · {names[0]}: {placement['width']}x{placement['height']}"
                         f"+{placement['x']}+{placement['y']}")
        self.footer_label.setText(text)

    def refresh_list(self):
        accounts = self.launcher.list_accounts()

        current_selection = set(self.get_selected_names())
        scroll = self.tree.verticalScrollBar().value()
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()

        for acc in accounts:
            item = QTreeWidgetItem([acc, "Unknown",
                                    format_last_launched(self.launcher.runtime_dir, acc)])
            self.tree.addTopLevelItem(item)
            if acc in current_selection:
                item.setSelected(True)

        self.apply_filter()
        self.poll_status()
        self.tree.setUpdatesEnabled(True)
        self.tree.verticalScrollBar().setValue(scroll)

    def _mirror_supervisor_log(self, name):
        """Mirror new supervisor lines from <runtime>/<name>.log into
        the GUI event log, prefixed with the account name. Runs on
        the GUI thread (poll_status, QTimer), so log_event — which is
        thread-safe — is the only cross-thread touch, and no widget
        is ever touched from the worker thread. A stopped account
        drops its offset, so its next launch starts clean."""
        path = self.launcher.runtime_dir / f"{name}.log"
        offset = self._sup_log_offsets.get(name, 0)
        lines, new_offset = tail_supervisor_log(path, offset)
        self._sup_log_offsets[name] = new_offset
        for line in lines:
            log_event(f"{name}: {line}")

    def poll_status(self):
        running = queued = 0
        for item in self._items():
            acc = item.text(0)
            status = account_status(self.launcher, acc)
            key = state_key(status)
            if key == STATE_RUNNING:
                running += 1
                self._mirror_supervisor_log(acc)
            elif status == "Queued":
                queued += 1
            else:
                # Not running: drop the tail offset, so the next
                # launch mirrors from the start of its fresh log.
                self._sup_log_offsets.pop(acc, None)
            placement = get_window_placement(self.settings, acc)
            stamp = format_last_launched_absolute(self.launcher.runtime_dir, acc)
            # Column 1 tooltip: placement line plus the absolute launch
            # time; the Last launched cell shows the relative time only.
            tips = []
            if placement:
                tips.append(f"Window: {placement['width']}x{placement['height']}"
                            f"+{placement['x']}+{placement['y']}")
            if stamp:
                tips.append(f"Last launched: {stamp}")
            item.setToolTip(1, "\n".join(tips))
            item.setToolTip(2, f"Last launched: {stamp}" if stamp else "")
            if item.text(1) != status:
                item.setText(1, status)
            item.setData(1, STATE_ROLE, key)
            launched = format_last_launched(self.launcher.runtime_dir, acc)
            if item.text(2) != launched:
                item.setText(2, launched)

        total = self.tree.topLevelItemCount()
        parts = [f"{total} account{'s' if total != 1 else ''}"]
        if running:
            parts.append(f"<span style='color:{self.theme.running.name()}'>"
                         f"{running} running</span>")
        if queued:
            parts.append(f"<span style='color:{self.theme.amber.name()}'>"
                         f"{queued} queued</span>")
        self.summary_label.setText(" · ".join(parts))
        self.update_selection_ui()
        self.refresh_log_window()

    def reload_config(self):
        """Re-read config.sh and rebuild the launcher in place, so
        Settings changes apply to the next launch without a restart.
        Supervisors do NOT re-read config.sh themselves: each one
        loads the config once at spawn, from the config data passed
        to it, so config.sh is the source of truth only for the next
        launch. The new config is assigned only after the new launcher
        builds and sets up successfully; if it cannot be built (e.g.
        the data dir moved to another device), the old config and
        launcher are kept and a warning is printed. Returns True when
        the in-memory launcher was rebuilt. A theme change saved from
        the Settings dialog is applied live here too (same as
        View → Theme)."""
        old_scheme = self.theme_scheme
        config = load_config()
        if not config:
            return False
        try:
            launcher = GW2Launcher(config)
            launcher.setup_dirs()
        except Exception as e:
            print(f"Warning: settings saved, but the new launcher could not "
                  f"be set up ({e}); next launch still uses the new config.")
            return False
        self.config = config
        self.launcher = launcher
        new_scheme = normalize_theme_scheme(config.get("GW2_THEME", "system"))
        if new_scheme != old_scheme:
            self.apply_theme(new_scheme)
            self._sync_theme_menu()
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

    def clear_log_window(self):
        clear_event_log()
        self.refresh_log_window()

    def on_double_click(self, item, column):
        name = item.text(0)
        activate_window(name)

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
            # override anymore. The runtime dir goes too: the worker
            # needs it for the readiness gate (it waits for each
            # supervisor's login-status file before starting the
            # next launch).
            enqueue_launches(names, self.launcher.launch_delay,
                             self.launcher.max_clients,
                             self.launcher.runtime_dir,
                             self.launcher.login_gate_timeout_secs)

        elif action == "config":
            if len(names) > 1:
                QMessageBox.warning(self, "Warning", "Select only one account to configure.")
                return
            name = names[0]
            if QMessageBox.question(self, "Confirm", f"Run {name} in exclusive config mode?") == QMessageBox.Yes:
                log_event(f"Configure started for {name}")
                mark_configuring(name)
                threading.Thread(target=self.run_blocking, args=(name, self.launcher.flags)).start()

        elif action == "normal":
            # Single-account, like Configure: a writable launch must
            # never share the archive with another writable client.
            # The queue refuses a second normal launch while one is
            # queued or running (logged to the event log).
            if len(names) > 1:
                QMessageBox.warning(self, "Warning", "Select only one account to launch normally.")
                return
            name = names[0]
            if QMessageBox.question(self, "Confirm", f"Run {name} without -shareArchive (writable, so it can patch its own files)?") == QMessageBox.Yes:
                log_event(f"Normal launch started for {name}")
                enqueue_launches([name], self.launcher.launch_delay,
                                 self.launcher.max_clients,
                                 self.launcher.runtime_dir,
                                 self.launcher.login_gate_timeout_secs,
                                 normal=True)

        elif action == "update":
            if QMessageBox.question(self, "Confirm", f"Run updater (-image) for {len(names)} accounts?") != QMessageBox.Yes:
                return

            log_event(f"Update started for {len(names)} account(s): {', '.join(names)}")
            # Not a daemon thread: quitting mid-update must not
            # abandon the exclusive-run restore (same as Configure).
            threading.Thread(target=update_batch_worker, args=(self.launcher, names)).start()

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
                # Pid liveness only, NOT the mount dir: a stale mount
                # is exactly what Unmount overlays is for, and
                # blocking on the mount dir would make it useless.
                if pid_file_is_live(self.launcher.runtime_dir / f"{name}.pid"):
                    QMessageBox.warning(self, "Running",
                        f"{name} is still running; stop it before "
                        "unmounting its overlay.")
                    log_event(f"Cleanup refused for {name}: account is running")
                    continue
                self.launcher.cleanup_account(name)
                log_event(f"Cleaned up {name}")
            self.poll_status()

    def arrange_grid(self):
        result = perform_grid_layout(self.launcher, self.launcher.grid_screen,
                                     self.get_selected_names(), self.launcher.grid_ar)
        if isinstance(result, str):
            log_event(f"Grid layout failed: {result}")
            QMessageBox.critical(self, "Error", result)
        else:
            log_event(f"Grid layout arranged {result} window(s)")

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
