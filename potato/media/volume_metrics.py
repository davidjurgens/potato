"""
Agreement between two 3D masks beyond Dice, in millimetres.

Dice says how much two masks overlap; it says nothing about where they
disagree. A lesion outlined one voxel too wide all round and a lesion with a
stray blob 4 cm away can have the same Dice. The boundary measures here, all
computed with the voxel spacing so a CT's 0.7 x 0.7 x 2.5 mm voxels count as
the distances they are:

* **HD95**: the 95th percentile of the distances from each mask's surface to
  the other's (both directions pooled). The maximum (plain Hausdorff) is one
  stray voxel; the 95th percentile is the usual compromise.
* **ASSD**: the average of those distances.
* **NSD** (normalised surface Dice) at a tolerance tau: the share of both
  surfaces within tau mm of the other surface. 1 when every boundary voxel is
  within tolerance.
* **Volume difference**: absolute in mm3, and relative to the mean volume.
* **Detection F1** over connected components (26-connected): a component of
  one mask is detected when the other mask overlaps it. For lesion counting,
  where missing a small lesion matters more than its exact outline.

Empty masks: two empty masks are left out (they say nothing); one empty and
one not has no surface distance, and the distance measures are None with
``one_side_empty`` set, while detection F1 is 0.

The work is done on the bounding box of the two masks (plus a voxel), so a
lesion in a 512 x 512 x 300 CT costs what the lesion costs.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np

#: Default NSD tolerance in millimetres. Task dependent: around one voxel's
#: width for organs on CT, more for MR lesions. Set per scheme with
#: ``nsd_tolerance_mm``.
DEFAULT_NSD_TOLERANCE_MM = 2.0


def _crop(a: np.ndarray, b: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    union = a | b
    idx = np.nonzero(union)
    box = tuple(slice(max(int(i.min()) - 1, 0), int(i.max()) + 2) for i in idx)
    return a[box], b[box]


def _surface(mask: np.ndarray) -> np.ndarray:
    from scipy.ndimage import binary_erosion
    padded = np.pad(mask, 1)
    inner = binary_erosion(padded, structure=np.ones((3, 3, 3), bool))[1:-1, 1:-1, 1:-1]
    return mask & ~inner


def _distances_to(surface_from: np.ndarray, surface_to: np.ndarray,
                  spacing: Sequence[float]) -> np.ndarray:
    """Distance in mm from each voxel of ``surface_from`` to ``surface_to``."""
    from scipy.ndimage import distance_transform_edt
    field = distance_transform_edt(~surface_to, sampling=tuple(float(s) for s in spacing))
    return field[surface_from]


def surface_metrics(a: np.ndarray, b: np.ndarray, spacing: Sequence[float],
                    tolerance_mm: float = DEFAULT_NSD_TOLERANCE_MM) -> Optional[Dict[str, Any]]:
    """HD95, ASSD, NSD and volume difference for two boolean masks, or None
    when both are empty."""
    a, b = np.asarray(a, dtype=bool), np.asarray(b, dtype=bool)
    voxel = float(np.prod([float(s) for s in spacing]))
    va, vb = float(a.sum()) * voxel, float(b.sum()) * voxel
    if not va and not vb:
        return None
    out: Dict[str, Any] = {
        "volume_difference_mm3": round(abs(va - vb), 4),
        "volume_difference_relative": round(abs(va - vb) / ((va + vb) / 2), 4),
    }
    if not va or not vb:
        out.update(hd95_mm=None, assd_mm=None, nsd=0.0, one_side_empty=True)
        return out
    a, b = _crop(a, b)
    sa, sb = _surface(a), _surface(b)
    d_ab = _distances_to(sa, sb, spacing)
    d_ba = _distances_to(sb, sa, spacing)
    pooled = np.concatenate([d_ab, d_ba])
    within = int((d_ab <= tolerance_mm).sum()) + int((d_ba <= tolerance_mm).sum())
    out.update(
        hd95_mm=round(float(np.percentile(pooled, 95)), 4),
        assd_mm=round(float(pooled.mean()), 4),
        nsd=round(within / len(pooled), 4),
    )
    return out


def detection_f1(a: np.ndarray, b: np.ndarray) -> Optional[Dict[str, Any]]:
    """Lesion-wise detection between two masks: components of ``a`` that
    ``b`` overlaps, and of ``b`` that ``a`` overlaps. None when both are
    empty."""
    from scipy.ndimage import label as components
    a, b = np.asarray(a, dtype=bool), np.asarray(b, dtype=bool)
    if not a.any() and not b.any():
        return None
    structure = np.ones((3, 3, 3), bool)
    la, na = components(a, structure=structure)
    lb, nb = components(b, structure=structure)
    found_a = len(set(np.unique(la[b])) - {0})      # a's components b touches
    found_b = len(set(np.unique(lb[a])) - {0})
    recall = found_a / na if na else 0.0
    precision = found_b / nb if nb else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"f1": round(f1, 4), "components_a": int(na), "components_b": int(nb),
            "matched_a": found_a, "matched_b": found_b}
