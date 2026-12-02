# Mouse-Tracking Reading

The `cursor_reveal` scheme shows the item's text blurred except for the words
near the mouse pointer. The reader moves the pointer along the line to read,
and the pointer path is recorded with timestamps and the word under it. This
is mouse tracking for reading (MoTR). MoTR measures reading times per word
without an eye tracker.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: cursor_reveal
    name: reading
    description: "Move the mouse pointer along the sentence to read it"
    radius: 40
    blur: 4
```

| Option | Default | Description |
|---|---|---|
| `source_field` | the configured `text_key` | Item field holding the text |
| `radius` | `40` | How far from the pointer, in pixels, words on the pointer's line are shown sharp (5 to 400) |
| `blur` | `4` | Blur of the other words, in pixels (0 to 40) |
| `sample_ms` | `20` | Shortest interval between two recorded pointer samples, in milliseconds (5 to 1000) |
| `finish_button` | `false` | `true`, or the button's text, to end the reading with a button. See [Questions after the reading](#questions-after-the-reading) |
| `hide_after_finish` | `true` | Hide the text once the reader presses the finish button (needs `finish_button`) |

The text is split into words at whitespace and shown as plain text. When the
scheme reads the main text field, the page hides its usual sharp display of
that text above the schemes, which would otherwise let the reader skip the
blur. A scheme that reads another field with `source_field` leaves the main
text on screen.

## Reading

Words on the pointer's line within `radius` pixels of it are shown sharp; the
rest stay blurred. The reading is saved when the pointer leaves the text, and
before the page saves for any other reason. On a return visit to the item,
new samples are added to the stored ones and continue their timeline.

The scheme needs a mouse or trackpad. A touch screen has no hover, and on a
phone the text stays blurred.

## Questions after the reading

Reading studies often show comprehension questions only once the passage has
been read. With `finish_button`, a button under the text ends the reading:
the reading is stored only when the reader presses it, recording stops, and
the text is hidden (unless `hide_after_finish: false`). A question gated with
`display_logic` on the reading being `not_empty` stays hidden until then:

```yaml
annotation_schemes:
  - annotation_type: cursor_reveal
    name: reading
    description: "Read the passage with the mouse pointer"
    finish_button: "I've finished reading"
  - annotation_type: radio
    name: comprehension
    description: "Was the vote held?"
    labels: ["yes", "no"]
    display_logic:
      show_when:
        - {schema: reading, operator: not_empty}
```

When each item has its own question, keep the question text in an item field
and give that field the same rule in `instance_display`, so the text appears
with the answers:

```yaml
instance_display:
  fields:
    - key: question
      type: text
      display_logic:
        show_when:
          - {schema: reading, operator: not_empty}
```

See [Showing a field after an answer](../instance_display.md#showing-a-field-after-an-answer).

Pressing the button before the pointer has crossed the text asks the reader
to read it first. A finished item shows the question, and the text stays hidden, when the
reader comes back to it; the reading is not added to. A reading left before
the button is pressed is not stored, and the server refuses an answer without
`"finished": true` on a scheme with a finish button.

## What is stored

```json
{"reading": {"reading": "{\"words\": [\"The\", \"black\", \"cat\"], \"samples\": [[0, 0.02, 0.4, 0], [20, 0.05, 0.4, 0], [40, 0.11, 0.4, 1]], \"dwell\": [40, 20, 0]}"}}
```

- `words`: the text's words, in order.
- `samples`: `[t, x, y, word]` each, where `t` is milliseconds since the text
  was shown, `x` and `y` are the pointer's position as fractions of the text
  box, and `word` is the index of the word under the pointer, or `-1`.
- `dwell`: the total time, in milliseconds, the pointer spent on each word.
- `finished`: `true` when the reader pressed the finish button. Only present
  with `finish_button`.

From `samples` you can compute first-pass reading time, regressions (a later
sample on an earlier word) and total reading time per word, as eye-tracking
studies do with fixations. The server refuses samples out of time order,
outside the text box, or naming a word the text does not have, and keeps at
most 50,000 samples per item.

## Example

```bash
python potato/flask_server.py start examples/advanced/mouse-tracking-reading/config.yaml -p 8000
```

## Related

- [Click-to-Reveal Images](../multimedia/click_reveal.md): the same idea for an image, driven by clicks
- [Text Annotation](text_annotation.md)
