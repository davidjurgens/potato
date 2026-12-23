"""graph_annotation: label nodes and edges of a node-link graph, add edges.

The page draws the graph with Cytoscape.js (vendored, pinned below) and
offers the same labels as menus in a list; the answer is one JSON blob.
"""

import base64
import hashlib
import json
from pathlib import Path

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.graph_annotation import PALETTE, label_list
from potato.server_utils.schemas.registry import schema_registry

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "potato" / "static" / "vendor" / "cytoscape-3.35.1"
#: SHA-256 of the vendored files, as jsDelivr publishes them for cytoscape@3.35.1.
CYTOSCAPE_SRI = {
    "cytoscape.min.js": "sha256-AfjrE2UeKrV21Zs3VwBnB6kW5GCChwfeN6NLQLeg/wY=",
    "LICENSE": "sha256-6zGcbm8jNgf3Ho4vRQORdRiDz8Dus8p+9XTBPR2cIgM=",
}


def scheme(**extra):
    base = {"annotation_type": "graph_annotation", "name": "relations",
            "description": "Check the relations.", "edge_labels": ["correct", "incorrect"]}
    base.update(extra)
    return base


def config_of(html):
    import html as h
    raw = html.split('data-gr-config="', 1)[1].split('"', 1)[0]
    return json.loads(h.unescape(raw).replace("&#123;", "{").replace("&#125;", "}"))


def test_renders_the_stage_list_and_hidden_answer():
    html, keys = schema_registry.generate(scheme(node_labels=["person"], allow_add_edges=True))
    assert 'data-annotation-type="graph_annotation"' in html
    assert 'class="annotation-data-input"' in html and 'name="relations"' in html
    assert "gr-stage" in html and "gr-list" in html
    assert 'data-gr-action="add_edge"' in html
    cfg = config_of(html)
    assert cfg["edgeLabels"][0]["name"] == "correct" and cfg["allowAddEdges"] is True
    assert keys == []


def test_no_add_edge_button_unless_allowed():
    html, _ = schema_registry.generate(scheme())
    assert 'data-gr-action="add_edge"' not in html


def test_labels_get_colours_from_the_palette_or_their_own():
    labels = label_list(["a", {"name": "b", "color": "#123456"}, {"name": ""}, "c"])
    assert [l["name"] for l in labels] == ["a", "b", "c"]
    assert labels[0]["color"] == PALETTE[0] and labels[1]["color"] == "#123456"


def test_an_unknown_layout_falls_back_to_cose_in_the_page():
    """Validation refuses it first; the generator's fallback is the backstop."""
    from potato.server_utils.schemas.graph_annotation import _generate
    html, _ = _generate(dict(scheme(), graph_layout="spiral"))
    assert config_of(html)["layout"] == "cose"


@pytest.mark.parametrize("bad,message", [
    ({"edge_labels": None, "node_labels": None}, "nothing to annotate"),
    ({"edge_labels": []}, "non-empty list"),
    ({"edge_labels": ["a", "a"]}, "names a label twice"),
    ({"edge_labels": [{"name": "a", "colour": "red"}]}, "unknown key"),
    ({"edge_labels": [3]}, "must be a label name"),
    ({"graph_layout": "spiral"}, "graph_layout must be one of"),
    ({"allow_add_edges": "yes"}, "true or false"),
    ({"graph_field": ""}, "must be a field name"),
    ({"height": 40}, "height must be"),
])
def test_config_validation_refuses(bad, message):
    s = scheme()
    for k, v in bad.items():
        if v is None:
            s.pop(k, None)
        else:
            s[k] = v
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(s, "annotation_schemes[0]")


def test_add_edges_alone_is_enough():
    s = scheme(allow_add_edges=True)
    s.pop("edge_labels")
    validate_single_annotation_scheme(s, "annotation_schemes[0]")


def test_answered_means_a_label_or_a_finished_added_edge():
    from potato.server_utils.annotation_values import ANSWER_KEYS
    judge = ANSWER_KEYS["graph_annotation"]
    assert judge({"nodes": {"a": "person"}, "edges": {}, "added_edges": []})
    assert judge({"nodes": {}, "edges": {"r1": {"label": "ok"}}, "added_edges": []})
    # An added edge waiting for its label is not an answer yet ...
    assert not judge({"nodes": {}, "edges": {}, "added_edges": [
        {"id": "added-1", "source": "a", "target": "b", "label": ""}]})
    # ... labelled, it is; and with no edge labels in the scheme, the edge is the answer.
    assert judge({"nodes": {}, "edges": {}, "added_edges": [
        {"id": "added-1", "source": "a", "target": "b", "label": "ok"}]})
    assert judge({"nodes": {}, "edges": {}, "added_edges": [{"id": "added-1", "source": "a", "target": "b"}]})
    assert not judge({"nodes": {}, "edges": {}, "added_edges": [], "next_added": 4})


@pytest.mark.parametrize("colour", ["notacolor", 'red;background:url(x)"><img>', "#12345", "rgb(1,2,3)"])
def test_label_colours_must_be_hex(colour):
    with pytest.raises(ConfigValidationError, match="hex colour"):
        validate_single_annotation_scheme(scheme(edge_labels=[{"name": "a", "color": colour}]),
                                          "annotation_schemes[0]")
    validate_single_annotation_scheme(scheme(edge_labels=[{"name": "a", "color": "#4e79a7"},
                                                          {"name": "b", "color": "#abc"}]),
                                      "annotation_schemes[0]")


def test_graph_problems_names_what_the_page_leaves_out():
    from potato.server_utils.schemas.graph_annotation import graph_problems
    assert graph_problems({"nodes": [{"id": "a"}, {"id": "b"}], "edges": [{"source": "a", "target": "b"}]}) == []
    found = " | ".join(graph_problems({
        "nodes": [{"id": 1}, {"id": "1"}, "c", {"id": "d", "label": {"x": 1}}],
        "edges": [{"id": "r", "source": "1", "target": "d"}, {"id": "r", "source": "d", "target": "1"},
                  {"source": "1", "target": "zzz"}],
    }))
    for part in ("not objects with an id", "repeated node id", "caption", "a node the graph does not have",
                 "repeated edge id"):
        assert part in found, (part, found)
    assert "preset" in graph_problems({"nodes": [{"id": "a", "x": 1, "y": 2}, {"id": "b"}]}, preset=True)[0]
    assert graph_problems({"nodes": [{"id": "a"}], "edges": {"x": 1}}) == ["'edges' is not a list; no edges are drawn"]
    assert graph_problems(["a", "b"]) == ["not a node-link graph (an object with a 'nodes' list)"]


def test_boot_warns_about_items_with_graph_problems():
    from types import SimpleNamespace
    from potato.server_utils.schemas.graph_annotation import check_items

    class Items:
        def __init__(self, rows): self.rows = rows
        def get_instance_ids(self): return list(self.rows)
        def get_item(self, iid): return SimpleNamespace(get_data=lambda: self.rows[iid])
    cfg = {"annotation_schemes": [scheme()]}
    good = {"nodes": [{"id": "a"}, {"id": "b"}], "edges": [{"source": "a", "target": "b"}]}
    bad = {"nodes": [{"id": "a"}], "edges": [{"source": "a", "target": "q"}]}
    assert check_items(cfg, Items({"1": {"graph": good}})) == []
    notes = check_items(cfg, Items({"1": {"graph": good}, "2": {"graph": bad}}))
    assert len(notes) == 1 and "item 2" in notes[0]
    assert "no item has a graph" in check_items(cfg, Items({"1": {"text": "x"}}))[0]


def test_the_example_validates():
    from potato.validate_cli import validate_config_file
    report = validate_config_file(str(REPO / "examples" / "advanced" / "graph-annotation" / "config.yaml"))
    assert report.ok and not report.other_warnings and not report.unknown_keys, report.to_dict()


@pytest.mark.parametrize("name,sri", sorted(CYTOSCAPE_SRI.items()))
def test_vendored_cytoscape_is_the_published_file(name, sri):
    digest = hashlib.sha256((VENDOR / name).read_bytes()).digest()
    assert "sha256-" + base64.b64encode(digest).decode() == sri


def test_layout_keeps_its_page_grid_meaning():
    """`layout` places any scheme in the page grid; the drawing's layout is
    `graph_layout`, so both can be set."""
    html, _ = schema_registry.generate(scheme(graph_layout="circle", layout={"columns": 2}))
    assert config_of(html)["layout"] == "circle"
    assert "grid-column" in html or "data-grid-columns" in html or "span 2" in html
