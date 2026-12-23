# Music Annotation

Annotate beats, downbeats, chords, keys and song sections on one timeline, or
correct a model's output for them, and score the model against the
corrections with the MIR community's measures (mir_eval).

Music annotation is a [tiered annotation](tiered_annotation.md) whose tiers
have a `music_role`. The role sets each tier up:

| `music_role` | Tier | What the annotator does |
|---|---|---|
| `beat` | Points labelled `downbeat` and `beat` | Taps `d` and `b` while the music plays, or places and drags points |
| `chord` | Intervals with a typed chord symbol | Draws a span per chord and types it in Harte syntax (`A:min7`), with the common chords offered as they type |
| `key` | Intervals with a typed key | Types `C:major`, `F#:minor`, or a mode name |
| `segment` | Intervals with a section label | Draws sections and picks `intro`, `verse`, `chorus`, ... |

## Configuration

```yaml
annotation_schemes:
  - annotation_type: tiered_annotation
    name: music
    description: "Mark the beats, chords, key and sections"
    source_field: audio_url
    media_type: audio
    tiers:
      - name: beats
        music_role: beat
      - name: chords
        music_role: chord
      - name: key
        music_role: key
      - name: sections
        music_role: segment
```

Each role fills in defaults that can be overridden:

| Role | Defaults | Override with |
|---|---|---|
| `beat` | `point: true`; labels `downbeat` (key `d`, accented click, red) and `beat` (key `b`, blue); `click: true` | `labels` with your own `key` and `accent` (see [tap keys](tiered_annotation.md#tap-keys-click-and-shift)); `click: false` |
| `chord` | `value_type: text`; suggestions `N` and the major, minor, 7, maj7 and min7 chords on every root | `suggestions` (each must be a valid chord); `suggestions_only: true` to allow only the list |
| `key` | `value_type: text`; suggestions `N` and the major and minor keys on every tonic | `suggestions`; `suggestions_only` |
| `segment` | Labels `intro`, `verse`, `pre-chorus`, `chorus`, `bridge`, `instrumental`, `solo`, `outro`, `silence` | `labels` |

The config is refused when it loads if a role does not fit its tier: a beat
tier with `point: false`, a chord or key tier with `value_type: label`, a
suggested chord that is not a chord, or two tiers whose labels share a key.

## Annotating

### Beats

Click the timeline so it has focus, press **Space** to play, and tap **`b`** on
each beat and **`d`** on each downbeat. Each tap places a point at the
playhead. Paused, the keys mark the current position, which is useful after
stepping with `,` and `.` (0.1 s each). Points can also be placed by clicking
the beat tier and dragged to move. On the timeline a downbeat shows as `1` and
a beat as a dot; the annotation list gives the full label.

While the music plays, a **click** sounds on each point, higher and louder on
downbeats, so you can hear whether the beats sit on the music. Toggle it with
**Click on / Click off**. The click is timed to the screen's refresh, so it
lands within about 16 ms of the point: close enough to hear a misplaced beat,
too loose to use as a timing reference.

Tapping lags the music by your reaction time and the audio output's latency
(Bluetooth headphones add more). With the beat tier active, the **Shift
points −10 ms / +10 ms** buttons move every point on it together, so a
consistently late tapping pass can be lined up afterwards. The move stops
when the first point reaches the start or the last reaches the end, so the
spacing between beats never changes; a move that was cut short there is not
undone by the same number of presses the other way. There is no keyboard
shortcut for it.
For timing studies, use wired headphones.

The **Speed** control slows playback (0.25× to 2×) for dense passages.

### Chords

Choose the `chords` tier, draw a span over the chord, and type its symbol in
the **Value** box. Chords use Harte syntax, the notation of MIR datasets and
mir_eval:

| Symbol | Chord |
|---|---|
| `C` or `C:maj` | C major |
| `A:min7` | A minor seventh |
| `G:7/3` | G dominant seventh, third in the bass |
| `F:maj(9)` | F major with an added ninth |
| `D:(1,4,5)` | A chord given by its degrees |
| `N` | No chord (silence, drums only) |
| `X` | Unknown |

The qualities are `maj`, `min`, `aug`, `dim`, `sus2`, `sus4`, `7`, `maj7`,
`min7`, `minmaj7`, `maj6`, `min6`, `dim7`, `hdim7`, `9`, `maj9`, `min9`, `11`,
`min11`, `13`, `maj13`, `min13`, `1` and `5`, the ones mir_eval can score. A
symbol that is not a chord is turned back as it is typed, with the reason, and
the server does not save it either.

### Key and sections

A key is a tonic with an optional mode: `C:major`, `F#:minor`, `D:dorian`
(`maj` and `min` are accepted for `major` and `minor`), or `N` for no key.
Sections are drawn like any interval tier and labelled from the label buttons.

## Correcting a model

Instead of annotating from scratch, annotators can correct a model's beats,
chords and sections, and their corrections then measure the model.

**Pre-annotations.** Give each item a `predictions` field holding the model's
answer in the tiered shape, and turn pre-annotation on:

```yaml
pre_annotation:
  enabled: true
  field: predictions
  allow_modification: true
```

```json
{"id": "song01", "audio_url": "song01.wav",
 "predictions": {"music": {"annotations": {
   "beats": [{"start_time": 520, "end_time": 520, "label": "downbeat"}],
   "chords": [{"start_time": 0, "end_time": 2000, "label": "chords", "value": "C:maj"}]}}}}
```

Times are in milliseconds. The annotator opens the item with the model's
answer drawn and corrects it. A predicted chord or key that is not a valid
symbol (a model's `Cmaj7`) is emptied when the page loads, with a warning in
the server log, so the span is there for the annotator to type; left in, the
server would refuse every save of the item.

**Importing model output.** `potato import` builds the project from the files
models and datasets write, with the audio beside each file under the same
name:

```bash
potato import -i analysis/ -o my-music-project
```

| File | Written by | Read into |
|---|---|---|
| `song01.jams` | JAMS datasets; any model saving JAMS | beats, chords, key, sections (the `beat`, `beat_position`, `chord`, `chord_harte`, `key_mode`, `segment_open`, `segment_salami_*` and `segment_tut` namespaces) |
| `song01.json` | The All-In-One Music Structure Analyzer (`allin1`) | beats, downbeats, sections |
| `song01.beats` | Beat This!, madmom's beat trackers | beats and downbeats (position 1) |

## Exporting

```bash
python -m potato.export -c config.yaml -f jams -o out/jams/
python -m potato.export -c config.yaml -f mirex_lab -o out/lab/
python -m potato.export -c config.yaml -f music_eval -o out/eval/
```

- **`jams`**: one JAMS file per item and annotator. A beat's value is its
  position in the bar, counted from the last downbeat. When the audio is a
  file in the project's media directory, its SHA-256 is recorded in
  `file_metadata.identifiers`, so the annotation names the recording it was
  made on. Audio is never copied into an export.
- **`mirex_lab`**: one tab-separated lab file per item, annotator and tier:
  `time` and position in the bar for beats, `start end label` for the rest.
- **`music_eval`**: scores. For every item it compares the model's
  pre-annotation with each annotator's answer, and every pair of annotators
  with each other:
  - `music_eval.csv`: one row per item, tier, comparison and measure;
  - `music_edits.csv`: what each annotator changed in the model's answer
    (points or spans kept, moved, relabelled, deleted and added);
  - `music_eval_summary.json`: the mean of each measure, model against people
    and people against people.

  The people-against-people figures are the ceiling for the model: a model
  cannot be expected to agree with an annotator more than annotators agree
  with each other. A tier an annotator left empty is not scored for them (the
  export's warnings say how many such comparisons were left out); a tier the
  model left empty scores 0.

### Measures

| Tier | Measure | Needs |
|---|---|---|
| beat | F-measure of beats matched within ±70 ms; the same for downbeats | nothing |
| beat | Cemgil accuracy, CMLt, AMLt | `music` extra |
| segment | Boundary hit-rate F-measure at ±0.5 s and ±3 s | nothing |
| segment | Pairwise frame-clustering F-measure (compares section labels) | `music` extra |
| chord | Share of time with the identical symbol | nothing |
| chord | Duration-weighted accuracy under `majmin`, `mirex` and `root` (the MIREX chord scores) | `music` extra |
| key | Share of time with the same key (`Db:major` and `C#:major` are the same) | nothing |
| key | MIREX key score, when each gives one major or minor key | `music` extra |

The measures marked `music` extra come from
[mir_eval](https://github.com/mir-evaluation/mir_eval); install them with
`pip install potato-annotation[music]`. Without it they are left out of the
export, which says so in its warnings. The beat and boundary F-measures are
computed by Potato with mir_eval's matching rule, including at the edge of the
window, and give the same values.

## Audio and copyright

Most music cannot be redistributed. Potato serves the audio from the project's
`media_directory` (or a URL) to annotators and never includes it in an export,
so a dataset of annotations can be shared without the recordings. Record which
recording was annotated (the JAMS export does this with the file's hash), and
keep any licence terms with the item's data.

## Example

```bash
python potato/flask_server.py start examples/audio/music-annotation/config.yaml -p 8000
```

The first item opens with a model's beats, chords and sections, each with an
error to find; the second is annotated from scratch. The audio is synthesised
by the example's `make_audio.py` and is free to reuse.

## Related

- [Tiered Annotation](tiered_annotation.md): the timeline music annotation is built on
- [Tap-Along](tap_along.md): record taps as a timing response, without editing
- [Music Scores](music_scores.md): select and label notes in an engraved score (MEI, MusicXML, ABC)
- [Listening Tests](listening_tests.md): MUSHRA and P.808 ratings of audio
- [Export Formats](../../data-export/export_formats.md#music-jams-mirex_lab-music_eval)
- [Import CLI](../../tools/import_cli.md)
