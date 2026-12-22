"""
Drone flight metadata: where the camera was, how high, and where it looked.

Two sources:

* **DJI SRT sidecars** beside a video (``DJI_0001.MP4`` and ``DJI_0001.SRT``):
  one subtitle per frame or second, holding the position and the camera
  state. Both layouts DJI has written are read: the bracketed one
  (``[latitude: 47.1] [longitude: 8.5] [rel_alt: 50.0 abs_alt: 512.0]
  [gb_yaw: 10 gb_pitch: -90 gb_roll: 0] [focal_len: 24]``) and the older
  one (``GPS (8.5, 47.1, 19) ... H 50.0m``).
* **Photos**: the EXIF GPS position and the ``drone-dji:`` XMP fields DJI
  writes (``RelativeAltitude``, ``GimbalYawDegree``, ``GimbalPitchDegree``,
  ``GimbalRollDegree``, ...), with ``FocalLengthIn35mmFilm`` for the field of
  view.

A record is ``{lat, lon, rel_alt, abs_alt, yaw, pitch, roll, focal_35mm,
time}`` (missing fields left out): degrees, metres above take-off
(``rel_alt``) and above sea level (``abs_alt``), and the gimbal's heading
clockwise from north, pitch (-90 looking straight down) and roll (positive
lifts the right edge of the picture). Some SRT files write the focal length
in tenths of a millimetre as a whole number (``focal_len : 240`` for 24 mm),
others in millimetres with decimals (``focal_len: 24.00``): a whole number of
100 or more is read as tenths, a number with a decimal point as millimetres.
A telephoto SRT that writes a whole number of millimetres (``162``) would be
misread; EXIF ``FocalLengthIn35mmFilm`` is always whole millimetres. A position outside -90..90 / -180..180, or exactly
0,0 (no fix yet), is dropped.

:func:`footprint` is the patch of ground the picture covers: the four image
corners' rays, from the gimbal's orientation and the field of view (from the
35 mm-equivalent focal length), meet flat ground ``rel_alt`` below the
camera. A ray at or above the horizon is cut at ``max_range`` times the
altitude. A record without gimbal angles is taken to look straight down
with north at the top of the picture. It is an estimate: flat ground, no
lens distortion, and the take-off point's height as the ground's.

``potato flight`` adds to each item of a data file a ``flight`` record, an
``altitude`` (for slicing model validation by height), and a
``flight_footprint`` GeoJSON FeatureCollection (the flight path and camera
footprints) that a ``geo_annotation`` scheme shows through ``basemap_field``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence
from urllib.parse import unquote

EARTH_RADIUS_M = 6378137.0
#: A ray that never meets the ground is cut at this many altitudes away.
MAX_RANGE = 10.0
DEFAULT_FOCAL_35MM = 24.0
#: Half the diagonal of a 36 x 24 mm frame, which the 35 mm equivalent is
#: defined against.
_HALF_DIAGONAL_35MM = math.hypot(36.0, 24.0) / 2


def _valid_position(lat, lon) -> bool:
    return (lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180
            and (lat, lon) != (0.0, 0.0))


def _srt_focal(text: str) -> Optional[float]:
    """An SRT ``focal_len`` in millimetres: a whole number of 100 or more is
    tenths (``240``), a decimal is millimetres (``24.00``, ``162.00``)."""
    value = _finite(text)
    if value is None or value <= 0:
        return None
    return value / 10 if value >= 100 and "." not in text else value

_BRACKET = re.compile(r"\[([^\]]+)\]")
_PAIR = re.compile(r"([A-Za-z_]+)\s*:\s*([-+]?\d+(?:\.\d+)?)")
_KEYS = {"latitude": "lat", "longitude": "lon", "longtitude": "lon", "rel_alt": "rel_alt",
         "abs_alt": "abs_alt", "altitude": "abs_alt", "gb_yaw": "yaw", "gb_pitch": "pitch",
         "gb_roll": "roll", "focal_len": "focal_35mm"}
_TIME = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->")


def _finite(value) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def parse_dji_srt(text: str) -> List[Dict[str, float]]:
    """The records of a DJI SRT file, in order, each with ``time`` (seconds
    from the start of the video) when the block has a time line."""
    out: List[Dict[str, float]] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("﻿", "")):
        rec: Dict[str, float] = {}
        m = _TIME.search(block)
        if m:
            h, mi, s, ms = (int(g) for g in m.groups())
            rec["time"] = h * 3600 + mi * 60 + s + ms / 1000
        for inner in _BRACKET.findall(block):
            for key, value in _PAIR.findall(inner):
                name = _KEYS.get(key.lower())
                v = _srt_focal(value) if name == "focal_35mm" else _finite(value)
                if name and v is not None:
                    rec[name] = v
        gps = re.search(r"GPS\s*\(\s*([-\d.]+)\s*,\s*([-\d.]+)(?:\s*,\s*([-\d.]+))?\s*\)", block)
        if gps and "lat" not in rec:
            lon, lat = _finite(gps.group(1)), _finite(gps.group(2))
            if lon is not None and lat is not None:
                rec["lon"], rec["lat"] = lon, lat
        height = re.search(r"\bH\s+([-\d.]+)\s*m\b", block, re.I) or \
            re.search(r"\bBAROMETER\s*:?\s*([-\d.]+)", block, re.I)
        if height and "rel_alt" not in rec and _finite(height.group(1)) is not None:
            rec["rel_alt"] = _finite(height.group(1))
        if _valid_position(rec.get("lat"), rec.get("lon")):
            out.append(rec)
    return out


def _ratio(value) -> Optional[float]:
    try:
        return float(value[0]) / float(value[1]) if isinstance(value, tuple) else float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def read_photo(path: str) -> Optional[Dict[str, float]]:
    """A drone photo's record from its EXIF GPS and DJI XMP, or None."""
    try:
        from PIL import Image
    except ImportError:
        return None
    rec: Dict[str, float] = {}
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            gps = exif.get_ifd(0x8825) if exif else {}
            focal = (exif.get_ifd(0x8769) or {}).get(0xA405) if exif else None
            xmp = img.info.get("xmp") or b""
    except Exception:
        return None
    if gps:
        def dms(values, ref, neg):
            # Without its N/S or E/W reference a coordinate's sign is
            # unknown; guessing north and east would mirror the other three
            # quarters of the world.
            if not values or len(values) < 3 or ref in (None, b"", ""):
                return None
            if isinstance(ref, bytes):
                ref = ref.decode("ascii", "replace")
            parts = [_ratio(v) for v in values]
            if None in parts:
                return None
            deg = parts[0] + parts[1] / 60 + parts[2] / 3600
            return -deg if str(ref).upper().startswith(neg) else deg
        lat, lon = dms(gps.get(2), gps.get(1), "S"), dms(gps.get(4), gps.get(3), "W")
        if _valid_position(lat, lon):
            rec["lat"], rec["lon"] = lat, lon
        alt = _ratio(gps.get(6)) if gps.get(6) is not None else None
        if alt is not None:
            rec["abs_alt"] = -alt if gps.get(5) in (1, b"\x01") else alt
    if focal and _finite(focal) and _finite(focal) > 0:
        rec["focal_35mm"] = float(focal)
    text = xmp.decode("utf-8", "replace") if isinstance(xmp, bytes) else str(xmp)
    fields = {"GpsLatitude": "lat", "GpsLongitude": "lon", "GpsLongtitude": "lon",
              "AbsoluteAltitude": "abs_alt", "RelativeAltitude": "rel_alt",
              "GimbalYawDegree": "yaw", "GimbalPitchDegree": "pitch",
              "GimbalRollDegree": "roll"}
    for tag, name in fields.items():
        m = re.search(r'drone-dji:%s\s*=\s*"([^"]+)"' % tag, text) or \
            re.search(r"<drone-dji:%s>([^<]+)</drone-dji:%s>" % (tag, tag), text)
        v = _finite(m.group(1)) if m else None
        if v is not None:
            rec[name] = v
    return rec if _valid_position(rec.get("lat"), rec.get("lon")) else None


def _offset(lat: float, lon: float, east: float, north: float) -> List[float]:
    """``[lon, lat]`` of a point east/north metres from (lat, lon)."""
    dlat = math.degrees(north / EARTH_RADIUS_M)
    dlon = math.degrees(east / (EARTH_RADIUS_M * math.cos(math.radians(lat))))
    lon2 = (lon + dlon + 180.0) % 360.0 - 180.0       # across the antimeridian
    return [round(lon2, 8), round(lat + dlat, 8)]


def footprint(rec: Dict[str, float], aspect: float = 4 / 3,
              max_range: float = MAX_RANGE) -> Optional[List[List[float]]]:
    """The ground the picture covers as a closed ``[[lon, lat], ...]`` ring
    (top-left, top-right, bottom-right, bottom-left, top-left), or None
    without a position or a height above the ground."""
    alt = rec.get("rel_alt")
    if alt is None or alt <= 0 or "lat" not in rec or "lon" not in rec:
        return None
    if abs(rec["lat"]) > 89.9:
        return None             # east and west stop meaning anything at a pole
    f35 = rec.get("focal_35mm") or DEFAULT_FOCAL_35MM
    # The 35 mm equivalent matches the field of view across the diagonal of
    # a 36 x 24 mm frame; this picture's diagonal is split by its aspect.
    tan_d = _HALF_DIAGONAL_35MM / f35
    tan_h = tan_d * aspect / math.hypot(aspect, 1.0)
    tan_v = tan_h / aspect
    yaw, pitch, roll = (math.radians(rec.get(k, d)) for k, d in
                        (("yaw", 0.0), ("pitch", -90.0), ("roll", 0.0)))
    # East, north, up: where the camera looks, its right, and its up.
    fwd = (math.sin(yaw) * math.cos(pitch), math.cos(yaw) * math.cos(pitch), math.sin(pitch))
    right = (math.cos(yaw), -math.sin(yaw), 0.0)
    up = (right[1] * fwd[2] - right[2] * fwd[1], right[2] * fwd[0] - right[0] * fwd[2],
          right[0] * fwd[1] - right[1] * fwd[0])
    if roll:
        c, s = math.cos(roll), math.sin(roll)
        right, up = (tuple(c * r + s * u for r, u in zip(right, up)),
                     tuple(-s * r + c * u for r, u in zip(right, up)))
    ring = []
    for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        d = [f + x * tan_h * r - y * tan_v * u for f, r, u in zip(fwd, right, up)]
        if d[2] < -1e-9:
            t = alt / -d[2]
            east, north = d[0] * t, d[1] * t
            reach = math.hypot(east, north)
            if reach > max_range * alt:
                east, north = east * max_range * alt / reach, north * max_range * alt / reach
        else:
            horiz = math.hypot(d[0], d[1]) or 1.0
            east, north = d[0] / horiz * max_range * alt, d[1] / horiz * max_range * alt
        ring.append(_offset(rec["lat"], rec["lon"], east, north))
    ring.append(ring[0])
    return ring


def _summary(records: Sequence[Dict[str, float]]) -> Dict[str, Any]:
    first = dict(records[0])
    alts = sorted(r["rel_alt"] for r in records if r.get("rel_alt") is not None)
    if alts:
        first["rel_alt_min"], first["rel_alt_max"] = alts[0], alts[-1]
        mid = len(alts) // 2
        first["rel_alt_median"] = alts[mid] if len(alts) % 2 else (alts[mid - 1] + alts[mid]) / 2
    first["n_records"] = len(records)
    return first


def item_metadata(records: Sequence[Dict[str, float]], aspect: float = 4 / 3,
                  footprints: int = 3) -> Optional[Dict[str, Any]]:
    """``{flight, altitude, flight_footprint}`` for an item, from its records
    (one for a photo, many for a video): the first record with the height
    range, the median height, and a GeoJSON FeatureCollection of the path and
    up to ``footprints`` camera footprints spread over the flight."""
    records = [r for r in records if "lat" in r and "lon" in r]
    if not records:
        return None
    features = []
    if len(records) > 1:
        features.append({"type": "Feature", "properties": {"kind": "flight_path"},
                         "geometry": {"type": "LineString", "coordinates": [
                             [round(r["lon"], 8), round(r["lat"], 8)] for r in records]}})
    # Spread from the first record to the last.
    k = min(footprints, len(records))
    picks = sorted({round(i * (len(records) - 1) / max(1, k - 1)) for i in range(k)})
    for i in picks:
        ring = footprint(records[i], aspect)
        if ring:
            props = {"kind": "camera_footprint"}
            if records[i].get("time") is not None:
                props["time"] = records[i]["time"]
            features.append({"type": "Feature", "properties": props,
                             "geometry": {"type": "Polygon", "coordinates": [ring]}})
    flight = _summary(records)
    altitude = flight.get("rel_alt_median", flight.get("rel_alt"))
    out: Dict[str, Any] = {"flight": flight,
                           "flight_footprint": {"type": "FeatureCollection",
                                                "features": features}}
    if altitude is not None:
        out["altitude"] = altitude
    return out


# --------------------------------------------------------------------- CLI

def _sidecar(media: Path, root: Path) -> Optional[Path]:
    """The SRT beside *media*, resolved, and only when it too is under
    *root*: a symlinked sidecar must not reach outside the media folder."""
    for suffix in (".SRT", ".srt"):
        candidate = media.with_suffix(suffix)
        if candidate.is_file():
            real = candidate.resolve()
            return real if root in real.parents else None
    return None


def _image_aspect(path: Path) -> float:
    try:
        from PIL import Image
        with Image.open(path) as img:
            w, h = img.size
        return w / h if h else 4 / 3
    except Exception:
        return 4 / 3


def _load(path: str):
    """The items, and whether the file held one object rather than a list."""
    text = Path(path).read_text(encoding="utf-8-sig")
    if path.endswith(".jsonl"):
        return [json.loads(line) for line in text.splitlines() if line.strip()], False
    data = json.loads(text)
    return (data, False) if isinstance(data, list) else ([data], True)


def annotate_items(items: List[Dict[str, Any]], media_dir: str, field: str,
                   warnings: List[str]) -> int:
    """Add flight metadata to *items* in place; returns how many got it."""
    root = Path(media_dir).resolve()
    done = missing = outside = bad = 0
    for item in items:
        ref = item.get(field)
        if not isinstance(ref, str) or "://" in ref:
            missing += 1
            continue
        try:
            path = (root / ref.lstrip("/")).resolve()
            if "%" in ref and not path.exists():
                path = (root / unquote(ref).lstrip("/")).resolve()   # a URL-encoded name
            if root not in path.parents:
                outside += 1
                continue
            sidecar = _sidecar(path, root)
        except (ValueError, OSError):        # a NUL byte, a name the OS refuses
            bad += 1
            continue
        if sidecar is not None:
            records = parse_dji_srt(sidecar.read_text(encoding="utf-8", errors="replace"))
            aspect = 16 / 9
        elif path.is_file():
            rec = read_photo(str(path))
            records = [rec] if rec else []
            aspect = _image_aspect(path)
        else:
            records = []
        meta = item_metadata(records, aspect) if records else None
        if meta is None:
            missing += 1
            continue
        item.update(meta)
        done += 1
    if missing:
        warnings.append(f"{missing} item(s) have no flight metadata (no SRT beside the video, "
                        "no GPS in the photo, or a URL rather than a file).")
    if outside:
        warnings.append(f"{outside} item(s) name a file outside {media_dir} and were skipped.")
    if bad:
        warnings.append(f"{bad} item(s) name a path that is not a usable file name and were "
                        "skipped.")
    return done


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="potato flight",
        description="Add drone flight metadata (DJI SRT sidecars, photo EXIF/XMP) to the items "
                    "of a data file: flight, altitude and flight_footprint.")
    parser.add_argument("data_file", help="JSON list or JSONL of items")
    parser.add_argument("--media-dir", required=True, help="Folder the media paths are under")
    parser.add_argument("--field", default=None,
                        help="Item field with the media path (default: video_url, then "
                             "image_url)")
    parser.add_argument("-o", "--output", required=True, help="Where to write the items")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not os.path.isdir(args.media_dir):
        print(f"error: --media-dir {args.media_dir} is not a folder", file=sys.stderr)
        return 2
    try:
        same = os.path.exists(args.output) and os.path.samefile(args.output, args.data_file)
    except OSError:
        same = False
    if same:
        print("error: --output is the input file; write somewhere else and compare first",
              file=sys.stderr)
        return 2
    try:
        items, single = _load(args.data_file)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.data_file}: {exc}", file=sys.stderr)
        return 2
    field = args.field or next((f for f in ("video_url", "image_url")
                                if any(isinstance(i, dict) and f in i for i in items)), None)
    if not field:
        print("error: no video_url or image_url field; pass --field", file=sys.stderr)
        return 2
    warnings: List[str] = []
    done = annotate_items([i for i in items if isinstance(i, dict)], args.media_dir, field,
                          warnings)
    try:
        with open(args.output, "w", encoding="utf-8") as fh:
            if args.output.endswith(".jsonl"):
                fh.write("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
            else:
                json.dump(items[0] if single else items, fh, ensure_ascii=False, indent=1)
    except OSError as exc:
        print(f"error: cannot write {args.output}: {exc}", file=sys.stderr)
        return 2
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    print(f"Added flight metadata to {done} of {len(items)} item(s); wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
