"""Tkinter-fallback removal regression test: no Tkinter reference may
creep back into the package, the README, or the project metadata.

The UV refactor dropped the Tkinter fallback entirely (Qt/PySide6 only):
GW2TkWindow, SettingsDialogTk, _ToolTip, the --tk flag, and the
USE_PYSIDE branching are all gone. This scans only text sources
(*.py, *.md, *.toml under src/, plus README.md and pyproject.toml) —
never __pycache__ or other build artifacts.

One exception is deliberate and stays: the README's single historical
note ("The old Tkinter fallback is gone too") uses capital-T
"Tkinter", which none of the patterns below match — the lowercase
package/import spelling "tkinter" is what is forbidden.
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# (pattern, why it is forbidden)
FORBIDDEN = [
    (re.compile(r"tkinter"), "Tkinter import / fallback"),
    (re.compile(r"USE_PYSIDE"), "Qt/Tk dual-interface branching"),
    (re.compile(r"--tk\b"), "the --tk CLI flag"),
    (re.compile(r"GW2TkWindow"), "the Tk main window"),
    (re.compile(r"SettingsDialogTk"), "the Tk settings dialog"),
    (re.compile(r"_ToolTip"), "the Tk tooltip helper"),
    (re.compile(r"\bTk\b"), "any other Tk reference"),
    (re.compile(r"import tk\b"), "a Tk import"),
]


def _text_files():
    yield REPO_ROOT / "README.md"
    yield REPO_ROOT / "pyproject.toml"
    for path in sorted((REPO_ROOT / "src").rglob("*")):
        if path.is_file() and path.suffix in {".py", ".md", ".toml"}:
            yield path


def test_no_tkinter_references():
    hits = []
    for path in _text_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern, why in FORBIDDEN:
            for match in pattern.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                hits.append(f"{path.relative_to(REPO_ROOT)}:{line_no}: {why}")
    assert not hits, "Tkinter references found:\n" + "\n".join(hits)
