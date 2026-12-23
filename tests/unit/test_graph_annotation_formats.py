"""graph_annotation reads any format potato.graphs reads, inline or from a
file in the project, and exports each annotator's graph with the labels as
attributes, in every format it writes."""

import csv
import json
import os

import pytest

from potato.graphs.formats import WRITERS, read_graph
from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.graph_annotation import convert_item_graphs, item_graph
from tests.helpers.test_utils import create_test_directory

SCHEME = {"annotation_type": "graph_annotation", "name": "rel", "description": "d",
          "edge_labels": ["correct", "incorrect"], "node_labels": ["person"], "allow_add_edges": True}

DOT = 'digraph { a [label="Ada", born=1815]; b [label="Babbage"]; a -> b [label="knew", id=r1]; b -> c; }'
GRAPHML = """<?xml version="1.0"?><graphml xmlns="http://graphml.graphdrawing.org/xmlns">
<key id="k" for="node" attr.name="label" attr.type="string"/>
<graph edgedefault="undirected"><node id="x"><data key="k">X</data></node><node id="y"/>
<edge source="x" target="y"/></graph></graphml>"""


@pytest.fixture
def project():
    d = create_test_directory("graph_formats_project")
    os.makedirs(os.path.join(d, "graphs"), exist_ok=True)
    with open(os.path.join(d, "graphs", "g1.graphml"), "w") as f:
        f.write(GRAPHML)
    with open(os.path.join(d, "graphs", "bad.dot"), "w") as f:
        f.write("digraph { a -> }")
    config = {"task_dir": d, "annotation_schemes": [SCHEME], "output_annotation_dir": os.path.join(d, "out")}
    return d, config


def test_inline_dot_becomes_node_link_with_keys_and_attributes(project):
    _, config = project
    g = item_graph(config, SCHEME, {"id": "1", "graph": DOT})
    assert g["format"] == "dot" and g["directed"] is True
    assert [n["id"] for n in g["nodes"]] == ["a", "b", "c"]
    assert g["nodes"][0]["label"] == "Ada" and g["nodes"][0]["attrs"] == {"born": "1815"}   # DOT is untyped
    assert [e["id"] for e in g["edges"]] == ["r1", "@1"]


def test_a_file_in_the_project_is_read_by_its_extension(project):
    _, config = project
    g = item_graph(config, SCHEME, {"id": "1", "graph": "graphs/g1.graphml"})
    assert g["format"] == "graphml" and g["directed"] is False
    assert g["nodes"][0]["label"] == "X"


@pytest.mark.parametrize("value,message", [
    ("graphs/missing.graphml", "does not exist"),
    ("../../../etc/hosts.dot", "cannot be read here"),
    ("graphs/bad.dot", "needs a node after"),
    ("not a graph at all", "could not tell the format"),
])
def test_what_cannot_be_read_says_why(project, value, message):
    _, config = project
    g = item_graph(config, SCHEME, {"id": "1", "graph": value})
    assert g["nodes"] == [] and message in g["error"]


def test_an_item_from_an_outside_sender_never_names_a_file(project):
    from potato.server_utils.item_files import UNTRUSTED_KEY
    _, config = project
    g = item_graph(config, SCHEME, {"id": "1", "graph": "graphs/g1.graphml", UNTRUSTED_KEY: "trace_ingestion"})
    assert "cannot be read here" in g["error"]


def test_graph_format_forces_a_reader_and_is_validated(project):
    _, config = project
    g = item_graph(config, dict(SCHEME, graph_format="edgelist"), {"graph": "source,target\na,b\n"})
    assert g["format"] == "edgelist"
    with pytest.raises(ConfigValidationError, match="graph_format must be"):
        validate_single_annotation_scheme(dict(SCHEME, graph_format="visio"), "annotation_schemes[0]")


def test_convert_item_graphs_only_touches_graph_fields(project):
    _, config = project
    rec = {"id": "1", "text": "hi", "graph": DOT}
    out = convert_item_graphs(config, rec)
    assert out["text"] == "hi" and out["graph"]["format"] == "dot" and rec["graph"] == DOT


def test_export_writes_every_format_with_the_labels_and_counts_votes(project):
    from potato.export.base import ExportContext
    from potato.export.registry import export_registry
    d, config = project
    out = os.path.join(d, "export")

    def ann(user, nodes, edges, added):
        return {"instance_id": "1", "user_id": user, "labels": {"rel": {"_data": json.dumps(
            {"nodes": nodes, "edges": edges, "added_edges": added, "next_added": len(added) + 1})}}}
    anns = [ann("u1", {"a": "person"}, {"r1": {"label": "correct", "source": "a", "target": "b"}},
                [{"id": "added-1", "source": "c", "target": "a", "label": "correct"}]),
            ann("u2", {}, {"r1": {"label": "incorrect"}}, [{"id": "added-3", "source": "c", "target": "a",
                                                           "label": "correct"}])]
    ctx = ExportContext(config=config, annotations=anns, items={"1": {"id": "1", "graph": DOT}},
                        schemas=[SCHEME], output_dir=out)
    result = export_registry.export("graph", ctx, out)
    assert result.success, result.errors
    for fmt, (_, ext) in WRITERS.items():
        hits = [f for f in os.listdir(os.path.join(out, fmt)) if f.startswith("rel__1__u1__") and f.endswith(ext)
                and not f.endswith(".nodes.csv")]
        assert len(hits) == 1, (fmt, hits)
        path = os.path.join(out, fmt, hits[0])
        if fmt == "edgelist":
            continue
        g = read_graph(open(path).read(), fmt)
        attrs = {n["id"]: n["attrs"] for n in g["nodes"]}
        assert attrs["a"].get("annotation") == "person", fmt
        edges = {(e["source"], e["target"]): e["attrs"] for e in g["edges"]}
        assert edges[("a", "b")].get("annotation") == "correct", fmt
        # GML has no boolean type (true is written as 1); DOT is untyped (text).
        assert edges[("c", "a")].get("added") == {"gml": 1, "dot": "true"}.get(fmt, True), fmt
    with open(os.path.join(out, "element_votes.csv")) as f:
        votes = list(csv.DictReader(f))
    r1 = {v["label"]: v["count"] for v in votes if v["key"] == "r1"}
    assert r1 == {"correct": "1", "incorrect": "1"}
    added = [v for v in votes if v["kind"] == "added_edge"]
    assert added == [{"item": "1", "scheme": "rel", "kind": "added_edge", "key": "c->a", "source": "c", "target": "a",
                      "label": "correct", "count": "2", "annotators": "2"}]


def test_export_refuses_an_unknown_format(project):
    from potato.export.base import ExportContext
    from potato.export.registry import export_registry
    d, config = project
    ctx = ExportContext(config=config, annotations=[{"instance_id": "1", "user_id": "u", "labels": {}}],
                        items={}, schemas=[SCHEME], output_dir=d)
    result = export_registry.export("graph", ctx, os.path.join(d, "x"), {"formats": "graphml,visio"})
    assert not result.success and "visio" in result.errors[0]


def test_export_file_names_never_collide_and_votes_count_annotators_once(project):
    """Ids that clean up to the same text ("a/b" and "a_b") get distinct
    files; one annotator adding the same edge twice is one vote; on an
    undirected graph B->A and A->B are the same added edge."""
    from potato.export.base import ExportContext
    from potato.export.registry import export_registry
    d, config = project
    out = os.path.join(d, "export2")
    undirected = "graph { a -- b; b -- c; }"

    def ann(user, iid, added):
        return {"instance_id": iid, "user_id": user, "labels": {"rel": {"_data": json.dumps(
            {"nodes": {}, "edges": {}, "added_edges": added, "next_added": 9})}}}
    twice = [{"id": "added-1", "source": "a", "target": "c", "label": "correct"},
             {"id": "added-2", "source": "a", "target": "c", "label": "correct"}]
    anns = [ann("a/b", "1", twice), ann("a_b", "1", [{"id": "added-1", "source": "c", "target": "a",
                                                      "label": "correct"}])]
    ctx = ExportContext(config=config, annotations=anns, items={"1": {"id": "1", "graph": undirected}},
                        schemas=[SCHEME], output_dir=out)
    result = export_registry.export("graph", ctx, out, {"formats": "graphml"})
    assert result.success
    assert len(os.listdir(os.path.join(out, "graphml"))) == 2
    with open(os.path.join(out, "element_votes.csv")) as f:
        votes = list(csv.DictReader(f))
    assert [(v["key"], v["count"], v["annotators"]) for v in votes] == [("a->c", "2", "2")]


def test_export_refuses_no_formats_and_neutralises_formulas(project):
    from potato.export.base import ExportContext
    from potato.export.registry import export_registry
    d, config = project
    ann = {"instance_id": "1", "user_id": "=cmd|' /C calc'!A0", "labels": {"rel": {"_data": json.dumps(
        {"nodes": {"a": "person"}, "edges": {}, "added_edges": [], "next_added": 1})}}}
    ctx = ExportContext(config=config, annotations=[ann], items={"1": {"id": "1", "graph": DOT}},
                        schemas=[SCHEME], output_dir=d)
    assert not export_registry.export("graph", ctx, os.path.join(d, "e3"), {"formats": " , "}).success
    out = os.path.join(d, "e4")
    assert export_registry.export("graph", ctx, out, {"formats": "graphml"}).success
    with open(os.path.join(out, "element_labels.csv")) as f:
        row = list(csv.DictReader(f))[0]
    assert not row["annotator"].startswith("=")
