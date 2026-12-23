"""
Graph file formats: one canonical graph, readers for nine formats, writers
for eight.

The canonical graph is a plain dict::

    {"directed": True,
     "attrs": {...},                                    # graph-level attributes
     "nodes": [{"id": "a", "label": "A", "x": 0.0, "y": 1.0, "attrs": {...}}],
     "edges": [{"id": "e1", "source": "a", "target": "b", "label": "knows",
                "attrs": {...}}]}

Ids are strings. ``label``, ``x``, ``y`` and an edge's ``id`` are optional.
``attrs`` holds every other attribute the input gave, with values that are
strings, numbers or booleans.

Readers (``read_graph(raw, fmt)``; ``fmt="auto"`` detects):

=============  ==========================================================
node_link      NetworkX ``node_link_data``: ``nodes`` and ``edges``/``links``
cytoscape      Cytoscape.js JSON: ``elements`` as ``{nodes, edges}`` or a list
jgf            JSON Graph Format, v1 (``nodes`` a list) and v2 (an object)
graphml        GraphML, with ``<key>`` definitions and ``edgedefault``
gexf           GEXF 1.2/1.3, with attributes and ``viz:position``
gml            GML (``graph [ node [ ... ] edge [ ... ] ]``)
dot            Graphviz DOT: graph/digraph, attribute lists, edge chains,
               subgraphs flattened, ``pos``
pajek          Pajek ``.net``: ``*Vertices``, ``*Arcs``, ``*Edges``
edgelist       CSV or TSV with a header naming ``source`` and ``target``
=============  ==========================================================

XML is parsed with defusedxml. Inputs over ``MAX_BYTES`` are refused.

Writers (``WRITERS[fmt](graph) -> str``): graphml, gexf, gml, dot,
node_link, cytoscape, jgf, and edgelist (edges CSV; ``nodes_csv`` writes the
node table beside it).
"""

from __future__ import annotations

import csv
import html
import io
import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

#: Larger inputs are refused rather than parsed. Parsing holds the whole
#: graph in memory at many times its size (a 42 MB DOT file took 8.5 GB), an
#: item's graph is meant to be looked at, and the page draws at most a few
#: thousand elements anyway.
MAX_BYTES = 5 * 1024 * 1024

FORMATS = ("node_link", "cytoscape", "jgf", "graphml", "gexf", "gml", "dot", "pajek", "edgelist")
#: File extensions the readers recognise, for file references in items.
EXTENSIONS = {
    ".json": None, ".graphml": "graphml", ".xml": None, ".gexf": "gexf", ".gml": "gml",
    ".dot": "dot", ".gv": "dot", ".net": "pajek", ".paj": "pajek", ".csv": "edgelist",
    ".tsv": "edgelist", ".jgf": "jgf", ".cyjs": "cytoscape",
}


class GraphFormatError(ValueError):
    """The input is not a graph in the expected format; the message says why."""


# ------------------------------------------------------------------ helpers

def _scalar(v: Any) -> Any:
    """An attribute value as a string, number or boolean."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return v if not (isinstance(v, float) and not math.isfinite(v)) else str(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return str(v)


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _coerce(text: str) -> Any:
    """A typed value from text: int, float or bool when it is one."""
    t = text.strip()
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    try:
        return int(t)
    except ValueError:
        pass
    f = _num(t)
    return f if f is not None else text


def _graph(directed: bool) -> Dict[str, Any]:
    return {"directed": bool(directed), "attrs": {}, "nodes": [], "edges": []}


def _node(nid: Any, label: Any = None, x: Any = None, y: Any = None, attrs: Optional[dict] = None) -> dict:
    n: Dict[str, Any] = {"id": str(nid)}
    if label is not None and str(label) != "":
        n["label"] = str(label)
    xf, yf = _num(x), _num(y)
    if xf is not None and yf is not None:
        n["x"], n["y"] = xf, yf
    n["attrs"] = {str(k): _scalar(v) for k, v in (attrs or {}).items()}
    return n


def _edge(source: Any, target: Any, eid: Any = None, label: Any = None, attrs: Optional[dict] = None) -> dict:
    e: Dict[str, Any] = {"source": str(source), "target": str(target)}
    if eid is not None and str(eid) != "":
        e["id"] = str(eid)
    if label is not None and str(label) != "":
        e["label"] = str(label)
    e["attrs"] = {str(k): _scalar(v) for k, v in (attrs or {}).items()}
    return e


def _ensure_nodes(g: dict) -> dict:
    """Add a node for every edge end the input did not declare (edge lists,
    DOT and GML allow that), in order of first mention."""
    have = {n["id"] for n in g["nodes"]}
    for e in g["edges"]:
        for end in (e["source"], e["target"]):
            if end not in have:
                g["nodes"].append(_node(end))
                have.add(end)
    return g


# ------------------------------------------------------------- JSON formats

def _own_attrs(rec: dict, core: Tuple[str, ...]) -> dict:
    """A record's attributes: its other fields, with an ``attrs`` object (as
    to_node_link writes it) folded in rather than kept as a field."""
    extra = {k: v for k, v in rec.items() if k not in core and k != "attrs"}
    if isinstance(rec.get("attrs"), dict):
        extra.update(rec["attrs"])
    return extra


def read_node_link(obj: Any) -> dict:
    if not isinstance(obj, dict) or not isinstance(obj.get("nodes"), list):
        raise GraphFormatError("node-link JSON needs a 'nodes' list")
    g = _graph(obj.get("directed", True))
    g["attrs"] = {k: _scalar(v) for k, v in (obj.get("graph") or {}).items()} if isinstance(obj.get("graph"), dict) else {}
    for n in obj["nodes"]:
        if not isinstance(n, dict) or n.get("id") is None:
            raise GraphFormatError("every node needs an 'id'")
        g["nodes"].append(_node(n["id"], n.get("label"), n.get("x"), n.get("y"),
                                _own_attrs(n, ("id", "label", "x", "y"))))
    edges = obj.get("edges", obj.get("links", []))
    if not isinstance(edges, list):
        raise GraphFormatError("'edges' (or 'links') must be a list")
    for e in edges:
        if not isinstance(e, dict) or "source" not in e or "target" not in e:
            raise GraphFormatError("every edge needs a 'source' and a 'target'")
        eid = e.get("id", e.get("key"))
        g["edges"].append(_edge(e["source"], e["target"], eid, e.get("label"),
                                _own_attrs(e, ("id", "key", "source", "target", "label"))))
    return g


def read_cytoscape(obj: Any) -> dict:
    els = obj.get("elements") if isinstance(obj, dict) else obj
    if isinstance(els, dict):
        nodes, edges = els.get("nodes") or [], els.get("edges") or []
    elif isinstance(els, list):
        nodes = [e for e in els if isinstance(e, dict) and (e.get("group") == "nodes" or
                 ("source" not in (e.get("data") or {}) and e.get("group") != "edges"))]
        edges = [e for e in els if isinstance(e, dict) and e not in nodes]
    else:
        raise GraphFormatError("Cytoscape JSON needs 'elements'")
    directed = True
    if isinstance(obj, dict):
        # Top-level (NetworkX cytoscape_data) or under "data" (Cytoscape).
        if "directed" in obj:
            directed = bool(obj["directed"])
        elif isinstance(obj.get("data"), dict) and "directed" in obj["data"]:
            directed = bool(obj["data"]["directed"])
    g = _graph(directed)
    for n in nodes:
        d = n.get("data") or {}
        if d.get("id") is None:
            raise GraphFormatError("every Cytoscape node needs data.id")
        pos = n.get("position") or {}
        extra = {k: v for k, v in d.items() if k not in ("id", "label", "name", "value")}
        g["nodes"].append(_node(d["id"], d.get("label", d.get("name")), pos.get("x"), pos.get("y"), extra))
    for e in edges:
        d = e.get("data") or {}
        if "source" not in d or "target" not in d:
            raise GraphFormatError("every Cytoscape edge needs data.source and data.target")
        extra = {k: v for k, v in d.items() if k not in ("id", "source", "target", "label", "interaction")}
        g["edges"].append(_edge(d["source"], d["target"], d.get("id"), d.get("label", d.get("interaction")), extra))
    return g


def read_jgf(obj: Any) -> dict:
    graph = obj.get("graph") if isinstance(obj, dict) else None
    if graph is None and isinstance(obj, dict) and isinstance(obj.get("graphs"), list) and obj["graphs"]:
        graph = obj["graphs"][0]
    if not isinstance(graph, dict):
        raise GraphFormatError("JSON Graph Format needs a 'graph' object")
    g = _graph(graph.get("directed", True))
    g["attrs"] = {k: _scalar(v) for k, v in (graph.get("metadata") or {}).items()}
    nodes = graph.get("nodes") or []
    items = nodes.items() if isinstance(nodes, dict) else ((n.get("id"), n) for n in nodes)
    for nid, n in items:
        n = n or {}
        if nid is None:
            raise GraphFormatError("every JGF node needs an id")
        meta = n.get("metadata") or {}
        g["nodes"].append(_node(nid, n.get("label"), meta.get("x"), meta.get("y"),
                                {k: v for k, v in meta.items() if k not in ("x", "y")}))
    for e in graph.get("edges") or []:
        if "source" not in e or "target" not in e:
            raise GraphFormatError("every JGF edge needs a source and a target")
        meta = dict(e.get("metadata") or {})
        if e.get("relation"):
            meta.setdefault("relation", e["relation"])
        g["edges"].append(_edge(e["source"], e["target"], e.get("id"), e.get("label"), meta))
    return g


# -------------------------------------------------------------- XML formats

def _xml(text: str):
    from defusedxml.ElementTree import fromstring
    try:
        return fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except Exception as exc:          # defusedxml raises its own types too
        raise GraphFormatError(f"not well-formed XML: {exc}") from None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el, name: str):
    return [c for c in el if _local(c.tag) == name]


def _typed(raw: str, kind: str) -> Any:
    """A value by its declared type (GraphML attr.type, GEXF type); text
    stays text, so "007" is not 7."""
    kind = (kind or "string").lower()
    t = raw.strip()
    try:
        if kind in ("int", "long", "integer", "short", "byte"):
            return int(t)
        if kind in ("float", "double"):
            f = float(t)
            return f if math.isfinite(f) else t
        if kind == "boolean":
            return t.lower() in ("true", "1")
    except ValueError:
        return raw
    return raw


_YFILES_NS_HINT = "yworks"


def _yed_label_and_geometry(d) -> Tuple[Optional[str], Optional[float], Optional[float]]:
    """yEd stores a node's label and position as yFiles markup inside <data>."""
    label = x = y = None
    for el in d.iter():
        tag = _local(el.tag)
        if tag in ("NodeLabel", "EdgeLabel") and label is None and (el.text or "").strip():
            label = el.text.strip()
        elif tag == "Geometry" and x is None:
            x, y = _num(el.get("x")), _num(el.get("y"))
    return label, x, y


def read_graphml(text: str) -> dict:
    root = _xml(text)
    if _local(root.tag) != "graphml":
        raise GraphFormatError("not GraphML: the root element is not <graphml>")
    keys: Dict[str, Tuple[str, str, str, Optional[str]]] = {}     # id -> (name, type, for, default)
    for k in _children(root, "key"):
        default = next(("".join(d.itertext()) for d in _children(k, "default")), None)
        keys[k.get("id")] = (k.get("attr.name") or k.get("id"), k.get("attr.type") or "string",
                             k.get("for") or "all", default)
    graphs = _children(root, "graph")
    if not graphs:
        raise GraphFormatError("GraphML without a <graph>")
    gel = graphs[0]
    g = _graph(gel.get("edgedefault", "directed") == "directed")

    def data(el, kind):
        out, yed = {}, (None, None, None)
        for d in _children(el, "data"):
            kid = d.get("key")
            name, typ, _, _ = keys.get(kid, (kid, "string", "all", None))
            if any(_YFILES_NS_HINT in c.tag for c in d.iter() if c is not d):
                yed = _yed_label_and_geometry(d)
                continue
            out[name] = _typed("".join(d.itertext()), typ)
        # Declared defaults for what the element leaves out.
        for kid, (name, typ, target, default) in keys.items():
            if default is not None and target in (kind, "all") and name not in out:
                out[name] = _typed(default, typ)
        return out, yed

    for n in gel.iter():
        if _local(n.tag) != "node" or n.get("id") is None:
            continue
        attrs, (ylabel, yx, yy) = data(n, "node")
        label = attrs.pop("label", None)
        if label is None:
            label = attrs.pop("name", None) if "name" in attrs and isinstance(attrs.get("name"), str) else ylabel
        x, y = attrs.pop("x", yx), attrs.pop("y", yy)
        g["nodes"].append(_node(n.get("id"), label, x, y, attrs))
    hyper = 0
    for e in gel.iter():
        tag = _local(e.tag)
        if tag == "hyperedge":
            hyper += 1
            continue
        if tag != "edge":
            continue
        if e.get("source") is None or e.get("target") is None:
            raise GraphFormatError("a GraphML edge without source or target")
        attrs, (ylabel, _, _) = data(e, "edge")
        if e.get("directed") is not None:
            attrs["directed"] = e.get("directed") == "true"
        label = attrs.pop("label", None)
        g["edges"].append(_edge(e.get("source"), e.get("target"), e.get("id"),
                                label if label is not None else ylabel, attrs))
    if hyper:
        g.setdefault("warnings", []).append(f"{hyper} hyperedge(s) left out: only edges between two nodes are drawn")
    return _ensure_nodes(g)


def read_gexf(text: str) -> dict:
    """GEXF 1.2/1.3. Dynamic graphs are read as one snapshot: spells and
    start/end are ignored, and an attribute given several timed values keeps
    the last."""
    root = _xml(text)
    if _local(root.tag) != "gexf":
        raise GraphFormatError("not GEXF: the root element is not <gexf>")
    gel = next((c for c in root if _local(c.tag) == "graph"), None)
    if gel is None:
        raise GraphFormatError("GEXF without a <graph>")
    g = _graph(gel.get("defaultedgetype", "undirected") == "directed")
    decl: Dict[str, Dict[str, Tuple[str, str, Optional[str]]]] = {"node": {}, "edge": {}}
    for block in _children(gel, "attributes"):
        cls = block.get("class", "node")
        for a in _children(block, "attribute"):
            default = next(("".join(d.itertext()) for d in _children(a, "default")), None)
            decl.setdefault(cls, {})[a.get("id")] = (a.get("title") or a.get("id"), a.get("type") or "string", default)

    def attvalues(el, cls):
        out = {}
        for avs in _children(el, "attvalues"):
            for av in _children(avs, "attvalue"):
                key = av.get("for") or av.get("id")
                title, typ, _ = decl.get(cls, {}).get(key, (key, "string", None))
                out[title] = _typed(av.get("value", ""), typ)
        for _, (title, typ, default) in decl.get(cls, {}).items():
            if default is not None and title not in out:
                out[title] = _typed(default, typ)
        return out

    for nodes in _children(gel, "nodes"):
        for n in _children(nodes, "node"):
            pos = next((c for c in n if _local(c.tag) == "position"), None)
            g["nodes"].append(_node(n.get("id"), n.get("label"), pos.get("x") if pos is not None else None,
                                    pos.get("y") if pos is not None else None, attvalues(n, "node")))
    for edges in _children(gel, "edges"):
        for e in _children(edges, "edge"):
            attrs = attvalues(e, "edge")
            if e.get("weight") is not None:
                attrs["weight"] = _typed(e.get("weight"), "double")
            if e.get("type"):
                attrs["directed"] = e.get("type") == "directed"
            g["edges"].append(_edge(e.get("source"), e.get("target"), e.get("id"), e.get("label"), attrs))
    return _ensure_nodes(g)


# ------------------------------------------------------------- text formats

_GML_TOKEN = re.compile(r'\s*(?:(#[^\n]*)|("(?:[^"\\]|\\.)*")|(\[)|(\])|([^\s\[\]"]+))', re.S)


_GML_ENTITY = re.compile(r"&(quot|amp|#\d+);")


def _gml_unescape(text: str) -> str:
    """Only the entities a GML writer uses: a literal "&para" stays."""
    def one(m):
        e = m.group(1)
        return {"quot": '"', "amp": "&"}.get(e) or chr(int(e[1:]))
    return _GML_ENTITY.sub(one, text)


def read_gml(text: str) -> dict:
    """GML. As NetworkX reads it: when every node has a distinct ``label``,
    the label is the node's id (and its caption); otherwise the numeric id is.
    A repeated key inside one record keeps its first value."""
    tokens = []
    pos = 0
    while pos < len(text):
        m = _GML_TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise GraphFormatError(f"GML: unexpected text near {text[pos:pos + 20]!r}")
            break
        pos = m.end()
        if m.group(1):
            continue
        tokens.append(m.group(2) or m.group(3) or m.group(4) or m.group(5))

    # Iterative, so deep nesting cannot exhaust the stack.
    root: List[Tuple[str, Any]] = []
    stack: List[List[Tuple[str, Any]]] = [root]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "]":
            if len(stack) == 1:
                raise GraphFormatError("GML: a ']' with no '['")
            stack.pop()
            i += 1
            continue
        if i + 1 >= len(tokens):
            raise GraphFormatError(f"GML: '{tok}' has no value")
        val = tokens[i + 1]
        if val == "[":
            sub: List[Tuple[str, Any]] = []
            stack[-1].append((tok, sub))
            stack.append(sub)
            if len(stack) > 200:
                raise GraphFormatError("GML: nested more than 200 levels deep")
        elif val == "]":
            raise GraphFormatError(f"GML: '{tok}' has no value")
        elif val.startswith('"'):
            stack[-1].append((tok, _gml_unescape(val[1:-1].replace('\\"', '"'))))
        else:
            stack[-1].append((tok, _coerce(val)))
        i += 2
    if len(stack) != 1:
        raise GraphFormatError("GML: a '[' is not closed")

    def first(pairs):
        d: Dict[str, Any] = {}
        for k, v in pairs:
            d.setdefault(k, v)
        return d

    graph = next((v for k, v in root if k == "graph" and isinstance(v, list)), None)
    if graph is None:
        raise GraphFormatError("GML without 'graph [ ... ]'")
    gd = first(graph)
    g = _graph(gd.get("directed") == 1)
    raw_nodes = [first(v) for k, v in graph if k == "node" and isinstance(v, list)]
    for d in raw_nodes:
        if "id" not in d:
            raise GraphFormatError("a GML node without an id")
    labels = [d.get("label") for d in raw_nodes]
    by_label = all(isinstance(l, str) and l for l in labels) and len(set(labels)) == len(labels)
    key_of = {}
    for d in raw_nodes:
        if str(d["id"]) in key_of:
            continue
        key_of[str(d["id"])] = str(d["label"]) if by_label else str(d["id"])
        gfx = first(d["graphics"]) if isinstance(d.get("graphics"), list) else {}
        extra = {k: v for k, v in d.items() if k not in ("id", "label", "graphics", "potatolabel")
                 and not isinstance(v, list)}
        caption = d.get("potatolabel", None if by_label else d.get("label"))
        g["nodes"].append(_node(key_of[str(d["id"])], caption, gfx.get("x"), gfx.get("y"), extra))
    for key, val in graph:
        if key == "edge" and isinstance(val, list):
            d = first(val)
            if "source" not in d or "target" not in d:
                raise GraphFormatError("a GML edge without source or target")
            extra = {k: v for k, v in d.items() if k not in ("id", "source", "target", "label", "graphics", "key")
                     and not isinstance(v, list)}
            s_, t_ = str(d["source"]), str(d["target"])
            g["edges"].append(_edge(key_of.get(s_, s_), key_of.get(t_, t_), d.get("id", d.get("key")),
                                    d.get("label"), extra))
        elif not isinstance(val, list) and key not in ("directed", "multigraph"):
            g["attrs"].setdefault(key, _scalar(val))
    return _ensure_nodes(g)


_DOT_TOKEN = re.compile(
    r'\s*(?:(//[^\n]*|#[^\n]*|/\*.*?\*/)|("(?:[^"\\]|\\.)*")|(<(?:[^<>]|<[^<>]*>)*>)|(->|--)|([{}\[\];,=:])|'
    r'([A-Za-z_\x80-\uffff][\w\x80-\uffff]*|-?(?:\.\d+|\d+(?:\.\d*)?)))', re.S)


_DOT_ESCAPE = re.compile(r'\\(.)', re.S)
_DOT_KEYWORDS = {"node", "edge", "graph", "digraph", "subgraph", "strict"}


def _dot_unescape(text: str) -> str:
    """The escapes write_dot uses: \\" \\\\ and \\n; a line continuation
    (backslash-newline) is dropped. Other backslash pairs are kept as written
    (Graphviz's own label escapes such as \\l)."""
    def one(m):
        c = m.group(1)
        return {'"': '"', "\\": "\\", "n": "\n", "\n": ""}.get(c, "\\" + c)
    return _DOT_ESCAPE.sub(one, text)


def read_dot(text: str) -> dict:
    """Graphviz DOT. Attribute values are kept as the strings DOT has; edges
    may join subgraphs (``{a b} -> c``), which join every node in them;
    subgraphs are otherwise flattened."""
    toks: List[Tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        m = _DOT_TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise GraphFormatError(f"DOT: unexpected text near {text[pos:pos + 20]!r}")
            break
        pos = m.end()
        if m.group(1):
            continue
        if m.group(2):
            toks.append(("id", _dot_unescape(m.group(2)[1:-1])))
        elif m.group(3):
            toks.append(("id", m.group(3)[1:-1]))
        elif m.group(4):
            toks.append(("op", m.group(4)))
        elif m.group(5):
            toks.append(("p", m.group(5)))
        else:
            toks.append(("kw" if m.group(6).lower() in _DOT_KEYWORDS else "id", m.group(6)))
    i = 0
    if i < len(toks) and toks[i][1].lower() == "strict":
        i += 1
    if i >= len(toks) or toks[i][1].lower() not in ("graph", "digraph"):
        raise GraphFormatError("DOT must start with 'graph' or 'digraph'")
    g = _graph(toks[i][1].lower() == "digraph")
    i += 1
    if i < len(toks) and toks[i][0] == "id":
        g["attrs"]["name"] = toks[i][1]
        i += 1
    if i >= len(toks) or toks[i][1] != "{":
        raise GraphFormatError("DOT: '{' expected")
    i += 1
    nodes: Dict[str, dict] = {}
    order: List[str] = []

    def attr_list(i):
        attrs = {}
        while i < len(toks) and toks[i][1] == "[":
            i += 1
            while i < len(toks) and toks[i][1] != "]":
                if toks[i][1] in (",", ";"):
                    i += 1
                    continue
                k = toks[i][1]
                if i + 2 < len(toks) and toks[i + 1][1] == "=":
                    attrs[k] = toks[i + 2][1]
                    i += 3
                else:
                    attrs[k] = "true"
                    i += 1
            i += 1
        return attrs, i

    def node(nid, attrs=None):
        if nid not in nodes:
            nodes[nid] = {}
            order.append(nid)
        if attrs:
            nodes[nid].update(attrs)

    def skip_port(i):
        if i < len(toks) and toks[i][1] == ":":
            i += 2
            if i < len(toks) and toks[i][1] == ":":
                i += 2
        return i

    def endpoint(i, depth):
        """One end of an edge statement: a node id (returns [id]) or a
        subgraph (returns every node declared in it)."""
        if toks[i][1] == "{" or (toks[i][0] == "kw" and toks[i][1].lower() == "subgraph"):
            before = len(order)
            if toks[i][0] == "kw" and toks[i][1].lower() == "subgraph":
                i += 1
                if i < len(toks) and toks[i][0] == "id":
                    i += 1
            if i >= len(toks) or toks[i][1] != "{":
                raise GraphFormatError("DOT: '{' expected after subgraph")
            seen_before = set(order)
            i = stmt_list(i + 1, depth + 1)
            members = [n for n in order[before:]] or []
            return members if members else [n for n in order if n not in seen_before], i
        if toks[i][0] != "id":
            raise GraphFormatError(f"DOT: unexpected '{toks[i][1]}'")
        nid = toks[i][1]
        return [nid], skip_port(i + 1)

    def stmt_list(i, depth):
        if depth > 200:
            raise GraphFormatError("DOT: subgraphs nested more than 200 levels deep")
        while i < len(toks) and toks[i][1] != "}":
            t = toks[i]
            if t[1] == ";":
                i += 1
                continue
            if t[0] == "kw" and t[1].lower() in ("graph", "node", "edge") and i + 1 < len(toks) and toks[i + 1][1] == "[":
                _, i = attr_list(i + 1)          # defaults: not per-element data
                continue
            if t[0] == "id" and i + 2 < len(toks) and toks[i + 1][1] == "=":
                if depth == 0:
                    g["attrs"][t[1]] = toks[i + 2][1]
                i += 3
                continue
            group, i = endpoint(i, depth)
            chain = [group]
            while i < len(toks) and toks[i][0] == "op":
                if i + 1 >= len(toks):
                    raise GraphFormatError("DOT: an edge needs a node after '->' or '--'")
                nxt = toks[i + 1]
                if nxt[0] != "id" and nxt[1] != "{" and not (nxt[0] == "kw" and nxt[1].lower() == "subgraph"):
                    raise GraphFormatError("DOT: an edge needs a node after '->' or '--'")
                grp, i = endpoint(i + 1, depth)
                chain.append(grp)
            attrs, i = attr_list(i)
            if len(chain) == 1:
                if len(group) == 1 and not (t[1] == "{" or (t[0] == "kw" and t[1].lower() == "subgraph")):
                    node(group[0], attrs)
                continue
            for a_grp, b_grp in zip(chain, chain[1:]):
                for a in a_grp:
                    for b in b_grp:
                        node(a)
                        node(b)
                        extra = dict(attrs)
                        g["edges"].append(_edge(a, b, extra.pop("id", None), extra.pop("label", None), extra))
        if i >= len(toks):
            raise GraphFormatError("DOT: a '{' is not closed")
        return i + 1

    stmt_list(i, 0)
    for nid in order:
        a = dict(nodes[nid])
        x = y = None
        if "pos" in a:
            parts = str(a.pop("pos")).rstrip("!").split(",")
            if len(parts) >= 2:
                x, y = parts[0], parts[1]
        g["nodes"].append(_node(nid, a.pop("label", None), x, y, a))
    return g


def read_pajek(text: str) -> dict:
    """Pajek .net. A vertex's number is its id and its quoted name its
    caption, so two vertices with the same name stay two nodes. Coordinates
    that are all zero (as NetworkX writes them when it has none) are dropped."""
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n")]
    g = _graph(False)
    section, known, directed_seen = None, set(), False
    for ln in lines:
        if not ln or ln.startswith("%"):
            continue
        if ln.startswith("*"):
            word = ln[1:].split()[0].lower() if ln[1:].split() else ""
            section = word
            if word in ("arcs", "arcslist"):
                directed_seen = True
            continue
        parts = re.findall(r'"[^"]*"|\S+', ln)
        if section == "vertices":
            idx = parts[0]
            label = parts[1].strip('"') if len(parts) > 1 else None
            x = parts[2] if len(parts) > 3 else None
            y = parts[3] if len(parts) > 3 else None
            known.add(idx)
            g["nodes"].append(_node(idx, label, x, y))
        elif section in ("arcs", "edges"):
            if len(parts) < 2:
                raise GraphFormatError(f"Pajek: an edge line needs two vertices: {ln!r}")
            attrs = {"weight": _typed(parts[2], "double")} if len(parts) > 2 else {}
            if section == "edges" and directed_seen:
                attrs["directed"] = False
            g["edges"].append(_edge(parts[0], parts[1], None, None, attrs))
        elif section in ("arcslist", "edgeslist"):
            for t in parts[1:]:
                g["edges"].append(_edge(parts[0], t))
        elif section == "network":
            continue
    if not any(ln.lower().startswith("*vertices") for ln in lines):
        raise GraphFormatError("Pajek needs a '*Vertices' line")
    g["directed"] = directed_seen
    placed = [n for n in g["nodes"] if "x" in n]
    if placed and all(n["x"] == 0 and n["y"] == 0 for n in placed):
        for n in placed:
            n.pop("x"), n.pop("y")
    return _ensure_nodes(g)


_SOURCE_COLS = ("source", "src", "from", "head", "node1", "u")
_TARGET_COLS = ("target", "tgt", "to", "tail", "node2", "v")


def read_edgelist(text: str) -> dict:
    """CSV, TSV, semicolon- or pipe-separated edges. With a header naming the
    source and target columns, other columns become edge attributes (kept as
    text; blank cells are left out). Without one, the first two columns are
    source and target."""
    lines = [ln for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        raise GraphFormatError("an empty edge list")
    try:
        delim = csv.Sniffer().sniff(lines[0], delimiters=",\t;|").delimiter
    except csv.Error:
        delim = "\t" if "\t" in lines[0] else ","
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    # The writers' formula guard ("'=1+1") comes off on the way back in.
    rows = [[c[1:] if c[:1] == "'" and c[1:2] in ("=", "+", "-", "@") else c for c in r] for r in rows]
    header = [h.strip().lower() for h in rows[0]]
    src = next((header.index(c) for c in _SOURCE_COLS if c in header), None)
    tgt = next((header.index(c) for c in _TARGET_COLS if c in header), None)
    if src is None or tgt is None:
        if all(len(r) >= 2 for r in rows):
            names, body, src, tgt = None, rows, 0, 1
        else:
            raise GraphFormatError("an edge list needs a header with 'source' and 'target' columns, "
                                   "or two columns on every line")
    else:
        names, body = rows[0], rows[1:]
    g = _graph(True)
    for r in body:
        if len(r) <= max(src, tgt):
            raise GraphFormatError(f"edge list row with too few columns: {r!r}")
        rec = {}
        if names:
            rec = {names[k].strip(): r[k] for k in range(len(r))
                   if k < len(names) and k not in (src, tgt) and r[k].strip() != ""}
        eid = rec.pop("id", None)
        label = rec.pop("label", None)
        g["edges"].append(_edge(r[src].strip(), r[tgt].strip(), eid, label, rec))
    return _ensure_nodes(g)


# --------------------------------------------------------------- detection

def _parse_json(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def detect_format(raw: Any) -> str:
    """The format of ``raw`` (a parsed JSON value or text), or raise."""
    obj = _parse_json(raw) if isinstance(raw, (dict, list)) or str(raw).lstrip()[:1] in "{[" else None
    if isinstance(obj, dict):
        if "elements" in obj:
            return "cytoscape"
        # Before JGF: NetworkX writes graph-level attributes under "graph".
        if isinstance(obj.get("nodes"), list):
            return "node_link"
        if isinstance(obj.get("graph"), dict) or isinstance(obj.get("graphs"), list):
            return "jgf"
    if isinstance(obj, list):
        return "cytoscape"
    if not isinstance(raw, str):
        raise GraphFormatError("not a graph: expected JSON with nodes, or the text of a graph file")
    head = raw.lstrip().lstrip("\ufeff")[:2000]
    low = head.lower()
    if low.startswith("<?xml") or low.startswith("<"):
        if "<graphml" in low:
            return "graphml"
        if "<gexf" in low:
            return "gexf"
        raise GraphFormatError("XML that is neither GraphML nor GEXF")
    if re.match(r"(%[^\n]*\n\s*|\*network[^\n]*\n\s*)*\*vertices", low):
        return "pajek"
    # GML before DOT: both start with "graph", but GML's opens a '['.
    if re.match(r"(#[^\n]*\n|\s)*(creator\s+\"[^\"]*\"\s*)?(version\s+\S+\s*)?graph\s*\[", low):
        return "gml"
    if re.match(r"(//[^\n]*\n|/\*.*?\*/|#[^\n]*\n|\s)*(strict\s+)?(di)?graph\s*(\"[^\"]*\"|[\w.]+)?\s*\{", low, re.S):
        return "dot"
    first = head.splitlines()[0] if head.splitlines() else ""
    cols = [c.strip().lower() for c in re.split(r"[,\t]", first)]
    if any(c in cols for c in _SOURCE_COLS) and any(c in cols for c in _TARGET_COLS):
        return "edgelist"
    raise GraphFormatError("could not tell the format; set graph_format in the scheme")


READERS: Dict[str, Callable[[Any], dict]] = {
    "node_link": lambda r: read_node_link(_parse_json(r)),
    "cytoscape": lambda r: read_cytoscape(_parse_json(r)),
    "jgf": lambda r: read_jgf(_parse_json(r)),
    "graphml": read_graphml, "gexf": read_gexf, "gml": read_gml, "dot": read_dot,
    "pajek": read_pajek, "edgelist": read_edgelist,
}


def read_graph(raw: Any, fmt: str = "auto") -> dict:
    """The canonical graph from ``raw`` (JSON value or text) in ``fmt``."""
    if isinstance(raw, str) and len(raw.encode("utf-8", "ignore")) > MAX_BYTES:
        raise GraphFormatError(f"larger than {MAX_BYTES // (1024 * 1024)} MB")
    if isinstance(raw, str):
        raw = raw.lstrip("\ufeff")
    fmt = detect_format(raw) if fmt in (None, "", "auto") else fmt
    if fmt not in READERS:
        raise GraphFormatError(f"unknown graph format {fmt!r}")
    if fmt in ("node_link", "cytoscape", "jgf") and _parse_json(raw) is None:
        raise GraphFormatError(f"{fmt}: not JSON")
    try:
        g = READERS[fmt](raw)
    except RecursionError:
        raise GraphFormatError(f"{fmt}: nested too deeply to read") from None
    g["format"] = fmt
    return g


# ------------------------------------------------------------------- keys

def edge_keys(graph: dict) -> List[str]:
    """One key per edge, in order: its id when no earlier edge has it, else
    "@<index>" (with "'" added until it is free). Ids are reserved first, so
    a position key never takes one. The page keys edges the same way."""
    edges = graph["edges"]
    taken = {e["id"] for e in edges if e.get("id") is not None}
    used, out = set(), []
    for i, e in enumerate(edges):
        if e.get("id") is not None and e["id"] not in used:
            key = e["id"]
        else:
            key = f"@{i}"
            while key in taken or key in used:
                key += "'"
        used.add(key)
        out.append(key)
    return out


def to_node_link(graph: dict) -> dict:
    """What the page reads: node-link JSON, every edge's key as its id, and
    the attributes beside the core fields (core fields win on a clash)."""
    nodes = []
    for n in graph["nodes"]:
        rec = dict(n.get("attrs") or {})
        rec.update({k: n[k] for k in ("id", "label", "x", "y") if k in n})
        rec["attrs"] = n.get("attrs") or {}
        nodes.append(rec)
    edges = []
    for key, e in zip(edge_keys(graph), graph["edges"]):
        rec = dict(e.get("attrs") or {})
        rec.update({"id": key, "source": e["source"], "target": e["target"]})
        if "label" in e:
            rec["label"] = e["label"]
        rec["attrs"] = e.get("attrs") or {}
        edges.append(rec)
    return {"directed": graph["directed"], "graph": graph.get("attrs") or {}, "nodes": nodes, "edges": edges}


# ------------------------------------------------------------------ writers

def _attr_keys(items: List[dict]) -> List[str]:
    keys: List[str] = []
    for it in items:
        for k in (it.get("attrs") or {}):
            if k not in keys:
                keys.append(k)
    return keys


def _xml_type(values: List[Any]) -> str:
    vals = [v for v in values if v is not None]
    if vals and all(isinstance(v, bool) for v in vals):
        return "boolean"
    if vals and all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
        return "long"
    if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        return "double"
    return "string"


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v)


_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_text(v: Any) -> str:
    """Text XML 1.0 can hold: control characters other than tab and newlines
    are dropped (they make the file not well-formed)."""
    return _XML_BAD.sub("", _text(v))


def write_graphml(graph: dict) -> str:
    import xml.etree.ElementTree as ET
    ns = "http://graphml.graphdrawing.org/xmlns"
    ET.register_namespace("", ns)
    root = ET.Element(f"{{{ns}}}graphml")
    nkeys, ekeys = _attr_keys(graph["nodes"]), _attr_keys(graph["edges"])
    ids: Dict[Tuple[str, str], str] = {}

    def key(target, name, values):
        kid = f"{target[0]}{len(ids)}"
        ids[(target, name)] = kid
        ET.SubElement(root, f"{{{ns}}}key", {"id": kid, "for": target, "attr.name": name,
                                              "attr.type": _xml_type(values)})

    key("node", "label", [n.get("label") for n in graph["nodes"]])
    key("node", "x", [n.get("x") for n in graph["nodes"] if "x" in n] or [0.0])
    key("node", "y", [n.get("y") for n in graph["nodes"] if "y" in n] or [0.0])
    for k in nkeys:
        if k not in ("label", "x", "y"):
            key("node", k, [(n.get("attrs") or {}).get(k) for n in graph["nodes"]])
    key("edge", "label", [e.get("label") for e in graph["edges"]])
    for k in ekeys:
        if k != "label":
            key("edge", k, [(e.get("attrs") or {}).get(k) for e in graph["edges"]])
    gel = ET.SubElement(root, f"{{{ns}}}graph", {"id": "G", "edgedefault": "directed" if graph["directed"] else "undirected"})

    def data(el, target, name, value):
        if value is None:
            return
        d = ET.SubElement(el, f"{{{ns}}}data", {"key": ids[(target, name)]})
        d.text = _xml_text(value)

    for n in graph["nodes"]:
        el = ET.SubElement(gel, f"{{{ns}}}node", {"id": _xml_text(n["id"])})
        data(el, "node", "label", n.get("label"))
        data(el, "node", "x", n.get("x"))
        data(el, "node", "y", n.get("y"))
        for k, v in (n.get("attrs") or {}).items():
            if k not in ("label", "x", "y"):
                data(el, "node", k, v)
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        el = ET.SubElement(gel, f"{{{ns}}}edge", {"id": _xml_text(key_), "source": _xml_text(e["source"]),
                                                   "target": _xml_text(e["target"])})
        data(el, "edge", "label", e.get("label"))
        for k, v in (e.get("attrs") or {}).items():
            if k != "label":
                data(el, "edge", k, v)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def write_gexf(graph: dict) -> str:
    import xml.etree.ElementTree as ET
    ns, vns = "http://gexf.net/1.3", "http://gexf.net/1.3/viz"
    ET.register_namespace("", ns)
    ET.register_namespace("viz", vns)
    root = ET.Element(f"{{{ns}}}gexf", {"version": "1.3"})
    gel = ET.SubElement(root, f"{{{ns}}}graph", {"defaultedgetype": "directed" if graph["directed"] else "undirected"})
    types = {"long": "long", "double": "double", "boolean": "boolean", "string": "string"}
    for cls, items in (("node", graph["nodes"]), ("edge", graph["edges"])):
        ks = _attr_keys(items)
        if ks:
            block = ET.SubElement(gel, f"{{{ns}}}attributes", {"class": cls})
            for i, k in enumerate(ks):
                ET.SubElement(block, f"{{{ns}}}attribute", {
                    "id": str(i), "title": k,
                    "type": types[_xml_type([(it.get("attrs") or {}).get(k) for it in items])]})
    nk, ek = _attr_keys(graph["nodes"]), _attr_keys(graph["edges"])

    def attvalues(el, item, ks):
        vals = [(i, (item.get("attrs") or {}).get(k)) for i, k in enumerate(ks)]
        vals = [(i, v) for i, v in vals if v is not None]
        if vals:
            avs = ET.SubElement(el, f"{{{ns}}}attvalues")
            for i, v in vals:
                ET.SubElement(avs, f"{{{ns}}}attvalue", {"for": str(i), "value": _xml_text(v)})

    nodes = ET.SubElement(gel, f"{{{ns}}}nodes")
    for n in graph["nodes"]:
        el = ET.SubElement(nodes, f"{{{ns}}}node", {"id": _xml_text(n["id"]), "label": _xml_text(n.get("label", n["id"]))})
        attvalues(el, n, nk)
        if "x" in n:
            ET.SubElement(el, f"{{{vns}}}position", {"x": str(n["x"]), "y": str(n["y"]), "z": "0.0"})
    edges = ET.SubElement(gel, f"{{{ns}}}edges")
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        attrs = {"id": _xml_text(key_), "source": _xml_text(e["source"]), "target": _xml_text(e["target"])}
        if "label" in e:
            attrs["label"] = _xml_text(e["label"])
        el = ET.SubElement(edges, f"{{{ns}}}edge", attrs)
        attvalues(el, e, ek)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _gml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    # GML strings cannot hold '"' and are ASCII by convention: HTML entities,
    # as NetworkX writes them (and read_gml unescapes).
    text = str(v).replace("&", "&amp;").replace('"', "&quot;")
    text = "".join(c if ord(c) < 128 else f"&#{ord(c)};" for c in text)
    return '"' + text + '"'


_GML_RESERVED = {"id", "label", "source", "target", "graphics", "potatolabel", "key"}


def _gml_keys(names: List[str]) -> Dict[str, str]:
    """GML keys are letters and digits, starting with a letter. Names that
    reduce to the same key, or to a reserved one, get a number appended."""
    out, used = {}, set(_GML_RESERVED)
    for name in names:
        base = re.sub(r"[^A-Za-z0-9]", "", name) or "attr"
        if not base[0].isalpha():
            base = "a" + base
        key, n = base, 2
        while key.lower() in used:
            key, n = f"{base}{n}", n + 1
        used.add(key.lower())
        out[name] = key
    return out


def write_gml(graph: dict) -> str:
    """GML with integer ids (as the format requires). The node's own id is its
    ``label``, which is how NetworkX and this reader name nodes; a caption
    that differs from the id goes in ``potatolabel``."""
    index = {n["id"]: i for i, n in enumerate(graph["nodes"])}
    pairs = [(e["source"], e["target"]) for e in graph["edges"]]
    multi = len(set(pairs)) != len(pairs)
    nkeys = _gml_keys(_attr_keys(graph["nodes"]))
    ekeys = _gml_keys(_attr_keys(graph["edges"]))
    out = ["graph [", f"  directed {1 if graph['directed'] else 0}"]
    if multi:
        out.append("  multigraph 1")
    for n in graph["nodes"]:
        out.append("  node [")
        out.append(f"    id {index[n['id']]}")
        out.append(f"    label {_gml_value(n['id'])}")
        if n.get("label") is not None and n.get("label") != n["id"]:
            out.append(f"    potatolabel {_gml_value(n['label'])}")
        for k, v in (n.get("attrs") or {}).items():
            if v is not None:
                out.append(f"    {nkeys[k]} {_gml_value(v)}")
        if "x" in n:
            out.append(f"    graphics [ x {_gml_value(n['x'])} y {_gml_value(n['y'])} ]")
        out.append("  ]")
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        out.append("  edge [")
        out.append(f"    source {index[e['source']]}")
        out.append(f"    target {index[e['target']]}")
        out.append(f"    id {_gml_value(key_)}")
        if "label" in e:
            out.append(f"    label {_gml_value(e['label'])}")
        for k, v in (e.get("attrs") or {}).items():
            if v is not None:
                out.append(f"    {ekeys[k]} {_gml_value(v)}")
        out.append("  ]")
    out.append("]")
    return "\n".join(out) + "\n"


def _dot_id(v: Any) -> str:
    s = _text(v)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*|-?(\.\d+|\d+(\.\d*)?)", s) and s.lower() not in _DOT_KEYWORDS:
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def write_dot(graph: dict) -> str:
    arrow = "->" if graph["directed"] else "--"
    out = [("digraph" if graph["directed"] else "graph") + " G {"]
    for n in graph["nodes"]:
        attrs = {"label": n.get("label", n["id"])}
        attrs.update({k: v for k, v in (n.get("attrs") or {}).items() if v is not None})
        if "x" in n:
            attrs["pos"] = f"{n['x']},{n['y']}"
        out.append(f"  {_dot_id(n['id'])} [" + ", ".join(f"{_dot_id(k)}={_dot_id(v)}" for k, v in attrs.items()) + "];")
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        attrs = {"id": key_}
        if "label" in e:
            attrs["label"] = e["label"]
        attrs.update({k: v for k, v in (e.get("attrs") or {}).items() if v is not None})
        out.append(f"  {_dot_id(e['source'])} {arrow} {_dot_id(e['target'])} ["
                   + ", ".join(f"{_dot_id(k)}={_dot_id(v)}" for k, v in attrs.items()) + "];")
    out.append("}")
    return "\n".join(out) + "\n"


def write_node_link(graph: dict) -> str:
    nl = to_node_link(graph)
    for rec in nl["nodes"] + nl["edges"]:
        rec.pop("attrs", None)
    nl["multigraph"] = False
    return json.dumps(nl, ensure_ascii=False, indent=2) + "\n"


def write_cytoscape(graph: dict) -> str:
    nodes, edges = [], []
    for n in graph["nodes"]:
        d = dict(n.get("attrs") or {})
        # value and name too: NetworkX's cytoscape_graph reads them.
        d.update({"id": n["id"], "value": n["id"], "name": n.get("label", n["id"]), "label": n.get("label", n["id"])})
        el = {"data": d}
        if "x" in n:
            el["position"] = {"x": n["x"], "y": n["y"]}
        nodes.append(el)
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        d = dict(e.get("attrs") or {})
        d.update({"id": key_, "source": e["source"], "target": e["target"]})
        if "label" in e:
            d["label"] = e["label"]
        edges.append({"data": d})
    return json.dumps({"directed": graph["directed"], "multigraph": False,
                       "data": {"directed": graph["directed"], **(graph.get("attrs") or {})},
                       "elements": {"nodes": nodes, "edges": edges}}, ensure_ascii=False, indent=2) + "\n"


def write_jgf(graph: dict) -> str:
    nodes = {}
    for n in graph["nodes"]:
        rec: Dict[str, Any] = {"label": n.get("label", n["id"])}
        meta = dict(n.get("attrs") or {})
        if "x" in n:
            meta.update({"x": n["x"], "y": n["y"]})
        if meta:
            rec["metadata"] = meta
        nodes[n["id"]] = rec
    edges = []
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        rec = {"id": key_, "source": e["source"], "target": e["target"]}
        if "label" in e:
            rec["label"] = e["label"]
        if e.get("attrs"):
            rec["metadata"] = dict(e["attrs"])
        edges.append(rec)
    return json.dumps({"graph": {"directed": graph["directed"], "metadata": graph.get("attrs") or {},
                                 "nodes": nodes, "edges": edges}}, ensure_ascii=False, indent=2) + "\n"


def _cell(v: Any) -> str:
    """A CSV cell a spreadsheet will not run as a formula (an apostrophe
    before =, +, -, @; numbers untouched). read_edgelist takes it off again."""
    from potato.export.csv_safety import spreadsheet_safe
    return spreadsheet_safe(_text(v))


def write_edgelist(graph: dict) -> str:
    ks = [k for k in _attr_keys(graph["edges"]) if k not in ("id", "source", "target", "label")]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["id", "source", "target", "label"] + ks)
    for key_, e in zip(edge_keys(graph), graph["edges"]):
        w.writerow([_cell(key_), _cell(e["source"]), _cell(e["target"]), _cell(e.get("label", ""))]
                   + [_cell((e.get("attrs") or {}).get(k)) for k in ks])
    return buf.getvalue()


def write_nodes_csv(graph: dict) -> str:
    ks = [k for k in _attr_keys(graph["nodes"]) if k not in ("id", "label", "x", "y")]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["id", "label", "x", "y"] + ks)
    for n in graph["nodes"]:
        w.writerow([_cell(n["id"]), _cell(n.get("label", "")), _text(n.get("x")), _text(n.get("y"))]
                   + [_cell((n.get("attrs") or {}).get(k)) for k in ks])
    return buf.getvalue()


#: format -> (writer, file extension)
WRITERS: Dict[str, Tuple[Callable[[dict], str], str]] = {
    "graphml": (write_graphml, ".graphml"),
    "gexf": (write_gexf, ".gexf"),
    "gml": (write_gml, ".gml"),
    "dot": (write_dot, ".dot"),
    "node_link": (write_node_link, ".json"),
    "cytoscape": (write_cytoscape, ".cyjs"),
    "jgf": (write_jgf, ".jgf.json"),
    "edgelist": (write_edgelist, ".edges.csv"),
}
