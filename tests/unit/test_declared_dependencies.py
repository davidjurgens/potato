"""Libraries the code relies on are declared, or fail with a clear message.

defusedxml: the FLExText, PAGE, TEI and LimeSurvey importers refuse entity
expansion through it. It was imported under a guard but declared nowhere, so
a plain `pip install potato-annotation` fell back to the stdlib parser.

msgpack: optional. BinaryCIF needs it, and its absence must say what to
install rather than raise a bare ImportError.
"""

import ast
import os
import re
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _setup_list(name):
    tree = ast.parse(open(os.path.join(REPO, "setup.py"), encoding="utf-8").read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return [ast.literal_eval(e) for e in node.value.elts]
    raise AssertionError(f"{name} not found in setup.py")


def _dist(spec):
    return re.split(r"[<>=!~\[; ]", spec.strip(), 1)[0].lower()


def _requirements():
    out = []
    for line in open(os.path.join(REPO, "requirements.txt"), encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            out.append(_dist(line))
    return out


def test_defusedxml_is_a_core_dependency():
    core = [_dist(s) for s in _setup_list("_CORE_DEPS")]
    assert "defusedxml" in core
    assert "defusedxml" in _requirements()


def test_defusedxml_pin_matches_between_setup_and_requirements():
    core = {_dist(s): s for s in _setup_list("_CORE_DEPS")}
    reqs = [ln.strip() for ln in open(os.path.join(REPO, "requirements.txt"), encoding="utf-8")
            if _dist(ln.split("#", 1)[0] or " ") == "defusedxml"]
    assert reqs == [core["defusedxml"]]


def test_binarycif_without_msgpack_says_what_to_install(monkeypatch):
    from potato.media.structures import StructureError, parse_bcif
    monkeypatch.setitem(sys.modules, "msgpack", None)   # import raises ImportError
    with pytest.raises(StructureError, match=r"pip install msgpack"):
        parse_bcif(b"\x80")


def test_every_extra_is_in_the_installation_table():
    """docs/deployment/installation.md lists every extra setup.py declares."""
    tree = ast.parse(open(os.path.join(REPO, "setup.py"), encoding="utf-8").read())
    extras = None
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "extras_require":
            extras = [k.value for k in node.value.keys]
    assert extras, "extras_require not found in setup.py"
    doc = open(os.path.join(REPO, "docs", "deployment", "installation.md"),
               encoding="utf-8").read()
    rows = [line for line in doc.splitlines() if line.startswith("| `")]
    listed = {name for row in rows
              for name in re.findall(r"`([a-z0-9-]+)`", row.split("|")[1])}
    assert sorted(set(extras) - listed) == []
    assert sorted(listed - set(extras)) == []


def test_mcp_extra_requires_the_2x_sdk():
    # The server imports mcp.server.mcpserver (2.x only) and uses Resolve
    # elicitation and the Apps extension, which arrived in 2.3. A 1.x SDK
    # imports as `mcp` and fails on the first 2.x name.
    from packaging.requirements import Requirement

    (spec,) = [s for s in _setup_list("_MCP_DEPS") if _dist(s) == "mcp"]
    req = Requirement(spec)
    assert "2.3.0" in req.specifier
    assert "1.26.0" not in req.specifier and "2.2.0" not in req.specifier
    assert "3.0.0" not in req.specifier
    # The SDK needs Python 3.10; Potato itself still installs on 3.9.
    assert not req.marker.evaluate({"python_version": "3.9"})
    assert req.marker.evaluate({"python_version": "3.12"})


def test_mcp_extra_brings_the_wsgi_bridge():
    assert "a2wsgi" in {_dist(s) for s in _setup_list("_MCP_DEPS")}
