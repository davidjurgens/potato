# Web session replays

`web_replay` replays a recorded browsing session and lets the annotator mark
stretches of it, and single moments, with labels. Typical uses are coding
usability sessions (where a participant hesitated, made an error or
recovered), reviewing a web agent's run step by step, and triaging support
sessions.

Recordings are in the format of [rrweb](https://www.rrweb.io/), the
open-source recorder used by many session-replay tools. They are played
with rrweb-player 2.4.1 (MIT licence), which ships with Potato under
`potato/static/vendor/` and loads only on pages that have this scheme.

## How the recorded page is kept apart

A recording is a copy of someone else's page. The replay is set up so that
it cannot act on the annotation page or contact the recorded site:

- rrweb rebuilds the page in an iframe sandboxed to `allow-same-origin`. The
  recorded page's scripts are not run, and it cannot submit forms, open
  windows or navigate the annotation page.
- The player runs in a frame of its own, `/web_replay/frame`, which is
  served with a Content-Security-Policy that allows nothing from other
  hosts. rrweb's iframe inherits that policy, so the recording's images,
  stylesheets and fonts are not fetched from the recorded site. A recording
  whose styles were captured inline, as rrweb does by default, still looks
  right; images that were not captured show as empty boxes.
- The annotation page gives the frame the recording and hears back the
  playback time, by messages that each side checks come from the other on
  this server.

Set `external_resources: true` to let the replay load images, stylesheets
and fonts from other `https:` hosts. The annotator's browser then fetches
whatever `https:` addresses the recording names, and whoever made the
recording chose those addresses, so a recording can carry a tracking pixel
that logs each annotator's visit. Use it only with recordings you trust.
Scripts stay blocked either way.

## Item format

Each item holds the rrweb events of one session, as a list, a JSON string of
one, or an object with an `events` list:

```json
{
  "id": "signup-error",
  "task": "Sign up for a library card.",
  "events": [
    {"type": 4, "data": {"href": "https://library.example/form.html", "width": 800, "height": 600}, "timestamp": 1734912000000},
    {"type": 2, "data": {"node": {"type": 0, "childNodes": []}}, "timestamp": 1734912000005}
  ]
}
```

A recording needs a full snapshot (type 2), which is the page itself, and
should have a meta event (type 4) with the page size; rrweb's `record()`
writes both at the start. Without a full snapshot the page treats the item as
having no recording. When the server starts, it logs a warning for each item
whose recording lacks either event or has timestamps that go backwards, and
when no item has a recording in `events_field`.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: web_replay
    name: moments
    description: "Mark where the user had trouble."
    events_field: events
    segment_labels:
      - {name: hesitation, color: "#f28e2b"}
      - {name: error, color: "#e15759"}
      - recovery
```

| Key | Default | Meaning |
|---|---|---|
| `segment_labels` | required | Labels for segments and moments: names, or `{name, color}` entries with a hex colour |
| `events_field` | `events` | The item field that holds the recording |
| `external_resources` | `false` | Lets the replay load images, styles and fonts from other hosts (see above) |
| `height` | `520` | Height of the replay frame in pixels, 200 to 2000 |
| `instructions` | none | A line of text above the replay |

## Annotating

- **Play the session** with the player's own controls (play and pause,
  speed, and its timeline), or with the **Play**/**Pause** button beside the
  labels.
- **Jump** by clicking the bar under the player, which shows the marked
  segments in their labels' colours and a line at the current time. The bar
  is also a slider: focus it with Tab, then the arrow keys move a second,
  Page Up and Page Down five seconds, and Home and End go to the ends.
- **Pick a label** from the row of buttons. The first label is picked when
  the page opens.
- **Mark a stretch:** press **Start segment** at its start and **End
  segment** at its end. **Cancel** drops a started segment.
- **Mark a moment:** press **Mark moment**.
- **Change, replay or delete** a mark in the list under the controls: each
  has a label menu, **Play from here** and **Delete**.

Everything works from the keyboard. The player's own controls are a mouse
convenience; the slider and the Play button cover them. Times are kept
within the recording's length.

## Stored answer

```json
{
  "segments": [
    {"id": "seg-1", "start_ms": 1830, "end_ms": 4410, "label": "error"},
    {"id": "seg-2", "start_ms": 5120, "end_ms": 5120, "label": "recovery"}
  ],
  "next_id": 3
}
```

Times are milliseconds from the first event. A moment has `start_ms` equal
to `end_ms`. Segment numbers are not reused for the item after a segment is
deleted, so an id in an export always names one segment.

An item counts as annotated when it has at least one labelled segment or
moment. An item whose recording cannot be replayed is stored with
`"unreadable": "no_recording"` and also counts, so a broken recording does not
block a required question. Once the recording is fixed, the next visit drops
the reason.

## Recording sessions

In the page to be recorded, after loading rrweb:

```js
const events = [];
rrweb.record({emit: (e) => events.push(e)});
```

Send `events` to your server when the session ends, and store it in the item
field. rrweb masks password fields by default. Its `maskAllInputs` and
`blockClass` options hide other inputs and elements. Decide what to mask
before recording real users.

## Example

```bash
python potato/flask_server.py start examples/advanced/web-replay/config.yaml -p 8000
```

The example has two recordings of a made-up library card form, one where the
user forgets to choose a branch and one where they don't.

## Troubleshooting

- **"This item has no recording that can be replayed."** The field is
  missing, is not a list of events, or lacks a meta event or full snapshot.
  The server's start-up log names the item.
- **The replay shows empty boxes where images were.** The images were not
  captured into the recording, and the frame does not fetch them. Record
  with rrweb's `inlineImages: true`, or set `external_resources: true`.

## Related documentation

- [Agent traces](../../agent-evaluation/agent_traces.md): annotate web agent
  runs step by step
- [Video annotation](video_annotation.md): the same kind of time-range
  labelling on video
- [Schemas and templates](../schemas_and_templates.md): all annotation types
