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

## Item format

Each item holds a graph in node-link form, the shape NetworkX's
`node_link_data` writes:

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
| `graph_field` | `graph` | The item field that holds the graph |
| `node_labels` | none | Labels for nodes: names, or `{name, color}` entries |
| `edge_labels` | none | Labels for edges, in the same form |
| `allow_add_edges` | `false` | Shows **Add edge** and **Delete added edge** buttons |
| `directed` | `true` | Draws arrowheads on edges |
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
next visit drops the reason.

The layout runs on the item's own nodes and edges, starting from the same
positions every time, so a graph looks the same on every visit, whatever
edges have been added.

## Example

```bash
python potato/flask_server.py start examples/advanced/graph-annotation/config.yaml -p 8000
```

The example shows three passages, each with a graph of the relations an
extractor might have found. Some of the relations are wrong, and some that
the passage states are missing.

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
