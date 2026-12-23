# Graph annotation

`graph_annotation` shows the graph stored in an item and lets the annotator
label its nodes and edges. Use it to check relations a model extracted from
text, to review edges a link predictor proposed, to type the entities in a
knowledge-graph fragment, or to add the edges a graph is missing.

The graph is drawn with [Cytoscape.js](https://js.cytoscape.org/) 3.35.1
(MIT licence), which ships with Potato under `potato/static/vendor/` and loads
only on pages that have this scheme. Below the drawing, a list shows every
node and edge with a menu of labels. The list sets the same labels as the
drawing does, and it is how a keyboard or screen-reader user annotates.

## Input formats

The item's graph field can hold a graph in any of these formats, written
into the field or as a path to a file in the project:

| Format | `graph_format` | Recognised by | Notes |
|---|---|---|---|
| Node-link JSON (NetworkX `node_link_data`, D3) | `node_link` | a JSON object with a `nodes` list | `edges` or `links` |
| Cytoscape.js JSON (`.cyjs`) | `cytoscape` | a JSON object with `elements` | elements as `{nodes, edges}` or one list; positions kept |
| JSON Graph Format (`.jgf`) | `jgf` | a JSON object with `graph` | version 1 (node list) and 2 (node object); `metadata` becomes attributes |
| GraphML (`.graphml`) | `graphml` | `<graphml>` | `<key>` definitions name and type the attributes; `edgedefault` sets the direction |
| GEXF (`.gexf`, Gephi) | `gexf` | `<gexf>` | 1.2 and 1.3; attribute values and `viz:position` are kept |
| GML (`.gml`) | `gml` | `graph [` | `directed 1`, `graphics [ x y ]` |
| Graphviz DOT (`.dot`, `.gv`) | `dot` | `graph {` or `digraph {` | attribute lists, edge chains (`a -> b -> c`), `pos`; subgraphs are flattened |
| Pajek (`.net`) | `pajek` | `*Vertices` | `*Arcs` (directed) and `*Edges`, coordinates, weights |
| Edge list (`.csv`, `.tsv`) | `edgelist` | a header with `source` and `target` (or `from`/`to`) | other columns become edge attributes; `label` and `id` columns are used as such |

With `graph_format: auto` (the default), the format is told from the content,
or from a file's extension. Set it when detection could be ambiguous, such
as for an edge list whose header uses other names.

A file reference is a path in the field, such as `graphs/net1.graphml`. It
is resolved inside the project directory. Paths outside it, Potato's own
files such as the user database, and every path in an item that arrived from
an outside sender (a trace webhook, MCP) are refused. A graph over 5 MB,
inline or in a file, is refused. Reading holds the whole graph in memory at
many times its size, and the page draws at most 3,000 elements anyway.

How each reader treats its format:

- **Values.** GraphML and GEXF values take the type their attribute
  declares (`int`, `double`, `boolean`, `string`), so a string `"007"` stays
  `"007"`. Declared `<default>` values fill in what an element leaves out.
  DOT and edge-list values are text, since those formats have no types. JSON
  and GML values keep their own types.
- **GraphML.** yEd's node labels and positions are read. A `<hyperedge>` is
  left out, with a warning in the start-up log.
- **GEXF.** A dynamic graph is read as one snapshot: spells and start/end
  times are ignored, and an attribute given several timed values keeps the
  last.
- **GML.** When every node has its own `label`, the label is the node's id,
  as NetworkX reads it; otherwise the numeric `id` is. One repeated label
  therefore switches every node in the file to numeric ids, and labels
  stored against the old ids no longer match. A key given twice in one
  record keeps its first value.
- **DOT.** An edge between subgraphs (`{a b} -> c`) joins every node in
  them, and subgraphs are otherwise flattened. Default statements
  (`node [shape=box]`) are not per-node data.
- **Pajek.** A vertex's number is its id and its name its caption, so two
  vertices with the same name stay two nodes. Coordinates that are all zero
  are treated as no positions.
- **Edge list.** The separator (comma, tab, semicolon or `|`) is taken from
  the header line. A file without a header is read as source and target in
  the first two columns. Blank cells are left out.

Attributes from the input (GraphML `<data>`, GEXF attribute values, DOT and
GML key-value pairs, extra JSON fields, extra CSV columns) are shown in the
**Details** panel when an element is selected, and are written back out by
the export.

The server reads each item when the page asks for it. When the graph
cannot be read, the page shows the reader's reason, such as
`DOT: a '{' is not closed`. The server also logs it at start-up, with the
item's id.

## Item format

In node-link form, the shape NetworkX's `node_link_data` writes, an item looks
like this:

```json
{
  "id": "lovelace",
  "text": "Ada Lovelace worked with Charles Babbage on the Analytical Engine.",
  "graph": {
    "nodes": [
      {"id": "Ada Lovelace", "label": "Ada Lovelace"},
      {"id": "Charles Babbage", "label": "Charles Babbage"},
      {"id": "Analytical Engine", "label": "Analytical Engine"}
    ],
    "edges": [
      {"id": "r1", "source": "Ada Lovelace", "target": "Charles Babbage", "label": "worked with"},
      {"id": "r2", "source": "Charles Babbage", "target": "Analytical Engine", "label": "designed"}
    ]
  }
}
```

- The edge list can be called `edges` or `links`.
- Ids can be strings or numbers.
- The graph can also be stored as a JSON string.
- An edge's `label` is drawn on the edge as its caption. It is not an
  annotation.
- An edge without an `id` is keyed `@<n>`, where n is its position in the
  list, counting from 0. So is an edge whose id an earlier edge already has.
  Give every edge its own id if the order of the list may change between
  data versions.
- Edges that name a node the graph does not have are left out. A repeated
  node id is left out too, and `1` and `"1"` count as the same id.
- When the server starts, it logs a warning for each item whose graph has
  any of these problems, and the line under the drawing says what was left
  out.
- With `graph_layout: preset`, each node needs numeric `x` and `y`. If any
  node lacks them, the page lays the graph out as a grid instead.

Graphs of more than 3,000 nodes plus edges are not drawn. For those, the page
says so and offers the list instead.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: graph_annotation
    name: relations
    description: "Check the relations extracted from the passage."
    instructions: >-
      Give each entity its type. Mark each relation correct if the passage
      states it, incorrect if it does not, and add any relation the
      extractor missed.
    graph_field: graph
    node_labels:
      - {name: person, color: "#4e79a7"}
      - {name: place, color: "#59a14f"}
    edge_labels: [correct, incorrect, unsure]
    allow_add_edges: true
    directed: true
    graph_layout: cose
```

| Key | Default | Meaning |
|---|---|---|
| `graph_field` | `graph` | The item field that holds the graph, or a path to a graph file in the project |
| `graph_format` | `auto` | The input format: `auto`, or one from [Input formats](#input-formats) |
| `node_labels` | none | Labels for nodes: names, or `{name, color}` entries |
| `edge_labels` | none | Labels for edges, in the same form |
| `allow_add_edges` | `false` | Shows **Add edge** and **Delete added edge** buttons |
| `directed` | the input's | Draws arrowheads on edges. Unset, it follows the input: GraphML `edgedefault`, `digraph`, GEXF `defaultedgetype`, the JSON `directed` flag; directed when the input does not say |
| `graph_layout` | `cose` | `cose` (force-directed), `breadthfirst`, `circle`, `concentric`, `grid`, or `preset` |
| `node_caption_field` | `label` | The node field shown as its caption; the id is used when the field is missing |
| `height` | `420` | Height of the drawing in pixels, 150 to 2000 |
| `instructions` | none | A line of text above the drawing |

A scheme needs at least one of `node_labels`, `edge_labels` and
`allow_add_edges: true`. A label's `color` is a hex colour such as
`"#4e79a7"`. Labels without one get a colour from a ten-colour palette, in
order.

The drawing's layout is set by `graph_layout`. The `layout` key keeps the
meaning it has for every scheme, which is the scheme's place in the page
grid.

## Annotating

- **Label a node or edge:** click it, then click a label in the row of
  buttons above the drawing. **Clear label** removes the label. A labelled
  node takes its label's colour. A labelled edge turns solid and takes its
  label's colour; an unlabelled one stays grey and dashed.
- **Add an edge:** click **Add edge**, then the node it starts from, then the
  node it goes to. Clicking the same node twice adds a self-loop. While
  adding, the drawing has a purple frame. Adding ends once the edge is
  drawn, and the new edge is selected, so the next label click labels it. Click **Add edge** again before the second node
  to cancel. **Delete added edge** removes the selected added edge. Edges
  that came with the item cannot be deleted; label them instead.
- **Move around:** drag the background to pan and scroll to zoom. Nodes can
  be dragged. **Fit to view** brings the whole graph back into the frame.
- **Find a node:** type part of its name or id in **Find a node** and press
  Enter. The first match is selected and centred.
- **See an element's data:** the **Details** panel under the drawing lists
  the selected node's or edge's attributes from the input.
- **Label from the list:** open **Label from a list** below the drawing. Each
  node and edge has a menu of labels, which works with Tab and the arrow
  keys. Focusing a row highlights its element in the drawing. An edge is
  listed by its two nodes and its caption, and by its key as well when that
  would otherwise read the same as another edge. Edges you added are marked
  "(added)" and have a delete button.
- **Add an edge from the list:** with `allow_add_edges`, the list starts with
  **From** and **To** menus, a label menu and an **Add edge** button.

The line under the drawing says what is selected and what the next click
will do. Screen readers announce it.

## Stored answer

The annotation is one JSON value:

```json
{
  "nodes": {"Ada Lovelace": "person"},
  "edges": {
    "r1": {"label": "correct", "source": "Ada Lovelace", "target": "Charles Babbage"},
    "r3": {"label": "incorrect", "source": "Ada Lovelace", "target": "London"}
  },
  "added_edges": [
    {"id": "added-1", "source": "Charles Babbage", "target": "London", "label": "correct"}
  ],
  "next_added": 2
}
```

`nodes` maps node ids to labels. `edges` maps the keys described under
[Item format](#item-format) to a label with the edge's two ends, so a reader
can check a label against the item. Nodes and edges left unlabelled are
absent.

Added edges are numbered `added-1`, `added-2`, and so on. A number is not
reused for the item after its edge is deleted, so an id in an export always
names one edge; `next_added` keeps the count. An added edge's `label` is
`""` until it is labelled. In a scheme without `edge_labels` it has no
`label` key, and the edge itself is the answer.

An item counts as annotated when it has a node or edge label, or an added
edge that is labelled or needs no label. That is what
`label_requirement: {required: true}` checks. An item whose graph cannot be
shown is stored with `"unreadable": "no_graph"` and also counts, so a broken
item does not block a required question. Once the item's data is fixed, the
next visit drops the reason. Until that visit, the item still counts as
answered.

The layout runs on the item's own nodes and edges, starting from the same
positions every time, so a graph looks the same on every visit, whatever
edges have been added.

## Export

The `graph` export writes each annotator's graph for each item, in the
input's structure with the annotation added:

```bash
potato export --config config.yaml --format graph --output exports/graphs
potato export --config config.yaml --format graph --output exports/graphs --option formats=graphml,gexf
```

- **One file per annotator, item and format:**
  `<format>/<scheme>__<item>__<annotator>__<hash>.<ext>`. The names are
  cleaned for the file system and cut to 60 characters. The 8-character hash
  of the exact scheme, item and annotator keeps two names that clean up to
  the same text, such as `a/b` and `a_b`, in separate files.
  - Formats: `graphml`, `gexf`, `gml`, `dot`, `node_link` (`.json`),
    `cytoscape` (`.cyjs`), `jgf` (`.jgf.json`) and `edgelist` (`.edges.csv`,
    with a `.nodes.csv` beside it). The default is all of them.
  - Each labelled node and edge has an `annotation` attribute holding its
    label.
  - Edges the annotator added are included, with `added` set to true.
  - The graph carries `annotator`, `item` and `scheme`.
  - Every attribute from the input is kept, so the files open in Gephi,
    Cytoscape, yEd, Graphviz and NetworkX with the input's data and the
    labels side by side.
- **`element_labels.csv`:** one row per labelled element per annotator: item,
  scheme, annotator, kind (`node`, `edge`, `added_edge`), key, source,
  target, label.
- **`element_votes.csv`:** for each item and element, how many annotators gave
  each label, out of how many annotated the item. An annotator counts once
  per element and label. Added edges are matched across annotators by their
  two ends, in either order when the graph is undirected. This is the table
  for agreement and for taking a majority.

  Labels, ids and names are written so that a spreadsheet does not read a
  cell starting with `=`, `+`, `-` or `@` as a formula.

Writing GML changes attribute names: GML keys are letters and digits, so
`a-b` is written `ab`, and a second name that reduces to the same key, or an
attribute called `id` or `label`, gets a number added (`ab2`, `id2`). DOT
has no types, so numbers and `true` come back as text. GML writes booleans
as `1` and `0`. The CSV files put an apostrophe before a value that starts
with `=`, `+`, `-` or `@` and is not a number, so a spreadsheet does not run
it. Potato's edge-list reader takes the apostrophe off again.

Edge keys in these files are the ones described under
[Item format](#item-format), so they match `edges` in the stored answer.

## Example

```bash
python potato/flask_server.py start examples/advanced/graph-annotation/config.yaml -p 8000
```

The example shows five passages, each with a graph of the relations an
extractor might have found. Some of the relations are wrong, and some that
the passage states are missing. The first three graphs are node-link JSON
in the data file. The fourth item names a GraphML file
(`data/graphs/curie.graphml`) with entity types and extraction confidences
as attributes. The fifth holds Graphviz DOT.

## Troubleshooting

- **"This item has no graph to show."** The field named by `graph_field` is
  missing, is not a node-link object, or has no nodes. Check the item in the
  data file and the field name.
- **The graph is a grid, not the positions I gave.** `graph_layout: preset`
  uses positions only when every node has numeric `x` and `y`.
- **An edge label disappeared after a data update.** The edge had no `id`
  and its position in the list changed. Give edges stable ids.

## Related documentation

- [Ego networks](ego_network.md): collect a personal network from a
  respondent, rather than annotate a given graph
- [Schemas and templates](../schemas_and_templates.md): all annotation types
