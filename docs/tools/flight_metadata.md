# Drone Flight Metadata

`potato flight` reads where a drone was, how high it flew and where its camera
pointed, and adds that to the items of a data file. With it, a map shows each
item's flight path and the patch of ground the camera saw, and model
validation can break results down by altitude.

## Sources

- **Videos**: the DJI SRT sidecar beside the video (`DJI_0001.MP4` and
  `DJI_0001.SRT`), one subtitle per frame or per second. Both layouts DJI
  writes are read: the bracketed one (`[latitude: 47.12] [longitude: 8.65]
  [rel_alt: 50.0 abs_alt: 512.3] [gb_yaw: 10 gb_pitch: -90 gb_roll: 0]
  [focal_len: 24]`) and the older one (`GPS (8.65, 47.12, 19) ... H 30.5m`,
  or `BAROMETER:30.5` for the height). Some models write the focal length as
  a whole number of tenths of a millimetre (`[focal_len : 240]` for 24 mm),
  others in millimetres with decimals (`[focal_len: 24.00]`), so a whole
  number of 100 or more is read as tenths. A telephoto camera whose SRT
  writes a whole number of millimetres (`162`) would be misread; check the
  footprint size on a known flight before relying on it.
- **Photos**: the EXIF GPS position and the `drone-dji:` XMP fields DJI writes
  (`RelativeAltitude`, `AbsoluteAltitude`, `GimbalYawDegree`,
  `GimbalPitchDegree`, `GimbalRollDegree`), with `FocalLengthIn35mmFilm` for
  the field of view. A photo whose EXIF position lacks its N/S or E/W
  reference has no position, since its hemisphere is unknown. Reading photos
  needs Pillow.

## Usage

```bash
potato flight data/flights.jsonl --media-dir media -o data/flights_geo.jsonl
```

| Option | Default | Meaning |
|---|---|---|
| `data_file` | required | A JSON list or JSONL of items |
| `--media-dir` | required | The folder the items' media paths are under; a path outside it, or an SRT linked from outside it, is skipped |
| `--field` | `video_url`, then `image_url` | The item field with the media path |
| `-o`, `--output` | required | Where to write the items (JSONL when the name ends in `.jsonl`); it must not be the input file |

Each item with metadata gets three fields:

| Field | Holds |
|---|---|
| `flight` | The first record (`lat`, `lon`, `rel_alt`, `abs_alt`, `yaw`, `pitch`, `roll`, `focal_35mm`, `time`), and for a video `rel_alt_min`, `rel_alt_max`, `rel_alt_median` and `n_records` |
| `altitude` | Height above the take-off point in metres: the median over a video |
| `flight_footprint` | A GeoJSON FeatureCollection: the flight path (a video) and up to three camera footprints, at the start, middle and end |

Items without metadata (a URL rather than a file, no SRT beside the video, a
photo without GPS) are written unchanged and counted in a warning. A position
of exactly 0,0 (a receiver without a fix yet) or off the globe is dropped.

## The camera footprint

The footprint is the ground the picture covers: the rays through the image's
four corners, from the gimbal's heading (clockwise from north), pitch (-90 is
straight down) and roll (positive lifts the picture's right edge), meet flat
ground `rel_alt` metres below the camera. A source without gimbal angles is
taken to look straight down with north at the top. The field of view comes
from the 35 mm-equivalent focal length (24 mm when the source has none),
which matches the diagonal of a 36 x 24 mm frame. A ray at or above the
horizon is cut 10 altitudes away. It is an estimate: the ground is taken as
flat and at the take-off point's height, and lens distortion is ignored. No
footprint is drawn within 0.1 degrees of a pole.

## On a map

A [`geo_annotation`](../annotation-types/spatial/geo_annotation.md) scheme
shows the footprint and path through `basemap_field`, over its own basemap:

```yaml
annotation_schemes:
  - annotation_type: geo_annotation
    name: site
    description: "Mark what the drone saw"
    basemap:
      tiles: "https://tiles.example.org/{z}/{x}/{y}.png"
      attribution: "Your tile provider"
    basemap_field: flight_footprint
    tools: [polygon, point]
    labels: [damage, debris]
```

## By altitude in model validation

`altitude` is an item field, so the [model validation
report](../ai-intelligence/model_review.md) breaks a model's results down by
it with `slice=altitude`; with more than eight distinct heights it splits them
at their quartiles.

## Related

- [Maps (Geographic Annotation)](../annotation-types/spatial/geo_annotation.md)
- [Video annotation: rotated boxes](../annotation-types/multimedia/video_annotation.md#rotated-boxes)
- [CV format matrix: drone and aerial imports](../data-export/format_matrix.md#importing)
