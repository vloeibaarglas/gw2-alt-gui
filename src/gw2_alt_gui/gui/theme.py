"""Theme: one palette-derived colour set and one stylesheet.

Every neutral colour is mixed from the application palette, so the
launcher follows the desktop's light or dark scheme instead of forcing
its own — unless a scheme is forced (View → Theme, GW2_THEME in
config.sh): "light" / "dark" base the neutrals on a fixed light / dark
palette instead. Only the accents (green / amber / blue / red) are
fixed, with a separate shade for dark and light backgrounds.

Inputs (QLineEdit, QSpinBox, QComboBox, QCheckBox) are deliberately left
native: styling their box model through QSS makes Qt drop the native
arrows and indicators. The one exception is QLineEdit, which has no
arrows or indicators to lose: it IS styled (background + text colour),
because an unstyled line edit keeps the desktop palette's colours and
goes unreadable whenever the app forces the opposite scheme.
"""
from string import Template

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from ..constants import (
    THEME_DARK,
    THEME_LIGHT,
    THEME_SYSTEM,
    normalize_theme_scheme,
)


def _mix(a, b, t):
    """Blend colour a toward b by t (0..1)."""
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
    )


def _rgba(c, pct):
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {pct}%)"


# Row states shown in the Status column.
STATE_RUNNING = "running"
STATE_QUEUED = "queued"
STATE_MOUNTED = "mounted"
STATE_STOPPED = "stopped"


def state_key(status):
    """Map account_status() text to a state key for colouring."""
    if status.startswith("Running"):
        return STATE_RUNNING
    if status == "Queued":
        return STATE_QUEUED
    if status.startswith("Mounted"):
        return STATE_MOUNTED
    return STATE_STOPPED


class Theme:
    def __init__(self, palette=None, scheme=THEME_SYSTEM):
        self.scheme = normalize_theme_scheme(scheme)
        if self.scheme == THEME_LIGHT:
            # Fixed light base (Breeze light window/text); the
            # application palette is ignored.
            window, text = QColor("#eff0f1"), QColor("#232627")
            highlight = QColor("#3daee9")
        elif self.scheme == THEME_DARK:
            # Fixed dark base (Breeze dark window/text).
            window, text = QColor("#31363b"), QColor("#fcfcfc")
            highlight = QColor("#3daee9")
        else:
            pal = palette or QApplication.palette()
            window = pal.color(QPalette.Window)
            text = pal.color(QPalette.WindowText)
            highlight = pal.color(QPalette.Highlight)
        self.dark = window.lightness() < 128

        self.bg = window
        self.text = text
        # Dark: cards sit slightly above the window; light: slightly whiter.
        self.surface = (_mix(window, text, 0.045) if self.dark
                        else _mix(window, QColor('white'), 0.65))
        self.hover = _mix(window, text, 0.08)
        self.pressed = _mix(window, text, 0.14)
        # Text inputs get a real background: white on light schemes
        # (the Filter input must read white), the card surface on
        # dark ones.
        self.input_bg = (QColor("white") if not self.dark else self.surface)
        self.border = _mix(window, text, 0.16)
        self.border_strong = _mix(window, text, 0.30)
        self.border_soft = _mix(window, text, 0.08)
        self.muted = _mix(window, text, 0.60)
        self.disabled = _mix(window, text, 0.35)
        self.selection = highlight

        if self.dark:
            self.green, self.green_hover = QColor("#1f9d55"), QColor("#26b866")
            self.green_dim = QColor("#1c4a33")
            self.amber, self.blue = QColor("#e0a526"), QColor("#5aa2ff")
            self.red = QColor("#f0605a")
            self.link = QColor("#5aa2ff")
            self.running = QColor("#3fb950")
        else:
            self.green, self.green_hover = QColor("#1a8a4a"), QColor("#16763f")
            self.green_dim = QColor("#a9d6bc")
            self.amber, self.blue = QColor("#b07a00"), QColor("#0b5fd6")
            self.red = QColor("#c9302c")
            self.link = QColor("#0b5fd6")
            self.running = QColor("#1a7f37")

    def state_color(self, state):
        return {
            STATE_RUNNING: self.running,
            STATE_QUEUED: self.amber,
            STATE_MOUNTED: self.blue,
        }.get(state, self.muted)

    def stylesheet(self):
        t = self
        return Template(_QSS).substitute(
            bg=t.bg.name(), text=t.text.name(), surface=t.surface.name(),
            hover=t.hover.name(), pressed=t.pressed.name(),
            border=t.border.name(), border_strong=t.border_strong.name(),
            border_soft=t.border_soft.name(), muted=t.muted.name(),
            disabled=t.disabled.name(), green=t.green.name(),
            green_hover=t.green_hover.name(), green_dim=t.green_dim.name(),
            input_bg=t.input_bg.name(),
            red=t.red.name(), red_border=_rgba(t.red, 45),
            red_soft=_rgba(t.red, 14), link=t.link.name(),
            selection=_rgba(t.selection, 28),
            amber=t.amber.name(),
        )


_QSS = """
QMainWindow, QDialog { background: $bg; color: $text; }

/* --- menu bar --------------------------------------------------- */
/* The bar itself draws no background of its own, so without an
   explicit colour its text comes from the application palette — white
   on a dark desktop — and goes unreadable on a forced-light
   background. Same for the dropdown menus, which get no rule at all
   unless stated here. */
QMenuBar { background: transparent; color: $text; padding: 4px 10px 0 10px; }
QMenuBar::item { background: transparent; color: $text; padding: 6px 12px; border-radius: 6px; }
QMenuBar::item:selected, QMenuBar::item:pressed { background: $hover; }
QMenu {
    background: $surface; color: $text; border: 1px solid $border;
    border-radius: 8px; padding: 4px;
}
QMenu::item { background: transparent; color: $text; padding: 6px 14px; border-radius: 6px; }
QMenu::item:selected { background: $selection; }
QMenu::separator { background: $border_soft; height: 1px; margin: 4px 8px; }

/* --- text roles -------------------------------------------------- */
/* Plain labels carry no objectName, so without this they too fall
   back to the palette's text colour — the "Accounts" title and the
   Settings dialog's row labels. The ID rules below still win for
   their roles (ID selectors beat type selectors). */
QLabel { color: $text; }
QLabel#muted, QLabel#hint { color: $muted; }
QLabel#section { color: $muted; font-weight: 600; }
QLabel#badge {
    color: $amber; border: 1px solid $amber; border-radius: 8px;
    padding: 0 6px;
}

/* --- cards ------------------------------------------------------- */
QFrame#card {
    background: $surface; border: 1px solid $border; border-radius: 12px;
}
QFrame#sep { background: $border_soft; border: 0; min-height: 1px; max-height: 1px; }

/* --- account list ------------------------------------------------ */
QTreeWidget {
    background: $surface; border: 1px solid $border; border-radius: 12px;
    outline: 0;
}
QTreeWidget::item { border-bottom: 1px solid $border_soft; }
QTreeWidget::item:hover { background: $hover; }
QTreeWidget::item:selected, QTreeWidget::item:selected:hover,
QTreeWidget::item:selected:!active { background: $selection; }
QHeaderView { background: transparent; border: 0; }
QHeaderView::section {
    background: transparent; color: $muted; font-weight: 600;
    border: 0; border-bottom: 1px solid $border; padding: 10px 14px;
}

/* --- log view ---------------------------------------------------- */
QTextEdit#log {
    background: $surface; color: $text; border: 1px solid $border;
    border-radius: 10px; padding: 8px;
}

/* --- text inputs ------------------------------------------------- */
/* QLineEdit only: it has no arrows or indicators to lose, unlike
   QComboBox/QSpinBox, which stay native. Without this the Filter
   input (and the dialog's text fields) keep the desktop palette's
   dark background under a forced-light theme. */
QLineEdit {
    background: $input_bg; color: $text; border: 1px solid $border;
    border-radius: 8px; padding: 0 8px;
}
QLineEdit:focus { border-color: $border_strong; }

/* --- splitter: invisible gutter, still draggable ------------------ */
QSplitter::handle { background: transparent; }

/* --- buttons ----------------------------------------------------- */
QPushButton {
    background: $surface; color: $text; border: 1px solid $border;
    border-radius: 8px; padding: 0 16px; min-height: 34px;
}
QPushButton:hover { background: $hover; border-color: $border_strong; }
QPushButton:pressed { background: $pressed; }

QPushButton[role="primary"] {
    background: $green; border-color: $green; color: white; font-weight: 600;
}
QPushButton[role="primary"]:hover { background: $green_hover; border-color: $green_hover; }

QPushButton[role="danger"] { color: $red; border-color: $red_border; }
QPushButton[role="danger"]:hover { background: $red_soft; border-color: $red; }

QPushButton[role="link"] {
    background: transparent; border: 0; color: $link;
    min-height: 26px; padding: 0 10px; border-radius: 6px;
}
QPushButton[role="link"]:hover { background: $hover; }

QPushButton:disabled {
    background: transparent; color: $disabled; border-color: $border_soft;
}
QPushButton[role="primary"]:disabled {
    background: $green_dim; border-color: $green_dim; color: rgba(255, 255, 255, 55%);
}
QPushButton[role="link"]:disabled { border: 0; color: $disabled; }
"""
