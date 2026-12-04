"""Qt Settings dialog: one row per config.sh option, grouped into cards
by section. Save writes the file on disk and reloads it into the running
launcher."""
import re

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    AR_CHOICES,
    SETTINGS_OPTIONS,
    _option_file_string,
    read_config_file_values,
    update_config_file_values,
)
from ..constants import CONFIG_FILE
from ..events import log_event

# Control column widths, so every input's right edge lines up.
TEXT_WIDTH = 300
AR_WIDTH = 150
NUMBER_WIDTH = 110
INPUT_HEIGHT = 32


def _spin_maximum(opt, cur, cast, default_max):
    """Maximum for an int/float spin box: the declared maximum, raised
    to cover the current value, so an untouched out-of-range value is
    never silently clamped (and rewritten) on Save. Only the maximum
    is raised — a below-minimum value is invalid and the Save-time
    min-clamp is deliberate validation."""
    try:
        current = cast(cur)
    except (TypeError, ValueError):
        return opt.get("max", default_max)
    try:
        declared = cast(opt.get("max", default_max))
    except (TypeError, ValueError):
        return current
    return max(declared, current)


def validate_aspect_ratio(text):
    """Error string when an aspect-ratio value is not N:M with both
    parts positive integers, else None. A zero component (e.g.
    "0:5") would make the grid layout divide by zero or size a
    degenerate window, so it is rejected here, not just downstream."""
    m = re.match(r"^(\d+):(\d+)$", text)
    if not m or int(m.group(1)) == 0 or int(m.group(2)) == 0:
        return "aspect ratio must look like 16:9"
    return None


def validate_offset_frac(text):
    """Error string when a 2FA button-offset value is not empty and
    not "x,y" with both parts fractions in (0, 1), else None. Empty
    is valid: it means the dismiss is disabled. An out-of-range or
    unparsable value is rejected here, not just at load time — a bad
    offset that silently disabled the dismiss would look identical
    to an unconfigured one."""
    text = text.strip()
    if not text:
        return None
    parts = text.split(",")
    if len(parts) != 2:
        return 'button offset must look like "0.50,0.82"'
    try:
        x, y = float(parts[0].strip()), float(parts[1].strip())
    except ValueError:
        return 'button offset must look like "0.50,0.82"'
    if not (0 < x < 1 and 0 < y < 1):
        return "button offset fractions must be between 0 and 1"
    return None


FLAGS_FORBIDDEN = (";", "\n", '"', "$", "`", "(", ")")


def validate_flags_value(text):
    """Error string when a flags value contains a character that would
    break config.sh on save, else None. The flags are written bare
    inside parens, so ; " $ ` ( ) and newlines must be rejected —
    ; would split the export, $ and ` would execute, ( ) would turn
    the value into an arithmetic expression."""
    for ch in FLAGS_FORBIDDEN:
        if ch in text:
            return (f"flags must not contain {ch!r} "
                    "(it would break config.sh)")
    return None


class _NoWheelUnlessFocused(QObject):
    """Inside a scroll area, the mouse wheel would otherwise change a
    spin box / combo box the cursor happens to pass over, silently
    editing a setting. Only let the wheel through once it has focus."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and not obj.hasFocus():
            event.ignore()
            return True
        return False


def _make_button(text, role=None):
    btn = QPushButton(text)
    if role:
        btn.setProperty("role", role)
    btn.setCursor(Qt.PointingHandCursor)
    return btn


class SettingsDialog(QDialog):
    """One row per config.sh option; Save writes the file on disk
    and reloads it into the running launcher. Cancel discards all
    changes. Modal (setModal + show, so tests can drive it too)."""

    def __init__(self, parent, window):
        super().__init__(parent)
        self.window = window
        self.setWindowTitle("Settings")
        self.resize(760, 680)
        self.setMinimumSize(600, 440)
        self.option_rows = {}
        self._wheel_filter = _NoWheelUnlessFocused(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = QLabel("Settings")
        f = title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 4)
        title.setFont(f)
        root.addWidget(title)
        sub = QLabel(f"Stored in {CONFIG_FILE}. Changes apply to the next launch; "
                     "options marked restart need the launcher restarted.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        sub.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setAutoFillBackground(False)
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 14, 0)    # right gap keeps cards off the scrollbar
        col.setSpacing(8)

        values = read_config_file_values()
        card_layout = None
        section = None
        for opt in SETTINGS_OPTIONS:
            if opt["section"] != section:
                section = opt["section"]
                if col.count():
                    col.addSpacing(12)
                sec = QLabel(section.upper())
                sec.setObjectName("section")
                sf = sec.font()
                sf.setBold(True)
                sf.setPointSizeF(max(sf.pointSizeF() - 1.5, 7))
                sf.setLetterSpacing(QFont.AbsoluteSpacing, 0.8)
                sec.setFont(sf)
                col.addWidget(sec)
                card = QFrame()
                card.setObjectName("card")
                card_layout = QVBoxLayout(card)
                card_layout.setContentsMargins(0, 0, 0, 0)
                card_layout.setSpacing(0)
                col.addWidget(card)
            else:
                sep = QFrame()
                sep.setObjectName("sep")
                card_layout.addWidget(sep)

            cur = values.get(opt["name"], opt["default"])
            w = self._make_input(opt, cur)
            w.setToolTip(opt["help"])
            self.option_rows[opt["name"]] = {"widget": w, "opt": opt}
            card_layout.addWidget(self._make_row(opt, w))

        col.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        btn_cancel = _make_button("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_save = _make_button("Save", "primary")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._save)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

    def _make_input(self, opt, cur):
        kind = opt["kind"]
        if kind == "bool":
            w = QCheckBox()
            w.setChecked(cur == "1")
            return w
        if kind == "int":
            w = QSpinBox()
            w.setMinimum(opt.get("min", 0))
            w.setMaximum(_spin_maximum(opt, cur, int, 64))
            try:
                w.setValue(int(cur))
            except (TypeError, ValueError):
                w.setValue(int(opt["default"]))
            w.setFixedWidth(NUMBER_WIDTH)
        elif kind == "float":
            w = QDoubleSpinBox()
            w.setMinimum(opt.get("min", 0))
            w.setMaximum(_spin_maximum(opt, cur, float, 3600))
            w.setSingleStep(0.5)
            try:
                w.setValue(float(cur))
            except (TypeError, ValueError):
                w.setValue(float(opt["default"]))
            w.setFixedWidth(NUMBER_WIDTH)
        elif kind == "ar":
            w = QComboBox()
            w.setEditable(True)
            w.addItems(AR_CHOICES)
            w.setCurrentText(cur)
            w.setFixedWidth(AR_WIDTH)
        elif kind == "choice":
            # Fixed set of values; the display label is shown, the
            # value itself is what gets written to config.sh.
            w = QComboBox()
            for value in opt["choices"]:
                w.addItem(opt.get("labels", {}).get(value, value), value)
            w.setCurrentIndex(max(0, w.findData(cur)))
            w.setFixedWidth(AR_WIDTH)
        else:
            disp = cur
            if kind == "flags" and disp.startswith("(") and disp.endswith(")"):
                disp = disp[1:-1].strip()
            w = QLineEdit(disp)
            w.setFixedWidth(TEXT_WIDTH)
        w.setMinimumHeight(INPUT_HEIGHT)
        if isinstance(w, (QSpinBox, QDoubleSpinBox, QComboBox)):
            w.setFocusPolicy(Qt.StrongFocus)
            w.installEventFilter(self._wheel_filter)
        return w

    def _make_row(self, opt, widget):
        """Label + muted help text on the left, input on the right."""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(20)

        text = QVBoxLayout()
        text.setSpacing(3)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        lbl = QLabel(opt["label"])
        lbl.setToolTip(opt["help"])
        name_row.addWidget(lbl)
        if opt.get("restart"):
            badge = QLabel("restart")
            badge.setObjectName("badge")
            name_row.addWidget(badge)
        name_row.addStretch(1)
        text.addLayout(name_row)
        help_lbl = QLabel(opt["help"])
        help_lbl.setObjectName("muted")
        help_lbl.setWordWrap(True)
        text.addWidget(help_lbl)
        lay.addLayout(text, 1)
        lay.addWidget(widget, 0, Qt.AlignRight | Qt.AlignVCenter)
        return row

    def _read_row(self, opt):
        w = self.option_rows[opt["name"]]["widget"]
        kind = opt["kind"]
        if kind == "bool":
            return "1" if w.isChecked() else "0"
        if kind == "int":
            return str(w.value())
        if kind == "float":
            return str(w.value())
        if kind == "ar":
            return w.currentText().strip()
        if kind == "choice":
            return w.currentData()
        return w.text()

    def _formatted(self, opt, value):
        """File string for a dialog value; "" means 'clear this
        option' (optional options only)."""
        return _option_file_string(opt, value)

    def _plain(self, opt, value):
        """Plain value to store for a dialog value: an unchecked
        optional checkbox means 'clear the option' (""), which
        update_config_file_values turns into removing its line."""
        if opt["kind"] == "bool" and opt.get("optional") and value == "0":
            return ""
        return value

    def _save(self):
        values = read_config_file_values()
        changes = {}
        errors = []
        for opt in SETTINGS_OPTIONS:
            new = self._read_row(opt)
            if opt["kind"] == "ar" and new:
                ar_error = validate_aspect_ratio(new)
                if ar_error:
                    errors.append(f"{opt['label']}: {ar_error}")
                    continue
            if opt["kind"] == "offset" and new:
                off_error = validate_offset_frac(new)
                if off_error:
                    errors.append(f"{opt['label']}: {off_error}")
                    continue
            if opt["kind"] == "choice" and new not in opt["choices"]:
                errors.append(f"{opt['label']}: must be one of "
                              f"{', '.join(opt['choices'])}")
                continue
            if opt["kind"] == "flags":
                flags_error = validate_flags_value(new)
                if flags_error:
                    errors.append(f"{opt['label']}: {flags_error}")
                    continue
            if opt["kind"] == "int":
                new = str(max(opt.get("min", 0), int(new)))
            if opt["kind"] == "float":
                try:
                    new = str(max(opt.get("min", 0.0), float(new)))
                except (TypeError, ValueError):
                    errors.append(f"{opt['label']}: must be a number")
                    continue
            plain = self._plain(opt, new)
            formatted = self._formatted(opt, plain)
            cur_formatted = self._formatted(opt, values.get(opt["name"], opt["default"]))
            if formatted != cur_formatted:
                changes[opt["name"]] = plain
        if errors:
            QMessageBox.warning(self, "Invalid Settings", "\n".join(errors))
            return
        if changes:
            changed = update_config_file_values(changes)
            if changed:
                self.window.reload_config()
                # Names only — never values (paths can be personal).
                log_event(f"Settings changed: {', '.join(changed)}")
        self.accept()
