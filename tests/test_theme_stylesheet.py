"""Stylesheet content (Qt-free).

PySide6 cannot be imported in this sandbox, so Theme cannot be
constructed here. These tests read theme.py's source instead and assert
on the artifact itself: the _QSS template must carry a scheme-driven
colour for every piece of text the app draws, and every $variable it
uses must be supplied by stylesheet(). This is a content assertion, not
a render test — the real rendering still needs one look on CachyOS.
"""
import ast
import re
from pathlib import Path

THEME_PY = (Path(__file__).resolve().parent.parent
            / "src" / "gw2_alt_gui" / "gui" / "theme.py")


def _source():
    return THEME_PY.read_text()


def _qss():
    tree = ast.parse(_source())
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "_QSS"
                        for t in node.targets)
                and isinstance(node.value, ast.Constant)):
            return node.value.value
    raise AssertionError("_QSS string not found in theme.py")


def _block(qss, selector):
    """The declaration block for `selector`, or "" if absent."""
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", qss)
    return m.group(1) if m else ""


def test_menu_bar_text_is_scheme_driven():
    qss = _qss()
    # The bar draws no background of its own; without an explicit
    # colour its text comes from the desktop palette (white on a dark
    # desktop) and is unreadable on a forced-light background.
    assert "color: $text" in _block(qss, "QMenuBar")
    assert "color: $text" in _block(qss, "QMenuBar::item")
    # The dropdown had no rules at all: palette background, wrong
    # scheme under a forced theme.
    assert "background: $surface" in _block(qss, "QMenu")
    assert "color: $text" in _block(qss, "QMenu")
    assert "background: $selection" in _block(qss, "QMenu::item:selected")


def test_plain_labels_are_scheme_driven():
    qss = _qss()
    # Labels with no objectName ("Accounts", the dialog's row labels
    # and title, message-box text) fell back to the palette.
    assert "color: $text" in _block(qss, "QLabel")
    # The root foreground cascades the same way.
    assert "color: $text" in _block(qss, "QMainWindow, QDialog")


def test_log_text_is_scheme_driven():
    qss = _qss()
    # QTextEdit#log had a surface background but no colour: its
    # setPlainText lines drew in the palette's text colour.
    assert "color: $text" in _block(qss, "QTextEdit#log")


def test_filter_input_is_white_on_light():
    qss = _qss()
    # The Filter input (and the dialog's text fields) kept the desktop
    # palette's dark background under a forced-light theme.
    block = _block(qss, "QLineEdit")
    assert "background: $input_bg" in block
    assert "color: $text" in block


def test_input_bg_is_wired():
    src = _source()
    # Light schemes get pure white; dark schemes get the card surface.
    assert 'self.input_bg = (QColor("white") if not self.dark else self.surface)' in src
    assert "input_bg=t.input_bg.name()" in src


def test_every_template_variable_is_supplied():
    """stylesheet() must pass a value for every $var in _QSS, or
    applying the theme raises KeyError at runtime."""
    qss = _qss()
    used = set(re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", qss))
    m = re.search(r"\.substitute\((.*)\n {8}\)", _source(), re.S)
    assert m, "stylesheet() substitute call not found"
    supplied = set(re.findall(r"(\w+)\s*=", m.group(1)))
    assert used == supplied, f"unused: {supplied - used}, missing: {used - supplied}"
