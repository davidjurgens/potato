"""
Image annotations on georeferenced rasters (orthomosaics, satellite scenes)
as GeoJSON in EPSG:4326.

An ``image_annotation`` item whose picture is a GeoTIFF carries its own
pixel-to-map transform and CRS in its tags (ModelPixelScale and
ModelTiepoint, or ModelTransformation, and the GeoKey directory). Each shape
drawn on it is taken from the picture's pixels to the map and written as an
RFC 7946 feature:

* boxes and rotated boxes as polygons (their four corners, the rotated ones
  turned as drawn), polygons as polygons, ellipses as their polygon;
* polylines as LineStrings, landmarks as Points.

A raster in a projected CRS (UTM, a national grid) is reprojected with pyproj
(``pip install 'potato-annotation[geo]'``); without it those items are left
out and counted. Only the tags are read, so a gigapixel orthomosaic costs no
more than a thumbnail. Properties: ``label``, ``shape``, ``item_id``,
``user_id``, ``schema``, and the shape's attributes.

``--option layout=per_item`` (default) writes ``image_geojson/<item>.geojson``;
``layout=single`` writes one ``image_annotations.geojson``.
"""

from __future__ import annotations

import json
import logging
import math
import os
from typing import Any, Dict, List, Optional, Tuple

from potato.export.option_safety import safe_path_part

from .base import BaseExporter, ExportContext, ExportResult

logger = logging.getLogger(__name__)


def _raster_path(context: ExportContext, item: dict) -> Optional[str]:
    """The item's picture on disk, inside the media or task directory."""
    from potato.export.cv_utils import get_image_filename
    from potato.media.paths import resolve_media_path, resolve_media_url
    from potato.server_utils.item_files import is_sensitive_file
    config = context.config or {}
    name = get_image_filename(item, config)
    if not name or "://" in name or name.startswith("data:"):
        return None
    try:
        # The stored /media/<file> form first, then a path in the media folder.
        resolved = resolve_media_url(config, name, context="GeoJSON export")
        if not resolved:
            _root, resolved = resolve_media_path(config, name.lstrip("/"),
                                                 context="GeoJSON export")
        if resolved and os.path.isfile(resolved):
            return resolved
        task_dir = config.get("task_dir") or context.output_dir or "."
        root = os.path.realpath(task_dir)
        candidate = os.path.realpath(os.path.join(task_dir, name.lstrip("/")))
        if os.path.commonpath([candidate, root]) != root or not os.path.isfile(candidate):
            return None
        return None if is_sensitive_file(candidate, config) else candidate
    except (ValueError, OSError):           # a NUL byte, a name the OS refuses
        return None


class _Unplaceable(Exception):
    """A shape with a corner that has no longitude and latitude."""


def _geometry(obj: dict, w: int, h: int, convert) -> Optional[Dict[str, Any]]:
    from potato.export.cv_utils import normalize_annotation_object
    canon = normalize_annotation_object(obj, w, h)
    if canon is None:
        return None
    kind = obj.get("type")

    def lonlat(pts):
        out = [[round(float(v), 9) for v in convert(x / w, y / h)] for x, y in pts]
        # pyproj gives inf for a point outside the CRS's area of use; such a
        # shape cannot be placed, and inf is not JSON.
        if not all(math.isfinite(v) for p in out for v in p):
            raise _Unplaceable()
        return out

    if kind == "landmark":
        pts = canon.get("points") or []
        return {"type": "Point", "coordinates": lonlat(pts[:1])[0]} if pts else None
    if kind == "polyline":
        pts = canon.get("points") or []
        return {"type": "LineString", "coordinates": lonlat(pts)} if len(pts) >= 2 else None
    if kind == "bbox":
        bx, by, bw, bh = canon["bbox"]
        pts = [(bx, by), (bx + bw, by), (bx + bw, by + bh), (bx, by + bh)]
    else:
        pts = canon.get("points") or []
    if len(pts) < 3:
        return None
    ring = lonlat(pts)
    ring.append(ring[0])
    # RFC 7946: exterior rings counter-clockwise. The picture's y points down,
    # so a ring clockwise on screen is counter-clockwise on the map, but a
    # transform with a flipped axis could reverse it; check rather than assume.
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:]))
    if area < 0:
        ring.reverse()
    return {"type": "Polygon", "coordinates": [ring]}


class ImageGeoJSONExporter(BaseExporter):
    format_name = "image_geojson"
    description = "Image annotations on GeoTIFFs (orthomosaics) as GeoJSON in EPSG:4326"
    file_extensions = [".geojson"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not any(s.get("annotation_type") == "image_annotation" for s in context.schemas):
            return False, "No image_annotation schema found in config"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.export.cv_utils import extract_image_annotations
        from potato.training.rasters import read_georef_header, to_lonlat
        options = options or {}
        layout = options.get("layout") or "per_item"
        if layout not in ("per_item", "single"):
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["layout must be per_item or single"])
        warnings: List[str] = []
        files: List[str] = []
        georefs: Dict[str, Any] = {}
        not_geo: List[str] = []
        no_pyproj: List[str] = []
        no_crs: List[str] = []
        by_item: Dict[str, List[dict]] = {}
        skipped = 0
        for ann in context.annotations:
            shapes = extract_image_annotations(ann)
            if not shapes:
                continue
            iid = str(ann.get("instance_id", ""))
            if iid not in georefs:
                path = _raster_path(context, context.items.get(iid, {}))
                try:
                    georefs[iid] = read_georef_header(path) if path else None
                except (ValueError, OSError, ImportError) as exc:
                    logger.debug("No georeference for %s: %s", iid, exc)
                    georefs[iid] = None
            if georefs[iid] is None:
                not_geo.append(iid)
                continue
            w, h, georef = georefs[iid]
            try:
                convert = to_lonlat(georef, w, h)
                convert(0.5, 0.5)           # builds the pyproj transformer
            except ImportError:
                no_pyproj.append(iid)
                continue
            except Exception as exc:  # noqa: BLE001 - pyproj's CRSError and kin
                logger.debug("Cannot reproject %s (%s): %s", iid, georef.get("crs"), exc)
                no_crs.append(f"{iid} ({georef.get('crs')})")
                continue
            for schema, objects in shapes:
                for obj in objects:
                    try:
                        geometry = _geometry(obj, w, h, convert)
                    except _Unplaceable:
                        geometry = None
                    if geometry is None:
                        skipped += 1
                        continue
                    props = {"label": obj.get("label", ""), "shape": obj.get("type"),
                             "item_id": iid, "user_id": ann.get("user_id"), "schema": schema}
                    for k, v in (obj.get("attributes") or {}).items():
                        props.setdefault(k, v)
                    by_item.setdefault(iid, []).append(
                        {"type": "Feature", "geometry": geometry, "properties": props})
        folder = os.path.join(output_path, "image_geojson")
        os.makedirs(folder, exist_ok=True)
        if layout == "single":
            path = os.path.join(output_path, "image_annotations.geojson")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"type": "FeatureCollection",
                           "features": [f for fs in by_item.values() for f in fs]}, fh,
                          allow_nan=False)
            files.append(path)
        else:
            for iid, features in sorted(by_item.items()):
                path = os.path.join(folder, f"{safe_path_part(iid)}.geojson")
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({"type": "FeatureCollection", "features": features}, fh,
                              allow_nan=False)
                files.append(path)
        if not_geo:
            warnings.append(f"{len(set(not_geo))} item(s) were left out: their picture is not "
                            "a GeoTIFF with georeferencing tags in the media directory.")
        if no_pyproj:
            warnings.append(f"{len(set(no_pyproj))} item(s) were left out: their raster is in a "
                            "projected CRS, and reprojecting it to longitude and latitude "
                            "needs pyproj (pip install 'potato-annotation[geo]').")
        if no_crs:
            shown = ", ".join(sorted(set(no_crs))[:5])
            warnings.append(f"{len(set(no_crs))} item(s) were left out: pyproj does not know "
                            f"their coordinate system ({shown}).")
        if skipped:
            warnings.append(f"{skipped} shape(s) could not be placed (masks, too few points, or "
                            "a corner outside the coordinate system's area of use).")
        if not by_item:
            warnings.append("Nothing was exported: no shape was drawn on a georeferenced "
                            "picture.")
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings,
                            stats={"items": len(by_item),
                                   "features": sum(len(v) for v in by_item.values())})
