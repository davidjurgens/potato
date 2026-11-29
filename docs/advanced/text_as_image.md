# Text as Image

Potato can render each item's text to a picture. The annotator reads the
picture. The words never reach the browser, so an annotator cannot select the
text, copy it, or paste it into a chatbot.

Turn the feature on with one key:

```yaml
text_as_image: true
```

The feature needs Pillow. Install it with the `text-image` extra:

```bash
pip install 'potato-annotation[text-image]'
```

If Pillow is missing, Potato refuses to start and names the extra.

## What the feature stops

An annotator who wants a shortcut usually selects the item text, copies it, and
pastes it into a chatbot. Four routes make that easy:

- The visible text in the item box.
- The `data-original-text` attribute, which span annotation reads.
- The item record, which the page embeds as JSON for dynamic schemas.
- The JSON endpoints that the page calls: `/api/current_instance`,
  `/api/instance_data` and `/api/spans/<id>`. An annotator can open one in a
  new tab.

The server blanks all four and sends a PNG instead. "Select all", "copy",
"view source" and the endpoints then return nothing to paste.

The feature protects only the `item_properties.text_key` field. The page JSON
and the endpoints still carry every other column of the data file. If another
column holds text that annotators must not copy, add it to
`item_properties.private_keys`, or remove it from the data file.

## What the feature does not stop

An annotator can still read the picture and retype the words. An annotator can
also screenshot the picture and run OCR on it, or point a phone camera at the
screen. The feature raises the cost of the shortcut. It does not remove the
shortcut.

Treat it as one control among several. Combine it with
[keystroke logging](keystroke_logging.md), which reports whether free text was
typed or pasted.

## Span schemes are refused

Every span scheme anchors its annotations to character offsets in the instance
text. The feature removes that text, so an annotator has nothing to select.

Potato refuses to start when `text_as_image` meets one of these schemes:

- `span`
- `span_link`
- `error_span`
- `coreference`
- `event_annotation`
- `extractive_qa`
- `context_attribution`
- `multi_document_event`

The message names the scheme:

```text
Configuration error: text_as_image is incompatible with these annotation
schemes: span. Each one anchors its annotations to character offsets in the
instance text, and text_as_image removes that text from the page, so an
annotator would have nothing to select. Turn off text_as_image, or use a
scheme that does not select text.
```

## Schemes that read the item text are refused

Some schemes name the data field they read with an attribute of their own:

- `text_edit` reads `source_field`
- `card_sort` reads `items_field`
- `conjoint` reads `profiles_field`
- `pairwise` reads `items_key`

About thirty such attributes exist across the registry. If the attribute names
the item text field, the scheme reads a field the feature blanks, and the scheme
renders empty. Potato refuses to start and names the scheme and the attribute:

```text
Configuration error: text_as_image is incompatible with these annotation
schemes: post_edit (source_field: text). Each one reads a data field that
text_as_image removes from the page, so the scheme would render empty. Point
the scheme at a different field, or turn off text_as_image.
```

Point the scheme at a different field, or turn `text_as_image` off. A
`text_edit` scheme that post-edits a separate `mt_output` field, for example,
runs beside the feature without trouble.

## Pocket Mode is refused

[Pocket Mode](pocket_mode.md) is a second annotation surface for phones, and it
does not use the picture. Its cards show each item's text as words, and
`/pocket/api/batch` returns the text of every item in the batch as JSON. Potato
refuses to start when `text_as_image` and `pocket.enabled: true` are both set:

```text
Configuration error: text_as_image is incompatible with pocket.enabled. Pocket
Mode shows each item's text as words and returns it from /pocket/api/batch, so
annotators on Pocket could still copy it. Turn off one of the two.
```

## Rooms is refused

[Rooms](multiplayer_rooms.md) show each item's text as words. `/rooms/api/disagreements`
and `/rooms/api/<room_id>/state` return it as JSON. Potato refuses to start when
`text_as_image` and `rooms.enabled: true` are both set:

```text
Configuration error: text_as_image is incompatible with rooms.enabled. Rooms
show each item's text as words and return it from /rooms/api/disagreements and
/rooms/api/<room_id>/state, so annotators in a room could still copy it. Turn
off one of the two.
```

## Other features that show the text are refused

These features show annotators the item text, or send it to a chatbot for
them, on a surface the picture never reaches. Potato refuses to start when `text_as_image` meets any of them, and
the message names each one:

| Key | What hands over the text |
|---|---|
| `grid_view.enabled` | `/annotate/grid` shows the full text of every item on the page |
| `boundary_probing.enabled` | Boundary Lab returns the item text and edited copies of it from `/api/probe` |
| `solo_mode.enabled` | The Solo Mode annotation page shows the item text as words |
| `chat_support.enabled` | The chat sidebar sends the item text to the LLM the annotator is talking to |
| `keyword_highlights_file` | `/api/keyword_highlights` returns each matched word of the item |

## Routes that stay on without the text

Some routes stay on but drop the text while the feature applies:

- The review queue (`/api/review/my_queue`) and the sessions page
  (`/api/sessions/<case_id>`) return an empty `preview` for each item.
- Adjudication shows the adjudicator the same picture the annotators read.
  `/adjudicate/api/item/<id>` returns the picture in place of `item_text`,
  drops the text fields from `item_data`, and empties the similar-item
  previews. The queue (`/adjudicate/api/queue`) and
  `/adjudicate/api/similar/<id>` return empty previews.
- `/api/keyword_highlights/<id>` returns no highlights, random distractor
  words included.
- The AI keyword assistant answers HTTP 409, because its suggestions are
  phrases copied from the item. The hint and rationale assistants still run.
  Their prompts are the ones you configure, but a rationale can still quote
  part of the item. If that matters for your study, say in the prompt that
  the answer must not quote the text.

## Why these are errors

A warning is easy to miss, and these failures are quiet. The annotator sees a
picture, the scheme finds nothing, and the study collects empty annotations. It
looks like it worked. The same reasoning applies to live ingestion with the
BATCH assignment strategy.

Potato checks in this order:

1. Does an `instance_display` block show text? Warn (see
   [Where the feature applies](#where-the-feature-applies)).
2. Does the feature apply at all? A media or `instance_display` project renders
   the item itself, so the feature stays inert and nothing can conflict. One
   case is the exception: an audio or video scheme that shows the item text.
   Refuse it (see above).
3. Is Pocket Mode on? Refuse.
4. Is Rooms on? Refuse.
5. Is grid view, Boundary Lab, Solo Mode, chat support or a keyword
   highlights file on? Refuse.
6. Is a span scheme present? Refuse.
7. Does a scheme read the blanked field? Refuse.

Step 2 comes before the scheme checks on purpose. An image project sets `text_key` to `image_url`
and its scheme reads `source_field: image_url`. That looks like a conflict, but
the feature never runs there, so it is not one.

## The one cost

**A screen reader gets nothing.** The alt text stays generic on purpose. Real
alt text would put the words back into the page and undo the feature. If your
study must stay accessible, leave `text_as_image` off.

Potato writes a warning at startup to state this.

## Options

The mapping form takes three more keys:

```yaml
text_as_image:
  enabled: true
  font_size: 20                   # points, default 18
  max_width: 800                  # CSS pixels, default 900
  font_path: fonts/DejaVuSans.ttf # a .ttf or .otf file, read from task_dir
```

### Font

Without `font_path`, Potato uses the first of these fonts that it finds in the
system font folders:

1. `DejaVuSans.ttf`, on most Linux systems. The Docker image has it when you
   build it with the `text-image` or `all` extra.
2. `Arial.ttf`, on Windows and macOS.
3. `LiberationSans-Regular.ttf`, on Red Hat systems.

If Potato finds none of them, it uses the default font of Pillow. That font
has ASCII letters only, so letters such as ü, ß, é and „ show as boxes. Potato
writes a warning at startup in this case. For text in a language other than
English, set `font_path` to a font that has the letters of that language.

A relative `font_path` is read from `task_dir`, like the data files. If the file
does not exist or Pillow cannot read it, Potato refuses to start.

Potato renders the picture at twice `font_size` and `max_width`, then displays
it at half. The text therefore stays sharp on a high-density screen.

The picture uses a white background and near-black text, to match the light card
that holds the item.

## Where the feature applies

The feature replaces the item text box. It does not replace the fields of an
`instance_display` block. A field of any type that shows words, such as
`text`, `html`, `dialogue`, `document`, `agent_trace` or `gallery` (its
captions), puts those words on the page, and annotators can copy them. Potato
starts, and writes a warning that names the fields:

```text
WARNING: text_as_image does not cover instance_display. It replaces only the
item_properties.text_key text box, so the text of these instance_display fields
stays on the page and can be copied: comment, issue. To protect the text,
remove the instance_display block and put the text in the text_key field.
```

`potato validate --strict` treats this warning as an error.

These types show media, a chart or a 3D view instead of item text, and get no
warning: `image`, `image_region`, `video`, `audio`, `depth_map`, `fits_cutout`,
`spectrum`, `time_series`, `molecule`, `protein_structure` and `genome_locus`.
Every other type gets the warning. So does a type Potato does not recognise.

The feature does nothing on a project that renders the item some other way:

- A project with an `instance_display` block whose fields are all of the
  types above that get no warning, for example only an image.
- A project with a `video_annotation`, `audio_annotation` or `image_annotation`
  scheme.
- A project with a `tiered_annotation` scheme. Its `media_type` is `audio` or
  `video`, and it defaults to `audio`.

On these projects the text box is normally a hidden fallback, not the thing the
annotator reads. Potato writes a warning at startup and changes nothing.

An audio, video or tiered scheme is the exception when it names a media field
and `item_properties.text_key` names a different field. The schemes are
`audio_annotation`, `video_annotation` and `tiered_annotation` with `audio` or
`video` media. The media field comes from `source_field`, or from `video_key` or
`audio_key`. A tiered scheme defaults to `audio_url`. In this case the page shows
the `text_key` field in a box beside the player, and the feature does not replace
the box. Potato refuses to start:

```text
Configuration error: text_as_image is incompatible with these annotation
schemes: linguistic_tiers. An audio_annotation, video_annotation or
tiered_annotation scheme shows the item text in a box beside the player, and
text_as_image does not replace that box, so annotators could still copy the
text. Point item_properties.text_key at the media field, or turn off
text_as_image.
```

The box is hidden when the item text is the media path. Potato leaves the
feature inert in two cases that follow from this: `text_key` is the media field,
or an `audio_annotation` or `video_annotation` scheme names no media field, so
the player reads the path from the item text. `image_annotation` always hides
the box.

Practice questions in the [training phase](../guides/getting-started.md) get the
same treatment as items.

## How it works

`potato/server_utils/text_to_image.py` renders the PNG with Pillow and inlines
it as a `data:` URI. The markup comes from a base64 payload, never from
annotation content.

The result is cached per text, font size and width, so a page reload costs
nothing. A typical paragraph produces 20 to 30 KB.

## Related

- [Keystroke Logging](keystroke_logging.md)
- [Behavioral Tracking](behavioral_tracking.md)
- [Configuration Reference](../configuration/config_reference.md)
