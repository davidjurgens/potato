# Computer Vision Format Matrix

What Potato can read, what it can write, and which geometry types survive each
direction. If you are deciding whether to migrate a dataset, this is the page.

!!! note "This table is tested"

    `tests/unit/test_format_matrix_accuracy.py` asserts every format named here
    is actually registered, that no registered CV format is missing from the
    table, and that one-way paths are labelled one-way **in both directions** —
    so a format that gains an exporter cannot keep being described as one-way.
    A matrix that can drift from the code is worse than no matrix: it tells
    people a migration will work when it will not, and understating what works
    steers them away from a migration that would have succeeded.

## Import

| Format | Source shape | Boxes | Polygons | Masks | Points | Polylines |
|---|---|:---:|:---:|:---:|:---:|:---:|
| `coco` | single JSON | ✅ | ✅ | ✅ RLE, incl. `iscrowd=1` | ✅ keypoint sets | ❌ |
| `cvat` | CVAT XML 1.1 | ✅ | ✅ | ❌ ⁴ | ✅ points + sets | ✅ |
| `darwin` | V7 JSON v2, one per item | ✅ | ⚠️ ⁵ | ❌ | ✅ skeletons | ✅ |
| `pascal_voc` | one XML per image | ✅ | ❌ ¹ | ❌ ¹ | ❌ | ❌ |
| `yolo` | `data.yaml` + `labels/*.txt` | ✅ | ✅ | ❌ ² | ❌ | ❌ |
| `labelme` | one JSON per image | ✅ | ✅ | ⚠️ ³ | ✅ | ✅ |
| `kitti` | `label_2/*.txt` | ✅ | ❌ | ❌ | ❌ | ❌ |
| `kitti_tracking` | `label_02/`, `velodyne/`, `calib/` | ✅ 3D cuboids on lidar sequences ¹⁴ | ❌ | ❌ | ❌ | ❌ |
| `nuscenes` | `v1.0-*/` tables + `samples/` | ✅ 3D cuboids on lidar sequences, with ego poses and cameras | ❌ | ❌ | ❌ | ❌ |
| `argoverse2` | Argoverse 2 sensor logs (Feather tables) | ✅ 3D cuboids on lidar sequences, with ego poses and cameras | ❌ | ❌ | ❌ | ❌ |
| `waymo` | Waymo Open Dataset v2 segments (Parquet components) | ✅ 3D cuboids on lidar sequences, with ego poses and cameras | ❌ | ❌ | ❌ | ❌ |
| `mcap` | ROS 2 recording (`.mcap`, or a bag folder) | ⚠️ lidar sequences with ego poses and cameras, no boxes | ❌ | ❌ | ❌ | ❌ |
| `openlabel` | ASAM OpenLABEL 1.0 JSON, one per item | ✅ 3D cuboids, tracked, with ego poses when the frames carry them | ❌ | ❌ | ❌ | ❌ |
| `mot` | `seqinfo.ini` + `gt/gt.txt` | ✅ ⁸ | ❌ | ❌ | ❌ | ❌ |
| `dota` | `labelTxt/*.txt` beside `images/` | ✅ rotated boxes (rectangles) | ✅ other quadrilaterals | ❌ | ❌ | ❌ |
| `visdrone` | `annotations/*.txt` beside `images/` (DET) or `sequences/` (VID, MOT) | ✅ ⁸ | ❌ | ❌ | ❌ | ❌ |
| `uavdt` | `GT/<seq>_gt_whole.txt` and the `<seq>/img*.jpg` frames | ✅ ⁸ | ❌ | ❌ | ❌ | ❌ |
| `cityscapes` | `*_gtFine_polygons.json` | ❌ | ✅ | ❌ ⁹ | ❌ | ❌ |
| `davis` | indexed PNG per frame | ❌ | ❌ | ✅ per instance | ❌ | ❌ |
| `via` | VIA project JSON | ✅ | ✅ | ❌ | ✅ | ✅ |
| `labelbox` | NDJSON export | ✅ | ✅ | ⚠️ ¹⁰ | ✅ | ✅ |
| `openimages` | CSV | ✅ | ❌ | ❌ | ✅ V7 points | ❌ |
| `webdataset` | `.tar` shards | ⚠️ ¹¹ | ⚠️ ¹¹ | ⚠️ ¹¹ | ⚠️ ¹¹ | ⚠️ ¹¹ |
| `huggingface` | Hub id or `save_to_disk` dir | ✅ | ❌ | ❌ | ❌ | ❌ |
| `qupath_geojson` | QuPath GeoJSON per slide | ✅ upright 4-gons | ✅ holes dropped | ❌ | ✅ | ✅ |
| `asap_xml` | ASAP XML per slide | ✅ `Rectangle` | ✅ incl. `Spline` | ❌ | ✅ `Dot`, `PointSet` | ✅ `Measurement` |

¹ Pascal VOC keeps segmentation in a separate `SegmentationObject/` directory of
indexed PNGs, not in the XML. The importer says so in a warning rather than
silently returning boxes only.

² YOLO's segmentation variant stores polygon outlines, which import as polygons.
There is no raster mask in the format.

³ LabelMe's `mask` shape type imports as its polygon outline.

⁴ CVAT's `<mask>` element and its video `<track>` elements are not imported. A
track is one object across frames, which the image schema cannot express;
flattening it to frame 0 would look like a successful import of a dataset that
had quietly lost its video annotations, so it is reported instead.

⁵ V7 "complex polygons" carry holes as extra rings. Potato's polygon has no hole
concept, and unioning the rings would **fill** the holes rather than preserve
them — a plausible-looking wrong answer. The exterior ring is imported and each
dropped hole is reported. V7 image-level `tag` annotations are classifications
rather than regions; they are reported with a pointer to using a radio or
multiselect schema.

⁸ MOT tracks import as **one box per frame**, with the track id kept in each
object's `instance` field. The identity survives and every box is editable, but
they do not yet move together as a single scrubable object.

⁹ Cityscapes' `*_labelIds.png` rasters are derived from the polygons, so the
polygons are the editable source and the PNGs need no separate path.

¹⁰ Labelbox stores each segmentation mask as a separate authenticated PNG URL,
not as pixels in the export. Downloading them needs your API key and an
unbounded fetch during what looks like a local conversion, so the URLs are kept
on each item under `labelbox_mask_urls` and reported. Download them, then import
the PNGs with `--input-format davis`.

¹¹ WebDataset is a **container, not an annotation format**. Sidecars are handed
to whichever importer recognises them, so a WebDataset-wrapped LabelMe file
imports as LabelMe, with LabelMe's conventions and caveats. Whatever that
format supports is what survives.

¹⁴ One item per sequence, its scans listed in `point_cloud` and its
`calib/<seq>.txt` as the calibration. Every labelled frame is a keyframe;
`DontCare` rows are left out and counted. Truncation and occlusion become the
`truncated` and `occluded` attributes the `kitti_3d` export reads back. A
track that disappears and comes back under the same id is interpolated across
the gap, and the import counts such gaps.

## Export

| Format | Boxes | Polygons | Masks | Keypoints | Notes |
|---|:---:|:---:|:---:|:---:|---|
| `coco` | ✅ | ✅ | ✅ RLE | ✅ | Preserves original (often sparse) category IDs |
| `yolo` | ✅ | ✅ | ❌ | ❌ | Normalized centre-based boxes |
| `pascal_voc` | ✅ | ❌ | ❌ | ❌ | Corner coordinates |
| `cvat` | ✅ | ✅ | ❌ ⁶ | ⚠️ ⁷ | Also polylines and ellipses — nothing is flattened to a box |
| `labelme` | ✅ | ✅ | ❌ | ⚠️ ⁷ | Also polylines; circular ellipses survive, others become polygons |
| `darwin` | ✅ | ✅ | ⚠️ ¹² | ✅ as keypoints | Also ellipses and lines; stable content-derived ids |
| `kitti` | ✅ | ❌ | ❌ | ❌ | Corners; 3D fields written as the devkit's unset sentinels |
| `kitti_3d` | ✅ 3D cuboids | ❌ | ❌ | ❌ | Point clouds: `label_2` per cloud, KITTI tracking `label_02` per sequence; needs each item's calibration — see [3D labels](#kitti-3d-labels) |
| `openlabel` | ✅ 3D cuboids | ❌ | ❌ | ❌ | ASAM OpenLABEL 1.0 JSON per item: tracks, per-frame boxes (interpolated between keyframes), attributes, and each frame's lidar-to-world transform for sequences with ego poses. No calibration needed |
| `volume_nifti` | — | — | ✅ 3D label volume | — | `volume_annotation`: label volume (each label its value) in the source's geometry, plus boxes and polygons as JSON — see [3D medical volumes](../annotation-types/multimedia/volume_annotation.md#export) |
| `bids_dseg` | — | — | ✅ 3D label volume | — | `volume_annotation`: BIDS derivative `_dseg` images with `dseg.tsv` tables — see [3D medical volumes](../annotation-types/multimedia/volume_annotation.md#export) |
| `dicom_seg` | — | — | ✅ 3D, one segment per label | — | `volume_annotation` on DICOM series: binary DICOM SEG referencing the source series |
| `dicom_sr` | — | — | ✅ 3D, SEG plus report | — | The `dicom_seg` SEG plus a TID 1500 measurement report: each segment's volume, the annotator as observer. See [Clinical formats](../annotation-types/science/clinical_formats.md) |
| `dicom_rtstruct` | — | — | ✅ 3D, contours per label | — | `volume_annotation` on DICOM series: an RT Structure Set with each label's contours on the series' own image planes, holes as separate contours. See [3D medical volumes](../annotation-types/multimedia/volume_annotation.md#export) |
| `swc` | — | — | — | ✅ as skeleton nodes | `volume_annotation` with the `skeleton` tool: one SWC morphology file per annotator and item, in the volume's units. See [3D medical volumes](../annotation-types/multimedia/volume_annotation.md#tracing-skeletons) |
| `qupath_geojson` | ✅ as a 4-corner polygon | ✅ | ❌ | ✅ `Point` | Level-0 slide pixels; labels as QuPath classifications. See [Clinical formats](../annotation-types/science/clinical_formats.md#pathology-regions-qupath-geojson-and-asap-xml) |
| `asap_xml` | ✅ `Rectangle` | ✅ | ❌ | ✅ `Dot` | Level-0 slide pixels; labels as `PartOfGroup` groups; polylines of 2 points only |
| `mot` | ✅ | ❌ | ❌ | ❌ | Origin+size; writes `seqinfo.ini` so the size survives. Also video tracks — see [video annotation](../annotation-types/multimedia/video_annotation.md) |
| `dota` | ✅ as 4 corners; rotated boxes turned | ✅ 4-point polygons; others as their enclosing box | ❌ | ❌ | DOTA `labelTxt/*.txt`: four corners in pixels, category, `difficult`. Images, and video box and rotated-box tracks one file per frame — see [video annotation](../annotation-types/multimedia/video_annotation.md#rotated-boxes) |
| `yolo_obb_video` | ✅ as 4 corners; rotated boxes turned | ❌ | ❌ | ❌ | Ultralytics YOLO-OBB per video frame (`labels/<video>/<frame>.txt`, fractions of the frame) from box and rotated-box tracks; images already export YOLO-OBB through `yolo` |
| `image_geojson` | ✅ as a polygon; rotated boxes turned | ✅ | ❌ | ✅ `Point` | Shapes on GeoTIFFs (orthomosaics) as GeoJSON in EPSG:4326 through each picture's georeferencing tags. See [orthomosaics](../annotation-types/spatial/orthomosaics.md) |
| `video_points` | ❌ | ❌ | ❌ | ✅ points on video frames | `video_annotation` points: frame and keyframe points and point tracks, as JSON and CSV, `x`/`y` as fractions of the picture. MOT leaves these out and says so. See [video annotation](../annotation-types/multimedia/video_annotation.md#points-on-frames) |
| `scene_graph` | ❌ | ❌ | ❌ | ❌ | `video_annotation` relations between tracks, with frame ranges, as scene-graph JSON and a CSV table; optionally one line per frame. The boxes are in `mot`. See [video annotation](../annotation-types/multimedia/video_annotation.md#exporting-relations) |
| `cityscapes` | ✅ as 4-gon | ✅ | ⚠️ traced | ❌ | Painter's order preserved — it **is** the occlusion |
| `davis` | ✅ rasterized | ✅ rasterized | ✅ | ❌ | Indexed PNG; pixel values are object ids |
| `mask_png` | — | ✅ | ✅ | — | One RGBA PNG per (image, label): mask pixels in the label's colour at alpha 200, the rest transparent |
| `web_annotation` | ✅ `xywh` fragment | ✅ SVG selector | ❌ | ❌ | W3C Web Annotation JSON-LD for IIIF viewers, Annotorious and Hypothesis; text spans as quote and position selectors. Pixels when the image size is known, else percent |
| `iiif_annotations` | ✅ `canvas#xywh` | ✅ SVG selector | ❌ | ✅ PointSelector | One AnnotationPage per canvas in canvas coordinates, plus a manifest copy that references them; polylines and ellipses as SVG. See [Digital humanities](../guides/digital-humanities.md) |
| `page_xml` | ✅ as a 4-point polygon | ✅ `Coords` | ❌ | ❌ | Edits the project's copy of each PAGE XML file in place: corrected line text, or moved, added and removed regions and lines |
| `megadetector` | ✅ normalized `[x, y, w, h]` | ❌ | ❌ | ❌ | MegaDetector batch-output JSON; reviewer-drawn or changed boxes get confidence 1.0. See [Camera traps](../guides/camera-traps.md) |
| `camtrap_dp` | ✅ `bboxX`/`bboxY`/`bboxWidth`/`bboxHeight` | ❌ | ❌ | ❌ | Camtrap DP 1.0.2 deployments, media and observations with `datapackage.json` |
| `raven` | ✅ time × frequency | ❌ | ❌ | ❌ | Raven selection tables from `spectrogram_annotation`, one per recording. See [Bioacoustics](../guides/bioacoustics.md) |
| `audacity_labels` | ✅ time × frequency | ❌ | ❌ | ❌ | Audacity label tracks, spectral form when the box has frequencies |
| `geojson` | — | ✅ geographic | ❌ | ✅ geographic | `geo_annotation` features as RFC 7946 GeoJSON (`[lon, lat]`, EPSG:4326). See [Maps](../annotation-types/spatial/geo_annotation.md) |
| `geo_overlap` | — | ✅ heat-map cells | ❌ | — | Share of participants whose polygon covers each grid cell, as GeoJSON and a PNG, plus name tables |
| `microscopy` | ✅ as a closed polygon | ✅ | ✅ cell classes as an OME-Zarr label image | ✅ `Point` | Full-resolution image pixels, as QuPath-readable GeoJSON; one CSV row per classified cell. See [Multichannel microscopy](../annotation-types/science/microscopy.md#export) |
| `consensus` | ✅ median box per group | ❌ | ❌ | ✅ point clusters | Consensus across annotators: boxes grouped by IoU, points clustered with DBSCAN, vote fractions for questions. See [Consensus aggregation](consensus_aggregation.md) |
| `episode_jsonl` | — | — | — | — | Per-frame phase, progress reward and outcome for embodied episodes, keyed by `(episode_id, frame_index)` ¹³ |

⁶ CVAT 1.1's `<mask>` uses its own RLE dialect with an offset origin. Emitting
an untested approximation of someone else's binary format would be worse than
saying it is unsupported, so masks are reported and you are pointed at COCO.

⁷ Neither format has an ordered skeleton type. CVAT's `<points>` has no
visibility flag, so unlabelled joints are dropped rather than written at (0, 0)
where they would read back as real points in the corner; LabelMe loses joint
identity entirely. Both report it. Use COCO to keep keypoints intact.

¹³ Not a geometry format: an episode annotation is temporal, so the spatial
columns do not apply. It is a **sidecar** rather than a rewrite of the source
dataset, because the dataset being annotated is usually read-only — see
`docs/annotation-types/embodied/episodes.md`.

¹² Darwin stores masks as `raster_layer`, a dense encoding tied to V7's own
layer model. Rather than write a plausible guess into a file you would upload to
a paid platform, masks are traced to polygons and the loss is reported.

Potato also exports `csv`, `tsv`, `jsonl`, `parquet`, `huggingface`, several
NLP formats, `adjudication`, `panel_csv` (every rater's answer side by side
with the final label), `labeling_engine` (the labeling engine's resolved
labels and quality certificate) and `jspsych` (trial data from embedded
jsPsych timelines); those carry annotations generically rather than as CV
geometry.

## What survives a round trip

| Path | Lossless? |
|---|---|
| COCO → Potato → COCO | ✅ including crowd RLE, sparse category IDs, and keypoint visibility flags |
| YOLO → Potato → YOLO | ✅ for boxes and polygons |
| Pascal VOC → Potato → Pascal VOC | ✅ for boxes; `difficult` / `truncated` / `occluded` flags are preserved |
| LabelMe → Potato → LabelMe | ✅ for boxes, polygons, polylines, points and circles |
| CVAT → Potato → CVAT | ✅ for boxes, polygons, polylines and ellipses, with label colours and shape attributes intact |
| V7 Darwin → Potato → Darwin | ✅ for boxes, polygons, ellipses, lines and keypoints; holes and raster masks are reported |
| KITTI → Potato → KITTI | ✅ for 2D boxes; `truncated` / `occluded` / `alpha` and the 3D fields ride through untouched |
| Potato → KITTI 3D | ✅ with the calibration; pitch and roll are dropped — see [3D labels](#kitti-3d-labels) |
| Potato → OpenLABEL → Potato | ✅ boxes, tracks, attributes and ego poses. Every exported frame comes back as a keyframe, since OpenLABEL stores interpolated frames like drawn ones |
| KITTI tracking → Potato → KITTI tracking | ✅ to the format's two decimals, through each sequence's calibration. It imports as `kitti_tracking` and exports as `kitti_3d`, so the format name alone is one-way |
| KITTI 3D object labels (`label_2` per cloud) → Potato | ⚠️ library only: `kitti3d.kitti_to_cuboid` converts a label exactly, but no `potato import` format reads per-cloud 3D label files yet |
| MOT → Potato → MOT | ✅ for boxes, track ids, ignore regions and visibility |
| Cityscapes → Potato → Cityscapes | ✅ for polygons, crowd `group` labels and painter's order |
| DAVIS → Potato → DAVIS | ✅ for per-instance masks and stable object ids |
| `nuscenes` → Potato | ⚠️ one-way — no nuScenes exporter; export the tracks as `openlabel` or `kitti_3d` |
| `argoverse2` → Potato | ⚠️ one-way — no Argoverse exporter; export the tracks as `openlabel` or `kitti_3d` |
| `waymo` → Potato | ⚠️ one-way — no Waymo exporter; export the tracks as `openlabel` or `kitti_3d` |
| `visdrone` → Potato | ⚠️ one-way — no VisDrone exporter; export boxes as `coco`, `yolo` or `mot` |
| `uavdt` → Potato | ⚠️ one-way — no UAVDT exporter; export boxes as `coco`, `yolo` or `mot` |
| `mcap` → Potato | ⚠️ one-way — a recording has no labels; export the tracks as `openlabel` or `kitti_3d` |
| `labelbox` → Potato | ⚠️ one-way — no exporter |
| `openimages` → Potato | ⚠️ one-way — no exporter |
| `via` → Potato | ⚠️ one-way — no exporter |
| `webdataset` → Potato | ⚠️ one-way — no exporter |
| CVAT masks / video tracks | ⚠️ not read on import, not written on export |
| COCO → Potato → YOLO | ⚠️ lossy: masks have no YOLO representation |

### Conversions worth knowing about

**Ellipses** export as a 36-vertex polygon approximation, so any format that
understands polygons accepts them. The parametric form is preserved inside
Potato, so re-importing your own export loses precision but editing in place
does not.

**Polylines** have `area: 0` and are never converted to a closed region.
Formats with no open-path concept simply omit them rather than fabricating one.

**Keypoint sets** round-trip through COCO's `keypoints` array with visibility
flags intact. In formats with no keypoint concept they are dropped with a
warning, not silently flattened into loose points.

**Masks to outlines** (Cityscapes, Darwin) is genuinely lossy: holes are
dropped and the traced contour will not re-rasterize to the source pixels.
Every exporter that does this reports it and names COCO as the lossless route.

## Coordinate conventions

The ones that produce a *plausible* wrong answer when misread, and are
therefore worth stating:

| Format | Box convention |
|---|---|
| COCO | `[x, y, width, height]`, absolute pixels, top-left origin |
| YOLO | `cx cy w h`, **normalized, centre-based** — reading as `x y w h` shifts every box by half its own size |
| Pascal VOC | `xmin ymin xmax ymax`, **corners** — reading `xmax` as a width makes every box run too far |
| LabelMe rectangle | **two opposite corners**, in whichever order the user dragged |
| CVAT | `xtl ytl xbr ybr`, **corners**, like VOC |
| V7 Darwin | `x y w h`, origin plus size, like COCO |
| KITTI | `x1 y1 x2 y2`, **corners** — and it sits next to MOT, which does not |
| MOT | `bb_left bb_top bb_width bb_height`, **origin plus size** — the opposite of KITTI |
| Open Images | `XMin XMax YMin YMax` — **both X values first**, normalized; every other CSV format here interleaves them |
| Labelbox | `{top, left, height, width}` — named differently from everything else, so reading `top` as `x` transposes every box |
| VIA ellipse | `theta` is in **radians**; Potato stores degrees |

Potato stores shapes normalized to 0–1 under `coordinates`; masks stay absolute
RLE. `potato/export/cv_utils.py` is the single definition of that contract.

## KITTI 3D labels

3D annotations are the one place with a **second** coordinate contract, because
a cuboid is in metres in a sensor frame with an orientation and there is no
image to normalize against. `potato/export/spatial_utils.py` defines it; the
KITTI conversion lives in `potato/export/kitti3d.py` and needs the sequence's
`calib` file.

The `kitti_3d` export format writes it. A single point cloud becomes
`label_2/<cloud name>.txt` in KITTI's object format. A
[sequence](../annotation-types/spatial/point_cloud.md#sequences) becomes
`label_02/<item id>.txt` in KITTI's tracking format, `frame track_id` and then
the same fifteen fields, with a line on every frame from a track's first
keyframe to its last and the boxes between keyframes interpolated. Track ids
are numbered from 0 in order of first appearance. The item's calibration
(the scheme's `calibration_field`) supplies the camera frame; an item without
one is skipped and named in a warning. Points and polylines are not written,
since KITTI has no such object.

The 2D box columns are the cuboid projected into the calibration's first camera
(P2 for a KITTI calibration file) and clipped to its image. KITTI evaluation
needs them: it grades each object's difficulty by its 2D box height and ignores
objects under 25 px, so a zero box drops the object from 3D evaluation too. A
KITTI calibration file does not record the image size, so give it with
`--option image_width=1242 --option image_height=375`, or name the camera's
image in the calibration; without a size the boxes are written unclipped, with a
warning. An object behind the camera or outside the image gets a zero box and is
counted in a warning.

An `occluded` attribute fills that column (`none`/`partly`/`largely` map to
KITTI's 0/1/2). Truncation starts from the share of the projected box outside
the image: a fraction in the object format, and 0, 1 (partly) or 2 (fully) in
the tracking format. A `truncated` attribute can only raise it, since KITTI
grades difficulty by truncation and a box the image edge cuts in half is not
Easy whatever the label says. The exception is an imported or model object
nobody edited: its own share or `none`/`partly`/`fully` is written as it is,
because the share measured from a cuboid's corners overstates truncation (on
one KITTI sequence it turned KITTI's 0 into 1 on 13 of 31 lines). Moving,
turning, relabeling or changing an attribute marks the object edited. The
tracking format writes six decimals, as KITTI's tracking labels do; the
object format writes two. 2D boxes are clipped to the last pixel, width − 1 and
height − 1. The attribute may be true/false, a number from 0
to 1, or `none`/`partly`/`fully`; `partly` with nothing cut off is written as
0.5 in the object format. Any other value is ignored and named in a warning.

```bash
python -m potato.export --config config.yaml --format kitti_3d --output ./kitti/ \
    --option image_width=1242 --option image_height=375
```

Four things in the format are easy to get wrong, and all four bite silently:

| | KITTI | Read naively |
|---|---|---|
| Frame | Rectified **reference** camera | Using a camera's own matrix shifts every box by that camera's stereo baseline |
| Location | Centre of the **bottom face** | Read as the centre, every object sinks half its height |
| Dimensions | `h w l`, with **length along the box's local X** and width along Z | Assuming length runs along camera +Z rotates every box exactly 90° |
| Rotation | A single yaw about camera Y | Hard-coding `yaw = −ry − π/2` is right for the standard rig and wrong, silently, for any other |

Potato derives the rotation from the calibration matrices rather than from that
constant, so a non-standard rig converts correctly and the standard one
reproduces the familiar number.

**Direction of loss.** KITTI → Potato is lossless: the *full* rotation is
carried across, including the roughly 0.85° at which the standard rig's camera
is mounted relative to its lidar — a box that is level in the camera frame is
genuinely tilted in the lidar frame, and storing only a yaw would throw that
away. Potato → KITTI discards pitch and roll, because the format has nowhere to
put them; the exporter reports how much rotation each box lost rather than
writing a flat box and saying nothing: the export warns with the number of
boxes tilted by more than 1°.

## Importing

```bash
potato import annotations.json --output-dir my-project     # auto-detects
potato import --input-format yolo ./yolo-dataset --output-dir my-project
potato import --hf-dataset cppe-5 --output-dir my-project
potato import --list-formats
```

Most CV formats are **directory-based** — point at the dataset root, not a
single file.

The aerial and drone sets read their images to learn each one's size, so they
need Pillow and the pictures in place. **DOTA** objects whose four corners make
a rectangle (right angles within 3 degrees, opposite sides within 5%) become
rotated boxes, and other quadrilaterals become polygons (`--dota-shapes
polygon` keeps every one a polygon); `difficult` becomes an attribute.
Corners listed counter-clockwise are read from the same first corner the
other way round, so the box is not mirrored. A label file with no objects
becomes an item with no boxes.
**VisDrone** boxes keep truncation and occlusion as attributes, and category 0
(an ignored region) or a ground-truth score of 0 sets `ignore: true`; an
ignored region has no track. **UAVDT** boxes keep `out_of_view` and
`occlusion`, named as the UAVDT toolkit's README lists the codes (out of view
1 none, 2 medium, 3 small; occlusion 1 none, 2 large, 3 medium, 4 small), with
the raw code beside each name. VisDrone VID/MOT and UAVDT sequences import as
one image item per annotated frame with the track id on each box, as MOT does.
Large aerial tiles are measured from their headers, so Pillow's limit on
decoding huge images does not stop them. COCO, Darwin, LabelMe, VIA and Labelbox are also readable as a
single file. See the [Import CLI guide](../tools/import_cli.md) for per-format
invocations and the flags each one needs.

## Related

- [Image Annotation](../annotation-types/multimedia/image_annotation.md)
- [Import CLI](../tools/import_cli.md)
- [Media ingest](../annotation-types/multimedia/media_ingest.md)
