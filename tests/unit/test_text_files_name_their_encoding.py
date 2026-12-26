"""Every text file Potato opens names its encoding.

open(), Path.read_text() and Path.write_text() without encoding= use the
locale's code page. That is UTF-8 on Linux and macOS and cp1252 (or another
ANSI page) on Windows, so on Windows an export with an Arabic label raised
UnicodeEncodeError, and a UTF-8 config or data file with Chinese text read
as mojibake or failed to load. This scans the package's source for calls that
open a file in text mode without saying which encoding.
"""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "potato"
TEXT_METHODS = {"read_text": 0, "write_text": 1}   # args before a positional encoding


def _mode(call):
    for kw in call.keywords:
        if kw.arg == "mode":
            return kw.value
    return call.args[1] if len(call.args) > 1 else None


def unnamed_encoding(call):
    """True for a text-mode open/read_text/write_text without an encoding."""
    f = call.func
    is_open = (isinstance(f, ast.Name) and f.id == "open") or (
        isinstance(f, ast.Attribute) and f.attr == "open"
        and isinstance(f.value, ast.Name) and f.value.id == "io")
    is_method = isinstance(f, ast.Attribute) and f.attr in TEXT_METHODS
    if not (is_open or is_method):
        return False
    if any(kw.arg in ("encoding", None) for kw in call.keywords):
        return False
    if is_method:
        return len(call.args) <= TEXT_METHODS[f.attr]
    if len(call.args) > 3:
        return False
    mode = _mode(call)
    if mode is None:
        return True
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return "b" not in mode.value
    return False   # a mode chosen at run time; checked by eye


def offenders():
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if "vendor" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and unnamed_encoding(node):
                found.append(f"{path.relative_to(PACKAGE.parent)}:{node.lineno}")
    return found


def test_every_text_open_names_an_encoding():
    found = offenders()
    assert not found, (
        "Text files opened without encoding= use the Windows code page there. "
        "Add encoding=\"utf-8\":\n  " + "\n  ".join(found))


@pytest.mark.parametrize("source, flagged", [
    ('open(p)', True),
    ('open(p, "w")', True),
    ('open(p, mode="a")', True),
    ('Path(p).read_text()', True),
    ('Path(p).write_text(s)', True),
    ('open(p, "rb")', False),
    ('open(p, "w", encoding="utf-8")', False),
    ('Path(p).read_text(encoding="utf-8")', False),
    ('Path(p).write_text(s, "utf-8")', False),
    ('open(p, mode)', False),
    ('os.open(p, flags)', False),
])
def test_the_scan_tells_text_from_binary(source, flagged):
    call = ast.parse(source).body[0].value
    assert unnamed_encoding(call) is flagged
