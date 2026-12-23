# Music Scores

`music_score` engraves a score and lets the annotator select notes and label
the selection: a phrase, a cadence type, a harmonic function, a motif. Each
labelled selection can carry a comment, such as the Roman numerals of a
cadence. With a recording attached, the score plays along with it.

For annotating audio on a timeline (beats, chord symbols, keys, sections), use
[Music Annotation](music_annotation.md) instead.

## Installing the score engraver

The score is drawn by [Verovio](https://www.verovio.org) 6.5.0, from RISM
Digital. Verovio is licensed under the LGPL-3.0, and its toolkit is an 8 MB
WebAssembly build. Potato does not ship it. Install it once per Potato
install:

```bash
potato vendor fetch verovio
```

The command downloads the toolkit from the npm registry and checks it against
the registry's published SHA-512 before writing anything. It also downloads
Verovio's licence text from the matching release on GitHub. Files go to
`potato/vendor_fetched/verovio-6.5.0/`, or to `$POTATO_VENDOR_DIR` when that is
set (for a read-only install or a Docker image). `potato vendor fetch
--for-config config.yaml` fetches every library a config needs, and `potato
vendor verify verovio` checks an install without the network.

A config with a `music_score` scheme does not start, and `potato validate`
fails, until Verovio is installed. The error names the fetch command.

## Item format

Each item holds the score as text in one field. Verovio reads:

- MEI (`<mei>` or `<music>` root);
- MusicXML, partwise or timewise;
- ABC (single voice only; Verovio's ABC reader does not take multi-voice
  tunes, so use MEI or MusicXML for more than one staff);
- Plaine & Easie (`@clef:`, `@data:` lines).

Humdrum needs a separate Verovio build that Potato does not fetch; convert it
to MEI or MusicXML first.

```json
{
  "id": "phrase-g",
  "title": "A two-phrase melody in G major",
  "score": "X:1\nT:Phrase in G\nM:3/4\nL:1/8\nK:G\nD2 | G2 B2 d2 | c2 A2 F2 | G2 B2 d2 | e4 d2 |]",
  "audio": "https://example.org/recordings/phrase-g.mp3"
}
```

When the server starts, it logs a warning for an item whose score is not one
of these formats and for a `score_field` that no item has.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: music_score
    name: analysis
    description: "Mark each phrase, then label the cadence that ends it."
    score_field: score
    audio_field: audio
    labels:
      - {name: phrase, color: "#4e79a7"}
      - {name: PAC, color: "#59a14f"}
      - {name: HC, color: "#f28e2b"}
      - deceptive
    comment_label: "Roman numerals"
```

| Key | Default | Meaning |
|---|---|---|
| `labels` | required | Labels for selections: names, or `{name, color}` entries with a hex colour. The first nine get the keys 1 to 9 |
| `score_field` | `score` | The item field that holds the score |
| `audio_field` | none | An item field with the URL of a recording (http, https, or a path on the Potato server) |
| `allow_comment` | `true` | Whether each labelled selection has a comment field |
| `comment_label` | `Comment` | Placeholder and accessible name of the comment field |
| `scale` | `40` | Engraving size, 15 to 100 (percent of Verovio's default) |
| `instructions` | none | A line of text above the score |

## Annotating

The score is laid out to the width of the page, with as many systems as it
needs.

**Mouse**

- **Click** a note to select it.
- **Shift-click** another note to select everything between the two: every
  note from the first onset to the last, on the staves from the first note's
  to the second's. A Shift-click from the melody down to the bass selects that
  span on both staves.
- **Ctrl-click** (Cmd-click on a Mac) adds or removes one note.
- **Double-click** a note to play the recording from it.
- **Select measure** selects every note in the measure of the last note
  clicked. **Clear selection** clears it.
- **A label button** labels the selection and adds it to the list below.

**Keyboard**, with the score focused (Tab to it):

| Key | Action |
|---|---|
| Left / Right | Previous or next note on the same staff |
| Up / Down | The other notes of a chord, then the nearest note on the staff above or below |
| Shift + arrow | Extends the selection |
| Space | Adds or removes the note under the cursor |
| M | Selects the cursor's measure |
| 1 to 9 | Labels the selection |
| Enter | Plays the recording from the cursor's note |
| Escape | Clears the selection |

While the score has focus, these keys do not reach label shortcuts of other
questions, and the arrows do not move to another item.

Selected notes are shaded blue, and the keyboard cursor has a pink box.
Labelled notes take their label's colour; a note in two selections shows the
later one's colour. In the list of labelled selections, each row shows its
measures and note count and has a menu to change the label, the comment
field, **Show** (selects the notes again), and **Delete**.

### Recordings

With `audio_field` set, a player appears above the score. While it plays,
the notes sounding at the current time are coloured orange. Playback
follows the score's own tempo (its tempo marking, or 120 quarter notes a
minute), so the marks line up with a recording made at that tempo, such as a
rendering of the score. A live performance drifts from it.

## Stored answer

```json
{
  "annotations": [
    {"id": "mus-2", "label": "PAC", "comment": "V–I",
     "elements": ["m3s1n1", "m3s2n1", "m3s1n2", "m3s2n2", "m4s1n1", "m4s2n1"],
     "measures": ["3", "4"], "start_ms": 4000, "end_ms": 6000}
  ],
  "next_id": 3
}
```

- `elements` are the `xml:id` of the selected notes, in time order. An MEI
  file's own ids are kept. For MusicXML, ABC and Plaine & Easie, Verovio
  generates ids from a checksum of the score text, so the same text gives the
  same ids on every load and for every annotator. Editing the score text
  changes them.
- `measures` are the measures' `@n` numbers. A score that does not number its
  measures (ABC) gets them counted from 1, so a pickup measure is measure 1.
- `start_ms` and `end_ms` are the first and last onset in the selection at
  the score's tempo.
- Selection numbers are not reused for the item after one is deleted.

An item counts as annotated when it has at least one labelled selection. An
item whose score Verovio cannot read is stored with
`"unreadable": "verovio_could_not_read"` (or `"no_score"` when the field is
empty) and also counts, so it does not block a required question. If the
engraver itself fails to load (a network error, say), nothing is stored and
the page asks the annotator to reload.

## Example

```bash
potato vendor fetch verovio
python potato/flask_server.py start examples/advanced/music-score/config.yaml -p 8000
```

The example has three short pieces written for it: a melody in ABC, a melody
and bass in MEI, and a MusicXML phrase that ends on a chord. The labels are
`phrase`, `PAC`, `IAC`, `HC` and `deceptive`, with a comment field for Roman
numerals.

## Troubleshooting

- **"The score viewer (Verovio) is not installed on this server."** The
  bundle was removed after the server started. Run `potato vendor fetch
  verovio` and reload.
- **"This item has no score that can be read."** Verovio rejected the text.
  Check that it is one of the formats above and that MusicXML is complete
  (a `<part-list>` and at least one `<part>`). Multi-voice ABC loads only
  its first voice.
- **The highlighted notes run ahead of or behind the recording.** The marks
  follow the score's tempo; see [Recordings](#recordings).

## Related documentation

- [Music Annotation](music_annotation.md): beats, chords, keys and sections on
  an audio timeline
- [Tap-Along](tap_along.md): tapping beats while music plays
- [Schemas and templates](../schemas_and_templates.md): all annotation types
