"""
Read-only overlays for volume_annotation: brain surfaces, fibre tracts, and
the transform that lines a comparison volume up with the one being labelled.

**Surfaces**: GIfTI (``.surf.gii``, ``.gii``) and FreeSurfer surface files
(``lh.pial``, ``rh.white``, ...). **Tracts**: TrackVis ``.trk`` and MRtrix
``.tck``. Each is read on the server, moved into the item volume's canonical
voxel grid (see volumes.py), and sent as plain numbers: no header, file name
or embedded text reaches the browser (a FreeSurfer surface records who made
it and when).

Coordinates: GIfTI points and tract points are taken as scanner RAS
millimetres, which is what nibabel gives for ``.trk`` and ``.tck`` and what
GIfTI surfaces from FreeSurfer, fMRIPrep and Connectome Workbench hold. A
GIfTI coordinate system whose transform leads elsewhere is applied first.
FreeSurfer surfaces hold "surface RAS" (tkregister) coordinates; the file's
``cras`` line, written by FreeSurfer 6 and later, moves them to scanner RAS.
A FreeSurfer surface without one is refused, because it would land offset
from the anatomy by the volume's centre.

Wire format (little-endian), ``X-Overlay-Kind: surface|tracts``:

* surface: ``uint32 vertices, uint32 triangles``, then ``float32 x 3`` per
  vertex (canonical voxel i, j, k) and ``uint32 x 3`` per triangle;
* tracts: ``uint32 streamlines, uint32 points``, then ``uint32`` per
  streamline (its point count) and ``float32 x 3`` per point (voxel i, j, k).
  Large tractograms are thinned to at most ``MAX_TRACT_POINTS`` points by
  keeping every n-th streamline, and the header says how many were kept.

**Transforms** map a point in the labelled volume's scanner space to the
comparison volume's (the direction ITK and ANTs write for a registration
whose fixed image is the labelled one and whose moving image is the
comparison). Accepted: a 4 x 4 matrix (in the item, or a text file of four
rows) in RAS millimetres, or an ITK text transform (``#Insight Transform
File``, an affine in LPS, converted here).
"""

from __future__ import annotations

import os
import struct
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

SURFACE_SUFFIXES = (".gii",)
FREESURFER_SURFACE_NAMES = ("pial", "white", "inflated", "sphere", "smoothwm", "orig",
                            "midthickness", "graymid")
TRACT_SUFFIXES = (".trk", ".tck")
#: The most tract points sent to the browser.
MAX_TRACT_POINTS = 1_500_000
#: The most surface vertices read (a full-resolution FreeSurfer hemisphere has ~150,000).
MAX_SURFACE_VERTICES = 2_000_000
#: The largest transform file read, in bytes.
MAX_TRANSFORM_BYTES = 64 * 1024
#: The largest surface or tractogram file read: nibabel loads a tractogram
#: whole before it can be thinned, so a multi-GB .tck would fill memory.
MAX_OVERLAY_BYTES = 256 * 1024 ** 2

_cache: "OrderedDict[Tuple, Tuple[str, bytes, Dict[str, Any]]]" = OrderedDict()
_lock = threading.Lock()


class OverlayError(ValueError):
    """An overlay or transform that cannot be read; the message says why."""


def overlay_kind(path: str) -> str:
    """"surface" or "tracts" from a file name, or raise."""
    name = Path(path).name.lower()
    if name.endswith(TRACT_SUFFIXES):
        return "tracts"
    if name.endswith(SURFACE_SUFFIXES):
        return "surface"
    stem = name.split(".")[-1] if "." in name else name
    if stem in FREESURFER_SURFACE_NAMES or name.startswith(("lh.", "rh.")):
        return "surface"
    raise OverlayError(f"{Path(path).name} is not a surface (.gii, FreeSurfer lh.pial ...) "
                       f"or a tractogram (.trk, .tck)")


def _to_voxels(points_mm: np.ndarray, volume) -> np.ndarray:
    inverse = np.linalg.inv(np.asarray(volume.affine, dtype=float))
    homogeneous = np.c_[points_mm, np.ones(len(points_mm))]
    return (homogeneous @ inverse.T)[:, :3].astype(np.float32)


def read_surface(path: str) -> Tuple[np.ndarray, np.ndarray]:
    """``(vertices in scanner RAS mm, triangles)``."""
    import nibabel as nib
    if Path(path).name.lower().endswith(SURFACE_SUFFIXES):
        try:
            image = nib.load(path)
        except Exception as exc:  # noqa: BLE001 - any parse failure
            raise OverlayError(f"{Path(path).name} could not be read as GIfTI: {exc}") from None
        points = triangles = None
        for array in getattr(image, "darrays", []):
            intent = nib.nifti1.intent_codes.label[array.intent]
            if intent == "pointset" and points is None:
                points = np.asarray(array.data, dtype=float)
                system = array.coordsys
                if system is not None and system.xform is not None \
                        and system.dataspace != system.xformspace:
                    xform = np.asarray(system.xform, dtype=float)
                    if not np.allclose(xform, np.eye(4)):
                        points = (np.c_[points, np.ones(len(points))] @ xform.T)[:, :3]
            elif intent == "triangle" and triangles is None:
                triangles = np.asarray(array.data, dtype=np.int64)
        if points is None or triangles is None:
            raise OverlayError(f"{Path(path).name} has no point set and triangles; is it a "
                               f"surface (.surf.gii) rather than data on one (.func.gii)?")
    else:
        from nibabel.freesurfer import read_geometry
        try:
            points, triangles, meta = read_geometry(path, read_metadata=True)
        except Exception as exc:  # noqa: BLE001
            raise OverlayError(f"{Path(path).name} could not be read as a FreeSurfer "
                               f"surface: {exc}") from None
        cras = (meta or {}).get("cras")
        if cras is None:
            raise OverlayError(f"{Path(path).name} has no cras line (FreeSurfer 6 and later "
                               f"write one), so its surface RAS coordinates cannot be placed "
                               f"on the volume. Convert it with mris_convert --to-scanner")
        points = np.asarray(points, dtype=float) + np.asarray(cras, dtype=float)
    if len(points) > MAX_SURFACE_VERTICES:
        raise OverlayError(f"{Path(path).name} has {len(points):,} vertices, more than "
                           f"{MAX_SURFACE_VERTICES:,}")
    triangles = np.asarray(triangles, dtype=np.int64).reshape(-1, 3)
    if triangles.size and (triangles.min() < 0 or triangles.max() >= len(points)):
        raise OverlayError(f"{Path(path).name} has triangles that name missing vertices")
    return np.asarray(points, dtype=float), triangles


def read_tracts(path: str) -> Tuple[List[np.ndarray], int]:
    """``(streamlines in scanner RAS mm, how many the file has)``, thinned to
    at most MAX_TRACT_POINTS points."""
    import nibabel as nib
    try:
        tractogram = nib.streamlines.load(path)
    except Exception as exc:  # noqa: BLE001
        raise OverlayError(f"{Path(path).name} could not be read as a tractogram: {exc}") from None
    streamlines = tractogram.streamlines
    total = len(streamlines)
    points = int(sum(len(s) for s in streamlines))
    every = max(1, int(np.ceil(points / MAX_TRACT_POINTS))) if points else 1
    kept = [np.asarray(streamlines[n], dtype=float) for n in range(0, total, every)]
    return kept, total


def overlay_payload(path: str, volume, cache_key: Any = None) -> Tuple[str, bytes, Dict[str, Any]]:
    """``(kind, bytes, info)`` for an overlay file on ``volume``'s grid."""
    kind = overlay_kind(path)
    size = os.path.getsize(path)
    if size > MAX_OVERLAY_BYTES:
        raise OverlayError(f"{Path(path).name} is {size / 1024 ** 2:.0f} MB, more than the "
                           f"{MAX_OVERLAY_BYTES // 1024 ** 2} MB an overlay may be; thin the "
                           f"tractogram first (tckedit -number, or tckresample)")
    key = (os.path.abspath(path), os.path.getmtime(path), cache_key)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    if kind == "surface":
        points, triangles = read_surface(path)
        voxels = _to_voxels(points, volume)
        payload = (struct.pack("<II", len(voxels), len(triangles))
                   + voxels.astype("<f4").tobytes() + triangles.astype("<u4").tobytes())
        info = {"vertices": len(voxels), "triangles": len(triangles)}
    else:
        streamlines, total = read_tracts(path)
        counts = np.array([len(s) for s in streamlines], dtype="<u4")
        joined = np.concatenate(streamlines) if streamlines else np.zeros((0, 3))
        voxels = _to_voxels(joined, volume) if len(joined) else joined.astype(np.float32)
        payload = (struct.pack("<II", len(streamlines), len(voxels)) + counts.tobytes()
                   + voxels.astype("<f4").tobytes())
        info = {"streamlines": len(streamlines), "total": total, "points": len(voxels)}
    result = (kind, payload, info)
    with _lock:
        _cache[key] = result
        while len(_cache) > 8:
            _cache.popitem(last=False)
    return result


# -- transforms ----------------------------------------------------------------

_LPS = np.diag([-1.0, -1.0, 1.0, 1.0])


def check_matrix(value: Any) -> np.ndarray:
    """A 4 x 4 affine from a nested list, or raise."""
    try:
        matrix = np.asarray(value, dtype=float)
    except (TypeError, ValueError):
        raise OverlayError("a transform must be a 4 x 4 matrix of numbers") from None
    if matrix.shape == (3, 4):
        matrix = np.vstack([matrix, [0, 0, 0, 1]])
    if matrix.shape != (4, 4) or not np.all(np.isfinite(matrix)):
        raise OverlayError("a transform must be a 4 x 4 matrix of numbers")
    if not np.allclose(matrix[3], [0, 0, 0, 1]):
        raise OverlayError("a transform's last row must be 0 0 0 1 (an affine)")
    if abs(np.linalg.det(matrix[:3, :3])) < 1e-9:
        raise OverlayError("the transform is singular (it flattens space)")
    return matrix


def read_transform(path: str) -> np.ndarray:
    """A 4 x 4 RAS-to-RAS affine from a text file (see the module notes)."""
    if os.path.getsize(path) > MAX_TRANSFORM_BYTES:
        raise OverlayError(f"{Path(path).name} is too large to be a transform")
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    if text.lstrip().startswith("#Insight Transform File"):
        return _itk_affine(text, Path(path).name)
    rows = [line.split() for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    try:
        numbers = [[float(v) for v in row] for row in rows]
    except ValueError:
        raise OverlayError(f"{Path(path).name} is not a 4 x 4 matrix or an ITK transform "
                           f"file") from None
    return check_matrix(numbers)


def _itk_affine(text: str, name: str) -> np.ndarray:
    fields: Dict[str, str] = {}
    transforms = 0
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        if key == "Transform":
            transforms += 1
        if transforms <= 1:
            fields.setdefault(key, value)
    kind = fields.get("Transform", "")
    if transforms != 1 or not kind.startswith(("AffineTransform", "MatrixOffsetTransformBase",
                                               "Euler3DTransform", "Rigid3DTransform",
                                               "Similarity3DTransform")):
        raise OverlayError(f"{name}: only a single affine ITK transform is read (found "
                           f"{kind or 'none'}{' and more' if transforms > 1 else ''})")
    if not kind.startswith(("AffineTransform", "MatrixOffsetTransformBase")):
        raise OverlayError(f"{name}: write the {kind.split('_')[0]} as an AffineTransform "
                           f"(antsApplyTransforms or ConvertTransformFile can)")
    try:
        params = [float(v) for v in fields["Parameters"].split()]
        fixed = [float(v) for v in fields.get("FixedParameters", "0 0 0").split()]
    except (KeyError, ValueError):
        raise OverlayError(f"{name}: no readable Parameters line") from None
    if len(params) != 12 or len(fixed) != 3:
        raise OverlayError(f"{name}: a 3D affine has 12 parameters and 3 fixed ones")
    matrix = np.array(params[:9]).reshape(3, 3)
    translation, centre = np.array(params[9:]), np.array(fixed)
    lps = np.eye(4)
    lps[:3, :3] = matrix
    lps[:3, 3] = translation + centre - matrix @ centre
    return check_matrix(_LPS @ lps @ _LPS)


def describe_transform(matrix: np.ndarray) -> List[List[float]]:
    return [[round(float(v), 8) for v in row] for row in matrix]


def map_point(matrix: Sequence[Sequence[float]], point: Sequence[float]) -> List[float]:
    m = np.asarray(matrix, dtype=float)
    return list((m @ np.r_[np.asarray(point, dtype=float), 1.0])[:3])
