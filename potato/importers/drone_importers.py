"""
Aerial and drone datasets: DOTA, VisDrone and UAVDT.

**DOTA** (``labelTxt/*.txt`` beside ``images/``) gives each object as four
corners in pixels, clockwise from the box's own top-left, then its category
and a ``difficult`` flag; the ``imagesource:`` and ``gsd:`` header lines are
skipped. A quadrilateral whose corners make a rectangle (right angles within
3 degrees, opposite sides within 5%) becomes a ``rotated_bbox`` with its centre,
size and angle; any other shape stays a polygon (``--dota-shapes polygon``
keeps every one a polygon). ``difficult`` becomes an attribute.

**VisDrone** comes in two layouts:

* DET: ``images/*.jpg`` and ``annotations/*.txt``, a line per box:
  ``left,top,width,height,score,category,truncation,occlusion``;
* VID and MOT: ``sequences/<seq>/0000001.jpg ...`` and
  ``annotations/<seq>.txt``, a line per box per frame:
  ``frame,id,left,top,width,height,score,category,truncation,occlusion``.

Category 0 is an "ignored region" and a ground-truth score of 0 marks a box
left out of evaluation; both are kept with ``ignore: true``, as the MOT import
keeps MOT's ``conf = 0``. Truncation and occlusion become attributes.

**UAVDT** (the MOT benchmark): ``GT/<seq>_gt_whole.txt`` lines of
``frame,id,left,top,width,height,out_of_view,occlusion,category`` (1 car,
2 truck, 3 bus), with the frames at ``<seq>/img000001.jpg`` somewhere under
the input folder.

Sequences import as one image item per annotated frame, the track id in each
box's ``instance`` and ``track_id`` attribute, as the MOT import does. Sizes
are read from the images (Pillow); an image that cannot be found or measured
is left out with a warning rather than given a guessed size.
"""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from potato.export.cv_utils import to_client_object

from ._common import apply_url_prefix, find_image, probe_image_size, safe_instance_id
from .base import BaseAnnotationImporter, ImportedImage, ImportResult

logger = logging.getLogger(__name__)

VISDRONE_CLASSES = {0: "ignored_region", 1: "pedestrian", 2: "people", 3: "bicycle",
                    4: "car", 5: "van", 6: "truck", 7: "tricycle", 8: "awning-tricycle",
                    9: "bus", 10: "motor", 11: "others"}
VISDRONE_OCCLUSION = {0: "none", 1: "partial", 2: "heavy"}
UAVDT_CLASSES = {1: "car", 2: "truck", 3: "bus"}
#: The codes as the UAVDT toolkit's README lists them (out-of-view 1 no-out,
#: 2 medium-out, 3 small-out; occlusion 1 no-occ, 2 large-occ, 3 medium-occ,
#: 4 small-occ). The paper names the bands but not their numbers, so the raw
#: code is kept beside each name.
UAVDT_OUT_OF_VIEW = {1: "none", 2: "medium", 3: "small"}
UAVDT_OCCLUSION = {1: "none", 2: "large", 3: "medium", 4: "small"}
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp")


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _numbers(row: List[str], count: int) -> Optional[List[float]]:
    try:
        values = [float(v) for v in row[:count]]
    except ValueError:
        return None
    return values if len(values) == count and all(math.isfinite(v) for v in values) else None


# ------------------------------------------------------------------- DOTA

def quad_to_obb(points: List[Tuple[float, float]]) -> Optional[Dict[str, float]]:
    """``{cx, cy, width, height, angle}`` (pixels, degrees clockwise) of a
    rectangular quadrilateral, or None when it is not a rectangle. DOTA lists
    the corners clockwise on screen; a counter-clockwise list is read in the
    other direction from the same first corner, or the box would be stored
    mirrored."""
    p0, p1, p2, p3 = points
    if (p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0]) < 0:
        points = [p0, p3, p2, p1]
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = points
    a, b = math.hypot(x1 - x0, y1 - y0), math.hypot(x2 - x1, y2 - y1)
    c, d = math.hypot(x3 - x2, y3 - y2), math.hypot(x0 - x3, y0 - y3)
    if min(a, b, c, d) <= 0:
        return None
    if abs(a - c) > 0.05 * max(a, c) or abs(b - d) > 0.05 * max(b, d):
        return None
    for (ax, ay), (bx, by), (cx_, cy_) in (((x0, y0), (x1, y1), (x2, y2)),
                                          ((x1, y1), (x2, y2), (x3, y3))):
        u, v = (ax - bx, ay - by), (cx_ - bx, cy_ - by)
        cos = (u[0] * v[0] + u[1] * v[1]) / (math.hypot(*u) * math.hypot(*v))
        if abs(cos) > math.sin(math.radians(3)):
            return None
    return {"cx": (x0 + x1 + x2 + x3) / 4, "cy": (y0 + y1 + y2 + y3) / 4,
            "width": (a + c) / 2, "height": (b + d) / 2,
            "angle": math.degrees(math.atan2(y1 - y0, x1 - x0)) % 360}


def label_folder(root: Path) -> Optional[Path]:
    """DOTA's label folder, when it holds label files."""
    for name in ("labelTxt", "labelTxt-v1.0", "labelTxt-v1.5", "labelTxt-v2.0"):
        if (root / name).is_dir() and any((root / name).rglob("*.txt")):
            return root / name
    return None


class DOTAImporter(BaseAnnotationImporter):
    format_name = "dota"
    description = "DOTA oriented boxes (labelTxt/*.txt beside images/)"
    file_extensions = [".txt"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and "dota_root" in data

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        base = Path(root)
        if label_folder(base) is None:
            raise ValueError(f"No labelTxt/ folder under {root}: a DOTA dataset has "
                             "labelTxt/*.txt beside images/.")
        return self.parse({"dota_root": base}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not a DOTA dataset. Point --input at its folder.")
        options = options or {}
        root: Path = data["dota_root"]
        polygons_only = str(options.get("shapes") or "").lower() == "polygon"
        result = ImportResult()
        labels: Dict[str, dict] = {}
        counts = {"polygon": 0, "no_image": 0, "bad": 0}
        for txt in sorted(label_folder(root).rglob("*.txt")):
            image = find_image(root, txt.stem, IMAGE_EXTS)
            size = probe_image_size(image) if image else None
            if not size:
                counts["no_image"] += 1
                continue
            w, h = size
            objects = []
            for line in txt.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                parts = line.split()
                if len(parts) < 9:
                    continue        # imagesource:/gsd: headers and blank lines
                nums = _numbers(parts, 8)
                if nums is None:
                    counts["bad"] += 1
                    continue
                # The category is everything up to a trailing difficult flag,
                # so a name with a space is not cut short.
                tail = parts[8:]
                difficult = tail[-1] if len(tail) > 1 and tail[-1] in ("0", "1") else None
                label = " ".join(tail[:-1] if difficult is not None else tail)
                points = [(nums[i], nums[i + 1]) for i in range(0, 8, 2)]
                obb = None if polygons_only else quad_to_obb(points)
                if obb is not None:
                    obj = to_client_object("rotated_bbox", label, img_w=w, img_h=h, obb=obb)
                else:
                    counts["polygon"] += not polygons_only
                    obj = to_client_object("polygon", label, img_w=w, img_h=h,
                                           points=[list(p) for p in points])
                if obj is None:
                    counts["bad"] += 1
                    continue
                if difficult == "1":
                    obj["attributes"] = {"difficult": True}
                objects.append(obj)
                labels.setdefault(label, {"name": label})
            rel = _relative(image, root)
            result.images.append(ImportedImage(
                instance_id=safe_instance_id(txt.stem), file_name=rel, width=w, height=h,
                objects=objects, extra={"image_url": apply_url_prefix(rel, options)}))
        if counts["no_image"]:
            result.warnings.append(
                f"{counts['no_image']} label file(s) were left out: their image was not "
                "found next to them (images/<name>.png) or could not be measured "
                "(Pillow is needed to read image sizes).")
        if counts["polygon"]:
            result.warnings.append(
                f"{counts['polygon']} object(s) are not rectangles and were imported as "
                "polygons.")
        if counts["bad"]:
            result.warnings.append(f"{counts['bad']} line(s) could not be read and were skipped.")
        if not result.images:
            raise ValueError("No DOTA image could be imported"
                             + (": " + "; ".join(result.warnings) if result.warnings else ""))
        result.labels = [labels[n] for n in sorted(labels)]
        result.tools = ["rotated_bbox", "polygon"]
        result.summarize()
        return result


# --------------------------------------------------------------- sequences

def _sequence_items(result: ImportResult, root: Path, seq: str, frames: Dict[int, List[dict]],
                    image_of, options: dict, counts: Dict[str, int]) -> None:
    """One image item per annotated frame, sized from its image."""
    for frame in sorted(frames):
        image = image_of(frame)
        size = probe_image_size(image) if image is not None and image.exists() else None
        if not size:
            counts["no_image"] += 1
            continue
        w, h = size
        objects = []
        for box in frames[frame]:
            obj = to_client_object("bbox", box["label"], img_w=w, img_h=h, bbox=box["bbox"],
                                   instance=box.get("track"))
            if obj is None:
                continue
            if box.get("attributes"):
                obj["attributes"] = box["attributes"]
            objects.append(obj)
        rel = _relative(image, root)
        result.images.append(ImportedImage(
            instance_id=safe_instance_id(f"{seq}_{frame:06d}"), file_name=rel, width=w,
            height=h, objects=objects,
            extra={"image_url": apply_url_prefix(rel, options), "sequence": seq,
                   "frame": frame}))


def _visdrone_box(nums: List[float], has_frame: bool) -> Tuple[Optional[int], Optional[int], dict]:
    off = 2 if has_frame else 0
    frame = int(nums[0]) if has_frame else None
    track = int(nums[1]) if has_frame else None
    x, y, w, h, score, cat = nums[off:off + 6]
    trunc, occl = nums[off + 6], nums[off + 7]
    attributes: Dict[str, Any] = {"truncation": int(trunc),
                                  "occlusion": VISDRONE_OCCLUSION.get(int(occl), str(int(occl)))}
    if int(cat) == 0 or score == 0:
        attributes["ignore"] = True
    if int(cat) == 0:
        track = None        # an ignored region is not an object with a track
    if track is not None and track >= 0:
        attributes["track_id"] = track
    box = {"label": VISDRONE_CLASSES.get(int(cat), f"class_{int(cat)}"),
           "bbox": [x, y, w, h], "track": track if track is not None and track >= 0 else None,
           "attributes": attributes}
    return frame, track, box


class VisDroneImporter(BaseAnnotationImporter):
    format_name = "visdrone"
    description = "VisDrone DET (images/ + annotations/) and VID/MOT (sequences/ + annotations/)"
    file_extensions = [".txt"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and "visdrone_root" in data

    @staticmethod
    def layout(root: Path) -> Optional[str]:
        ann = root / "annotations"
        if not ann.is_dir():
            return None
        # The first line that is all numbers, in whichever file has one: an
        # empty or broken first file says nothing about the rest.
        n = None
        for sample in sorted(ann.glob("*.txt"))[:50]:
            for line in sample.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                row = line.strip().rstrip(",").split(",")
                if line.strip() and _numbers(row, len(row)) is not None:
                    n = len(row)
                    break
            if n is not None:
                break
        if (root / "sequences").is_dir() and n == 10:
            return "vid"
        if (root / "images").is_dir() and n == 8:
            return "det"
        return None

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        base = Path(root)
        if self.layout(base) is None:
            raise ValueError(f"{root} is not a VisDrone folder: expected annotations/*.txt "
                             "beside images/ (DET) or sequences/ (VID, MOT).")
        return self.parse({"visdrone_root": base}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not a VisDrone dataset. Point --input at its folder.")
        options = options or {}
        root: Path = data["visdrone_root"]
        layout = self.layout(root)
        result = ImportResult()
        counts = {"no_image": 0, "bad": 0, "ignored": 0}
        labels: Dict[str, dict] = {}
        tracks = set()
        for txt in sorted((root / "annotations").glob("*.txt")):
            frames: Dict[int, List[dict]] = {}
            for line in txt.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                row = line.strip().rstrip(",").split(",")
                if not line.strip():
                    continue
                nums = _numbers(row, 10 if layout == "vid" else 8)
                if nums is None:
                    counts["bad"] += 1
                    continue
                frame, track, box = _visdrone_box(nums, layout == "vid")
                if box["bbox"][2] <= 0 or box["bbox"][3] <= 0:
                    continue
                counts["ignored"] += bool(box["attributes"].get("ignore"))
                labels.setdefault(box["label"], {"name": box["label"]})
                if track is not None and track >= 0:
                    tracks.add((txt.stem, track))
                frames.setdefault(frame if frame is not None else 0, []).append(box)
            if layout == "vid":
                seq_dir = root / "sequences" / txt.stem
                _sequence_items(result, root, txt.stem, frames,
                                lambda f, d=seq_dir: find_image(d, f"{f:07d}", IMAGE_EXTS),
                                options, counts)
            else:
                image = find_image(root, txt.stem, IMAGE_EXTS)
                _sequence_items(result, root, txt.stem, frames, lambda f, i=image: i,
                                options, counts)
                if result.images and result.images[-1].extra.get("sequence") == txt.stem:
                    # A DET image is not a sequence.
                    item = result.images[-1]
                    item.instance_id = safe_instance_id(txt.stem)
                    item.extra.pop("sequence", None)
                    item.extra.pop("frame", None)
        _finish(result, labels, counts, len(tracks), "VisDrone",
                "category 0 (an ignored region) or a score of 0")
        return result


class UAVDTImporter(BaseAnnotationImporter):
    format_name = "uavdt"
    description = "UAVDT MOT benchmark (GT/<seq>_gt_whole.txt and the <seq>/img*.jpg frames)"
    file_extensions = [".txt"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and "uavdt_root" in data

    @staticmethod
    def gt_files(root: Path) -> List[Path]:
        return sorted(root.rglob("*_gt_whole.txt"))

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        base = Path(root)
        if not self.gt_files(base):
            raise ValueError(f"No UAVDT ground truth (GT/<seq>_gt_whole.txt) under {root}.")
        return self.parse({"uavdt_root": base}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not a UAVDT dataset. Point --input at its folder.")
        options = options or {}
        root: Path = data["uavdt_root"]
        result = ImportResult()
        counts = {"no_image": 0, "bad": 0, "ignored": 0}
        labels: Dict[str, dict] = {}
        tracks = set()
        seq_dirs = {p.name: p for p in root.rglob("*") if p.is_dir()
                    and re.fullmatch(r"M\d{4}", p.name)}
        for gt in self.gt_files(root):
            seq = gt.name[: -len("_gt_whole.txt")]
            frames: Dict[int, List[dict]] = {}
            for line in gt.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                if not line.strip():
                    continue
                nums = _numbers(line.strip().split(","), 9)
                if nums is None:
                    counts["bad"] += 1
                    continue
                frame, track, x, y, w, h, oov, occl, cat = nums
                if w <= 0 or h <= 0:
                    continue
                label = UAVDT_CLASSES.get(int(cat), f"class_{int(cat)}")
                labels.setdefault(label, {"name": label})
                tracks.add((seq, int(track)))
                frames.setdefault(int(frame), []).append({
                    "label": label, "bbox": [x, y, w, h], "track": int(track),
                    "attributes": {"track_id": int(track),
                                   "out_of_view": UAVDT_OUT_OF_VIEW.get(int(oov), str(int(oov))),
                                   "out_of_view_code": int(oov),
                                   "occlusion": UAVDT_OCCLUSION.get(int(occl), str(int(occl))),
                                   "occlusion_code": int(occl)}})
            seq_dir = seq_dirs.get(seq)
            if seq_dir is None:
                counts["no_image"] += len(frames)
                continue
            _sequence_items(result, root, seq, frames,
                            lambda f, d=seq_dir: find_image(d, f"img{f:06d}", IMAGE_EXTS),
                            options, counts)
        _finish(result, labels, counts, len(tracks), "UAVDT", "")
        return result


def _finish(result: ImportResult, labels, counts, n_tracks: int, name: str,
            ignore_rule: str) -> None:
    if counts["no_image"]:
        result.warnings.append(
            f"{counts['no_image']} frame(s) or image(s) were left out: the picture was not "
            "found or could not be measured (Pillow is needed to read image sizes).")
    if counts["bad"]:
        result.warnings.append(f"{counts['bad']} line(s) could not be read and were skipped.")
    if counts.get("ignored") and ignore_rule:
        result.warnings.append(
            f"{counts['ignored']} box(es) are {ignore_rule}, which {name} leaves out of "
            "evaluation; they carry attributes.ignore = true.")
    if n_tracks:
        result.warnings.append(
            f"{n_tracks} track(s) were imported as one box per frame, with the track id in "
            "each box's `instance` and `track_id`, as the MOT import does.")
    if not result.images:
        raise ValueError(f"No {name} image could be imported"
                         + (": " + "; ".join(result.warnings) if result.warnings else ""))
    result.labels = [labels[n] for n in sorted(labels)]
    result.tools = ["bbox"]
    result.summarize(num_tracks=n_tracks)
