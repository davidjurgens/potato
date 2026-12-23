"""potato.graphs.formats: nine readers, eight writers, one canonical graph.

Each writer's output is read back by its own reader and must give the same
nodes, edges, labels, attributes and direction (round trip), and each
reader is also checked on a sample written the way other tools write it.
"""

import json

import pytest

from potato.graphs.formats import (WRITERS, GraphFormatError, detect_format, edge_keys, read_graph,
                                   to_node_link, write_nodes_csv)


def sample():
    return {
        "directed": True, "attrs": {},
        "nodes": [
            {"id": "a", "label": "Ada Lovelace", "x": 10.0, "y": 20.0, "attrs": {"kind": "person", "born": 1815}},
            {"id": "b", "label": "Charles Babbage", "x": -5.5, "y": 3.0, "attrs": {"kind": "person", "born": 1791}},
            {"id": "c d", "label": "Analytical \"Engine\"", "attrs": {"kind": "machine", "built": False}},
        ],
        "edges": [
            {"id": "r1", "source": "a", "target": "b", "label": "worked with", "attrs": {"weight": 0.9}},
            {"source": "b", "target": "c d", "label": "designed", "attrs": {"weight": 1}},
            {"id": "r1", "source": "a", "target": "c d", "attrs": {}},          # repeated id
        ],
    }


def core(g, with_xy=True):
    """What must survive a round trip, keyed so order does not matter."""
    keys = edge_keys(g)
    nodes = {n["id"]: (n.get("label", n["id"]), (n.get("x"), n.get("y")) if with_xy and "x" in n else None,
                       {k: v for k, v in (n.get("attrs") or {}).items()}) for n in g["nodes"]}
    edges = {k: (e["source"], e["target"], e.get("label"), {a: v for a, v in (e.get("attrs") or {}).items()})
             for k, e in zip(keys, g["edges"])}
    return g["directed"], nodes, edges


def test_edge_keys_reserve_ids_and_bump():
    g = {"edges": [{"source": "v", "target": "w"}, {"id": "@0", "source": "w", "target": "v"},
                   {"id": "r", "source": "v", "target": "w"}, {"id": "r", "source": "w", "target": "v"}]}
    # Same keys as parseGraph in static/graph-annotation.js (jest pins those).
    assert edge_keys(g) == ["@0'", "@0", "r", "@3"]


ROUND_TRIP = ["graphml", "gexf", "gml", "dot", "node_link", "cytoscape", "jgf"]


@pytest.mark.parametrize("fmt", ROUND_TRIP)
def test_round_trip(fmt):
    g = sample()
    writer, _ = WRITERS[fmt]
    text = writer(g)
    back = read_graph(text, fmt)
    assert detect_format(text) == fmt
    want_directed, want_nodes, want_edges = core(g)
    got_directed, got_nodes, got_edges = core(back)
    assert got_directed == want_directed
    assert set(got_nodes) == set(want_nodes)
    for nid, (label, xy, attrs) in want_nodes.items():
        g_label, g_xy, g_attrs = got_nodes[nid]
        assert g_label == label, (fmt, nid)
        if xy is not None:
            assert g_xy == pytest.approx(xy), (fmt, nid)
        for k, v in attrs.items():
            # DOT is untyped: its values come back as the text written.
            want = str(v).lower() if fmt == "dot" and isinstance(v, bool) else (str(v) if fmt == "dot" else v)
            assert g_attrs.get(k) == want, (fmt, nid, k, g_attrs)
    # Written edges carry their keys as ids, so they read back under the same keys.
    assert set(got_edges) == set(want_edges)
    for key, (s, t, label, attrs) in want_edges.items():
        gs, gt, glabel, gattrs = got_edges[key]
        assert (gs, gt, glabel) == (s, t, label), (fmt, key)
        for k, v in attrs.items():
            want = str(v) if fmt == "dot" else v
            assert gattrs.get(k) == want, (fmt, key, k)


def test_edgelist_round_trip_and_nodes_table():
    g = sample()
    text = WRITERS["edgelist"][0](g)
    back = read_graph(text, "edgelist")
    assert [(e["source"], e["target"]) for e in back["edges"]] == [(e["source"], e["target"]) for e in g["edges"]]
    assert [e.get("label") for e in back["edges"]] == ["worked with", "designed", None]
    # Edge lists are untyped: cells stay text ("007" stays "007").
    assert back["edges"][0]["attrs"]["weight"] == "0.9"
    nodes = write_nodes_csv(g).splitlines()
    assert nodes[0] == "id,label,x,y,kind,born,built" and nodes[1].startswith("a,Ada Lovelace,10.0,20.0,person,1815")


# Samples as other tools write them ------------------------------------------

GRAPHML = """<?xml version="1.0" encoding="UTF-8"?>
<graphml xmlns="http://graphml.graphdrawing.org/xmlns">
  <key id="d0" for="node" attr.name="name" attr.type="string"/>
  <key id="d1" for="edge" attr.name="weight" attr.type="double"><default>1.0</default></key>
  <graph id="G" edgedefault="undirected">
    <node id="n0"><data key="d0">alpha</data></node>
    <node id="n1"><data key="d0">beta</data></node>
    <edge source="n0" target="n1"><data key="d1">2.5</data></edge>
    <edge source="n1" target="n2"/>
  </graph>
</graphml>"""

GEXF = """<?xml version="1.0" encoding="UTF-8"?>
<gexf xmlns="http://gexf.net/1.2" xmlns:viz="http://gexf.net/1.2/viz" version="1.2">
  <graph defaultedgetype="directed">
    <attributes class="node"><attribute id="0" title="group" type="string"/></attributes>
    <nodes>
      <node id="0" label="Hello"><attvalues><attvalue for="0" value="g1"/></attvalues><viz:position x="15.7" y="40.1" z="0.0"/></node>
      <node id="1" label="World"/>
    </nodes>
    <edges><edge id="0" source="0" target="1" weight="3"/></edges>
  </graph>
</gexf>"""

GML = """Creator "igraph"
graph [
  directed 0
  node [ id 1 label "A" ]
  node [ id 2 label "B" graphics [ x 1.5 y 2 ] ]
  # a comment
  edge [ source 1 target 2 value 7 ]
]"""

DOT = """// produced by hand
strict digraph "net" {
  graph [rankdir=LR];
  node [shape=box];
  a [label="Alpha", pos="1,2!"];
  "b c" -> d -> a [label=flows, weight=2];
  subgraph cluster_x { e; f -> e; }
  a:n -> e:s;
}"""

PAJEK = """*Vertices 3
1 "Ann" 0.1 0.2 0.5
2 "Bob"
3 "Cy"
*Arcs
1 2 1.5
*Edges
2 3
"""

CYTOSCAPE = {"data": {"directed": False}, "elements": [
    {"group": "nodes", "data": {"id": "n1", "name": "One"}, "position": {"x": 1, "y": 2}},
    {"data": {"id": "n2"}},
    {"group": "edges", "data": {"id": "e1", "source": "n1", "target": "n2", "interaction": "pp"}},
]}

JGF2 = {"graph": {"directed": True, "nodes": {"A": {"label": "a", "metadata": {"x": 1, "y": 2, "k": "v"}}, "B": {}},
                  "edges": [{"source": "A", "target": "B", "relation": "r", "metadata": {"w": 3}}]}}

NETWORKX = {"directed": False, "multigraph": False, "graph": {"name": "g"},
            "nodes": [{"id": 1, "color": "red"}, {"id": 2}], "links": [{"source": 1, "target": 2, "key": 0}]}

EDGES_TSV = "from\tto\tweight\tlabel\nx\ty\t1\tknows\ny\tz\t2\t\n"


def test_graphml_from_other_tools():
    g = read_graph(GRAPHML)
    assert g["format"] == "graphml" and g["directed"] is False
    assert [(n["id"], n.get("label")) for n in g["nodes"]] == [("n0", "alpha"), ("n1", "beta"), ("n2", None)]
    assert g["edges"][0]["attrs"]["weight"] == 2.5


def test_gexf_from_other_tools():
    g = read_graph(GEXF)
    assert g["format"] == "gexf" and g["directed"] is True
    assert g["nodes"][0] == {"id": "0", "label": "Hello", "x": 15.7, "y": 40.1, "attrs": {"group": "g1"}}
    assert g["edges"][0]["attrs"]["weight"] == 3


def test_gml_from_other_tools():
    g = read_graph(GML)
    assert g["format"] == "gml" and g["directed"] is False
    assert g["nodes"][1]["x"] == 1.5 and g["edges"][0]["attrs"] == {"value": 7}


def test_dot_from_other_tools():
    g = read_graph(DOT)
    assert g["format"] == "dot" and g["directed"] is True
    ids = [n["id"] for n in g["nodes"]]
    assert ids == ["a", "b c", "d", "e", "f"]
    a = g["nodes"][0]
    assert a["label"] == "Alpha" and (a["x"], a["y"]) == (1.0, 2.0)
    assert [(e["source"], e["target"], e.get("label")) for e in g["edges"]] == [
        ("b c", "d", "flows"), ("d", "a", "flows"), ("f", "e", None), ("a", "e", None)]
    # Defaults (node [shape=box]) are not per-node data.
    assert "shape" not in a["attrs"]


def test_pajek_from_other_tools():
    g = read_graph(PAJEK)
    assert g["format"] == "pajek" and g["directed"] is True
    # Vertex numbers are ids, names are captions.
    assert [(n["id"], n["label"]) for n in g["nodes"]] == [("1", "Ann"), ("2", "Bob"), ("3", "Cy")]
    assert g["nodes"][0]["x"] == 0.1
    assert g["edges"][0]["attrs"] == {"weight": 1.5}
    assert g["edges"][1]["attrs"] == {"directed": False}


def test_json_flavours():
    c = read_graph(CYTOSCAPE)
    assert c["format"] == "cytoscape" and c["directed"] is False
    assert c["nodes"][0]["label"] == "One" and c["edges"][0]["label"] == "pp"
    j = read_graph(JGF2)
    assert j["format"] == "jgf" and j["nodes"][0]["x"] == 1.0 and j["edges"][0]["attrs"] == {"w": 3, "relation": "r"}
    n = read_graph(json.dumps(NETWORKX))
    assert n["format"] == "node_link" and n["directed"] is False and n["nodes"][0]["attrs"] == {"color": "red"}
    assert n["edges"][0]["id"] == "0"


def test_edge_list_tsv():
    g = read_graph(EDGES_TSV)
    assert g["format"] == "edgelist"
    assert [n["id"] for n in g["nodes"]] == ["x", "y", "z"]
    assert g["edges"][0]["label"] == "knows" and g["edges"][0]["attrs"] == {"weight": "1"}
    assert g["edges"][1]["attrs"] == {"weight": "2"}          # the blank label cell is left out


@pytest.mark.parametrize("raw,message", [
    ("<graphml><graph><edge target='a'/></graph></graphml>", "without source or target"),
    ("<root/>", "neither GraphML nor GEXF"),
    ("<graphml><graph>", "not well-formed XML"),
    ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><graphml/>', "not well-formed XML"),
    ("digraph { a -> }", "needs a node after"),
    ("graph [ node [ label \"x\" ] ]", "without an id"),
    ("just some text", "could not tell the format"),
    ("source,weight\n1,2\n", "could not tell the format"),
    ({"nodes": [{"label": "no id"}]}, "needs an 'id'"),
    ({"elements": {"edges": [{"data": {"source": "a"}}]}}, "needs data.source and data.target"),
])
def test_malformed_inputs_say_why(raw, message):
    with pytest.raises(GraphFormatError, match=message):
        read_graph(raw)


def test_explicit_format_and_unknown_format():
    assert read_graph(GML, "gml")["format"] == "gml"
    with pytest.raises(GraphFormatError, match="unknown graph format"):
        read_graph(GML, "visio")
    with pytest.raises(GraphFormatError, match="not JSON"):
        read_graph("nope", "node_link")


def test_to_node_link_gives_the_page_keys_and_attributes():
    nl = to_node_link(sample())
    assert [e["id"] for e in nl["edges"]] == ["r1", "@1", "@2"]
    assert nl["nodes"][0]["kind"] == "person" and nl["nodes"][0]["attrs"]["born"] == 1815
    assert nl["directed"] is True



# Review findings (potato-skill, snap66) -----------------------------------------

def test_attrs_written_by_to_node_link_fold_back_in():
    from potato.graphs.formats import to_node_link
    g = read_graph(to_node_link(sample()), "node_link")
    assert "attrs" not in g["nodes"][0]["attrs"] and g["nodes"][0]["attrs"]["born"] == 1815
    assert 'attrs="{}"' not in WRITERS["dot"][0](g) and "attrs" not in WRITERS["graphml"][0](g)


def test_declared_types_are_honoured_and_text_stays_text():
    gml = """<graphml xmlns="http://graphml.graphdrawing.org/xmlns">
      <key id="s" for="node" attr.name="code" attr.type="string"/>
      <key id="b" for="node" attr.name="ok" attr.type="boolean"/>
      <key id="i" for="node" attr.name="n" attr.type="int"/>
      <graph><node id="a"><data key="s">007</data><data key="b">1</data><data key="i">42</data></node></graph></graphml>"""
    a = read_graph(gml)["nodes"][0]["attrs"]
    assert a == {"code": "007", "ok": True, "n": 42}
    gexf = """<gexf xmlns="http://gexf.net/1.3"><graph><attributes class="node">
      <attribute id="0" title="code" type="string"/><attribute id="1" title="f" type="float"/></attributes>
      <nodes><node id="a"><attvalues><attvalue for="0" value="1e3"/><attvalue for="1" value="1e3"/></attvalues></node></nodes>
      </graph></gexf>"""
    assert read_graph(gexf)["nodes"][0]["attrs"] == {"code": "1e3", "f": 1000.0}
    assert read_graph('digraph { a [code="007", flag=true]; }')["nodes"][0]["attrs"] == {"code": "007", "flag": "true"}


def test_declared_defaults_apply():
    gml = """<graphml xmlns="http://graphml.graphdrawing.org/xmlns">
      <key id="c" for="all" attr.name="color" attr.type="string"><default>grey</default></key>
      <graph><node id="a"/><node id="b"><data key="c">red</data></node><edge source="a" target="b"/></graph></graphml>"""
    g = read_graph(gml)
    assert [n["attrs"]["color"] for n in g["nodes"]] == ["grey", "red"] and g["edges"][0]["attrs"]["color"] == "grey"
    gexf = """<gexf xmlns="http://gexf.net/1.3"><graph><attributes class="node"><attribute id="0" title="t" type="string">
      <default>x</default></attribute></attributes><nodes><node id="a"/></nodes></graph></gexf>"""
    assert read_graph(gexf)["nodes"][0]["attrs"] == {"t": "x"}


def test_yed_labels_and_positions_and_hyperedges():
    yed = """<graphml xmlns="http://graphml.graphdrawing.org/xmlns" xmlns:y="http://www.yworks.com/xml/graphml">
      <key id="d0" for="node" yfiles.type="nodegraphics"/>
      <graph edgedefault="directed">
        <node id="n0"><data key="d0"><y:ShapeNode><y:Geometry x="10" y="20" width="30" height="30"/>
          <y:NodeLabel>Alpha</y:NodeLabel></y:ShapeNode></data></node>
        <node id="n1"/>
        <edge source="n0" target="n1"/>
        <hyperedge><endpoint node="n0"/><endpoint node="n1"/></hyperedge>
      </graph></graphml>"""
    g = read_graph(yed)
    assert g["nodes"][0] == {"id": "n0", "label": "Alpha", "x": 10.0, "y": 20.0, "attrs": {}}
    assert g["warnings"] == ["1 hyperedge(s) left out: only edges between two nodes are drawn"]


@pytest.mark.parametrize("raw", [
    "graph [" + " node [ id 1 x [" * 400 + "]" * 801,
    "digraph {" + " subgraph {" * 400 + "}" * 401,
    "[" * 100000,
])
def test_deep_nesting_is_a_format_error_not_a_crash(raw):
    with pytest.raises(GraphFormatError):
        read_graph(raw)


def test_the_size_cap():
    from potato.graphs.formats import MAX_BYTES
    assert MAX_BYTES == 5 * 1024 * 1024
    with pytest.raises(GraphFormatError, match="larger than 5 MB"):
        read_graph("source,target\n" + "a,b\n" * (MAX_BYTES // 4 + 10))


def test_dot_subgraph_ends_keywords_and_escapes():
    g = read_graph('digraph { {a b} -> c [label="say \\"hi\\"\\nthen"]; subgraph s { label=inner; d } }')
    assert [(e["source"], e["target"]) for e in g["edges"]] == [("a", "c"), ("b", "c")]
    assert g["edges"][0]["label"] == 'say "hi"\nthen' and "label" not in g["attrs"]
    odd = {"directed": True, "attrs": {}, "nodes": [{"id": "node", "attrs": {"p": "a\\b"}}, {"id": "strict", "attrs": {}}],
           "edges": [{"source": "node", "target": "strict", "label": "x\ny", "attrs": {}}]}
    back = read_graph(WRITERS["dot"][0](odd), "dot")
    assert [n["id"] for n in back["nodes"]] == ["node", "strict"] and back["nodes"][0]["attrs"] == {"p": "a\\b"}
    assert back["edges"][0]["label"] == "x\ny"


def test_xml_writers_drop_control_characters():
    g = {"directed": True, "attrs": {}, "nodes": [{"id": "a\x01", "label": "b\x02", "attrs": {"t": "c\x1f"}}],
         "edges": []}
    for fmt in ("graphml", "gexf"):
        text = WRITERS[fmt][0](g)
        assert "\x01" not in text and "\x02" not in text and "\x1f" not in text
        read_graph(text, fmt)                    # well-formed


def test_gml_writes_integer_ids_multigraph_and_distinct_keys():
    g = {"directed": False, "attrs": {}, "nodes": [{"id": "a b", "label": "A", "attrs": {"id": "x", "a-b": 1, "ab": 2,
                                                                                         "note": "&para; ok"}},
                                                   {"id": "c", "attrs": {}}],
         "edges": [{"source": "a b", "target": "c", "attrs": {}}, {"source": "a b", "target": "c", "attrs": {}}]}
    text = WRITERS["gml"][0](g)
    assert "    id 0\n" in text and "multigraph 1" in text
    back = read_graph(text, "gml")
    assert [(n["id"], n.get("label")) for n in back["nodes"]] == [("a b", "A"), ("c", None)]
    assert back["nodes"][0]["attrs"] == {"id2": "x", "ab": 1, "ab2": 2, "note": "&para; ok"}
    assert [(e["source"], e["target"]) for e in back["edges"]] == [("a b", "c"), ("a b", "c")]
    # A repeated key keeps its first value, so an edge cannot be redirected.
    dup = read_graph('graph [ node [ id 1 id 2 label "A" ] node [ id 3 label "B" ] edge [ source 1 target 3 ] ]')
    assert [(e["source"], e["target"]) for e in dup["edges"]] == [("A", "B")]


def test_cytoscape_reads_networkx_direction_and_writes_what_networkx_reads():
    g = read_graph({"directed": False, "multigraph": False, "elements": {"nodes": [{"data": {"id": "a", "value": "a", "name": "A"}}],
                                                                       "edges": []}})
    assert g["directed"] is False and g["nodes"][0]["attrs"] == {} and g["nodes"][0]["label"] == "A"
    out = json.loads(WRITERS["cytoscape"][0](sample()))
    assert out["directed"] is True and out["elements"]["nodes"][0]["data"]["value"] == "a"


def test_pajek_repeated_names_network_header_and_zero_coordinates():
    g = read_graph('*Network demo\n*Vertices 2\n1 "x" 0.0 0.0\n2 "x" 0.0 0.0\n*Arcs\n1 2\n')
    assert [(n["id"], n["label"]) for n in g["nodes"]] == [("1", "x"), ("2", "x")]
    assert all("x" not in n for n in g["nodes"]) and (g["edges"][0]["source"], g["edges"][0]["target"]) == ("1", "2")


@pytest.mark.parametrize("text,edges", [
    ("source\ttarget\tnote\na\tb\tx, y, z\n", [("a", "b", {"note": "x, y, z"})]),
    ("source;target\na;b\n", [("a", "b", {})]),
    ("a,b\nb,c\n", [("a", "b", {}), ("b", "c", {})]),
    ("source,target,w\na,b,\n", [("a", "b", {})]),
])
def test_edge_list_dialects(text, edges):
    g = read_graph(text, "edgelist")
    assert [(e["source"], e["target"], e["attrs"]) for e in g["edges"]] == edges



def test_a_quoted_subgraph_is_a_node_name():
    g = {"directed": True, "attrs": {}, "nodes": [{"id": "subgraph", "attrs": {}}, {"id": "x", "attrs": {}}],
         "edges": [{"source": "subgraph", "target": "x", "attrs": {}}]}
    back = read_graph(WRITERS["dot"][0](g), "dot")
    assert [n["id"] for n in back["nodes"]] == ["subgraph", "x"]
    assert [(e["source"], e["target"]) for e in back["edges"]] == [("subgraph", "x")]


def test_edge_list_output_is_formula_safe_and_still_round_trips():
    from potato.graphs.formats import write_nodes_csv
    g = {"directed": True, "attrs": {}, "nodes": [{"id": "=1+1", "label": "+cmd", "attrs": {}},
                                                   {"id": "-5", "attrs": {}}],
         "edges": [{"source": "=1+1", "target": "-5", "label": "@x", "attrs": {"w": "-2.5"}}]}
    text = WRITERS["edgelist"][0](g)
    assert "\n'@0,'=1+1,-5,'@x,-2.5\n" in text          # numbers stay numbers
    assert "'=1+1,'+cmd" in write_nodes_csv(g)
    back = read_graph(text, "edgelist")
    e = back["edges"][0]
    assert (e["id"], e["source"], e["target"], e["label"]) == ("@0", "=1+1", "-5", "@x")
