"""
Graph Exporter

For ``graph_annotation`` schemes. Writes, under the output directory:

    <format>/<scheme>__<item>__<annotator>__<hash>.<ext>
                    the item's graph, read from whatever format the item
                    holds, with the annotator's work as attributes: every
                    labelled node and edge gets ``annotation`` (its label),
                    edges the annotator added are included with
                    ``added=true``, and the graph records ``annotator``,
                    ``item`` and ``scheme``. One file per format asked for.
                    The names are made filesystem-safe, so the hash (of the
                    exact scheme, item and annotator) keeps two that clean up
                    to the same text apart.
    element_labels.csv
                    one row per labelled element per annotator: item, scheme,
                    annotator, kind (node / edge / added_edge), key, source,
                    target, label
    element_votes.csv
                    per item, scheme and element: how many annotators gave
                    each label (each annotator once), out of how many
                    annotated the item. Added edges are matched across
                    annotators by their two ends, in either order when the
                    graph is undirected.

Formats (``--option formats=graphml,gexf``; default all): graphml, gexf,
gml, dot, node_link (.json), cytoscape (.cyjs), jgf (.jgf.json), edgelist
(.edges.csv, with the node table beside it as .nodes.csv).
"""

from __future__ import annotations

import copy
import csv
import json
import os
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult


def _safe(part: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(part))[:60] or "_"


def _stem(scheme: str, item: str, user: str) -> str:
    """A file name for one annotator's graph. The readable part is cleaned and
    cut short, so two different triples can clean up to the same text; the
    hash of the exact triple keeps them apart."""
    import hashlib
    digest = hashlib.sha1("\x1f".join((scheme, item, user)).encode("utf-8")).hexdigest()[:8]
    return f"{_safe(scheme)}__{_safe(item)}__{_safe(user)}__{digest}"


def _answer(labels: Any, schema: str) -> Optional[dict]:
    value = (labels or {}).get(schema)
    if isinstance(value, dict) and "_data" in value:
        value = value["_data"]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def annotated_graph(graph: dict, answer: dict, annotator: str, item: str, scheme: str) -> dict:
    """``graph`` (canonical) with one annotator's labels and added edges as
    attributes. Edge labels are matched by key, as the page keyed them."""
    from potato.graphs.formats import edge_keys
    g = copy.deepcopy(graph)
    g.setdefault("attrs", {}).update({"annotator": annotator, "item": item, "scheme": scheme})
    node_labels = answer.get("nodes") or {}
    for n in g["nodes"]:
        label = node_labels.get(n["id"])
        if label:
            n.setdefault("attrs", {})["annotation"] = label
    edge_labels = answer.get("edges") or {}
    for key, e in zip(edge_keys(g), g["edges"]):
        v = edge_labels.get(key)
        label = v.get("label") if isinstance(v, dict) else v
        e["id"] = key
        if label:
            e.setdefault("attrs", {})["annotation"] = label
    have = {n["id"] for n in g["nodes"]}
    for a in answer.get("added_edges") or []:
        if not isinstance(a, dict) or a.get("source") not in have or a.get("target") not in have:
            continue
        attrs = {"added": True}
        if a.get("label"):
            attrs["annotation"] = a["label"]
        g["edges"].append({"id": str(a.get("id")), "source": str(a["source"]), "target": str(a["target"]),
                           "attrs": attrs})
    return g


class GraphExporter(BaseExporter):
    format_name = "graph"
    description = ("graph_annotation: each annotator's graph in GraphML, GEXF, GML, DOT, node-link, "
                   "Cytoscape, JGF and CSV, plus per-element labels and votes")
    file_extensions = [".graphml", ".gexf", ".gml", ".dot", ".json", ".cyjs", ".csv"]

    def _schemes(self, context: ExportContext) -> Dict[str, dict]:
        return {s["name"]: s for s in context.schemas or []
                if isinstance(s, dict) and s.get("annotation_type") == "graph_annotation"}

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not self._schemes(context):
            return False, "No graph_annotation scheme in this project"
        if not context.annotations:
            return False, "No annotations to export"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.graphs.formats import FORMATS, WRITERS, GraphFormatError, read_graph, write_nodes_csv
        from potato.server_utils.schemas.graph_annotation import item_graph
        from .csv_safety import spreadsheet_safe
        options = options or {}
        wanted = [f.strip() for f in str(options.get("formats", ",".join(WRITERS))).split(",") if f.strip()]
        if not wanted:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=[f"formats= names no format; choose from {list(WRITERS)}"])
        unknown = [f for f in wanted if f not in WRITERS]
        if unknown:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=[f"unknown graph format(s) {unknown}; choose from {list(WRITERS)}"])
        os.makedirs(output_path, exist_ok=True)
        schemes = self._schemes(context)
        files, warnings = [], []
        label_rows: List[List[Any]] = []
        # (scheme, item, kind, key) -> label -> annotators who gave it
        votes: Dict[Tuple[str, str, str, Any], Dict[str, set]] = defaultdict(lambda: defaultdict(set))
        voters: Dict[Tuple[str, str], set] = defaultdict(set)
        ends: Dict[Tuple[str, str, str, str], Tuple[str, str]] = {}
        graphs: Dict[Tuple[str, str], Optional[dict]] = {}

        for ann in context.annotations:
            iid, user = str(ann.get("instance_id", "")), str(ann.get("user_id", ""))
            for name, scheme in schemes.items():
                answer = _answer(ann.get("labels"), name)
                if answer is None:
                    continue
                if (name, iid) not in graphs:
                    record = (context.items or {}).get(iid) or {}
                    converted = item_graph(context.config, scheme, record)
                    if not converted or converted.get("error"):
                        warnings.append(f"{name}/{iid}: the item's graph could not be read"
                                        + (f" ({converted['error']})" if converted else ""))
                        graphs[(name, iid)] = None
                    else:
                        try:
                            graphs[(name, iid)] = read_graph(converted, "node_link")
                        except GraphFormatError as exc:
                            warnings.append(f"{name}/{iid}: {exc}")
                            graphs[(name, iid)] = None
                base = graphs[(name, iid)]
                if base is None:
                    continue
                voters[(name, iid)].add(user)
                g = annotated_graph(base, answer, user, iid, name)
                have = {n["id"] for n in base["nodes"]}
                lost = [a for a in answer.get("added_edges") or []
                        if isinstance(a, dict) and (a.get("source") not in have or a.get("target") not in have)]
                if lost:
                    warnings.append(f"{name}/{iid}/{user}: {len(lost)} added edge(s) name a node the item's "
                                    f"graph no longer has; left out of the graph files")
                stem = _stem(name, iid, user)
                for fmt in wanted:
                    writer, ext = WRITERS[fmt]
                    d = os.path.join(output_path, fmt)
                    os.makedirs(d, exist_ok=True)
                    path = os.path.join(d, stem + ext)
                    with open(path, "w", encoding="utf-8", newline="") as f:
                        f.write(writer(g))
                    files.append(path)
                    if fmt == "edgelist":
                        npath = os.path.join(d, stem + ".nodes.csv")
                        with open(npath, "w", encoding="utf-8", newline="") as f:
                            f.write(write_nodes_csv(g))
                        files.append(npath)
                by_key = {e["id"]: e for e in g["edges"]}
                for nid, label in sorted((answer.get("nodes") or {}).items()):
                    if label:
                        label_rows.append([iid, name, user, "node", nid, "", "", label])
                        votes[(name, iid, "node", nid)][label].add(user)
                for key, v in sorted((answer.get("edges") or {}).items()):
                    label = v.get("label") if isinstance(v, dict) else v
                    e = by_key.get(key)
                    if label and e is not None:
                        label_rows.append([iid, name, user, "edge", key, e["source"], e["target"], label])
                        votes[(name, iid, "edge", key)][label].add(user)
                        ends[(name, iid, "edge", key)] = (e["source"], e["target"])
                for a in answer.get("added_edges") or []:
                    if not isinstance(a, dict):
                        continue
                    label = a.get("label") or ""
                    label_rows.append([iid, name, user, "added_edge", a.get("id", ""), a.get("source", ""),
                                       a.get("target", ""), label])
                    # Added edges have per-annotator ids; match them by their
                    # ends (a tuple: an id may contain "->"), in either order
                    # on an undirected graph.
                    pair = (str(a.get("source")), str(a.get("target")))
                    if not base["directed"]:
                        pair = tuple(sorted(pair))
                    vkey = (name, iid, "added_edge", pair)
                    votes[vkey][label or "(added)"].add(user)
                    ends[vkey] = pair

        def write(fname, header, rows):
            path = os.path.join(output_path, fname)
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(header)
                # Ids and labels are data: a cell starting = + - @ is not a formula.
                w.writerows([[spreadsheet_safe(c) for c in row] for row in rows])
            files.append(path)

        write("element_labels.csv", ["item", "scheme", "annotator", "kind", "key", "source", "target", "label"],
              label_rows)
        vote_rows = []
        for (name, iid, kind, key), counts in sorted(votes.items(), key=lambda kv: tuple(map(str, kv[0]))):
            s, t = ends.get((name, iid, kind, key), ("", ""))
            shown = f"{key[0]}->{key[1]}" if isinstance(key, tuple) else key
            for label, users in sorted(counts.items(), key=lambda kv: (-len(kv[1]), kv[0])):
                vote_rows.append([iid, name, kind, shown, s, t, label, len(users), len(voters[(name, iid)])])
        write("element_votes.csv", ["item", "scheme", "kind", "key", "source", "target", "label", "count",
                                    "annotators"], vote_rows)
        return ExportResult(success=True, format_name=self.format_name, files_written=files, warnings=warnings,
                            stats={"graphs": len([1 for p in files if not p.endswith(".csv")]),
                                   "labels": len(label_rows)})
