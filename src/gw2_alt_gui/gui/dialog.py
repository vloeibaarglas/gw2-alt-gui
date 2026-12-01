"""Qt Settings dialog: one row per config.sh option. Save writes
the file on disk and reloads it into the running launcher."""
import re

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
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
from ..constants import BUTTON_HEIGHT, CONFIG_FILE
from ..events import log_event


class SettingsDialog(QDialog):
        """One row per config.sh option; Save writes the file on disk
        and reloads it into the running launcher. Cancel discards all
        changes. Modal (setModal + show, so tests can drive it too)."""
        def __init__(self, parent, window):
            super().__init__(parent)
            self.window = window
            self.setWindowTitle("Settings")
            self.resize(640, 560)
            self.option_rows = {}
            layout = QVBoxLayout(self)
            header = QLabel(f"Settings are stored in {CONFIG_FILE}\n"
                            "Changes apply to the next launch. "
                            "Rows marked (restart) need the launcher restarted.")
            header.setWordWrap(True)
            layout.addWidget(header)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body = QWidget()
            form = QVBoxLayout(body)
            values = read_config_file_values()
            section = None
            for opt in SETTINGS_OPTIONS:
                if opt["section"] != section:
                    section = opt["section"]
                    sec = QLabel(section)
                    sec.setStyleSheet("font-weight: bold; padding-top: 8px;")
                    form.addWidget(sec)
                row = QHBoxLayout()
                label_text = opt["label"]
                if opt.get("restart"):
                    label_text += " (restart)"
                lbl = QLabel(label_text)
                lbl.setFixedWidth(180)
                lbl.setToolTip(opt["help"])
                row.addWidget(lbl)
                cur = values.get(opt["name"], opt["default"])
                kind = opt["kind"]
                if kind == "bool":
                    w = QCheckBox()
                    w.setChecked(cur == "1")
                elif kind == "int":
                    w = QSpinBox()
                    w.setMinimum(opt.get("min", 0))
                    w.setMaximum(opt.get("max", 64))
                    try:
                        w.setValue(int(cur))
                    except (TypeError, ValueError):
                        w.setValue(int(opt["default"]))
                elif kind == "float":
                    w = QDoubleSpinBox()
                    w.setMinimum(opt.get("min", 0))
                    w.setMaximum(3600)
                    w.setSingleStep(0.5)
                    try:
                        w.setValue(float(cur))
                    except (TypeError, ValueError):
                        w.setValue(float(opt["default"]))
                elif kind == "ar":
                    w = QComboBox()
                    w.setEditable(True)
                    w.addItems(AR_CHOICES)
                    w.setCurrentText(cur)
                else:
                    disp = cur
                    if kind == "flags" and disp.startswith("(") and disp.endswith(")"):
                        disp = disp[1:-1].strip()
                    w = QLineEdit(disp)
                w.setToolTip(opt["help"])
                row.addWidget(w, 1)
                form.addLayout(row)
                self.option_rows[opt["name"]] = {"widget": w, "opt": opt}
            form.addStretch(1)
            scroll.setWidget(body)
            layout.addWidget(scroll)
            btn_row = QHBoxLayout()
            btn_row.addStretch()
            btn_save = QPushButton("Save")
            btn_save.setFixedHeight(BUTTON_HEIGHT)
            btn_save.clicked.connect(self._save)
            btn_cancel = QPushButton("Cancel")
            btn_cancel.setFixedHeight(BUTTON_HEIGHT)
            btn_cancel.clicked.connect(self.reject)
            btn_row.addWidget(btn_save)
            btn_row.addWidget(btn_cancel)
            layout.addLayout(btn_row)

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
                if opt["kind"] == "ar" and new and not re.match(r"^\d+:\d+$", new):
                    errors.append(f"{opt['label']}: aspect ratio must look like 16:9")
                    continue
                if opt["kind"] == "flags" and (";" in new or "\n" in new):
                    errors.append(f"{opt['label']}: flags must not contain ';' or newlines")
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
                    if self.window.reload_config():
                        # The Delay field shows the config default unless
                        # edited for one batch; re-sync it so the next
                        # Run uses the new value.
                        self.window.sync_delay_field()
                    # Names only — never values (paths can be personal).
                    log_event(f"Settings changed: {', '.join(changed)}")
            self.accept()
