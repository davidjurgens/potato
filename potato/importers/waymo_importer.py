"""
Waymo Open Dataset v2 perception segments as point-cloud sequences, in world
coordinates.

The v2 release stores each component of a segment as its own Parquet file::

    <split>/lidar/<segment>.parquet              range images, per frame and laser
           lidar_calibration/<segment>.parquet   laser mounts and beam angles
           lidar_pose/<segment>.parquet          the top laser's per-pixel poses
           vehicle_pose/<segment>.parquet        the vehicle in the world frame
           lidar_box/<segment>.parquet           3D boxes (vehicle frame)
           camera_image/<segment>.parquet        JPEGs, with the vehicle pose at each
           camera_calibration/<segment>.parquet  camera mounts and intrinsics
           stats/<segment>.parquet               location, time of day, weather

The tables are read with pyarrow and numpy; neither the Waymo toolkit nor
TensorFlow is needed. The first four components are required, the rest
optional. Each segment becomes one item:

* ``point_cloud`` lists one cloud per frame (every ``stride``-th), with one
  **ego pose** per frame: the vehicle in the world frame at the frame's time.
  Lidar comes as range images, so each frame's clouds are computed here and
  written under ``<output>/media/<segment>/lidar/`` as Feather tables (x, y,
  z, intensity) in the vehicle frame. The conversion is the toolkit's
  (``v2.perception.utils.lidar_utils.convert_range_image_to_point_cloud``):
  beam inclinations from the calibration (uniform between ``min`` and
  ``max`` when it lists none), reversed so that row 0 is the highest beam;
  azimuth from the column, corrected by the laser's mounting yaw; the
  extrinsic into the vehicle frame; and for the top laser, each pixel's own
  vehicle pose, which undoes the vehicle's motion during the sweep. A pixel
  with range 0 or less is not a return.
* every ``lidar_box`` row becomes a keyframe of its ``laser_object_id``'s
  track, moved from the vehicle frame at its frame into the world frame:
  centre, ``[length, width, height]`` (Waymo's size x, y, z), and the
  heading as a rotation about z. Its type (vehicle, pedestrian, sign,
  cyclist) is the label.
* the cameras (all five unless ``cameras`` names some, or ``none``) become
  a calibration with one picture per frame. Waymo's camera frame has x
  forward, y left and z up; the transforms written here are into the
  optical frame Potato projects with (x right, y down, z forward), and go
  through the world frame at the picture's own vehicle pose, since the
  vehicle moves between the sweep and the exposure. Rolling shutter is not
  modelled: a moving vehicle's boxes can land a few pixels off in the
  picture.

Options (``potato import --waymo-*``): ``segments`` (comma-separated names),
``lidars`` (comma-separated laser names, default all five), ``returns``
(``1``, the default, or ``both``), ``cameras`` (comma-separated names, or
``none``), ``stride``. An import writes clouds and pictures, so it needs
``--output-dir``.
"""

from __future__ import annotations

import logging
import math
import os
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from ._common import apply_url_prefix
from .base import BaseAnnotationImporter, ImportedImage, ImportResult

logger = logging.getLogger(__name__)

REQUIRED = ("lidar", "lidar_calibration", "lidar_pose", "vehicle_pose")

LASERS = {1: "TOP", 2: "FRONT", 3: "SIDE_LEFT", 4: "SIDE_RIGHT", 5: "REAR"}
TOP = 1
CAMERAS = {1: "FRONT", 2: "FRONT_LEFT", 3: "FRONT_RIGHT", 4: "SIDE_LEFT", 5: "SIDE_RIGHT"}
BOX_TYPES = {0: "unknown", 1: "vehicle", 2: "pedestrian", 3: "sign", 4: "cyclist"}

SEG = "key.segment_context_name"
TS = "key.frame_timestamp_micros"
LASER = "key.laser_name"
CAMERA = "key.camera_name"

#: Waymo camera frame (x forward, y left, z up) to the optical frame the
#: projection uses (x right, y down, z forward).
OPTICAL_FROM_WAYMO = ((0.0, -1.0, 0.0, 0.0),
                      (0.0, 0.0, -1.0, 0.0),
                      (1.0, 0.0, 0.0, 0.0),
                      (0.0, 0.0, 0.0, 1.0))


def _c(component: str, field: str) -> str:
    """A flattened column name, ``[LiDARComponent].range_image_return1.values``."""
    return f"[{component}].{field}"


#: Every component folder the import reads. ``lidar`` and ``stats`` are
#: names another dataset could use; the others are Waymo's own.
COMPONENTS = REQUIRED + ("lidar_box", "camera_image", "camera_calibration", "stats")
_GENERIC = {"lidar", "stats"}


def is_dataset(path: Path) -> bool:
    return all((path / c).is_dir() for c in REQUIRED)


def looks_like_dataset(path: Path) -> bool:
    """Two or more component folders, one of them Waymo's own: enough to say
    what the folder is meant to be, so a missing one can be named."""
    have = [c for c in COMPONENTS if (path / c).is_dir()]
    return len(have) >= 2 and any(c not in _GENERIC for c in have)


def find_datasets(root: Path) -> List[Path]:
    """The folders at *root* that hold the component folders: itself, or a
    split's (``training/``, ``validation/``)."""
    if looks_like_dataset(root):
        return [root]
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return []
    return [c for c in children if looks_like_dataset(c)]


def segments(ds: Path) -> Tuple[List[str], Dict[str, List[str]]]:
    """``(complete, partial)``: the segments with every required component,
    and those with some, mapped to the components they lack."""
    have = {c: {p.stem for p in (ds / c).glob("*.parquet")} for c in REQUIRED}
    names = set().union(*have.values())
    complete = sorted(n for n in names if all(n in have[c] for c in REQUIRED))
    partial = {n: [c for c in REQUIRED if n not in have[c]]
               for n in sorted(names) if n not in complete}
    return complete, partial


# ---------------------------------------------------------------------------
# Geometry (numpy)
# ---------------------------------------------------------------------------

def inclinations(beam_min: float, beam_max: float, values: Optional[Sequence[float]],
                 height: int):
    """One inclination per range-image row, row 0 the highest beam."""
    import numpy as np
    if values is not None and len(values):
        inc = np.asarray(values, dtype=np.float64)
        if inc.shape[0] != height:
            raise ValueError(f"the calibration lists {inc.shape[0]} beam inclinations "
                             f"for a range image {height} rows high")
    else:
        inc = (0.5 + np.arange(height, dtype=np.float64)) / height \
            * (beam_max - beam_min) + beam_min
    return inc[::-1]


def rpy_matrices(roll, pitch, yaw):
    """``[..., 3, 3]`` rotations R = Rz(yaw) Ry(pitch) Rx(roll)."""
    import numpy as np
    cr, sr = np.cos(roll), np.sin(roll)
    cp, sp = np.cos(pitch), np.sin(pitch)
    cy, sy = np.cos(yaw), np.sin(yaw)
    out = np.empty(np.shape(roll) + (3, 3), dtype=np.float64)
    out[..., 0, 0] = cy * cp
    out[..., 0, 1] = cy * sp * sr - sy * cr
    out[..., 0, 2] = cy * sp * cr + sy * sr
    out[..., 1, 0] = sy * cp
    out[..., 1, 1] = sy * sp * sr + cy * cr
    out[..., 1, 2] = sy * sp * cr - cy * sr
    out[..., 2, 0] = -sp
    out[..., 2, 1] = cp * sr
    out[..., 2, 2] = cp * cr
    return out


def range_image_points(range_image, extrinsic, inclination, pixel_pose=None,
                       frame_pose=None):
    """
    The returns of one range image in the vehicle frame.

    *range_image* is ``[H, W, C]`` (channel 0 the range, 1 the intensity),
    *extrinsic* the laser-to-vehicle 4 x 4, *inclination* one angle per row
    (row 0 first, as :func:`inclinations` gives). With *pixel_pose*
    (``[H, W, 6]``: roll, pitch, yaw, x, y, z, vehicle to world per pixel)
    and *frame_pose* (world from vehicle at the frame), each point goes to
    the world through its pixel's pose and back through the frame's.

    Returns ``(points [N, 3], intensity [N])`` for the pixels whose range is
    above 0, in row-major order. A pixel with a non-finite range, intensity
    or pose is left out.
    """
    import numpy as np
    ri = np.asarray(range_image, dtype=np.float64)
    if ri.ndim != 3 or ri.shape[2] < 2:
        raise ValueError(f"a range image is H x W x C with C >= 2, not {ri.shape}")
    h, w = ri.shape[:2]
    ext = np.asarray(extrinsic, dtype=np.float64).reshape(4, 4)
    inc = np.asarray(inclination, dtype=np.float64)
    if inc.shape != (h,):
        raise ValueError(f"{inc.shape[0] if inc.ndim else 0} inclinations for {h} rows")
    az_correction = math.atan2(ext[1, 0], ext[0, 0])
    ratios = (np.arange(w, 0, -1, dtype=np.float64) - 0.5) / w
    azimuth = (ratios * 2.0 - 1.0) * math.pi - az_correction
    rng = ri[..., 0]
    cos_inc = np.cos(inc)[:, None]
    sensor = np.stack([np.cos(azimuth)[None, :] * cos_inc * rng,
                       np.sin(azimuth)[None, :] * cos_inc * rng,
                       np.sin(inc)[:, None] * rng], axis=-1)
    pts = sensor @ ext[:3, :3].T + ext[:3, 3]
    if pixel_pose is not None:
        if frame_pose is None:
            raise ValueError("a pixel pose needs the frame pose")
        pp = np.asarray(pixel_pose, dtype=np.float64)
        if pp.shape[:2] != (h, w) or pp.shape[2] < 6:
            raise ValueError(f"a {pp.shape} pixel pose for a {h} x {w} range image")
        rot = rpy_matrices(pp[..., 0], pp[..., 1], pp[..., 2])
        world = np.einsum("hwij,hwj->hwi", rot, pts) + pp[..., 3:6]
        fp = np.asarray(frame_pose, dtype=np.float64).reshape(4, 4)
        inv = np.linalg.inv(fp)
        pts = world @ inv[:3, :3].T + inv[:3, 3]
    with np.errstate(invalid="ignore"):
        mask = np.isfinite(rng) & (rng > 0) & np.isfinite(ri[..., 1]) \
            & np.isfinite(pts).all(axis=-1)
    return pts[mask], ri[..., 1][mask]


def camera_from_vehicle(extrinsic) -> List[List[float]]:
    """The 4 x 4 transform from the vehicle frame into the optical frame of a
    camera whose Waymo extrinsic (camera to vehicle) is *extrinsic*."""
    from potato.importers.mcap_importer import _mul
    from potato.media.poses import invert
    ext = [list(map(float, extrinsic[r * 4:r * 4 + 4])) for r in range(4)]
    return _mul([list(r) for r in OPTICAL_FROM_WAYMO], invert(ext))


# ---------------------------------------------------------------------------
# Parquet access
# ---------------------------------------------------------------------------

def _where(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


def _open(path: Path):
    """A component file opened to be read page by page. Both settings are
    needed (measured on pyarrow 27, 40 real-sized lidar frames): with
    pre-buffering, a file of small row groups is read ahead into memory as
    the rows are iterated (716 MB, growing with the frame count); with
    ``buffer_size`` 0, a single row group's column chunk is decoded whole
    (476 MB). Without either, 85-91 MB on both layouts."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    try:
        return pq.ParquetFile(str(path), buffer_size=1 << 20, pre_buffer=False)
    except (pa.ArrowException, OSError) as e:
        raise ValueError(f"{_where(path)} is not a readable Parquet file ({e})") from e


def _need(f, path: Path, columns: Sequence[str]) -> None:
    names = set(f.schema_arrow.names)
    missing = [c for c in columns if c not in names]
    if missing:
        raise ValueError(f"{_where(path)} has no {', '.join(missing)} column")


def _table(path: Path, columns: Sequence[str]) -> Dict[str, list]:
    """Small columns of a component, whole."""
    import pyarrow as pa
    f = _open(path)
    _need(f, path, columns)
    try:
        return f.read(columns=list(columns)).to_pydict()
    except (pa.ArrowException, OSError) as e:
        raise ValueError(f"{_where(path)} could not be read ({e})") from e


def _stream(path: Path, columns: Sequence[str]) -> Iterator[Dict[str, Any]]:
    """The rows of a component one at a time, as ``{column: Arrow scalar}``.
    Memory stays near one row whatever the file's row groups (see
    :func:`_open`): a segment's lidar file is about a gigabyte."""
    import pyarrow as pa
    f = _open(path)
    _need(f, path, columns)
    try:
        for batch in f.iter_batches(batch_size=1, columns=list(columns), use_threads=False):
            cols = {c: batch.column(batch.schema.get_field_index(c)) for c in columns}
            for i in range(batch.num_rows):
                yield {c: cols[c][i] for c in columns}
    except (pa.ArrowException, OSError) as e:
        raise ValueError(f"{_where(path)} could not be read ({e})") from e


def _floats(scalar, dtype="float64"):
    """A numpy array from an Arrow list scalar (None for a null)."""
    import numpy as np
    if scalar is None or not scalar.is_valid:
        return None
    return np.asarray(scalar.values.to_numpy(zero_copy_only=False), dtype=dtype)


def _value(scalar):
    if scalar is None:
        return None
    return scalar.as_py() if hasattr(scalar, "as_py") else scalar


def _shaped(values, shape, what: str):
    """*values* reshaped to *shape*, or None when either is missing."""
    import numpy as np
    if values is None or not shape or not values.size:
        return None
    if values.size != int(np.prod(shape)):
        raise ValueError(f"{what} holds {values.size} values, not the {shape} its shape says")
    return values.reshape(shape)


def _matrix16(values) -> List[List[float]]:
    v = [float(x) for x in values]
    if len(v) != 16 or not all(math.isfinite(x) for x in v):
        raise ValueError("a transform is 16 finite numbers")
    return [v[0:4], v[4:8], v[8:12], v[12:16]]


def _list(option: Any, flag: str, what: str) -> Optional[List[str]]:
    """Comma-separated names; None when the option was not given. Given but
    naming nothing (``""``, ``","``) is refused rather than read as all."""
    if option is None:
        return None
    parts = [p.strip() for p in str(option).split(",") if p.strip()]
    if not parts:
        raise ValueError(f"{flag} {str(option)!r} names no {what}; leave it out for all of "
                         "them")
    return parts


def _names(option: Any, table: Dict[int, str], what: str, flag: str) -> Optional[List[int]]:
    """Comma-separated names (or ``none``) as enum values; None for all."""
    if option is not None and str(option).strip().lower() == "none":
        return []
    names = _list(option, flag, what)
    if names is None:
        return None
    by_name = {v.lower(): k for k, v in table.items()}
    out = []
    for name in names:
        if name.lower() not in by_name:
            raise ValueError(f"Unknown {what} {name!r}; the {what}s are "
                             f"{', '.join(table.values())}")
        out.append(by_name[name.lower()])
    return out


# ---------------------------------------------------------------------------
# Importer
# ---------------------------------------------------------------------------

class WaymoImporter(BaseAnnotationImporter):
    format_name = "waymo"
    description = ("Waymo Open Dataset v2 perception segments (Parquet) as lidar "
                   "sequences with ego poses, boxes and cameras")
    file_extensions = [".parquet"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and "waymo_datasets" in data

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        found = find_datasets(Path(root))
        if not found:
            raise ValueError(f"No Waymo Open Dataset v2 folder under {root}: it holds "
                             f"{', '.join(c + '/' for c in REQUIRED)} with one "
                             "<segment>.parquet each.")
        return self.parse({"waymo_datasets": found}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        import shutil
        from potato.importers.mcap_importer import _safe_name, _unique
        if not self.detect(data):
            raise ValueError("Not a Waymo Open Dataset v2 folder.")
        options = options or {}
        out_dir = options.get("output_dir")
        if not out_dir:
            raise ValueError("A Waymo import writes the clouds and pictures it computes, so "
                             "it needs --output-dir.")
        media_root = os.path.abspath(os.path.join(out_dir, "media"))
        wanted = set(_list(options.get("segments"), "--waymo-segments", "segment") or ())
        lidars = _names(options.get("lidars"), LASERS, "lidar", "--waymo-lidars")
        if lidars == []:
            raise ValueError("--waymo-lidars none leaves nothing to import.")
        # A sensor named on the command line and missing is worth a warning;
        # one of the defaults a segment does not have is not.
        named = {"lidars": lidars is not None}
        lidars = lidars if lidars is not None else sorted(LASERS)
        cameras = _names(options.get("cameras"), CAMERAS, "camera", "--waymo-cameras")
        named["cameras"] = cameras is not None
        cameras = cameras if cameras is not None else sorted(CAMERAS)
        returns_opt = str(options.get("returns") or "1").strip().lower()
        if returns_opt not in ("1", "both"):
            raise ValueError(f"--waymo-returns is 1 or both, not {returns_opt!r}")
        returns = (1,) if returns_opt == "1" else (1, 2)
        raw_stride = options.get("stride")
        stride = 1 if raw_stride is None else int(raw_stride)
        if stride < 1:
            raise ValueError(f"the stride must be at least 1, not {stride}")

        result = ImportResult()
        labels: Dict[str, dict] = {}
        counts = {"tracks": 0, "frames": 0}
        used: set = set()
        seen_any = False
        for ds in data["waymo_datasets"]:
            missing = [c + "/" for c in REQUIRED if not (ds / c).is_dir()]
            if missing:
                result.warnings.append(f"{ds}: no {', '.join(missing)} folder, so none of "
                                       "its segments can be imported.")
                continue
            complete, partial = segments(ds)
            for seg, lacking in partial.items():
                if wanted and seg not in wanted:
                    continue
                seen_any = True
                result.warnings.append(
                    f"Segment {seg}: no {', '.join(f'{c}/{seg}.parquet' for c in lacking)}; "
                    "skipped.")
            for seg in complete:
                if wanted and seg not in wanted:
                    continue
                seen_any = True
                stem = _unique(_safe_name(seg), str(ds / seg), used)
                # Written beside media/ and moved in only when the whole
                # segment imports, so a failure leaves nothing behind.
                staging = os.path.join(media_root, f".staging-{stem}")
                shutil.rmtree(staging, ignore_errors=True)
                try:
                    item = self._segment(ds, seg, stem, staging, lidars, returns, cameras,
                                         stride, dict(options, _named=named), counts,
                                         result.warnings)
                    if item is not None:
                        _publish(staging, media_root)
                except (ValueError, OSError) as e:
                    result.warnings.append(f"Segment {seg}: {e}; skipped.")
                    continue
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
                if item is None:
                    continue
                for obj in item.objects:
                    labels.setdefault(obj["label"], {"name": obj["label"]})
                result.images.append(item)
        if not result.images:
            raise ValueError("No segment could be imported"
                             + (f" (asked for {', '.join(sorted(wanted))})"
                                if wanted and not seen_any else "")
                             + (": " + "; ".join(result.warnings[:3]) if result.warnings
                                else ""))
        result.labels = [labels[n] for n in sorted(labels)]
        result.tools = ["cuboid_3d"]
        result.project = {
            "annotation_type": "spatial_annotation",
            "source_field": "point_cloud",
            "text_key": "notes",
            "media_root": media_root,
            "noun": "segment",
            "scheme": {"calibration_field": "calibration"},
        }
        result.summarize(num_tracks=counts["tracks"], num_frames=counts["frames"])
        return result

    # -- one segment ---------------------------------------------------------

    def _segment(self, ds: Path, seg: str, stem: str, staging: str, lidars, returns,
                 cameras, stride, options, counts, warnings) -> Optional[ImportedImage]:
        import numpy as np
        from potato.importers.mcap_importer import _inside

        def comp(name: str) -> Path:
            return ds / name / f"{seg}.parquet"

        V = "VehiclePoseComponent"
        vp = _table(comp("vehicle_pose"), [TS, _c(V, "world_from_vehicle.transform")])
        pose_of: Dict[int, List[List[float]]] = {}
        for ts, m in zip(vp[TS], vp[_c(V, "world_from_vehicle.transform")]):
            if m is not None:
                pose_of[int(ts)] = _matrix16(m)
        if not pose_of:
            raise ValueError("vehicle_pose has no rows")

        L = "LiDARCalibrationComponent"
        cal = _table(comp("lidar_calibration"),
                     [LASER, _c(L, "extrinsic.transform"), _c(L, "beam_inclination.min"),
                      _c(L, "beam_inclination.max"), _c(L, "beam_inclination.values")])
        calib = {}
        for i, laser in enumerate(cal[LASER]):
            calib[int(laser)] = {
                "extrinsic": _matrix16(cal[_c(L, "extrinsic.transform")][i]),
                "min": cal[_c(L, "beam_inclination.min")][i],
                "max": cal[_c(L, "beam_inclination.max")][i],
                "values": cal[_c(L, "beam_inclination.values")][i]}
        uncalibrated = [LASERS[x] for x in lidars if x not in calib]
        if uncalibrated and options["_named"]["lidars"]:
            warnings.append(f"Segment {seg}: no calibration for {', '.join(uncalibrated)}; "
                            "left out.")
        use = [x for x in lidars if x in calib]
        if not use:
            raise ValueError("none of the lidars asked for has a calibration")

        # Which frames, from the key columns alone.
        lidar_path = comp("lidar")
        R = "LiDARComponent"
        use_returns = list(returns)
        if 2 in use_returns:
            names = set(_open(lidar_path).schema_arrow.names)
            if not {_c(R, "range_image_return2.values"),
                    _c(R, "range_image_return2.shape")} <= names:
                warnings.append(f"Segment {seg}: {_where(lidar_path)} has no second return; "
                                "the first return only.")
                use_returns = [1]
        keys = _table(lidar_path, [TS, LASER])
        pairs = {(int(t), int(la)) for t, la in zip(keys[TS], keys[LASER]) if int(la) in use}
        lidar_ts = sorted({t for t, _ in pairs})
        chosen = set(lidar_ts[::stride])
        no_pose = sorted(t for t in chosen if t not in pose_of)
        wanted_ts = chosen - set(no_pose)
        expected: Dict[int, int] = {}
        for t, _ in pairs:
            if t in wanted_ts:
                expected[t] = expected.get(t, 0) + 1

        # The top laser's per-pixel poses, read alongside: both files list
        # frames in time order, so the buffer holds a frame or two.
        P = "LiDARPoseComponent"
        pose_cols = [TS, LASER, _c(P, "range_image_return1.values"),
                     _c(P, "range_image_return1.shape")]
        pose_iter = None
        if TOP in use and any(la == TOP for _, la in pairs):
            pose_iter = iter(_stream(comp("lidar_pose"), pose_cols))
        pending: Dict[int, Any] = {}

        def pixel_pose(ts):
            if ts in pending:
                return pending.pop(ts)
            if pose_iter is None:
                return None
            for row in pose_iter:
                t = int(_value(row[TS]))
                if int(_value(row[LASER])) != TOP or t not in wanted_ts:
                    continue
                pp = _shaped(_floats(row[pose_cols[2]], "float32"), _value(row[pose_cols[3]]),
                             f"the {_where(comp('lidar_pose'))} pose image at {t}")
                if t == ts:
                    return pp
                pending[t] = pp
            return None

        cols = [TS, LASER]
        for r in use_returns:
            cols += [_c(R, f"range_image_return{r}.values"), _c(R, f"range_image_return{r}.shape")]
        lidar_dir = os.path.join(stem, "lidar")
        parts: Dict[int, list] = {}
        written: Dict[int, str] = {}
        done = set()
        no_pixel_pose = dropped = empty = 0
        second_seen = False

        def flush(ts):
            nonlocal empty
            got = parts.pop(ts, [])
            xyz = np.concatenate([g[0] for g in got]) if got else np.zeros((0, 3))
            if not len(xyz):
                empty += 1
                return
            inten = np.concatenate([g[1] for g in got])
            rel = os.path.join(lidar_dir, f"{ts}.feather")
            self._write_cloud(_inside(staging, rel), xyz, inten)
            written[ts] = rel

        for row in _stream(lidar_path, cols):
            ts, laser = int(_value(row[TS])), int(_value(row[LASER]))
            if laser not in use or ts not in wanted_ts or (ts, laser) in done:
                continue
            done.add((ts, laser))
            c = calib[laser]
            pp = None
            if laser == TOP and pose_iter is not None:
                pp = pixel_pose(ts)
                if pp is None:
                    no_pixel_pose += 1
            bucket = parts.setdefault(ts, [])
            for r in use_returns:
                ri = _shaped(_floats(row[_c(R, f"range_image_return{r}.values")], "float32"),
                             _value(row[_c(R, f"range_image_return{r}.shape")]),
                             f"the {LASERS.get(laser, laser)} range image at {ts}")
                if ri is None:
                    continue
                second_seen = second_seen or r == 2
                inc = inclinations(c["min"], c["max"], c["values"], ri.shape[0])
                xyz, inten = range_image_points(ri, c["extrinsic"], inc, pp,
                                                pose_of[ts] if pp is not None else None)
                # NaN is not <= 0, so a NaN range counts as a return here.
                dropped += int(np.count_nonzero(~(ri[..., 0] <= 0))) - len(xyz)
                bucket.append((xyz, inten))
            expected[ts] -= 1
            if expected[ts] == 0:
                flush(ts)
        for ts in list(parts):
            flush(ts)

        if 2 in use_returns and done and not second_seen:
            warnings.append(f"Segment {seg}: {_where(lidar_path)} holds no second-return "
                            "values; the first return only.")
        if no_pose:
            warnings.append(f"Segment {seg}: left out {len(no_pose)} frame(s) with no "
                            "vehicle pose.")
        if no_pixel_pose:
            warnings.append(f"Segment {seg}: {no_pixel_pose} top-lidar sweep(s) have no "
                            "per-pixel pose; their points are not corrected for the "
                            "vehicle's motion during the sweep.")
        if dropped:
            warnings.append(f"Segment {seg}: left out {dropped} return(s) with a non-finite "
                            "range, intensity or pose.")
        if empty:
            warnings.append(f"Segment {seg}: left out {empty} frame(s) with no returns.")
        kept_ts = sorted(written)
        if not kept_ts:
            warnings.append(f"Segment {seg}: no lidar frames; skipped.")
            return None
        frames = [apply_url_prefix(written[t].replace(os.sep, "/"), options) for t in kept_ts]
        poses = [[[round(v, 9) for v in row] for row in pose_of[t]] for t in kept_ts]
        frame_of = {ts: k for k, ts in enumerate(kept_ts)}

        objects, tracks = self._boxes(comp("lidar_box"), frame_of, set(lidar_ts), poses, seg,
                                      warnings)
        extra: Dict[str, Any] = {"point_cloud": {"frames": frames, "poses": poses}}
        cams = self._cameras(ds, seg, stem, staging, cameras, kept_ts, poses, options,
                             warnings)
        if cams:
            extra["calibration"] = {"cameras": cams}
        about = self._stats(comp("stats"))
        extra["notes"] = (f"Waymo segment {seg} ({len(frames)} frames, {len(tracks)} tracks"
                          + (f"; {about}" if about else "") + ")")
        counts["tracks"] += len(tracks)
        counts["frames"] += len(frames)
        objects.sort(key=lambda o: (o["frame"], o["track_id"]))
        return ImportedImage(instance_id=stem, file_name=stem, width=0, height=0,
                             objects=objects, extra=extra)

    @staticmethod
    def _write_cloud(dest: str, xyz, intensity) -> None:
        import numpy as np
        import pyarrow as pa
        import pyarrow.feather as feather
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        table = pa.table({"x": xyz[:, 0].astype(np.float32),
                          "y": xyz[:, 1].astype(np.float32),
                          "z": xyz[:, 2].astype(np.float32),
                          "intensity": np.asarray(intensity, dtype=np.float32)})
        feather.write_feather(table, dest, version=2)

    def _boxes(self, path: Path, frame_of, lidar_ts, poses, seg, warnings):
        from potato.export.spatial_utils import to_client_spatial_object
        from potato.media.poses import transform_object
        objects: List[dict] = []
        tracks: set = set()
        if not path.is_file():
            warnings.append(f"Segment {seg}: no lidar_box file (a test-split segment?); "
                            "imported without boxes.")
            return objects, tracks
        B = "LiDARBoxComponent"
        t = _table(path, [TS, "key.laser_object_id", _c(B, "box.center.x"),
                          _c(B, "box.center.y"), _c(B, "box.center.z"), _c(B, "box.size.x"),
                          _c(B, "box.size.y"), _c(B, "box.size.z"), _c(B, "box.heading"),
                          _c(B, "type"), _c(B, "num_lidar_points_in_box")])
        bad = unmatched = 0
        for i, ts in enumerate(t[TS]):
            k = frame_of.get(int(ts))
            if k is None:
                # A frame left out (by the stride, or for want of a pose) is
                # expected; a time with no lidar frame at all is not.
                if int(ts) not in lidar_ts:
                    unmatched += 1
                continue
            vals = [t[_c(B, f)][i] for f in ("box.center.x", "box.center.y", "box.center.z",
                                              "box.size.x", "box.size.y", "box.size.z",
                                              "box.heading")]
            if any(v is None or not math.isfinite(float(v)) for v in vals):
                bad += 1
                continue
            cx, cy, cz, sx, sy, sz, heading = (float(v) for v in vals)
            half = heading / 2.0
            box = transform_object({"center": [cx, cy, cz],
                                    "rotation": (0.0, 0.0, math.sin(half), math.cos(half)),
                                    "points": None}, poses[k])
            label = BOX_TYPES.get(int(t[_c(B, "type")][i] or 0), "unknown")
            obj = to_client_spatial_object(
                "cuboid_3d", label, track_id=str(t["key.laser_object_id"][i]),
                center=[round(float(v), 6) for v in box["center"]],
                size=[sx, sy, sz],
                rotation=[round(float(v), 9) for v in box["rotation"]])
            if obj is None:
                bad += 1
                continue
            obj["frame"] = k
            n = t[_c(B, "num_lidar_points_in_box")][i]
            if n is not None:
                obj["attributes"] = {"num_lidar_points_in_box": int(n)}
            objects.append(obj)
            tracks.add(obj["track_id"])
        if bad:
            warnings.append(f"Segment {seg}: left out {bad} box(es) with missing or "
                            "non-finite values.")
        if unmatched:
            warnings.append(f"Segment {seg}: left out {unmatched} box(es) at times with no "
                            "lidar frame.")
        return objects, tracks

    def _cameras(self, ds, seg, stem, staging, cameras, kept_ts, poses, options,
                 warnings) -> List[dict]:
        from potato.importers.mcap_importer import _inside, _mul
        from potato.media.poses import invert
        if not cameras:
            return []
        cal_path = ds / "camera_calibration" / f"{seg}.parquet"
        img_path = ds / "camera_image" / f"{seg}.parquet"
        if not cal_path.is_file() or not img_path.is_file():
            warnings.append(f"Segment {seg}: no camera_calibration or camera_image file; "
                            "pictures left out.")
            return []
        C = "CameraCalibrationComponent"
        cal = _table(cal_path, [CAMERA, _c(C, "extrinsic.transform"), _c(C, "width"),
                                _c(C, "height")]
                     + [_c(C, f"intrinsic.{k}") for k in ("f_u", "f_v", "c_u", "c_v", "k1",
                                                          "k2", "p1", "p2", "k3")])
        calib = {int(n): i for i, n in enumerate(cal[CAMERA])}
        mounts: Dict[int, List[List[float]]] = {}
        for cam in cameras:
            name = CAMERAS[cam]
            if cam not in calib:
                if options["_named"]["cameras"]:
                    warnings.append(f"Segment {seg}: camera {name} has no calibration; "
                                    "left out.")
                continue
            try:
                mounts[cam] = camera_from_vehicle(
                    [v for row in _matrix16(cal[_c(C, "extrinsic.transform")][calib[cam]])
                     for v in row])
            except ValueError as e:
                warnings.append(f"Segment {seg}: camera {name}: {e}; left out.")
        if not mounts:
            return []

        # One pass over the pictures, writing those at the imported frames.
        I = "CameraImageComponent"
        cols = [TS, CAMERA, _c(I, "image"), _c(I, "pose.transform")]
        frame_set = set(kept_ts)
        shots: Dict[int, Dict[int, Tuple[str, List[List[float]]]]] = {c: {} for c in mounts}
        for row in _stream(img_path, cols):
            cam, ts = int(_value(row[CAMERA])), int(_value(row[TS]))
            if cam not in mounts or ts not in frame_set or ts in shots[cam]:
                continue
            blob, pic_pose = _value(row[cols[2]]), _value(row[cols[3]])
            if not blob or pic_pose is None:
                continue
            try:
                vehicle_at_pic = _matrix16(pic_pose)
            except ValueError:
                continue
            rel = os.path.join(stem, CAMERAS[cam], f"{ts}.jpg")
            dest = _inside(staging, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(blob)
            shots[cam][ts] = (apply_url_prefix(rel.replace(os.sep, "/"), options),
                              vehicle_at_pic)

        out = []
        for cam, cam_from_vehicle in mounts.items():
            name, i = CAMERAS[cam], calib[cam]
            images, rts = [], []
            for ts, pose in zip(kept_ts, poses):
                shot = shots[cam].get(ts)
                if shot is None:
                    images.append("")
                    rts.append(None)
                    continue
                images.append(shot[0])
                # frame's vehicle -> world -> vehicle at the picture -> camera
                rts.append(_mul(cam_from_vehicle, _mul(invert(shot[1]), pose)))
            first = next((r for r in rts if r is not None), None)
            if first is None:
                warnings.append(f"Segment {seg}: camera {name} has no picture at the "
                                "imported frames; left out.")
                continue
            k = {f: float(cal[_c(C, f"intrinsic.{f}")][i] or 0.0)
                 for f in ("f_u", "f_v", "c_u", "c_v", "k1", "k2", "p1", "p2", "k3")}
            out.append({"name": name,
                        "intrinsics": [[k["f_u"], 0.0, k["c_u"]],
                                       [0.0, k["f_v"], k["c_v"]],
                                       [0.0, 0.0, 1.0]],
                        "distortion": [k["k1"], k["k2"], k["p1"], k["p2"], k["k3"]],
                        "extrinsics": [list(r) for r in first[:3]],
                        "frame_extrinsics": [[list(r) for r in (rt or first)[:3]]
                                             for rt in rts],
                        "width": int(cal[_c(C, "width")][i]),
                        "height": int(cal[_c(C, "height")][i]),
                        "image": images})
        return out

    @staticmethod
    def _stats(path: Path) -> str:
        if not path.is_file():
            return ""
        S = "StatsComponent"
        try:
            t = _table(path, [_c(S, "location"), _c(S, "time_of_day"), _c(S, "weather")])
        except (ValueError, OSError):
            return ""
        if not t[_c(S, "location")]:
            return ""
        parts = [t[_c(S, f)][0] for f in ("location", "time_of_day", "weather")]
        return ", ".join(str(p) for p in parts if p)


def _publish(staging: str, media_root: str) -> None:
    """Move every file under *staging* to the same place under *media_root*,
    replacing a file a previous import wrote there."""
    from potato.importers.mcap_importer import _inside
    for folder, _dirs, files in os.walk(staging):
        for name in files:
            src = os.path.join(folder, name)
            dest = _inside(media_root, os.path.relpath(src, staging))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.replace(src, dest)
