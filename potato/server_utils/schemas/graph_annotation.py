"""
Network and graph annotation (``annotation_type: graph_annotation``).

The item holds a graph in node-link form, the shape NetworkX's
``node_link_data`` writes::

    {"nodes": [{"id": "BRCA1", "label": "BRCA1"}, ...],
     "edges": [{"id": "e1", "source": "BRCA1", "target": "TP53"}, ...]}

(``links`` is read as well as ``edges``). The annotator labels nodes and
edges from the scheme's label sets (``node_labels``, ``edge_labels``), for
instance to confirm or reject edges a model proposed, and, with
``allow_add_edges``, draws edges the graph is missing. The graph is drawn
with Cytoscape.js (``static/vendor/cytoscape-3.35.1``, MIT), loaded only on a
page with this scheme; the same labels can be set from a list of nodes and
edges, which is what a keyboard or screen-reader user works with.

The answer is one JSON value in a hidden ``.annotation-data-input``::

    {"nodes": {"BRCA1": "gene"},
     "edges": {"e1": {"label": "confirmed", "source": "BRCA1", "target": "TP53"}},
     "added_edges": [{"id": "added-1", "source": "TP53", "target": "MDM2",
                      "label": "confirmed"}],
     "next_added": 2}

An edge without an ``id`` (or with an id an earlier edge already has) is
keyed ``@<index>``, its position in the item's edge list. An added edge's
``label`` is "" until the annotator labels it, and absent when the scheme has
no edge labels.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any, Dict, List, Optional

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

LAYOUTS = ("cose", "breadthfirst", "circle", "concentric", "grid", "preset")
#: Above this many nodes plus edges the page shows a message instead of a
#: drawing: Cytoscape slows past a few thousand elements, and no one labels
#: them one by one.
MAX_ELEMENTS = 3000
TEXT_KEYS = (
    "loading", "no_graph", "too_large", "label_mode", "add_edge", "fit", "delete_edge",
    "clear_label", "node_labels", "edge_labels", "list", "nodes", "edges", "node", "edge",
    "label", "unlabeled", "select_prompt", "pick_source", "pick_target", "edge_added",
    "added", "canvas", "from", "to", "add_row", "skipped", "skipped_dangling",
    "skipped_dup_nodes", "skipped_dup_edges", "find", "not_found", "details", "bad_graph",
)
#: Colours for labels that do not name one: the project's categorical palette.
PALETTE = ("#4e79a7", "#f28e2b", "#59a14f", "#e15759", "#76b7b2", "#edc948", "#b07aa1",
           "#ff9da7", "#9c755f", "#bab0ac")


def _attr_json(obj: Any) -> str:
    """JSON for an HTML attribute, braces as entities so a ``{{`` cannot
    reach Jinja when the layout is rendered as a template."""
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("gr_" + k) for k in TEXT_KEYS}


def label_list(raw: Any) -> List[Dict[str, str]]:
    """``[{name, color}]`` from strings or ``{name, color}`` entries, with a
    colour from the palette for any that has none."""
    out = []
    for i, entry in enumerate(raw or []):
        if isinstance(entry, dict):
            name = str(entry.get("name", "")).strip()
            color = str(entry.get("color") or "").strip()
        else:
            name, color = str(entry).strip(), ""
        if name:
            out.append({"name": name, "color": color or PALETTE[i % len(PALETTE)]})
    return out


def generate_graph_annotation_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    # `graph_layout`, not `layout`: that key places a scheme in the page grid.
    layout = annotation_scheme.get("graph_layout", "cose")
    cfg = {
        "schema": name,
        "graphField": str(annotation_scheme.get("graph_field", "graph")),
        "captionField": str(annotation_scheme.get("node_caption_field", "label")),
        "nodeLabels": label_list(annotation_scheme.get("node_labels")),
        "edgeLabels": label_list(annotation_scheme.get("edge_labels")),
        "allowAddEdges": bool(annotation_scheme.get("allow_add_edges", False)),
        # Unset: the input's own direction (GraphML edgedefault, digraph, ...).
        "directed": (bool(annotation_scheme["directed"]) if annotation_scheme.get("directed") is not None
                     else None),
        "layout": layout if layout in LAYOUTS else "cose",
        "maxElements": MAX_ELEMENTS,
        "texts": texts,
    }
    t = {k: escape_html_content(v) for k, v in texts.items()}
    height = int(annotation_scheme.get("height", 0) or 0) or 420
    instructions = annotation_scheme.get("instructions", "")
    add_edge = (f'<button type="button" class="gr-btn" data-gr-action="add_edge" aria-pressed="false">'
                f'{t["add_edge"]}</button>'
                f'<button type="button" class="gr-btn" data-gr-action="delete_edge" disabled>'
                f'{t["delete_edge"]}</button>') if cfg["allowAddEdges"] else ""
    html_out = f"""
<div class="graph-annotation-container annotation-form" data-annotation-type="graph_annotation"
     data-schema-name="{esc}" data-gr-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="gr-fieldset">
        <legend class="gr-title">{escape_html_content(annotation_scheme["description"])}</legend>
        {f'<p class="gr-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <div class="gr-toolbar" role="toolbar" aria-label="{t['label_mode']}">
            <button type="button" class="gr-btn" data-gr-action="fit">{t['fit']}</button>
            {add_edge}
            <input type="search" class="gr-find" aria-label="{t['find']}" placeholder="{t['find']}">
        </div>
        <div class="gr-palette" role="group" aria-label="{t['label']}"></div>
        <div class="gr-stage" style="height: {height}px" role="img" aria-label="{t['canvas']}">
            <p class="gr-loading" role="status">{t['loading']}</p>
        </div>
        <p class="gr-status" role="status" aria-live="polite">{t['select_prompt']}</p>
        <div class="gr-details" hidden></div>
        <details class="gr-list">
            <summary>{t['list']}</summary>
            <div class="gr-list-body"></div>
        </details>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []


def answered(blob: Dict[str, Any]) -> bool:
    """A label on a node or an edge, or an added edge that is finished: one
    with a label, or one in a scheme without edge labels (no ``label`` key)."""
    if blob.get("nodes") or blob.get("edges"):
        return True
    if blob.get("unreadable"):
        # The item's graph could not be shown; the page recorded why.
        return True
    for e in blob.get("added_edges") or []:
        if isinstance(e, dict) and ("label" not in e or str(e.get("label") or "").strip()):
            return True
    return False


def _graph_value(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def graph_problems(raw: Any, caption_field: str = "label", preset: bool = False) -> List[str]:
    """What the page will leave out of, or show oddly from, one item's graph.
    Mirrors parseGraph() in static/graph-annotation.js."""
    g = _graph_value(raw)
    if not isinstance(g, dict) or not isinstance(g.get("nodes"), list):
        return ["not a node-link graph (an object with a 'nodes' list)"]
    out = []
    ids, scalar, captions, positions = set(), 0, 0, 0
    dup = 0
    for n in g["nodes"]:
        if not isinstance(n, dict) or n.get("id") is None:
            scalar += 1
            continue
        key = str(n["id"])
        if key in ids:
            dup += 1
            continue
        ids.add(key)
        if isinstance(n.get(caption_field), (dict, list)):
            captions += 1
        if isinstance(n.get("x"), (int, float)) and isinstance(n.get("y"), (int, float)):
            positions += 1
    if scalar:
        out.append(f"{scalar} node(s) that are not objects with an id")
    if dup:
        out.append(f"{dup} repeated node id(s) (1 and \"1\" are the same id); the first is used")
    if captions:
        out.append(f"{captions} node caption(s) in '{caption_field}' that are not text; the id is shown")
    if preset and ids and positions != len(ids):
        out.append(f"graph_layout: preset, but {len(ids) - positions} node(s) have no x and y; "
                   f"drawn as a grid")
    edges = g.get("edges", g.get("links"))
    if edges is not None and not isinstance(edges, list):
        out.append("'edges' is not a list; no edges are drawn")
        edges = []
    seen_ids, dangling, dup_edges = set(), 0, 0
    for e in edges or []:
        if not isinstance(e, dict):
            continue
        if str(e.get("source")) not in ids or str(e.get("target")) not in ids:
            dangling += 1
            continue
        if e.get("id") is not None:
            if str(e["id"]) in seen_ids:
                dup_edges += 1
            seen_ids.add(str(e["id"]))
    if dangling:
        out.append(f"{dangling} edge(s) to a node the graph does not have; left out")
    if dup_edges:
        out.append(f"{dup_edges} repeated edge id(s); keyed by position instead")
    return out


#: Largest graph file an item may name: the same as inline graphs (parsing
#: holds a graph in memory at many times its file size).
from potato.graphs.formats import MAX_BYTES as MAX_FILE_BYTES  # noqa: E402


def _graph_file(config: dict, record: dict, value: str) -> Optional[str]:
    """The path an item's graph field names, when it names a readable graph
    file inside the project; None when it is not a file reference."""
    import os
    from potato.graphs.formats import EXTENSIONS
    if "\n" in value or len(value) > 1024 or value.lstrip()[:1] in "{[<":
        return None
    if os.path.splitext(value.strip().lower())[1] not in EXTENSIONS:
        return None
    from potato.server_utils.item_files import reading_item, resolve_item_file
    with reading_item(record):
        return resolve_item_file(config, value.strip(), context="graph") or ""


def item_graph(config: Optional[dict], scheme: dict, record: dict) -> Optional[dict]:
    """The item's graph as the page reads it: node-link JSON with each
    edge's key as its id, from any format :mod:`potato.graphs` reads, given
    inline or as a path to a file in the project. On failure, an empty graph
    with ``error`` saying why. None when the item has no such field."""
    import os
    from potato.graphs.formats import EXTENSIONS, GraphFormatError, read_graph, to_node_link
    field = str(scheme.get("graph_field", "graph"))
    raw = record.get(field) if isinstance(record, dict) else None
    if raw is None:
        return None
    fmt = scheme.get("graph_format", "auto")
    if isinstance(raw, str):
        path = _graph_file(config or {}, record, raw)
        if path == "":
            return {"nodes": [], "edges": [], "error": f"the graph file {raw.strip()!r} cannot be read here"}
        if path:
            if not os.path.isfile(path):
                return {"nodes": [], "edges": [], "error": f"the graph file {raw.strip()!r} does not exist"}
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    return {"nodes": [], "edges": [],
                            "error": f"the graph file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB"}
                with open(path, encoding="utf-8-sig") as f:
                    raw = f.read()
            except (OSError, UnicodeDecodeError) as exc:
                return {"nodes": [], "edges": [], "error": f"the graph file could not be read ({exc.__class__.__name__})"}
            if fmt in (None, "", "auto"):
                fmt = EXTENSIONS.get(os.path.splitext(path.lower())[1]) or "auto"
    try:
        g = read_graph(raw, fmt)
    except GraphFormatError as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}
    out = to_node_link(g)
    out["format"] = g.get("format")
    return out


def convert_item_graphs(config: Optional[dict], record: dict) -> dict:
    """``record`` with each graph_annotation field replaced by
    :func:`item_graph`'s node-link JSON, for /api/instance_data."""
    schemes = [s for s in (config or {}).get("annotation_schemes") or []
               if isinstance(s, dict) and s.get("annotation_type") == "graph_annotation"]
    if not schemes or not isinstance(record, dict):
        return record
    out = dict(record)
    for s in schemes:
        field = str(s.get("graph_field", "graph"))
        if field in record:
            out[field] = item_graph(config, s, record)
    return out


def check_items(config: dict, ism, limit: int = 5) -> List[str]:
    """Boot warnings for items whose graph the page cannot fully use."""
    schemes = [s for s in (config or {}).get("annotation_schemes") or []
               if isinstance(s, dict) and s.get("annotation_type") == "graph_annotation"]
    notes = []
    for s in schemes:
        field = str(s.get("graph_field", "graph"))
        caption = str(s.get("node_caption_field", "label"))
        preset = s.get("graph_layout") == "preset"
        bad, has_any = [], False
        for iid in ism.get_instance_ids():
            try:
                data = ism.get_item(iid).get_data()
            except Exception:
                continue
            if not isinstance(data, dict) or data.get(field) is None:
                continue
            has_any = True
            converted = item_graph(config, s, data)
            problems = ([f"could not be read: {converted['error']}"] if converted and converted.get("error")
                        else graph_problems(data[field] if isinstance(data[field], dict) and "nodes" in data[field]
                                            else converted, caption, preset))
            if problems:
                bad.append((iid, problems))
        name = s.get("name")
        if not has_any:
            notes.append(f"graph_annotation '{name}': no item has a graph in '{field}'")
        for iid, problems in bad[:limit]:
            notes.append(f"graph_annotation '{name}', item {iid}: " + "; ".join(problems))
        if len(bad) > limit:
            notes.append(f"graph_annotation '{name}': {len(bad) - limit} more item(s) with the same kinds "
                         f"of problem")
    for note in notes:
        logger.warning(note)
    return notes
