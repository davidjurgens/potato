# Tap-Along

The `tap_along` scheme records taps in time with audio as it plays. The
annotator presses Play and taps a key, or a button on a touch screen, along
with the music. Each tap is stored with its time in the audio. Beat and
downbeat tapping studies use it, with a separate key for each kind of tap.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: tap_along
    name: beats
    description: "Tap the space bar on every beat, and d on the first beat of each bar"
    source_field: audio
    tap_types:
      - name: beat
        key: space
      - name: downbeat
        key: d
    min_taps: 4
```

| Option | Default | Description |
|---|---|---|
| `source_field` | `audio` | Item field holding the audio URL: an `http`/`https` URL, a path rooted at `/`, or a file name under `media_directory` |
| `tap_types` | one type, `tap`, on the space bar | The kinds of tap, each `{name, key}`. A key is one character, `space` or `enter`, and each type needs its own key |
| `min_taps` | `0` | Taps needed before the scheme counts as answered. With `0`, one tap is still needed: a clip played with no taps is unanswered |
| `allow_restart` | `true` | Whether the **Start over** button, which clears the taps, is shown |

## Tapping

1. Press **Play and tap**. The clip plays from the start.
2. Press a tap type's key, or press its button, in time with the audio. A tap
   is taken when the key goes down; holding the key does not repeat it. Keys
   pressed while nothing plays are not taps.
3. When the clip ends (or **Stop** is pressed), the taps are saved and drawn
   on a strip under the buttons, one row per tap type.

**Play again** adds taps to the same list, for protocols where the listener
taps along again on a second hearing. The list is kept in time order, so a
second hearing's taps fall between the first's. **Start over** clears them.

While a clip plays, the tap keys reach only this scheme. The page's own
keyboard shortcuts and the space bar's scrolling do not see them.

## What is stored

```json
{"beats": {"taps": "{\"taps\": [{\"t\": 0.512, \"type\": \"downbeat\"}, {\"t\": 1.004, \"type\": \"beat\"}], \"duration\": 6.0, \"plays\": 1}"}}
```

`t` is the audio's playback position in seconds when the key went down,
`duration` the clip's length and `plays` how many times the clip was
started. The server refuses a saved answer with a tap type the scheme does
not have, a negative time, a tap after the end of the clip, or fewer than
`min_taps` taps.

Taps are timed against the audio element's position. Browsers report it to
the millisecond but update it in steps of a few milliseconds that depend on
the browser and the audio output. Output latency (Bluetooth
headphones in particular) also delays what the listener hears. For timing
studies, ask annotators to use wired headphones and measure the offset with a
calibration clip.

## Example

```bash
python potato/flask_server.py start examples/audio/tap-along/config.yaml -p 8000
```

## Related

- [Recording Audio](record_audio.md): record a spoken clip per item
- [Listening Tests](listening_tests.md): MUSHRA and P.808 ratings of audio clips
- [Audio Annotation](audio_annotation.md): segment and label existing audio
