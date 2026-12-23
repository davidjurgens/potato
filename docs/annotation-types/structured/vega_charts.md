# Vega-Lite Charts

The `vega_chart` display draws a chart from a [Vega-Lite](https://vega.github.io/vega-lite/)
or [Vega](https://vega.github.io/vega/) specification held in an item. Use it to
judge generated charts: whether a chart a model wrote for a question answers
it, what is wrong with it, how readable it is. Text-to-visualisation benchmarks
such as nvBench and VisEval produce Vega-Lite specifications of this kind.

It is a display, not an annotation type. Annotators answer with the ordinary
schemes beside it: `radio`, `multiselect`, `likert`, `text` and the rest.

## Item format

The field holds one specification, as a JSON object or as JSON text:

```json
{
  "id": "q1",
  "question": "How did monthly sales change in each region?",
  "chart": {
    "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
    "data": {"values": [{"month": "Jan", "region": "North", "sales": 120}]},
    "mark": "line",
    "encoding": {
      "x": {"field": "month", "type": "ordinal"},
      "y": {"field": "sales", "type": "quantitative"},
      "color": {"field": "region", "type": "nominal"}
    }
  }
}
```

A specification is read as Vega when its `$schema` says so, or when it has
top-level `marks` and no `mark` or `layer`; otherwise as Vega-Lite.

**Data must be inside the specification** (`data.values`). A specification
that loads data from a URL is drawn without that data. The display names the
URL under the chart and makes no request for it. A specification larger than
2 MB is not drawn.

## Configuration

```yaml
instance_display:
  fields:
    - key: question
      type: text
    - key: chart
      type: vega_chart
      label: "Generated chart"
      display_options:
        height: 320
        show_spec: true

annotation_schemes:
  - annotation_type: radio
    name: answers_question
    description: "Does the chart answer the question?"
    labels: ["yes", "partly", "no"]
```

| Option | Default | Meaning |
|---|---|---|
| `height` | `360` | Height of the chart frame in pixels before the chart is drawn, 80 to 4000. The frame then grows or shrinks to the chart |
| `max_height` | `900` | The tallest the frame grows, in pixels, 80 to 8000; a taller chart scrolls inside it |
| `show_spec` | `true` | A collapsed **Specification** section under the chart with the JSON, for checking the encoding against the question |
| `renderer` | `svg` | `svg` or `canvas` |

## Security

A specification is code: Vega evaluates its expressions, and Vega's
expression language has had cross-site scripting advisories. The chart is
therefore drawn in a frame of its own, `/vega_chart/frame`:

- The frame is sandboxed to `allow-scripts`, so it runs with an opaque origin.
  It cannot read the annotation page, its cookies or its storage.
- The frame's Content-Security-Policy allows scripts from the Potato server
  only and no network connections, so a specification cannot load or send
  anything.
- The page sends the specification to the frame and accepts messages only
  from that frame's window: the chart's height, and an error if it could not
  be drawn.

The libraries, Vega 6.4.3 and Vega-Lite 6.5.0 (BSD-3-Clause), are vendored
under `potato/static/vendor/` and load inside the frame only, on pages that
have a chart.

## Annotating

The chart is drawn in a white frame, with Vega's tooltips on hover. Open
**Specification** to read the JSON. When a chart cannot be drawn, the line
under the frame says why, as Vega-Lite or Vega reported it, and warnings
(such as an encoding Vega-Lite dropped) are listed the same way.

## Example

```bash
python potato/flask_server.py start examples/advanced/chart-review/config.yaml -p 8000
```

Four questions about one small sales table, each with a chart written for this
example: a correct line chart, a bar chart that drops the region, a donut
chart, and a chart that loads its data from a URL and so is drawn empty. The
schemes ask whether the chart answers the question and what is wrong with it.

## Troubleshooting

- **The frame is empty and the note names a URL.** The specification loads
  its data from that URL. Put the rows in `data.values`.
- **"The chart could not be drawn: …"** The message is Vega-Lite's or Vega's.
  A common one is a field name that is not in the data.
- **The chart is wider than the frame.** The frame scrolls sideways; set the
  specification's `width`, or `"width": "container"` in Vega-Lite.

## Related documentation

- [Instance display](../instance_display.md): every display type
- [Graph annotation](graph_annotation.md): annotate a graph's nodes and edges
- [Choosing annotation types](../choosing_annotation_types.md)
