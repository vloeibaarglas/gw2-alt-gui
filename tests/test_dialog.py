"""Settings-dialog pure helpers (gui/dialog.py): _spin_maximum,
validate_aspect_ratio, validate_flags_value.

PySide6 cannot be imported headlessly in this sandbox (libEGL.so.1
is missing), and dialog.py imports it at top level — so the module
is imported with bare stub modules injected into sys.modules first.
Only the pure helpers are exercised; no Qt widget code is driven.
The stubs and the dialog module are removed again in teardown, so
nothing leaks into other tests.
"""
import sys
import types

import pytest

_QTCORE_NAMES = ("QEvent", "QObject", "Qt")
_QTGUI_NAMES = ("QFont",)
_QTWIDGETS_NAMES = (
    "QCheckBox",
    "QComboBox",
    "QDialog",
    "QDoubleSpinBox",
    "QFrame",
    "QHBoxLayout",
    "QLabel",
    "QLineEdit",
    "QMessageBox",
    "QPushButton",
    "QScrollArea",
    "QSpinBox",
    "QVBoxLayout",
    "QWidget",
)


def _stub_module(name, attr_names):
    module = types.ModuleType(name)
    for attr in attr_names:
        setattr(module, attr, type(attr, (), {}))
    return module


@pytest.fixture
def dialog_helpers():
    # Restore, don't just pop: when real PySide6 (or the real dialog
    # module) was imported before this fixture ran, dropping it from
    # sys.modules makes a later import load a second copy of Qt's
    # extension modules, which segfaults the interpreter.
    dialog_name = "gw2_alt_gui.gui.dialog"
    gui_package = sys.modules.get("gw2_alt_gui.gui")
    saved_dialog = sys.modules.pop(dialog_name, None)
    saved_attr = getattr(gui_package, "dialog", None)
    stubs = {
        "PySide6": types.ModuleType("PySide6"),
        "PySide6.QtCore": _stub_module("PySide6.QtCore", _QTCORE_NAMES),
        "PySide6.QtGui": _stub_module("PySide6.QtGui", _QTGUI_NAMES),
        "PySide6.QtWidgets": _stub_module(
            "PySide6.QtWidgets", _QTWIDGETS_NAMES),
    }
    saved_modules = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        from gw2_alt_gui.gui.dialog import (
            _spin_maximum,
            validate_aspect_ratio,
            validate_flags_value,
            validate_offset_frac,
        )
        yield (_spin_maximum, validate_aspect_ratio,
               validate_flags_value, validate_offset_frac)
    finally:
        sys.modules.pop(dialog_name, None)
        if saved_dialog is not None:
            sys.modules[dialog_name] = saved_dialog
            if gui_package is not None and saved_attr is not None:
                gui_package.dialog = saved_attr
        for name, original in saved_modules.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


def test_spin_maximum_raised_to_cover_current(dialog_helpers):
    _spin_maximum, _, _, _ = dialog_helpers
    # Current value above the declared max: raise the max to cover it,
    # so an untouched out-of-range value is never silently clamped.
    assert _spin_maximum({"max": 64}, "100", int, 64) == 100


def test_spin_maximum_declared_max_when_current_below(dialog_helpers):
    _spin_maximum, _, _, _ = dialog_helpers
    assert _spin_maximum({"max": 64}, "4", int, 64) == 64


def test_spin_maximum_bogus_current_keeps_declared_max(dialog_helpers):
    _spin_maximum, _, _, _ = dialog_helpers
    assert _spin_maximum({"max": 64}, "bogus", int, 64) == 64


def test_spin_maximum_float_no_declared_max(dialog_helpers):
    _spin_maximum, _, _, _ = dialog_helpers
    assert _spin_maximum({}, "100.5", float, 3600) == 3600


def test_spin_maximum_float_raised_to_cover_current(dialog_helpers):
    _spin_maximum, _, _, _ = dialog_helpers
    assert _spin_maximum({"max": 10}, "100.5", float, 3600) == 100.5


@pytest.mark.parametrize("text", ["16:9", "1:1"])
def test_validate_aspect_ratio_valid(dialog_helpers, text):
    _, validate_aspect_ratio, _, _ = dialog_helpers
    assert validate_aspect_ratio(text) is None


@pytest.mark.parametrize("text", ["0:5", "5:0", "0:0", "16x9", "abc", ""])
def test_validate_aspect_ratio_invalid(dialog_helpers, text):
    _, validate_aspect_ratio, _, _ = dialog_helpers
    assert validate_aspect_ratio(text) is not None


@pytest.mark.parametrize("text", ["", "-mapLoadinfo -nosound"])
def test_validate_flags_value_valid(dialog_helpers, text):
    _, _, validate_flags_value, _ = dialog_helpers
    assert validate_flags_value(text) is None


@pytest.mark.parametrize(
    "text", [";", '"', "$", "`", "(", ")", "a\nb"])
def test_validate_flags_value_invalid(dialog_helpers, text):
    _, _, validate_flags_value, _ = dialog_helpers
    assert validate_flags_value(text) is not None


@pytest.mark.parametrize("text", ["", "0.5,0.75", "0.1,0.9", " 0.5 , 0.5 "])
def test_validate_offset_frac_valid(dialog_helpers, text):
    _, _, _, validate_offset_frac = dialog_helpers
    assert validate_offset_frac(text) is None


@pytest.mark.parametrize(
    "text",
    ["0.5", "0.5,0.75,0.1", "abc,0.5", "0,0.5", "1,0.5", "0.5,1.5",
     "-0.1,0.5", "0.5,"])
def test_validate_offset_frac_invalid(dialog_helpers, text):
    _, _, _, validate_offset_frac = dialog_helpers
    assert validate_offset_frac(text) is not None
