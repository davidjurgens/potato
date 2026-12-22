"""
ROS 2 recordings in MCAP as point-cloud sequences, with ego poses and
camera pictures.

An MCAP file (``.mcap``, or a ROS 2 bag folder holding one or more) is a log
of timestamped messages on topics. This importer reads the ROS 2 (CDR)
messages it needs with ``mcap`` and ``mcap-ros2-support`` (the ``lidar``
extra) and writes what the viewer reads:

* each ``sensor_msgs/msg/PointCloud2`` message on the lidar topic becomes a
  frame, written as a KITTI-style ``.bin`` (float32 x, y, z, intensity;
  intensity 0 when the cloud has none, points with a non-finite coordinate
  left out) under ``<output>/media/<recording>/<topic>/``;
* the frames are cut into items of ``frames_per_item`` frames (``stride``
  keeps every Nth cloud), each item a sequence;
* **ego poses** come from ``/tf`` and ``/tf_static`` (``tf2_msgs/msg/TFMessage``)
  and, when ``odometry_topic`` is given, ``nav_msgs/msg/Odometry``: the
  cloud's frame (its ``header.frame_id``) is looked up in the world frame at
  the cloud's own stamp, translation interpolated linearly and rotation by
  slerp between the two nearest transforms. The world frame is
  ``world_frame`` when given, otherwise the root of the cloud frame's tree
  when the chain to it moves (a static chain gives no poses: the clouds stay
  in the sensor frame);
* each camera topic (``sensor_msgs/msg/CompressedImage``, or ``Image`` in
  ``rgb8``, ``bgr8`` or ``mono8``) gives each frame the picture nearest in
  time within ``max_skew`` seconds. With a ``CameraInfo`` in the same
  namespace and the camera's frame in the transform tree, the item gets a
  calibration: the intrinsics and distortion from ``CameraInfo``, and per
  frame the transform from that sweep's lidar to the camera at the
  picture's own stamp, through the world frame when there is one.

Nothing is labelled: a recording has no boxes. Messages in other encodings
(ROS 1, Protobuf, JSON) are not read.
"""

from __future__ import annotations

import bisect
import logging
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ._common import apply_url_prefix
from .base import BaseAnnotationImporter, ImportedImage, ImportResult

logger = logging.getLogger(__name__)

MAGIC = b"\x89MCAP0\r\n"
CLOUD = "sensor_msgs/msg/PointCloud2"
COMPRESSED = "sensor_msgs/msg/CompressedImage"
RAW_IMAGE = "sensor_msgs/msg/Image"
CAMERA_INFO = "sensor_msgs/msg/CameraInfo"
TF = "tf2_msgs/msg/TFMessage"
ODOMETRY = "nav_msgs/msg/Odometry"
#: PointField datatypes to numpy codes.
DATATYPES = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 8: "f8"}
INTENSITY_NAMES = ("intensity", "i", "reflectivity", "reflectance")
#: How far outside its transforms' time span a lookup may still clamp.
TF_SLACK_S = 0.1
#: Float slack on time comparisons (stamps are sums of seconds and nanoseconds).
EPS = 1e-9


def is_mcap(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def _natural(path: str):
    """``bag_2.mcap`` before ``bag_10.mcap``."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t)
            for t in re.split(r"(\d+)", Path(path).name)]


def mcap_files(path: str) -> List[str]:
    """The MCAP files at *path*: the file itself, or a bag folder's. A bag's
    ``metadata.yaml`` lists its files in order (``relative_file_paths``), and
    then only those are read; without it, every ``.mcap`` in split order
    (``<bag>_0``, ``<bag>_1``, ... ``<bag>_10``)."""
    if os.path.isfile(path):
        return [path] if is_mcap(path) else []
    folder = Path(path).resolve()

    def inside(p: Path) -> bool:
        # A file in the folder, not a link that leads out of it.
        return folder in p.resolve().parents and is_mcap(str(p.resolve()))

    listed = _listed(path)
    if listed:
        return [str((Path(path) / rel).resolve()) for rel in listed
                if inside(Path(path) / rel)]
    return sorted((str(p.resolve()) for p in Path(path).glob("*.mcap") if inside(p)),
                  key=_natural)


def _listed(path: str) -> List[str]:
    """The files a bag's ``metadata.yaml`` names (``relative_file_paths``);
    empty when there is none or it cannot be read."""
    meta = Path(path) / "metadata.yaml"
    if not meta.is_file():
        return []
    try:
        import yaml
        info = (yaml.safe_load(meta.read_text(encoding="utf-8")) or {}).get(
            "rosbag2_bagfile_information") or {}
        listed = info.get("relative_file_paths") or []
        if isinstance(listed, str):
            listed = [listed]
        return [str(f) for f in listed]
    except Exception:  # noqa: BLE001 - another tool's metadata.yaml must not break detection
        return []


# ------------------------------------------------------------------ geometry

def _quat_matrix(q) -> List[List[float]]:
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def _matrix(t, q) -> List[List[float]]:
    r = _quat_matrix(q)
    return [r[0] + [t[0]], r[1] + [t[1]], r[2] + [t[2]], [0.0, 0.0, 0.0, 1.0]]


def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _slerp(q0, q1, f):
    dot = sum(a * b for a, b in zip(q0, q1))
    if dot < 0:
        q1, dot = [-v for v in q1], -dot
    if dot > 0.9995:
        q = [a + f * (b - a) for a, b in zip(q0, q1)]
    else:
        th = math.acos(dot)
        s0, s1 = math.sin((1 - f) * th) / math.sin(th), math.sin(f * th) / math.sin(th)
        q = [s0 * a + s1 * b for a, b in zip(q0, q1)]
    n = math.sqrt(sum(v * v for v in q)) or 1.0
    return [v / n for v in q]


class TransformTree:
    """``/tf``-style transforms, child to parent, looked up at a time.

    A frame has one parent. A transform naming a second parent, or one that
    would close a loop, is not used, and :attr:`conflicts` counts it so the
    import can say so. Samples from a preferred source (an odometry topic the
    user named) replace the ``/tf`` samples of the same frame."""

    def __init__(self) -> None:
        self.static: Dict[str, Tuple[str, list, list]] = {}
        self.dynamic: Dict[str, Tuple[str, List[float], List[tuple]]] = {}
        #: ``{(child, kept parent, refused parent): count}``
        self.conflicts: Dict[Tuple[str, str, str], int] = {}
        self._source: Dict[str, str] = {}
        #: ``{child: (the /tf parent, the preferred source's parent)}`` for
        #: the frames whose ``/tf`` samples a preferred source replaced
        self.replaced: Dict[str, Tuple[Optional[str], Optional[str]]] = {}

    def _refuse(self, child: str, kept: str, refused: str) -> None:
        key = (child, kept, refused)
        self.conflicts[key] = self.conflicts.get(key, 0) + 1

    def add(self, parent: str, child: str, stamp: float, t, q, static: bool,
            source: str = "tf") -> None:
        parent, child = parent.lstrip("/"), child.lstrip("/")
        if not parent or not child or parent == child:
            return
        if not static:
            if source != "tf" and self._source.get(child) == "tf":
                # The named odometry topic wins over /tf for this frame,
                # whatever parent /tf gave it.
                old = self.dynamic.pop(child, None)
                self._source.pop(child, None)
                self.replaced[child] = (old[0] if old else None, parent)
            elif source == "tf" and self._source.get(child, "tf") != "tf":
                self.replaced.setdefault(child, (parent, self.parent(child)))
                return
        current = self.parent(child)
        if current is not None and current != parent:
            self._refuse(child, current, parent)
            return
        if current is None and child in self.chain(parent):
            self._refuse(child, "(none: it would close a loop)", parent)
            return
        if static:
            self.static[child] = (parent, list(t), list(q))
            return
        self._source[child] = source
        entry = self.dynamic.setdefault(child, (parent, [], []))
        i = bisect.bisect(entry[1], stamp)
        entry[1].insert(i, stamp)
        entry[2].insert(i, (list(t), list(q)))

    def parent(self, frame: str) -> Optional[str]:
        if frame in self.dynamic:
            return self.dynamic[frame][0]
        if frame in self.static:
            return self.static[frame][0]
        return None

    def chain(self, frame: str) -> List[str]:
        out, seen = [frame], {frame}
        while True:
            p = self.parent(out[-1])
            if p is None or p in seen:
                return out
            out.append(p)
            seen.add(p)

    def moves(self, frame: str, root: str) -> bool:
        for f in self.chain(frame):
            if f == root:
                return False
            if f in self.dynamic and len(self.dynamic[f][1]) > 1:
                return True
        return False

    def _edge(self, child: str, stamp: float):
        if child in self.dynamic:
            _parent, stamps, values = self.dynamic[child]
            i = bisect.bisect(stamps, stamp)
            if len(stamps) == 1:
                # Published once (a map -> odom alignment, say): it holds.
                t, q = values[0]
            elif i == 0:
                if stamps[0] - stamp > TF_SLACK_S + EPS:
                    return None
                t, q = values[0]
            elif i == len(stamps):
                if stamp - stamps[-1] > TF_SLACK_S + EPS:
                    return None
                t, q = values[-1]
            else:
                f = (stamp - stamps[i - 1]) / ((stamps[i] - stamps[i - 1]) or 1.0)
                (t0, q0), (t1, q1) = values[i - 1], values[i]
                t = [a + f * (b - a) for a, b in zip(t0, t1)]
                q = _slerp(q0, q1, f)
            return _matrix(t, q)
        _parent, t, q = self.static[child]
        return _matrix(t, q)

    def lookup(self, frame: str, target: str, stamp: float) -> Optional[List[List[float]]]:
        """The transform taking points in *frame* into *target* at *stamp*;
        None when *target* is not above *frame* or a transform is missing."""
        frame, target = frame.lstrip("/"), target.lstrip("/")
        m = [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]
        if frame == target:
            return m
        chain = self.chain(frame)
        if target not in chain:
            return None
        for child in chain[:chain.index(target)]:
            edge = self._edge(child, stamp)
            if edge is None:
                return None
            m = _mul(edge, m)
        return m

    def between(self, src: str, dst: str, stamp_src: float, stamp_dst: float,
                world: Optional[str]) -> Optional[List[List[float]]]:
        """Points in *src* at *stamp_src* into *dst* at *stamp_dst*, through
        *world* (or the two frames' common root when there is none)."""
        from potato.media.poses import invert
        via = world
        if via is None:
            a, b = self.chain(src.lstrip("/")), set(self.chain(dst.lstrip("/")))
            via = next((f for f in a if f in b), None)
            if via is None:
                return None
        to_world = self.lookup(src, via, stamp_src)
        dst_world = self.lookup(dst, via, stamp_dst)
        if to_world is None or dst_world is None:
            return None
        return _mul(invert(dst_world), to_world)


# ------------------------------------------------------------------ messages

def _stamp(header) -> float:
    return float(header.stamp.sec) + float(header.stamp.nanosec) * 1e-9


def cloud_points(msg):
    """A PointCloud2 as an ``(N, 4)`` float32 array: x, y, z, intensity."""
    import numpy as np
    fields = {f.name: f for f in msg.fields}
    if not all(k in fields for k in ("x", "y", "z")):
        raise ValueError("the cloud has no x, y and z fields")
    order = ">" if msg.is_bigendian else "<"
    names, formats, offsets = [], [], []
    inten = next((n for n in INTENSITY_NAMES if n in fields), None)
    for name in ("x", "y", "z") + ((inten,) if inten else ()):
        f = fields[name]
        code = DATATYPES.get(int(f.datatype))
        if code is None:
            raise ValueError(f"field {name} has datatype {f.datatype}")
        names.append(name)
        formats.append(order + code if code not in ("i1", "u1") else code)
        offsets.append(int(f.offset))
    step, width, height = int(msg.point_step), int(msg.width), int(msg.height)
    row_step = int(msg.row_step) or width * step
    data = bytes(msg.data)
    sizes = [np.dtype(f).itemsize for f in formats]
    if step <= 0 or any(o + z > step for o, z in zip(offsets, sizes)) \
            or row_step < width * step:
        raise ValueError("the cloud's field offsets or row length do not fit its points")
    if height and len(data) < (height - 1) * row_step + width * step:
        raise ValueError("the cloud's data is shorter than its points")
    dtype = np.dtype({"names": names, "formats": formats, "offsets": offsets,
                      "itemsize": step})
    # Rows may be padded (row_step > width * point_step).
    rows = [np.frombuffer(data, dtype=dtype, count=width, offset=r * row_step)
            for r in range(height)]
    arr = np.concatenate(rows) if rows else np.zeros(0, dtype=dtype)
    out = np.zeros((len(arr), 4), dtype=np.float32)
    # A float64 value beyond float32 becomes inf here and is dropped below.
    with np.errstate(over="ignore", invalid="ignore"):
        for k, name in enumerate(("x", "y", "z")):
            out[:, k] = arr[name]
        if inten:
            out[:, 3] = arr[inten]
    return out[np.isfinite(out[:, :3]).all(axis=1)]


def _image_bytes(schema_name: str, msg) -> Tuple[Optional[bytes], str]:
    """``(encoded picture, extension)``; ``(None, why)`` when unreadable."""
    if schema_name == COMPRESSED:
        fmt = str(getattr(msg, "format", "") or "").lower()
        ext = ".png" if "png" in fmt else ".jpg"
        return bytes(msg.data), ext
    enc = str(msg.encoding).lower()
    # encoding: (channels, bytes per channel)
    layouts = {"rgb8": (3, 1), "bgr8": (3, 1), "rgba8": (4, 1), "bgra8": (4, 1),
               "mono8": (1, 1), "mono16": (1, 2)}
    if enc not in layouts:
        return None, f"encoding {msg.encoding}"
    try:
        import io
        import numpy as np
        from PIL import Image
    except ImportError:
        return None, "Pillow is not installed"
    ch, depth = layouts[enc]
    w, h, step = int(msg.width), int(msg.height), int(msg.step)
    data = bytes(msg.data)
    if w <= 0 or h <= 0 or step < w * ch * depth or len(data) < h * step:
        return None, f"a {w}x{h} {enc} picture with step {step} and {len(data)} bytes"
    if depth == 1:
        arr = np.frombuffer(data, dtype=np.uint8)
    else:
        arr = np.frombuffer(data, dtype=">u2" if int(getattr(msg, "is_bigendian", 0))
                            else "<u2").astype(np.uint16)
        step //= 2
    arr = arr[: h * step].reshape(h, step)[:, : w * ch].reshape(h, w, ch)
    if enc in ("bgr8", "bgra8"):
        arr = arr[:, :, [2, 1, 0] + ([3] if ch == 4 else [])]
    buf = io.BytesIO()
    if ch == 1:
        # uint8 reads as L, uint16 as I;16.
        img = Image.fromarray(np.ascontiguousarray(arr[:, :, 0]))
    else:
        img = Image.fromarray(np.ascontiguousarray(arr))
    img.save(buf, format="PNG")
    return buf.getvalue(), ".png"


def _safe_name(text: str) -> str:
    """A topic or recording name as one path part: never empty, never a
    dot-only name such as ``..``, never hidden."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", text.strip("/")).lstrip(".")
    return name if name.strip("._-") else "topic"


def _unique(name: str, raw: str, used: set) -> str:
    """*name*, or *name* plus a short hash of *raw* when it is taken."""
    if name in used:
        import hashlib
        name = f"{name}_{hashlib.sha1(raw.encode()).hexdigest()[:6]}"
    used.add(name)
    return name


def _inside(root: str, rel: str) -> str:
    """The absolute path of *rel* under *root*; refuses anything outside."""
    dest = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([dest, os.path.realpath(root)]) != os.path.realpath(root):
        raise ValueError(f"{rel!r} would be written outside {root}")
    return dest


def _namespace(topic: str) -> str:
    """``/cam/front/image_raw/compressed`` -> ``/cam/front``."""
    parts = [p for p in topic.split("/") if p]
    while parts and parts[-1] in ("compressed", "image_raw", "image_rect", "image_color",
                                  "image_rect_color", "image", "camera_info"):
        parts.pop()
    return "/" + "/".join(parts)


class MCAPImporter(BaseAnnotationImporter):
    @staticmethod
    def _world(tree: "TransformTree", lidar_frame: str, options, path) -> Optional[str]:
        """The frame poses are given in, or None for no poses."""
        world = options.get("world_frame")
        if world:
            world = str(world).lstrip("/")
            if world not in tree.chain(lidar_frame):
                raise ValueError(f"{path}: {world} is not above {lidar_frame} in the "
                                 f"transform tree ({' -> '.join(tree.chain(lidar_frame))}).")
            return world
        root = tree.chain(lidar_frame)[-1]
        return root if root != lidar_frame and tree.moves(lidar_frame, root) else None

    @staticmethod
    def _camera_model(topic: str, info, path: str, warnings: List[str]) -> Optional[dict]:
        """Intrinsics and distortion for the pictures on *topic*. A rectified
        topic (``image_rect*``) is already undistorted: its model is ``P``'s
        left 3x3 with no distortion. Distortion other than ``plumb_bob`` has
        no counterpart here and is left out, with a warning."""
        parts = [p for p in topic.split("/") if p]
        rectified = any(p.startswith("image_rect") for p in parts)
        k = [float(v) for v in info.k]
        d = [float(v) for v in info.d]
        model = str(getattr(info, "distortion_model", "") or "").lower()
        if rectified:
            p = [float(v) for v in info.p]
            if len(p) == 12 and any(p):
                k = [p[0], p[1], p[2], p[4], p[5], p[6], p[8], p[9], p[10]]
                if abs(p[3]) > 1e-9 or abs(p[7]) > 1e-9:
                    # A right stereo camera: P[0,3] = -fx * baseline. The
                    # offset belongs to the rectified frame, not the optical
                    # frame /tf gives, so its points would sit a baseline off.
                    warnings.append(
                        f"{path}: {topic} is the second camera of a stereo pair (its P has "
                        "a translation); its rectified frame is not in /tf, so its overlays "
                        "will be off by the baseline. Use the left camera's topic.")
            else:
                warnings.append(f"{path}: {topic} is rectified but its CameraInfo has no "
                                "P; its K is used.")
            d = []
        elif model not in ("", "plumb_bob", "rational_polynomial") or any(d[5:]):
            # rational_polynomial with k4-k6 zero is plumb_bob.
            warnings.append(
                f"{path}: {topic}'s distortion model is {model or 'unnamed'}, which this "
                "calibration cannot express; its pictures are taken as undistorted, so "
                "points near the edges will be off. Import the rectified topic instead.")
            d = []
        if not any(k):
            warnings.append(f"{path}: {topic}'s CameraInfo has no intrinsics; left out.")
            return None
        return {"K": k, "D": d[:5], "width": int(info.width), "height": int(info.height)}

    format_name = "mcap"
    description = "ROS 2 recordings (MCAP) as lidar sequences with ego poses and camera pictures"
    file_extensions = [".mcap"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and ("recordings" in data or "mcap_files" in data)

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        files = mcap_files(root)
        if not files and os.path.isdir(root) and _listed(root):
            raise ValueError(f"{root}/metadata.yaml lists {', '.join(_listed(root)[:5])}, but "
                             "none of them is an MCAP file inside the folder.")
        if not files:
            raise ValueError(f"No MCAP file at {root}. Point --input at a .mcap file or a "
                             "ROS 2 bag folder holding them.")
        # A bag folder is one recording, split across its files.
        name = Path(root).name if os.path.isdir(root) else Path(root).stem
        return self.parse({"recordings": [(name, files)]}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not an MCAP recording.")
        try:
            from mcap.reader import make_reader
            from mcap_ros2.decoder import DecoderFactory
        except ImportError:
            raise ValueError("Reading MCAP needs the lidar extra: "
                             "pip install 'potato-annotation[lidar]'") from None
        options = options or {}
        out_dir = options.get("output_dir")
        if not out_dir:
            raise ValueError("An MCAP import writes the clouds and pictures it extracts, so "
                             "it needs --output-dir.")
        media_root = os.path.abspath(os.path.join(out_dir, "media"))

        def number(key, default, kind, low, what):
            value = options.get(key)
            value = default if value is None else kind(value)
            if value < low:
                raise ValueError(f"{what} must be at least {low}, not {value}")
            return value
        per_item = number("frames_per_item", 50, int, 1, "frames per item")
        stride = number("stride", 1, int, 1, "the stride")
        max_skew = number("max_skew", 0.05, float, 0.0, "the picture time skew")
        result = ImportResult()
        totals = {"frames": 0, "items": 0}
        recordings = data.get("recordings")
        if recordings is None:
            # Files from different folders are different recordings.
            by_dir: Dict[str, List[str]] = {}
            for f in data["mcap_files"]:
                by_dir.setdefault(os.path.dirname(os.path.abspath(f)), []).append(f)
            recordings = [(Path(d).name if len(fs) > 1 else Path(fs[0]).stem, fs)
                          for d, fs in by_dir.items()]
        used: set = set()
        for name, files in recordings:
            files = list(files)

            def messages(_label, topics, files=files):
                """One pass over *topics* across the recording's files; a
                recording is read a few times so that no more than one cloud
                or picture is held at once."""
                for path in files:
                    with open(path, "rb") as fh:
                        reader = make_reader(fh, decoder_factories=[DecoderFactory()])
                        yield from reader.iter_decoded_messages(topics=topics,
                                                                log_time_order=True)

            summaries = []
            for path in files:
                with open(path, "rb") as fh:
                    summary = make_reader(fh).get_summary()
                if summary is None:
                    raise ValueError(f"{path} has no summary section; re-write it with "
                                     "`mcap recover`.")
                summaries.append(summary)
            stem = _unique(_safe_name(name), "|".join(files), used)
            label = files[0] if len(files) == 1 else f"{name} ({len(files)} files)"
            self._recording(summaries, messages, label, stem, options, media_root, per_item,
                            stride, max_skew, result, totals)
        if not result.images:
            raise ValueError("Nothing could be imported"
                             + (": " + "; ".join(result.warnings[:3]) if result.warnings else ""))
        result.labels = []
        result.tools = ["cuboid_3d"]
        result.project = {
            "annotation_type": "spatial_annotation",
            "source_field": "point_cloud",
            "text_key": "notes",
            "media_root": media_root,
            "noun": "recording segment",
            "scheme": {"calibration_field": "calibration"},
        }
        result.summarize(num_frames=totals["frames"])
        return result

    def _recording(self, summaries, messages, path, name, options, media_root, per_item,
                   stride, max_skew, result, totals) -> None:
        topics: Dict[str, str] = {}
        encodings: Dict[str, str] = {}
        for summary in summaries:
            for ch in summary.channels.values():
                schema = summary.schemas.get(ch.schema_id)
                topics.setdefault(ch.topic, schema.name if schema else "")
                encodings.setdefault(ch.topic, ch.message_encoding)
        stem = name                        # already safe and unique
        used_dirs: set = set()
        lidar = options.get("lidar_topic") or next(
            (t for t, s in sorted(topics.items()) if s == CLOUD), None)
        if not lidar or topics.get(lidar) != CLOUD:
            result.warnings.append(
                f"{path}: no PointCloud2 topic"
                + (f" named {lidar}" if options.get("lidar_topic") else "")
                + f" (topics: {', '.join(sorted(topics)) or 'none'}); skipped.")
            return
        if encodings.get(lidar) != "cdr":
            result.warnings.append(f"{path}: {lidar} is {encodings.get(lidar)}, not ROS 2 "
                                   "CDR; skipped.")
            return
        cam_opt = str(options.get("cameras") or "").strip()
        if cam_opt.lower() == "none":
            cameras: List[str] = []
        elif cam_opt:
            cameras = [c.strip() for c in cam_opt.split(",") if c.strip()]
            unknown = [c for c in cameras if topics.get(c) not in (COMPRESSED, RAW_IMAGE)]
            if unknown:
                raise ValueError(f"Not image topics in {path}: {', '.join(unknown)}")
        else:
            cameras = sorted(t for t, s in topics.items() if s in (COMPRESSED, RAW_IMAGE)
                             and encodings.get(t) == "cdr")
        infos = {t for t, s in topics.items() if s == CAMERA_INFO}
        odom = options.get("odometry_topic")
        if odom and topics.get(odom) != ODOMETRY:
            raise ValueError(f"{odom} is not a nav_msgs/msg/Odometry topic in {path}")
        import numpy as np

        # Pass A: the transform tree and the camera models (small messages).
        tree = TransformTree()
        info_of: Dict[str, Any] = {}
        small = sorted(infos) + [t for t, s in topics.items() if s == TF] + ([odom] if odom else [])
        for schema, channel, _message, msg in (messages(path, small) if small else ()):
            topic, name = channel.topic, schema.name if schema else ""
            if name == TF:
                static = channel.topic.endswith("tf_static")
                for tr in msg.transforms:
                    tree.add(tr.header.frame_id, tr.child_frame_id, _stamp(tr.header),
                             (tr.transform.translation.x, tr.transform.translation.y,
                              tr.transform.translation.z),
                             (tr.transform.rotation.x, tr.transform.rotation.y,
                              tr.transform.rotation.z, tr.transform.rotation.w), static)
            elif topic == odom:
                p = msg.pose.pose
                tree.add(msg.header.frame_id, msg.child_frame_id, _stamp(msg.header),
                         (p.position.x, p.position.y, p.position.z),
                         (p.orientation.x, p.orientation.y, p.orientation.z,
                          p.orientation.w), False, source="odometry")
            elif name == CAMERA_INFO:
                info_of.setdefault(_namespace(topic), msg)
        for (child, kept, refused), n in sorted(tree.conflicts.items()):
            result.warnings.append(
                f"{path}: {n} transform(s) give {child} the parent {refused}, but it already "
                f"has {kept}; a frame has one parent, so those were not used.")
        for child, (tf_parent, odom_parent) in sorted(tree.replaced.items()):
            change = (f" ({tf_parent} -> {child} on /tf becomes {odom_parent} -> {child})"
                      if tf_parent and odom_parent and tf_parent != odom_parent else "")
            result.warnings.append(f"{path}: {odom} replaces the /tf transforms of "
                                   f"{child}{change}.")

        # Pass B: each kept cloud is decoded, posed and written straight away.
        lidar_dir = os.path.join(stem, _unique(_safe_name(lidar), lidar, used_dirs))
        unstamped = 0

        def stamp_of(msg, message) -> float:
            nonlocal unstamped
            t = _stamp(msg.header)
            if t <= 0:
                # A driver that never sets the header stamp: the log time.
                unstamped += 1
                t = message.log_time * 1e-9
            return t
        written_clouds: List[Tuple[float, str, str, Optional[list]]] = []
        world: Optional[str] = None
        world_set = False
        bad = no_pose = n_cloud = 0
        for _schema, _channel, message, msg in messages(path, [lidar]):
            k, n_cloud = n_cloud, n_cloud + 1
            if k % stride:
                continue
            stamp, frame_id = stamp_of(msg, message), msg.header.frame_id
            if not world_set:
                world, world_set = self._world(tree, frame_id.lstrip("/"), options, path), True
            try:
                pts = cloud_points(msg)
            except ValueError as e:
                bad += 1
                if bad == 1:
                    result.warnings.append(f"{path}: a cloud on {lidar} is unreadable ({e}).")
                continue
            pose = None
            if world:
                pose = tree.lookup(frame_id, world, stamp)
                if pose is None:
                    no_pose += 1
                    continue
            rel = os.path.join(lidar_dir, f"{k:06d}.bin")
            dest = _inside(media_root, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            pts.tofile(dest)
            written_clouds.append((stamp, frame_id, rel.replace(os.sep, "/"),
                                   [[round(v, 9) for v in row] for row in pose]
                                   if pose is not None else None))
        if not n_cloud:
            result.warnings.append(f"{path}: {lidar} has no messages; skipped.")
            return
        if bad:
            result.warnings.append(f"{path}: left out {bad} unreadable cloud(s).")
        if no_pose:
            result.warnings.append(
                f"{path}: left out {no_pose} cloud(s) with no transform to {world} at "
                f"their time (more than {TF_SLACK_S} s from the nearest).")
        if not written_clouds:
            return
        # In time order: a recorder may log a sweep after a later one.
        written_clouds.sort(key=lambda c: c[0])
        # What the item stores: the path under media/, behind any URL prefix.
        frames = [apply_url_prefix(c[2], options) for c in written_clouds]
        stamps = [(c[0], c[1]) for c in written_clouds]
        poses = [c[3] for c in written_clouds] if world else []
        lidar_frame = stamps[0][1].lstrip("/")

        # Pass C: picture times only; pass D: the pictures that were matched.
        cam_frames: Dict[str, List[str]] = {}
        cam_rts: Dict[str, List[Optional[list]]] = {}
        cam_meta: Dict[str, dict] = {}
        for topic in cameras:
            times: List[Tuple[float, int, str]] = []
            for n, (_s, _c, message, msg) in enumerate(messages(path, [topic])):
                times.append((stamp_of(msg, message), n, msg.header.frame_id))
            times.sort()
            only = [t[0] for t in times]
            chosen: List[Optional[int]] = []
            for stamp, _frame_id in stamps:
                i = bisect.bisect(only, stamp)
                near = [j for j in (i - 1, i) if 0 <= j < len(only)]
                j = min(near, key=lambda j: abs(only[j] - stamp)) if near else None
                chosen.append(j if j is not None and abs(only[j] - stamp) <= max_skew + EPS
                              else None)
            needed = {times[j][1]: j for j in chosen if j is not None}
            cam_name = _unique(_safe_name(topic), topic, used_dirs)
            cam_dir = os.path.join(stem, cam_name)
            written: Dict[int, str] = {}
            skipped = None
            if needed:
                for n, (schema, _c, _m, msg) in enumerate(messages(path, [topic])):
                    if n not in needed:
                        continue
                    blob, ext = _image_bytes(schema.name if schema else "", msg)
                    if blob is None:
                        skipped = ext
                        continue
                    rel = os.path.join(cam_dir, f"{n:06d}{ext}")
                    dest = _inside(media_root, rel)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with open(dest, "wb") as out:
                        out.write(blob)
                    written[needed[n]] = apply_url_prefix(rel.replace(os.sep, "/"), options)
            images, rts = [], []
            for (stamp, frame_id), j in zip(stamps, chosen):
                if j is None or j not in written:
                    images.append("")
                    rts.append(None)
                    continue
                images.append(written[j])
                rts.append(tree.between(frame_id, times[j][2], stamp, times[j][0], world))
            if skipped:
                result.warnings.append(f"{path}: pictures on {topic} were left out ({skipped}).")
            if not any(images):
                continue
            cam_frames[topic] = images
            cam_rts[topic] = rts
            info = info_of.get(_namespace(topic))
            if info is not None:
                meta = self._camera_model(topic, info, path, result.warnings)
                if meta is not None:
                    cam_meta[topic] = dict(meta, name=cam_name)

        for start in range(0, len(frames), per_item):
            end = min(start + per_item, len(frames))
            part = start // per_item
            iid = f"{stem}_{part:03d}" if len(frames) > per_item else stem
            cloud: Dict[str, Any] = {"frames": frames[start:end]}
            if poses:
                cloud["poses"] = poses[start:end]
            extra: Dict[str, Any] = {
                "point_cloud": cloud,
                "notes": (f"{Path(path).name}, {lidar}: frames {start + 1}-{end} of "
                          f"{len(frames)} ({stamps[start][0]:.3f} to {stamps[end - 1][0]:.3f} s)")}
            cams, no_calibration = [], []
            for topic, images in cam_frames.items():
                meta = cam_meta.get(topic)
                rts = cam_rts[topic][start:end]
                first = next((r for r in rts if r is not None), None)
                if meta is None or first is None:
                    no_calibration.append(topic)
                    continue
                # A picture with no transform at its time is not shown: the
                # first frame's transform would put its points elsewhere.
                shown = [img if rt is not None else "" for img, rt in
                         zip(images[start:end], rts)]
                k = meta["K"]
                cams.append({"name": meta["name"],
                             "intrinsics": [k[0:3], k[3:6], k[6:9]],
                             "distortion": meta["D"] + [0.0] * (5 - len(meta["D"])),
                             "extrinsics": [list(r) for r in first[:3]],
                             "frame_extrinsics": [[list(r) for r in (rt or first)[:3]]
                                                  for rt in rts],
                             "width": meta["width"], "height": meta["height"],
                             "image": shown})
            if cams:
                extra["calibration"] = {"cameras": cams}
            if no_calibration and part == 0:
                result.warnings.append(
                    f"{path}: no calibration for {', '.join(no_calibration)} (no CameraInfo "
                    "in its namespace, or its frame is not in the transform tree); the "
                    "pictures are not shown.")
            result.images.append(ImportedImage(instance_id=iid, file_name=iid, width=0,
                                               height=0, objects=[], extra=extra))
            totals["items"] += 1
        totals["frames"] += len(frames)
        if unstamped:
            result.warnings.append(
                f"{path}: {unstamped} message(s) have no header stamp; their log time was "
                "used instead.")
        if not poses:
            result.warnings.append(
                f"{path}: no ego poses ({lidar_frame} has no moving transform above it"
                + ("" if options.get("odometry_topic") else "; --mcap-odometry-topic adds one")
                + "), so the clouds are in the sensor frame.")
