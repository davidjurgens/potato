# Recording Audio

The `record_audio` scheme has the annotator record a short clip for each
item, listen back, and record again until they are satisfied. Use it when
the data you are collecting is speech that participants produce. Examples
are a phrase read in an assigned context, a spoken answer to a question, and
an imitation of a stimulus. The recordings can then be copied into a second task where
other people rate them.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: record_audio
    name: production
    description: "Record the phrase above as you would say it in this situation"
    max_seconds: 15
    min_seconds: 0.5
    allow_rerecord: true
    label_requirement:
      required: true
```

| Option | Default | Description |
|---|---|---|
| `max_seconds` | `60` | Longest recording. Recording stops by itself at this length. At most 600. |
| `min_seconds` | `0` | Shortest recording kept. A shorter one is discarded and the annotator is asked to record again. |
| `allow_rerecord` | `true` | With `false`, the Record button disappears once a clip is saved. |

The page shows the item's text above the scheme as usual. Put the phrase and
its context in the text field, or show them with `instance_display`.

## Recording

1. Press **Record**. The browser asks for the microphone the first time.
2. Speak, then press **Stop**. The timer shows the length so far and the limit.
3. The clip uploads and appears in a player. Press **Record again** to replace it.

Browsers allow the microphone only on `https` pages and on `localhost`. A
study served over plain `http` on another host cannot record; deploy it with
TLS (`potato deploy` does) or put it behind a reverse proxy that terminates
TLS. If the annotator blocks the microphone, the scheme says so and records
nothing.

## Storage

Each take is stored as a file under
`<output_annotation_dir>/recordings/<annotator>/`, in the format the browser
records (WebM or Ogg Opus in Chrome and Firefox, MP4 in Safari). The three
latest takes for each item are kept, and an older one is deleted when a new
one arrives. The annotation is a small JSON object that names the latest
take:

```json
{"production": {"recording": "{\"file\": \"alice_3f2a9c01de/phrase_1__production__9b31c0de__20261201T140312004118.webm\", \"duration\": 3.42, \"mime\": \"audio/webm\", \"takes\": 2}"}}
```

`takes` counts how many times the annotator recorded the item.

Recordings are personal data. The server plays a recording only to the
annotator who made it and to admins. Another annotator gets a 403, and a
request without a signed-in session a 401. A saved answer must name one of
the annotator's own recordings, or the server refuses the save. Keep the output
directory as private as the rest of your participants' data, and say in your
consent text that voices are recorded and how they will be used.

## Rating the recordings

`potato recordings export` copies the recordings into another task's
directory and writes one item per recording:

```bash
potato recordings export examples/audio/record-audio/config.yaml --to rating-task
```

The command writes `rating-task/recordings.jsonl` and copies the audio into
`rating-task/media/recordings/`. Each item looks like this:

```json
{"id": "rec_6b1f0c2d9a7e", "audio": "/media/recordings/rec_6b1f0c2d9a7e.webm",
 "source_id": "phrase_1", "schema": "production", "recorded_by": "speaker_1",
 "duration": 3.42, "prompt": "\"Oh, it's you.\" You open the door ..."}
```

`recorded_by` is a pseudonym (`speaker_1`, `speaker_2`, ...) unless you pass
`--names`. The rating task reads that file and plays the clip:

```yaml
annotation_task_name: "Rate the productions"
task_dir: .
output_annotation_dir: annotation_output
media_directory: media
data_files:
  - recordings.jsonl
item_properties:
  id_key: id
  text_key: prompt
instance_display:
  fields:
    - key: prompt
      type: text
    - key: audio
      type: audio
annotation_schemes:
  - annotation_type: likert
    name: fit
    description: "How well does the way it is said fit the situation?"
    size: 5
    min_label: Not at all
    max_label: Perfectly
```

Run the export again after more people have recorded; it rewrites the data
file and copies any new clips.

## Troubleshooting

**"Recording needs access to a microphone"**: the browser blocked the
microphone, or the page is not on `https` or `localhost`. Allow the microphone
in the address bar's site settings and press Record again.

**"The recording could not be saved"**: the upload failed. The server refuses
a take larger than 25 MB, longer than `max_seconds` or shorter than
`min_seconds`, whose bytes are not the audio format it was sent as, or for an
item the study does not have. With `allow_rerecord: false` it also refuses a
second take for the same item.

**The export finds no recordings**: run it with the same config the study
used, from the same directory. `output_annotation_dir` then points at the
study's output.

## Related

- [Audio Annotation](audio_annotation.md): segment and label existing audio
- [Listening Tests](listening_tests.md): MUSHRA and P.808 ratings of audio clips
- [Think-Aloud Mode](../../advanced/think_aloud.md): spoken rationales alongside other answers
