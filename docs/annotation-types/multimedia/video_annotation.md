# Video Annotation

The `video_annotation` schema lets annotators mark temporal segments, classify individual frames, and attach notes to keyframes.

> **New in v2.0**: Video annotation with frame-level precision, timeline visualization, and keyboard-driven workflow.

## Overview

The schema covers:

- **Temporal Segment Marking**: Mark start and end points to create labeled segments
- **Frame-by-Frame Navigation**: Step through video frame by frame for precise annotations
- **Frame Classification**: Classify individual frames with labels
- **Keyframe Annotation**: Mark important keyframes with notes
- **Timeline Visualization**: Visual representation of annotations using Peaks.js
- **Keyboard Shortcuts**: Efficient annotation workflow with keyboard controls

![Video Annotation Interface](../../img/screenshots/video_annotation_full.png)
*The video annotation interface showing the video player, toolbar, timeline, and annotation list*

## Quick Start

### Example Configuration

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: video_segments
    description: "Watch the video and mark segments for different content types."
    mode: segment
    labels:
      - name: intro
        color: "#4ECDC4"
        key_value: "1"
      - name: main_content
        color: "#FF6B6B"
        key_value: "2"
      - name: outro
        color: "#95A5A6"
        key_value: "3"
    min_segments: 1
    timeline_height: 70
    playback_rate_control: true
    frame_stepping: true
    show_timecode: true
    video_fps: 30
```

### Sample Data Format

```json
[
    {
        "id": "video_001",
        "video_url": "https://example.com/video.mp4",
        "title": "Sample Video",
        "description": "A sample video for annotation"
    }
]
```

The video can also be a local file. Put it in the task's `media_directory`
(`media/` by default) and give its name relative to that directory, such as
`"video_url": "clip.mp4"` or `"clips/clip.mp4"`. Potato serves it at
`/media/clip.mp4`; writing `/media/clip.mp4` yourself works as well. The name
can be in `source_field` or the item text. `audio_annotation` and
`image_annotation` read local files the same way, and `spectrogram_annotation`
and `tiered_annotation` do when the name is in `source_field`.

### Running the Example

```bash
python potato/flask_server.py start examples/video/video-frame-annotation/config.yaml -p 8000
```

Then open http://localhost:8000 in your browser.

## Configuration Options

### Required Fields

| Field | Type | Description |
|-------|------|-------------|
| `name` | string | Unique identifier for the annotation scheme |
| `description` | string | Description displayed to annotators |
| `labels` | array | List of labels for segments/frames/keyframes |

### Optional Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `mode` | string | `"segment"` | Annotation mode (see Annotation Modes) |
| `min_segments` | integer | `0` | Fewest segments the annotator must mark. Blocks Next until they have, and says how many are still missing. Needs `label_requirement.required: true` to take effect. |
| `max_segments` | integer | `null` | Maximum allowed segments (null = unlimited) |
| `segment_schemes` | list | `[]` | Per-segment annotation schemes (see [Per-segment questions](#per-segment-questions)). Read in `segment` and `combined` mode. |
| `point_marks` | boolean | `false` | Frame classifications and keyframes are placed by clicking the video, and store where on the picture they apply. `frame`, `keyframe` and `combined` mode. See [Points on frames](#points-on-frames) |
| `point_fade_frames` | integer | `5` | Frames before and after its own on which a point stays drawn, fading out |
| `speech_activity_key` | string | none | Item field holding `[[start, end], ...]` speech regions in seconds, drawn as shaded bands on the timeline. `segment` and `combined` mode. See [Audio description](#audio-description) |
| `description_fit` | mapping | none | Compares how long a segment's description takes to say with how long the segment lasts. See [Audio description](#audio-description) |
| `relations` | list | none | Predicates between two tracks over a frame range, for scene graphs. `tracking` and `combined` mode. See [Relations between tracks](#relations-between-tracks) |
| `timeline_height` | integer | `70` | Height of timeline in pixels |
| `overview_height` | integer | `40` | Height of overview bar in pixels |
| `zoom_enabled` | boolean | `true` | Enable timeline zoom controls |
| `playback_rate_control` | boolean | `true` | Show playback speed selector |
| `frame_stepping` | boolean | `true` | Enable frame-by-frame navigation |
| `show_timecode` | boolean | `true` | Display frame number and timecode |
| `video_fps` | number | `30` | Video frames per second for frame calculations |

### Label Configuration

Labels can be defined as simple strings or detailed objects:

```yaml
# Simple labels (colors auto-assigned)
labels:
  - intro
  - content
  - outro

# Detailed labels
labels:
  - name: intro
    color: "#4ECDC4"
    key_value: "1"  # Keyboard shortcut
  - name: content
    color: "#FF6B6B"
    key_value: "2"
```

## Annotation Modes

### Segment Mode (`segment`)

The default mode for marking temporal segments in the video.

- Use `[` to mark segment start
- Use `]` to mark segment end
- Use `Enter` to create the segment
- Select a label before creating the segment

### Frame Mode (`frame`)

For classifying individual frames.

- Use `,` and `.` to step through frames
- Use `C` or the "Classify Frame" button to classify the current frame
- Select a label before classifying
- With `point_marks: true`, click the video instead: each click puts a labelled
  point on the current frame (see [Points on frames](#points-on-frames))

### Keyframe Mode (`keyframe`)

For marking important moments in the video.

- Use `K` to mark the current position as a keyframe
- Keyframes can have labels and optional notes
- With `point_marks: true`, a click on the video marks the keyframe and records
  the point clicked

### Tracking Mode (`tracking`)

For object tracking across video frames with keyframe-based bounding box annotation.

**Features:**
- Canvas overlay for drawing directly on the video
- Track multiple objects across frames with color-coded labels
- **Boxes and polygons** both interpolate between keyframes; masks are held
- Keyframe-based workflow: annotate key positions and let the system fill in

**Tracking-Specific Options:**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `tracking_options.interpolation` | string | `"linear"` | How a new track fills frames between keyframes: `linear`, `cubic` (Catmull-Rom) or `constant` (hold the last keyframe) |
| `tracking_options.auto_advance_frames` | integer | `0` | Frames to step forward after you draw a box, so the next keyframe is one drag away. `0` stays on the frame |
| `tracking_options.tools` | list | `[bbox]` | What a track can be: `bbox`, `point`, or both. With both, a Box / Point switch appears beside **+ Track**. See [Point tracks](#point-tracks) |
| `attributes` | list | none | Typed fields for each track (occlusion, ...), edited in a panel under the track list; `per_keyframe: true` lets one change along the track. See [Per-Object Attributes](object_attributes.md) |

**Model-assisted tracking**

Draw the object once, press **Track forward**, and SAM 2 follows it through the
frames that follow. Each result arrives as a keyframe you can scrub through and
correct.

```bash
potato download-models sam2_video_tiny   # 181 MB, once per install
```

The model keeps a memory of what the object looked like on earlier frames and
conditions each new frame on it, so it can lose an object behind an occluder and
pick it up again on the other side. It also decides for itself when the object
is hidden, and hands back an empty frame when it is. That is the answer you want
while correcting: a guessed mask on an occluded frame is work to undo.

Measured on a moving object against known ground truth: per-frame IoU of 0.974
to 0.979 across the sequence, with no decay from the first frame to the last.
Roughly 1.3 seconds per frame on a CPU; considerably faster on a GPU.

Segmentation and text prompting run in the browser; this one runs on the
server. You pay the cost once per frame instead of once per prompt, the model is
five graphs, and the video file is already sitting on the server. A hundred
frames in the browser would be minutes of a frozen tab. A run is capped at 120
frames by default, and says so when it stops early.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `propagation.max_frames` | integer | `120` | Upper bound on one request |

**Interpolation Methods:**
- `linear` - Linear interpolation between keyframes (smooth movement)
- `cubic` - Cubic/smooth interpolation (natural motion curves)
- `constant` - Constant/hold interpolation (box stays in place until next keyframe)

**Shape kinds**

A track is not always a box.

| Kind | Between keyframes |
|---|---|
| Box | Interpolated, by the method above |
| Polygon | Interpolated by **arc-length resampling** (see below) |
| Mask | **Held** from the nearest keyframe, and marked as held |
| Point | Moves in a straight line (`cubic` is treated as `linear`; `constant` holds). See [Point tracks](#point-tracks) |

Polygon tracks cannot simply interpolate vertex-to-vertex. Two outlines of the
same object rarely have the same vertex count, and even when they do, an
annotator who starts tracing at the nose on one frame and the tail on the next
produces two correct outlines whose vertices correspond to nothing —
interpolating them pairwise turns the shape inside out halfway between
keyframes. Potato resamples both outlines to equal fractions of their perimeter
and rotates the second to the offset that best matches the first, so differing
vertex counts and start points both work.

Masks are **not** blended. Averaging two rasters produces a shape that is
neither — ghost regions where the object was and where it will be, with holes
between. Potato holds the nearest keyframe and draws a hollow circle marker on
held frames, so an annotator can always tell a frame somebody drew from a frame
nobody did.

**Tracking Workflow:**
1. Press `t` (or click **+ Track**) to create a new object track
2. Draw a shape on the video at the current frame
3. Advance to another frame using frame stepping (`,` and `.`)
4. Draw the same object again
5. The system interpolates between the keyframes
6. Scrub with `<` and `>` to jump between this track's keyframes
7. Press `Ctrl/Cmd+K` on any interpolated frame to pin it as a real keyframe

**Tracking keyboard shortcuts**

| Key | Action |
|---|---|
| `t` | New track |
| `,` / `.` | Step one frame back / forward |
| `<` / `>` (Shift+`,` / Shift+`.`) | Previous / next **keyframe** of the active track |
| `Ctrl/Cmd+K` | Pin the current interpolated shape as a keyframe |
| `Delete` / `Backspace` | Delete the selected keyframe |
| `Escape` | Deselect |

`,` and `.` step frames; the shifted pair jumps keyframes. This mirrors video
editors, where `,`/`.` are frames and `<`/`>` are markers — and it keeps the two
handlers from firing on the same press.

**Example Configuration:**

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: object_tracking
    description: "Track objects across video frames"
    source_field: video_url
    mode: tracking
    labels:
      - name: person
        color: "#FF6B6B"
      - name: vehicle
        color: "#4ECDC4"
      - name: object
        color: "#45B7D1"
    tracking_options:
      interpolation: linear
      auto_advance_frames: 5
    video_fps: 30
    show_timecode: true
    frame_stepping: true
```

**Tracking Keyboard Shortcuts:**

| Key | Action |
|-----|--------|
| `T` | Create new track |
| `,` | Step back one frame |
| `.` | Step forward one frame |
| `Delete` | Delete selected keyframe |

**Tracking Output Format:**

```json
{
    "tracks": {
        "track_1": {
            "id": "track_1",
            "label": "person",
            "color": "#FF6B6B",
            "interpolation": "linear",
            "startFrame": 0,
            "endFrame": 150,
            "attributes": {"occluded": "partial"},
            "keyframes": {
                "0": {
                    "frame": 0,
                    "time": 0.0,
                    "bbox": {"x": 100, "y": 50, "width": 80, "height": 160},
                    "bboxNorm": {"x": 0.15, "y": 0.12, "width": 0.13, "height": 0.4}
                },
                "30": {
                    "frame": 30,
                    "time": 1.0,
                    "bbox": {"x": 150, "y": 60, "width": 85, "height": 165},
                    "bboxNorm": {"x": 0.23, "y": 0.15, "width": 0.13, "height": 0.41}
                }
            }
        }
    }
}
```

`bbox` is in the overlay's pixels, which depend on the annotator's window size.
`bboxNorm` is the same box as fractions of the video picture (0 to 1), which is
what agreement compares and what an export should read. Tracks are saved as
they change, with the rest of the scheme's answer.

**Agreement on tracks.** With two or more annotators on a video, the
agreement report gives tracks an `identity` group: `mota`, `idf1`,
`id_switches`, and `hota` with its `deta` and `assa` parts, computed between
each pair of annotators with boxes matched at IoU 0.5 on every frame of each
track (HOTA averages over IoU thresholds from 0.05 to 0.95 instead). They catch what box overlap cannot: two
annotators who box the same cars but swap two of them halfway through. The
measures are explained under
[point-cloud sequences](../spatial/point_cloud.md#sequences), which get the
same group.

Only one video scheme per page can use `tracking` or `combined` mode. The
tracker's keyboard shortcuts act on the whole page, so a second tracker would
receive every track you create; the config is refused at startup. Put a second
tracking task in its own phase, or use one scheme with several labels.

**Getting tracks out.** The `mot` export writes each video as a
MOTChallenge sequence named after its item: a `gt/gt.txt` row on every frame
from a track's first keyframe to its last (frames numbered from 1), with the
boxes between keyframes interpolated, and a `seqinfo.ini`. MOT boxes are in
pixels, so the export needs the video's size: pass
`--option width=1920 --option height=1080`, give the items `width` and
`height` fields, or install ffprobe so the export can read it from a local
file. A video whose size is unknown is skipped and named in a warning. A track
with `constant` interpolation holds each box until the next keyframe; `cubic`
tracks are written with linear interpolation, with a warning.

Rows are numbered in the video file's own frames. The annotation page counts
frames at the scheme's `video_fps` (30 when unset), which may not be the file's
rate, so each row is placed from the keyframe's stored `time` at the file's rate,
and that rate is written to `seqinfo.ini`. The rate comes from
`--option fps=25`, an `fps` field on the item, or ffprobe. Without any of those
the scheme's `video_fps` is used, and if that is unset too the export warns that
it assumed 30 fps. The `cvat`
export reads `image_annotation` schemes only and does not write video tracks.

```bash
python -m potato.export --config config.yaml --format mot --output ./mot \
    --option width=1280 --option height=720
```

MOT has no attribute columns except `visibility` and the `ignore` flag (`conf`
0), which are read from attributes of those names. All attributes reach the
`jsonl`, `csv` and `parquet` exports, and each annotator's `user_state.json`,
as part of the scheme's answer: a JSON string under `_data` with the structure
shown above. In `jsonl` that is
`labels.<scheme>._data`; in `csv` and `parquet` it is the column
`<scheme>._data`. Parse the string and read `tracks.<id>.attributes` and
`tracks.<id>.keyframes.<frame>.bboxNorm`:

```python
import json
for line in open("export/annotations.jsonl"):
    row = json.loads(line)
    answer = json.loads(row["labels"]["object_tracking"]["_data"])
    for track in answer["tracks"].values():
        print(row["instance_id"], track["label"], track["attributes"],
              [kf["bboxNorm"] for kf in track["keyframes"].values()])
```

### Relations between tracks

A scene graph records which object acts on which, and when. For example, a
grasper retracts the gallbladder from frame 120 to frame 310. Declare the
relations on a tracking scheme.

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: scene
    description: Track each tool and structure, then relate them
    mode: tracking
    labels: [grasper, hook, gallbladder, cystic_duct]
    relations:
      - name: retracts
        subject_labels: [grasper]          # omit to allow any track
        object_labels: [gallbladder]
      - name: dissects
        subject_labels: [hook]
```

A **Relations between tracks** panel appears under the video. Choose the
subject track, the relation and the object track; the track lists offer only
tracks whose label the relation allows, named by label and place (`grasper 1`,
`grasper 2`). The frame range starts and ends at the current frame; **Now**
sets either end to the frame on screen. **Add relation** adds it to the list,
where a click on a relation jumps to its first frame and × removes it.

Each relation is stored in the scheme's answer next to the tracks:

```json
{"tracks": {"track_k3_1": {"label": "grasper", "...": "..."}, "track_k3_2": {"label": "gallbladder", "...": "..."}},
 "relations": [{"id": "rel_9a_1", "subject": "track_k3_1", "predicate": "retracts",
                "object": "track_k3_2", "start_frame": 120, "end_frame": 310}]}
```

The server refuses a relation that names a relation the scheme does not
declare, a track the answer does not have, the same track on both sides, a
track whose label the relation does not allow, or a start frame after its end
frame. Deleting a track deletes the relations that name it.

#### Exporting relations

The `scene_graph` export writes the relations of every scheme that declares
them:

```bash
python -m potato.export --config config.yaml --format scene_graph --output ./graphs
```

- `scene_graphs.json` has one entry per item, annotator and scheme, with the
  tracks a relation names as `objects` (`id`, `label`, `start_frame`,
  `end_frame`) and the `relations`, each with its subject's and object's
  label.
- `relations.csv` has one row per relation. A text cell that a spreadsheet
  would run as a formula (starting with `=`, `+`, `-` or `@`) is written with
  a leading apostrophe.
- `--option per_frame=true` also writes `scene_graph_frames.jsonl`, one line
  per frame on which a relation holds, listing the relations in force on that
  frame as `[subject, predicate, object]` triples.

Track ids belong to each annotator, so the same grasper has a different id
under each annotator. The MOT and other track formats carry the boxes and
leave the relations out.

#### Agreement on relations

The agreement report (`/admin/iaa`) scores relations under the scheme's
`relations` entry. Each annotator's tracks are first matched to the others'
by position over time (temporal overlap times box IoU, at 0.5), so a relation
compares the objects rather than the ids. Two annotators' relations then
match when the subject, relation and object match and their frame ranges
overlap by a temporal IoU of at least 0.5.

| Measure | What it is |
|---|---|
| `relation_f1` | Mean over annotator pairs of 2 × matched relations / both annotators' relations |
| `relation_f1_ignoring_time` | The same with any frame ranges matching. A gap between the two is disagreement about when, not about what |
| `mean_matched_temporal_iou` | Mean frame-range overlap of the relations matched ignoring time |
| `per_predicate` | `relation_f1` for each relation name |

A relation on a track no other annotator drew can only count as unmatched.
Tracks without normalized boxes cannot be matched, and are counted in
`n_tracks_unmatchable`.

### Combined Mode (`combined`)

Enables all annotation types in one interface.

- Segment, frame, and keyframe controls all available
- Useful when a video needs both segment and frame-level labels

#### Per-segment questions

In `segment` and `combined` mode, `segment_schemes` asks the annotator a set of
questions about each segment. The annotator marks a segment, selects it, and answers the
questions in the panel that opens for it:

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: scene_review
    description: "Mark each scene and describe it"
    mode: combined
    labels:
      - name: scene
    segment_schemes:
      - annotation_type: radio
        name: setting
        description: "Where does this scene take place?"
        labels: ["indoor", "outdoor", "unclear"]
      - annotation_type: multiselect
        name: content
        description: "What appears in this scene?"
        labels: ["people", "text on screen", "animals"]
```

`segment_schemes` is read in `segment` and `combined` mode. In `frame`,
`keyframe` and `tracking` mode there are no segments, so no questions appear.

Each entry is an ordinary annotation scheme, rendered by the same generator as
a top-level one, so any annotation type works inside a segment. Media types
(`audio_annotation`, `video_annotation`, `tiered_annotation`) are refused,
since a segment cannot hold its own timeline. Answers are stored on the
segment, keyed by the sub-scheme's `name`:

```json
{"segments": [
  {"id": "segment_1", "start_time": 0.0, "end_time": 10.5, "label": "scene",
   "annotations": {"setting": "indoor", "content": ["people"]}}
]}
```

As with [audio segment questions](audio_annotation.md), keybindings are not
bound to segment fields, and `label_requirement` is not enforced on a
sub-scheme. Use `min_segments` to require segments.

## Points on frames

Some tasks need to say where on a frame something is, as well as when. A
deepfake reviewer clicks the blur at the jawline on frame 212; a gaze study
marks what a speaker looks at. `point_marks: true` adds that to frame and
keyframe annotation.

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: artifacts
    description: "Click each visible manipulation artifact"
    mode: frame
    point_marks: true
    point_fade_frames: 5
    labels:
      - name: blur
        color: "#FF6B6B"
      - name: warping
        color: "#4ECDC4"
```

**Marking points**

- In `frame` mode, pick a label and click the video. The point goes on the
  current frame with that label. A frame can hold several points.
- In `keyframe` mode the same click marks a keyframe at that spot.
- In `combined` mode a click on the video draws a track, so press `C` (frame
  point) or `K` (keyframe point), or use the toolbar button, and then click.
  `Escape` cancels.
- `C` and `K` never make a mark without a click when `point_marks` is on.
- Click a point to select it, and press `Delete` to remove it. Its row in the
  annotation list is selected too.
- A point is drawn filled on its own frame. On the `point_fade_frames` frames
  either side it is drawn hollow and fades out, so you can see what you marked
  while you step through the clip.
- Each point also gets a marker on the timeline, as frame classifications
  already do.

Clicks on the black bars beside a letterboxed picture are ignored.

**Stored values.** Each point is stored as `x` and `y`, fractions of the video
picture from its top-left corner (the same convention as the image `landmark`
tool), so the window size does not change them. In `frame` mode there is one
entry per point in `frame_annotations`, keyed by the point's own id. In
`keyframe` mode each keyframe gets `x` and `y`:

```json
{
  "frame_annotations": {
    "frame_212_k3x9q1_4": {"id": "frame_212_k3x9q1_4", "frame": 212,
                           "time": 7.07, "label": "blur", "x": 0.41, "y": 0.63}
  },
  "keyframes": [
    {"id": "keyframe_k3x9q1_5", "frame": 230, "time": 7.67, "label": "warping",
     "x": 0.52, "y": 0.31}
  ]
}
```

Without `point_marks`, `frame_annotations` stays keyed by frame number with
one label per frame, as before.

### Point tracks

To follow a point across frames, use a track. Add `point` to
`tracking_options.tools`:

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: gaze
    description: "Follow the gaze target"
    mode: tracking
    labels:
      - name: target
        color: "#45B7D1"
    tracking_options:
      tools: [bbox, point]
      interpolation: linear
```

With both tools a Box / Point switch appears next to **+ Track**. With
`tools: [point]` every track is a point track. Create a track, click the
object, step forward and click it again. Between keyframes the point moves in
a straight line and is drawn hollow; keyframes are drawn filled. Drag a
keyframe point to move it, or click near an interpolated point to pin a
keyframe there. A track holds one kind of shape: a box track refuses points
and a point track refuses boxes, with a message under the toolbar. **Track
forward** (SAM 2) starts from a box, so it does not apply to point tracks.

A point keyframe is stored as fractions of the picture, with no pixel box:

```json
{"frame": 30, "time": 1.0, "type": "point", "xNorm": 0.44, "yNorm": 0.27}
```

### Rotated boxes

For objects seen from above, such as ships, planes and vehicles in drone or
satellite footage, an upright box covers a lot of background. Add
`rotated_bbox` to `tracking_options.tools`:

```yaml
    tracking_options:
      tools: [rotated_bbox]        # or [bbox, rotated_bbox] for a Box / Rotated box switch
```

Draw a box as usual; it starts upright. Select a keyframe to see its handles:
the square ones resize it along its own sides, keeping the opposite side in
place, and the round one above its top edge turns it (hold Shift to turn in
15-degree steps). **Q** and **E** turn the selected box 5 degrees left and
right, or 1 degree with Shift. Between keyframes the angle turns the short way
round, so a box at 350 degrees and one at 10 degrees meet at 0. A track holds
one kind of box: an upright-box track refuses rotated boxes and the other way
round.

A rotated keyframe stores its angle, in degrees clockwise about the box
centre, and the picture's aspect ratio (width over height) beside the usual
fractions, so the corners can be rebuilt in pixels:

```json
{"frame": 30, "type": "rotated_bbox",
 "bboxNorm": {"x": 0.41, "y": 0.22, "width": 0.18, "height": 0.07,
              "angle": 32.5, "aspect": 1.778}}
```

Agreement compares rotated boxes as polygons. The `dota` export writes each
frame's turned corners (`labelTxt/<video>/<frame>.txt`) and `yolo_obb_video`
writes YOLO-OBB labels per frame; `mot` has no angle, so it writes the upright
box enclosing each rotated box and says how many it changed. All three need
the video's pixel size, from the item's `width` and `height`, the export's
`--option width=... --option height=...`, or ffprobe. `yolo_obb_video` writes
labels only: extract each frame's picture to `images/<video>/<frame>.jpg`
before training. YOLO-OBB corners past the frame edge are clamped to it, with
a warning; DOTA keeps them as they are, negative or not.

### Exporting points

The `video_points` export writes every frame point, keyframe point and
point-track keyframe:

```bash
python -m potato.export --config config.yaml --format video_points --output ./points
```

`video_points.json` and `video_points.csv` have one row per point with
`instance_id`, `user_id`, `schema`, `source` (`frame`, `keyframe` or `track`),
`mark_id`, `frame`, `time`, `x`, `y`, `label`, `keyframe` and `media`. Add
`--option interpolate=true` to get a track row on every frame between its
first and last keyframe, worked out as the page draws it, with `keyframe`
false on those rows.

MOT holds boxes only. The `mot` export leaves points out and says how many it
left out.

### Agreement on points

A point has no area, so overlap measures do not apply. The agreement report
gives a video scheme with points a `points` group, with `marks` and `tracks`
parts, each giving the **distance** between paired points in fractions of the
picture: `mean_pairwise_distance`, `median_pairwise_distance`,
`n_pairs_compared`, and `n_unmatched` for points nobody else marked. 0 means
the same spot. Two marks can pair when they have the same label and lie
within `point_fade_frames` frames of each other (`tolerance_frames` in the
report). Two point tracks can pair when they have the same label and their
frame spans overlap, and their distance is the mean over the shared frames.
Pairs are chosen to give the least total distance.

### Predictions

A `predictions_file` can suggest points. For a point track, give keyframes as
`{"frame": 30, "type": "point", "xNorm": 0.44, "yNorm": 0.27}`. For a scheme
with `point_marks`, give `frame_annotations` and `keyframes` as lists of
`{"frame": 212, "x": 0.41, "y": 0.63, "label": "blur"}`. A point off the
picture (outside 0 to 1), with a label the scheme does not have, or of a kind
the mode does not make, is left out with a warning, and so is a track that
mixes boxes and points.

## Audio description

Audio description is written into the gaps between dialogue, and each
description has to be short enough to say in its gap. Two options help with
both, in `segment` and `combined` mode.

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: description
    description: "Describe what happens in each gap"
    mode: segment
    labels:
      - name: AD
    label_requirement:
      required: true
    speech_activity_key: speech_activity
    segment_schemes:
      - annotation_type: text
        name: text
        description: "Description"
    description_fit:
      scheme: text
      words_per_second: 2.5
      block_on_overflow: true
```

**The speech lane.** `speech_activity_key` names an item field holding the
speech regions as `[[start, end], ...]` in seconds (`{"start", "end"}` objects
work too). They are drawn as grey bands on the timeline, which cannot be
selected or moved. Double-click a gap between bands to make a segment that
fills it; the segment is selected so you can write the description straight
away. A double-click on a band does nothing. An item without the field gets a
note under the timeline. The lane needs the timeline, which needs an audio
track the browser can decode.

To fill the field, run `potato transcripts vad` over the data file (see
[Finding speech](transcript_formats.md#finding-speech-potato-transcripts-vad)):

```bash
potato transcripts vad data/films.json --media-dir ./media
```

**The fit check.** `description_fit.scheme` names a `text` question in
`segment_schemes`. The panel for the selected segment shows the word count,
how long that takes to say at `words_per_second` (2.5 by default, about 150
words a minute), and the segment's length, and marks it red when the text
does not fit. Each segment in the annotation list also gets a badge such as
`4.8/3.0 s (too long)`. By default this is a warning. With
`block_on_overflow: true`, Next is blocked until every description fits, and
the page says how many do not. Blocking needs `label_requirement: {required:
true}` on the scheme, as `min_segments` does, because the page checks only
required questions before Next; the config is refused without it.

Words are the runs of text between spaces. Chinese, Japanese, Thai, Lao,
Khmer and Burmese are written without spaces, so their letters are counted
instead: a Chinese or Japanese character as half a word and a Thai, Lao,
Khmer or Burmese letter as a third, which is roughly how long each takes to
say against English at the same pace. These are approximations. For a
project in one of these languages, check the estimate against a describer
reading aloud and adjust `words_per_second`.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `description_fit.scheme` | string | required | The `text` question in `segment_schemes` holding the description |
| `description_fit.words_per_second` | number | `2.5` | Speaking rate used for the estimate |
| `description_fit.block_on_overflow` | boolean | `false` | Block Next while a description is too long for its segment. Needs `label_requirement.required: true` |

## Showing and Hiding Classes

A timeline of stacked segments becomes unreadable in the same way a densely
boxed image does, so video shares the per-class show/hide used by
[image annotation](image_annotation.md#showing-and-hiding-classes). Each label
in the toolbar carries an eye toggle; hiding a class removes its segments from
the timeline and the annotation list.

- Hiding is **presentation only** — hidden segments are still saved and exported.
- The state persists per project and schema, so a class stays hidden as the
  annotator moves between items.

Nothing needs to be configured; the toggles appear automatically.

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Space` | Play/Pause video |
| `Left/Right` | Seek 5 seconds backward/forward |
| `,` | Previous frame (when frame_stepping enabled) |
| `.` | Next frame (when frame_stepping enabled) |
| `[` | Set segment start |
| `]` | Set segment end |
| `Enter` | Create segment |
| `K` | Mark keyframe (keyframe/combined mode) |
| `C` | Classify current frame (frame/combined mode). With `point_marks`, the next click on the video places the point |
| `Escape` | Cancel a frame or keyframe point that `C` or `K` started (combined mode) |
| `Delete` | Delete selected annotation |
| `+` | Zoom in on timeline |
| `-` | Zoom out on timeline |
| `0` | Fit timeline to view |
| `1-9` | Select label (if key_value defined) |

## Annotation Output Format

Annotations are saved in JSON format:

```json
{
    "video_metadata": {
        "duration": 120.5,
        "fps": 30,
        "width": 1920,
        "height": 1080
    },
    "segments": [
        {
            "id": "segment_1",
            "start_time": 0.0,
            "end_time": 10.5,
            "start_frame": 0,
            "end_frame": 315,
            "label": "intro"
        },
        {
            "id": "segment_2",
            "start_time": 10.5,
            "end_time": 95.0,
            "start_frame": 315,
            "end_frame": 2850,
            "label": "main_content"
        }
    ],
    "frame_annotations": {
        "450": {
            "frame": 450,
            "time": 15.0,
            "label": "scene_change"
        }
    },
    "keyframes": [
        {
            "id": "kf_1",
            "frame": 900,
            "time": 30.0,
            "label": "important_moment",
            "note": "Key dialogue"
        }
    ],
    "tracking": {}
}
```

## User Interface

![Video Annotation Panel](../../img/screenshots/video_annotation_annotation.png)
*Close-up of the annotation controls and timeline*

### Video Preview Panel

The top section displays the video with:
- Standard video controls (provided by browser)
- Frame number and timecode overlay (when `show_timecode: true`)
- Tracking canvas overlay (when in tracking mode)

### Toolbar

Below the video, the toolbar contains:
- **Playback controls**: Play/Pause, Stop buttons
- **Frame stepping**: Previous/Next frame buttons
- **Speed control**: Dropdown to select playback rate (0.1x to 2x)
- **Label selector**: Buttons to select the active label
- **Mode controls**: Mark Keyframe, Classify Frame buttons (based on mode)
- **Zoom controls**: Zoom In, Zoom Out, Fit buttons
- **Segment controls**: Set Start, Set End, Create Segment, Delete buttons
- **Annotation count**: Shows number of segments created

### Timeline

The timeline uses Peaks.js to display:
- Visual waveform of the video's audio track
- Colored segments representing annotations
- Current playback position
- Selection markers for segment start/end

Below the zoomed timeline is an **overview** bar showing the whole clip.

### Creating Segments by Dragging

In addition to the `[` / `]` / `+ Segment` buttons and keyboard shortcuts, you can
draw segments directly on the timeline:

- **Timeline (zoomed view)** — **right-click and drag** to draw a segment. If the
  drag reaches an edge, the view **auto-scrolls** so the segment can extend past the
  visible window in one gesture.
- **Overview** — **right-click and drag** to draw a coarse segment anywhere across
  the whole video, even outside the current zoom window.

**Left-click** still seeks the playhead, and Peaks' native drag/resize still edits
existing segment markers.

> **Note:** The timeline requires the video to have a decodable audio track for the
> waveform. If Peaks.js can't initialize, the player still works and segments can be
> created with the buttons/keyboard.

### Annotation List

A scrollable list showing all annotations:
- Color-coded by label
- Shows time range for segments
- Click to select/seek to annotation
- Delete button on each annotation

## Tips for Annotators

1. **Watch First**: Watch the video through once before annotating to understand the content
2. **Use Keyboard Shortcuts**: They're much faster than clicking buttons
3. **Select Label First**: Always select your label before marking segment boundaries
4. **Use Frame Stepping**: For precise boundaries, use `,` and `.` to find exact frames
5. **Slow Playback**: Use 0.5x or 0.25x speed for detailed annotation
6. **Timeline Navigation**: Click on the timeline to seek to specific positions
7. **Zoom In**: Use zoom for precise segment boundaries on longer videos

## Dependencies

The video annotation feature uses:
- **Peaks.js**: For timeline visualization (bundled with Potato)
- **HTML5 Video**: Standard browser video element

No additional server-side dependencies are required. The waveform for the timeline is generated from the video's audio track using the existing WaveformService (if audiowaveform is installed).

## Troubleshooting

### Video Not Loading

1. Check that the video URL is accessible
2. Ensure the video format is supported by the browser (MP4 with H.264 is most compatible)
3. Check browser console for CORS errors if loading from external URLs

### Timeline Not Showing

1. The timeline requires the video to be fully loaded
2. Waveform generation requires audiowaveform to be installed (falls back to basic timeline if not available)

### Frame Numbers Incorrect

1. Verify the `video_fps` setting matches your video's actual frame rate
2. Frame counts are estimates based on FPS and time position

### Segments Not Saving

1. Ensure you have at least `min_segments` segments created. With
   `label_requirement.required: true` the widget says how many are still
   missing ("1 of 2 segments marked") and blocks Next; without it, neither
   `min_segments` nor an unlabelled segment stops anyone.
2. Check browser console for any JavaScript errors
3. Verify the annotation scheme name matches expectations

## Common Use Cases

### 1. Video Content Classification

Segment videos into content types (intro, main content, ads, credits):

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: content_segments
    mode: segment
    labels:
      - name: intro
        color: "#4ECDC4"
      - name: main_content
        color: "#FF6B6B"
      - name: advertisement
        color: "#FFD93D"
      - name: credits
        color: "#95A5A6"
    min_segments: 2
```

### 2. Action Recognition / Event Detection

Mark specific events or actions in sports, surveillance, or activity videos:

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: actions
    mode: keyframe
    labels:
      - name: goal_scored
        key_value: "g"
      - name: foul
        key_value: "f"
      - name: substitution
        key_value: "s"
    show_timecode: true
    frame_stepping: true
```

### 3. Scene Change Detection

Mark frame-level scene transitions:

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: scenes
    mode: frame
    labels:
      - name: scene_change
        color: "#FF6B6B"
      - name: fade_transition
        color: "#4ECDC4"
      - name: cut_transition
        color: "#45B7D1"
    frame_stepping: true
    video_fps: 24
```

### 4. Interview/Dialogue Annotation

Segment speaker turns in interviews or conversations:

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: speakers
    mode: segment
    labels:
      - name: speaker_a
        color: "#4ECDC4"
        key_value: "a"
      - name: speaker_b
        color: "#FF6B6B"
        key_value: "b"
      - name: both_speaking
        color: "#9B59B6"
        key_value: "c"
    playback_rate_control: true
```

### 5. Object Tracking

Track objects moving through a video:

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: object_tracking
    description: "Track objects across video frames"
    source_field: video_url
    mode: tracking
    labels:
      - name: person
        color: "#FF6B6B"
      - name: animal
        color: "#4ECDC4"
      - name: vehicle
        color: "#45B7D1"
      - name: object
        color: "#96CEB4"
    tracking_options:
      interpolation: linear
      auto_advance_frames: 5
    video_fps: 30
    show_timecode: true
    frame_stepping: true
```

Run the example:

```bash
python potato/flask_server.py start examples/video/video-tracking/config.yaml -p 8000
```

## Comparison with Audio Annotation

| Feature | Video Annotation | Audio Annotation |
|---------|-----------------|------------------|
| Media Type | Video files (.mp4, .webm) | Audio files (.mp3, .wav) |
| Timeline | Peaks.js waveform | Peaks.js waveform |
| Frame Navigation | Yes (`,` and `.` keys) | N/A |
| Timecode Display | Frame + time | Time only |
| Segment Marking | `[` and `]` keys | `[` and `]` keys |
| Playback Control | 0.1x to 2x speed | 0.1x to 2x speed |

Both use Peaks.js for timeline visualization, so the annotation workflow is similar. Choose video annotation when you need:
- Frame-level precision
- Visual context for annotations
- Scene/object-based labeling

## API Endpoints

The video annotation schema uses these API endpoints:

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/video/metadata` | POST | Get video metadata (duration, FPS, resolution) |
| `/api/video/waveform/generate` | POST | Generate waveform from video's audio track |

## Browser Compatibility

Video annotation works best with modern browsers:

| Browser | Status | Notes |
|---------|--------|-------|
| Chrome 80+ | ✓ Full support | Recommended |
| Firefox 75+ | ✓ Full support | |
| Safari 13+ | ✓ Full support | |
| Edge 80+ | ✓ Full support | |

### Video Format Support

For maximum compatibility, use:
- **Format**: MP4 container
- **Video codec**: H.264
- **Audio codec**: AAC

## Annotating video with a transcript

Video temporal annotation works on the timeline. If your video also has subtitles
or a transcript — downloaded captions, or ASR run over the audio track — you can
annotate the speech alongside it.

Potato reads WebVTT, SubRip, SubStation Alpha, TTML, and YouTube's `json3` /
`srv1`-`srv3` caption formats, plus ASR output from Whisper and the major cloud
providers. Subtitles pulled with `yt-dlp` work directly:

```bash
yt-dlp --write-auto-subs --sub-langs en --sub-format vtt --skip-download <URL>
potato transcripts ./captions --media-url-prefix https://cdn.example.org/video \
  -o data/clips.json
```

A caveat worth knowing before you design a scheme: auto-generated captions have
no punctuation and no speaker labels, and their cue boundaries fall wherever the
caption window filled up rather than at sentence ends. Sentence-level annotation
over auto-captions is guesswork.

See [Working with Transcripts](../../guides/working_with_transcripts.md) and
[Transcript Format Support](transcript_formats.md).

## See Also

- [Audio Annotation](audio_annotation.md) - Similar annotation for audio files
- [Working with Transcripts](../../guides/working_with_transcripts.md) - Subtitles and ASR output
- [Transcript Format Support](transcript_formats.md) - Every supported transcript format
- [Schemas and Templates](../schemas_and_templates.md) - All annotation types
- [Keyboard Shortcuts](../../administration/productivity.md#keyboard-shortcuts) - Productivity features
