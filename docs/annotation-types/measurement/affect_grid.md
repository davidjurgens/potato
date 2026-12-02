# Affect Grid

An affect grid rates two dimensions at once with one marker on a pad. The usual pair is valence (unpleasant to pleasant, left to right) and arousal (calm to excited, bottom to top), as in Russell's affect grid and the circumplex model of emotion, but the axes can be any two continuous dimensions with their own names, end labels and ranges.

The pad is a square or a disc. On a disc the corners are out of reach: a click or drag outside the circle puts the marker on its edge.

With `continuous`, the grid also records where the marker is while an audio or video field plays, so an annotator can follow the emotion of a piece of music or a recording as it unfolds and the item still gets one final rating.

## When to use it

- Valence and arousal ratings of text, images, music or speech
- Any two continuous judgments you want made together rather than one after the other
- Continuous emotion tracing over a recording (`continuous`)

For one continuous dimension, use the [Visual Analog Scale](vas.md).

## Configuration

```yaml
annotation_schemes:
  - annotation_type: affect_grid
    name: affect
    description: "How does this sentence feel?"
    x_axis:
      name: valence
      label: Valence
      min: -1
      max: 1
      min_label: Unpleasant
      max_label: Pleasant
    y_axis:
      name: arousal
      label: Arousal
      min: -1
      max: 1
      min_label: Calm
      max_label: Excited
    shape: circle
    grid_lines: 4
    center_marker: Neutral
    quadrant_labels:
      top_left: Tense
      top_right: Elated
      bottom_left: Sad
      bottom_right: Relaxed
    label_requirement:
      required: true
```

With no `x_axis` or `y_axis`, the grid is valence by arousal from -1 to 1 with the end labels above.

### Options

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `x_axis` | mapping | valence, -1 to 1 | The horizontal axis: `name`, `label`, `min`, `max`, `min_label`, `max_label`, `step` |
| `y_axis` | mapping | arousal, -1 to 1 | The vertical axis, same keys. `max` is at the top |
| `shape` | `square` or `circle` | `square` | A disc keeps the marker inside the circle |
| `quadrant_labels` | mapping | none | Text shown in each quadrant: `top_left`, `top_right`, `bottom_left`, `bottom_right` |
| `grid_lines` | boolean or 2 to 20 | `true` (4 divisions) | Dashed grid lines; `false` leaves only the two axes |
| `center_marker` | boolean or text | `false` | A dot at the centre; text replaces the "Neutral" caption under it |
| `precision` | 0 to 6 | `3` | Decimal places stored for each coordinate. A point is stored at the nearest value with that many places that still lies on the pad. On a circle, the server refuses at startup a precision that leaves no such value near the centre, such as `0` on a 0 to 1 range |
| `size` | 160 to 800 | `320` | Largest width of the pad in pixels. It shrinks to fit narrow screens |
| `show_value` | boolean | `true` | Show the coordinates under the pad |
| `continuous` | mapping | none | Record the marker while media plays; see below |
| `instructions` | text | none | A line of help under the question |

Axis keys:

| Key | Default | Description |
|-----|---------|-------------|
| `name` | `valence` / `arousal` | Used in agreement reports, the export and over MCP. The two axes need different names |
| `label` | the name | Axis title shown on the page |
| `min`, `max` | `-1`, `1` | The range; `min` must be less than `max` |
| `min_label`, `max_label` | see above | Text at each end. An axis given its own `name` has no end labels unless you set them |
| `step` | 1/20 of the range | How far one arrow-key press moves the marker |

## Placing the marker

- **Mouse or touch**: click or tap to place the marker; drag to move it. On a phone, dragging on the pad moves the marker and does not scroll the page.
- **Keyboard**: Tab to the pad (it shows a focus ring). The first arrow key places the marker at the centre; after that each arrow moves it one `step`, and Shift with an arrow moves five steps. Home returns it to the centre. Delete or Backspace clears it.
The Clear button under the pad removes the marker, and the question is unanswered again. The left and right arrows do not change the item while the pad has focus.

## Stored data

The answer is one JSON value under the scheme's name:

```json
{"affect": {"affect": "{\"x\":0.42,\"y\":-0.13}"}}
```

`x` is the horizontal axis and `y` the vertical one, each in its own range, with `y` growing upwards. A required grid blocks Next until the marker is placed.

The grid works on survey and other phase pages too (prestudy, poststudy), and is restored there as it is on item pages.

## Continuous mode

```yaml
instance_display:
  fields:
    - key: audio_url
      type: audio
      display_options:
        controls: true

annotation_schemes:
  - annotation_type: affect_grid
    name: affect_trace
    description: "Keep the marker on how the speaker sounds while the recording plays."
    shape: circle
    continuous:
      display_field: audio_url   # an audio or video field of instance_display
      sample_hz: 10              # samples per second of playback (1 to 60)
```

`display_field` must name an `audio` or `video` field in `instance_display`; the config is refused otherwise. The annotator places the marker, presses play, and moves the marker as the recording goes. A line under the pad shows how many samples have been recorded and over what stretch of the recording.

How the trace is recorded:

- A sample is taken `sample_hz` times a second while the media is playing and the marker is on the pad. Nothing is recorded while it is paused, seeking, ended or before the marker is placed.
- Each sample is `[t, x, y]`, where `t` is the media time in seconds (not the wall clock). If the media stalls while buffering, its clock stands still and the sample at that time is replaced rather than repeated.
- The trace is kept sorted by `t`. Playing a stretch again replaces the samples recorded for that stretch before: after seeking back to 0:05 and playing to 0:09, the trace holds the new samples for 0:05 to 0:09 and the old ones elsewhere.
- The final position is the item's answer, as without `continuous`.

The trace is stored in the scheme's `_data` value next to the answer:

```json
{"display_field": "audio_url", "sample_hz": 10,
 "trace": [[0.0, 0.1, 0.2], [0.1, 0.12, 0.21]],
 "final": {"x": 0.3, "y": 0.4}}
```

It is saved every two seconds during playback and whenever the media pauses or ends. Clear removes the trace as well as the marker.

Phase pages have no `instance_display`, so continuous mode applies to item pages only.

## Agreement

The agreement report scores each axis separately as interval data (Krippendorff's alpha, ICC and the other continuous measures), under the axis names, plus a pooled block that treats both axes as one scale. Read the per-axis rows when the two axes have different ranges. Traces are not compared.

## Export

```bash
python -m potato.export --config config.yaml --format affect_trace --output out/
```

writes:

- `affect_points.csv`: one row per answer, with `instance_id`, `user_id`, `schema`, `page` (for a phase-page answer), the axis names and `x`, `y`.
- `affect_trace.csv`: one row per trace sample, sorted by time within each annotator and item: `instance_id`, `user_id`, `schema`, `page`, the axis names, `t`, `x`, `y`. Written only when a trace was recorded.


## MCP

Agents answer an affect grid over MCP with `{"x": .., "y": ..}` (the axis names work as keys too). Values outside an axis range, or outside the disc on a circular grid, are refused with a message saying which. `potato__get_task_spec` lists the axes, their ranges and the shape. A trace cannot be written over MCP.

## Troubleshooting

- **"continuous.display_field ... does not name an audio or video field"**: the key must match a field `key` in `instance_display` whose `type` is `audio` or `video`.
- **The status line says no audio or video was found**: the item has no media in that field, or the field is not rendered on the page.
- **Arrow keys change the item instead of moving the marker**: the pad does not have focus. Click it or Tab to it first.

## Example

```bash
python potato/flask_server.py start examples/classification/affect-grid/config.yaml -p 8000
python potato/flask_server.py start examples/classification/affect-grid/config-continuous.yaml -p 8000
```

The continuous example plays the two recordings from `examples/audio/segment-questions`.

## Related

- [Visual Analog Scale](vas.md): one continuous dimension
- [Semantic Differential](semantic_differential.md): several bipolar scales
- [Choosing Annotation Types](../choosing_annotation_types.md)
