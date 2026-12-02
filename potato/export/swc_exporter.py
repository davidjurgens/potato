"""
SWC export for skeletons traced with the volume_annotation ``skeleton`` tool.

Writes, per annotator and item, ``<user>/<item>__<schema>.swc``: one line per
node, ``n T x y z R P``, the standard morphology format read by neuTube,
Vaa3D, NEURON, the Allen SDK and navis. Nodes are numbered so that every
parent comes before its children; a root's parent is -1, and several trees in
one item are written one after another.

Coordinates are the canonical voxel position (i, j, k) times the voxel
spacing the page recorded, so they are in the volume's own units (NIfTI and
DICOM give millimetres); the radius is in the same units. The header says
which. ``T`` is the node label's ``swc_type``, or a type inferred from the
label's name (soma 1, axon 2, dendrite or basal dendrite 3, apical dendrite 4),
or 0 (undefined).
"""

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult

logger = logging.getLogger(__name__)

#: SWC structure types for common label names (Cannon et al. 1998).
NAMED_TYPES = {"soma": 1, "axon": 2, "dendrite": 3, "basal dendrite": 3,
               "basal_dendrite": 3, "apical dendrite": 4, "apical_dendrite": 4}


def _safe(name: Any) -> str:
    """A file name for a user or item id. A hash of the id is added when
    cleaning changed it, so "a b" and "a_b" do not share a file."""
    text = str(name)
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._") or "item"
    if cleaned != text:
        import hashlib
        cleaned += "_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return cleaned


def _finite(value: Any) -> Optional[float]:
    import math
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


#: A voxel index past this is no volume's; such a node is left out rather
#: than written as a number hundreds of digits long.
MAX_VOXEL_INDEX = 1e6


def _skeleton_schemes(context: ExportContext) -> List[dict]:
    return [s for s in context.schemas
            if s.get("annotation_type") == "volume_annotation"
            and "skeleton" in (s.get("tools") or [])]


def _types(scheme: dict) -> Dict[str, int]:
    out = {}
    for item in scheme.get("labels") or []:
        item = {"name": item} if isinstance(item, str) else (item or {})
        name = str(item.get("name", ""))
        swc = item.get("swc_type")
        out[name] = swc if isinstance(swc, int) and not isinstance(swc, bool) \
            else NAMED_TYPES.get(name.strip().lower(), 0)
    return out


def _skeleton(record: dict, scheme: dict) -> Optional[dict]:
    value = (record.get("labels") or {}).get(scheme.get("name"))
    if isinstance(value, dict) and "_data" in value:
        value = value["_data"]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    skeleton = value.get("skeleton") if isinstance(value, dict) else None
    if not isinstance(skeleton, dict) or not isinstance(skeleton.get("nodes"), list):
        return None
    return skeleton


def skeleton_to_swc(skeleton: dict, types: Dict[str, int],
                    header: Optional[List[str]] = None,
                    problems: Optional[List[str]] = None) -> Tuple[str, int]:
    """``(text, node count)``: the SWC file for one skeleton.

    Nodes whose parent is missing (or that sit in a cycle) become roots, so
    the file is always a forest SWC readers accept. A node without three
    finite coordinates, or with an id already used, is left out; a radius
    that is not a finite number of 0 or more becomes 1. Each is described in
    ``problems`` when a list is given.
    """
    problems = problems if problems is not None else []
    nodes, by_id = [], {}
    for n in skeleton.get("nodes") or []:
        position = n.get("position") if isinstance(n, dict) else None
        coords = [_finite(v) for v in position] if isinstance(position, list) else []
        if len(coords) != 3 or any(c is None for c in coords):
            problems.append(f"node {n.get('id') if isinstance(n, dict) else n!r}: "
                            f"position is not three numbers; left out")
            continue
        if any(abs(c) > MAX_VOXEL_INDEX for c in coords):
            problems.append(f"node {n.get('id')}: position {coords} is far outside any "
                            f"volume; left out")
            continue
        key = str(n.get("id"))
        if key in by_id:
            problems.append(f"node {key}: the id is used twice; the second is left out")
            continue
        radius = _finite(n.get("radius"))
        if radius is None or radius < 0:
            if n.get("radius") is not None:
                problems.append(f"node {key}: radius {n.get('radius')!r} is not a number of 0 "
                                f"or more; written as 1")
            radius = 1.0
        clean = dict(n, position=coords, radius=radius)
        nodes.append(clean)
        by_id[key] = clean
    spacing = skeleton.get("spacing")
    if not (isinstance(spacing, list) and len(spacing) == 3
            and all(_finite(v) is not None and float(v) > 0 for v in spacing)):
        spacing = [1.0, 1.0, 1.0]
    spacing = [float(v) for v in spacing]
    children: Dict[Optional[str], List[dict]] = {}
    for n in nodes:
        parent = str(n.get("parent")) if n.get("parent") is not None else None
        children.setdefault(parent if parent in by_id else None, []).append(n)

    numbers: Dict[str, int] = {}
    lines = list(header or [])
    mean_spacing = sum(spacing) / 3

    def emit(node: dict, parent_number: int):
        stack = [(node, parent_number)]
        while stack:
            current, parent_no = stack.pop()
            key = str(current.get("id"))
            if key in numbers:
                continue
            numbers[key] = len(numbers) + 1
            i, j, k = (float(v) for v in current["position"])
            radius = float(current["radius"]) * mean_spacing
            lines.append(f"{numbers[key]} {types.get(str(current.get('label')), 0)} "
                         f"{i * spacing[0]:.4f} {j * spacing[1]:.4f} {k * spacing[2]:.4f} "
                         f"{radius:.4f} {parent_no}")
            for child in reversed(children.get(key, [])):
                stack.append((child, numbers[key]))

    for root in children.get(None, []):
        emit(root, -1)
    for n in nodes:                       # nodes in a cycle: no root reached them
        if str(n.get("id")) not in numbers:
            emit(n, -1)
    return "\n".join(lines) + "\n", len(numbers)


class SwcExporter(BaseExporter):
    format_name = "swc"
    description = "Skeletons traced with the volume_annotation skeleton tool, as SWC files"
    file_extensions = [".swc"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not _skeleton_schemes(context):
            return False, "No volume_annotation scheme with the skeleton tool in config"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        files, warnings = [], []
        n_items = 0
        for scheme in _skeleton_schemes(context):
            types = _types(scheme)
            for record in context.annotations:
                skeleton = _skeleton(record, scheme)
                if not skeleton or not skeleton.get("nodes"):
                    continue
                instance = str(record.get("instance_id"))
                item = context.items.get(instance) or {}
                volume = item.get(scheme.get("source_field") or "volume")
                spacing = skeleton.get("spacing")
                header = [
                    f"# Potato skeleton: item {instance}, scheme {scheme.get('name')}, "
                    f"annotator {record.get('user_id')}",
                    f"# Source volume: {volume}" if volume else "# Source volume: (not recorded)",
                    "# Coordinates: canonical RAS+ voxel (i, j, k) times voxel spacing "
                    + (f"{spacing} (volume units, usually mm)" if spacing else "(spacing unknown; voxels)"),
                    "# Types: " + ", ".join(f"{name}={t}" for name, t in types.items()),
                    "# n T x y z R P",
                ]
                problems: List[str] = []
                text, count = skeleton_to_swc(skeleton, types, header, problems)
                warnings.extend(f"{instance} ({record.get('user_id')}): {p}" for p in problems)
                if not count:
                    warnings.append(f"{instance}: the skeleton has no readable nodes")
                    continue
                folder = os.path.join(output_path, _safe(record.get("user_id")))
                os.makedirs(folder, exist_ok=True)
                path = os.path.join(folder, f"{_safe(instance)}__{_safe(scheme['name'])}.swc")
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                files.append(path)
                n_items += 1
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats={"num_items": n_items})
