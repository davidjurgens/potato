"""
Region tools for volume_annotation: a threshold from a box, and grow-cut.

Both run on the server, where the volume's values are, and answer with masks
the browser adds to the selected label. Neither changes another label: what
they fill is only ever added to one label, and grow-cut treats every other
label's voxels as background, so a region does not grow into its neighbours.

**Threshold** (Otsu): the annotator drags a box on one slice. Otsu's method
splits the box's values into two classes and the class holding the box's
centre is kept. A box drawn around a structure often holds three kinds of
tissue (air, soft tissue and the lesion; or soft tissue, the lesion and
bone), so the kept class is split again while it is clearly two classes
itself: while Otsu's split explains at least ``BIMODAL`` of its variance. One
bell-shaped class split by Otsu explains about 0.64 (2/pi), so a class of
one tissue is not split. Of the voxels in the final range, only the
connected region (8-connected, within the box) holding the centre is kept.
Works on the slice the box is drawn on.

**Grow-cut** (Vezhnevets and Konouchine, 2005): the label's painted voxels
are foreground seeds, and the voxels of every other label are background
seeds. Grow-cut needs a background, and a study may have only one label, so
the faces of the region it works in are background too: the region is the
foreground's bounding box widened by ``margin`` voxels on each side (clipped
to the volume). Each voxel holds a label and a strength; seeds start at
strength 1. On every pass each voxel is taken by the neighbour (6-connected)
that attacks it hardest, attack = neighbour's strength x (1 - |difference in
value| / the region's value range), when that beats its own strength. Passes
repeat until nothing changes or ``MAX_PASSES``. The answer is the voxels
foreground ends with.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Dict, Optional, Sequence, Tuple

import numpy as np

#: The most voxels grow-cut works on, after widening by the margin.
GROW_MAX_VOXELS = 6_000_000
#: The most passes grow-cut makes (each pass moves a front by one voxel). A
#: run that stops here says so (``converged: false``) and Grow continues it.
#: At GROW_MAX_VOXELS a pass takes about 65 ms, so a run is at most ~13 s.
MAX_PASSES = 200
#: Grow-cut runs at once on one server, and per user (see grow_cut_slot).
MAX_CONCURRENT_GROWS = 2
DEFAULT_MARGIN = 8
#: Split a class again when Otsu's split explains at least this share of its
#: variance (one normal distribution gives 2/pi, about 0.64).
BIMODAL = 0.8
#: The most times Threshold splits.
MAX_SPLITS = 4


class ToolError(ValueError):
    """A request a tool cannot carry out; the message says why."""


class ToolBusy(RuntimeError):
    """Too many grow-cut runs at once; the message says whose."""


_grow_slots = threading.BoundedSemaphore(MAX_CONCURRENT_GROWS)
_growing: set = set()
_growing_lock = threading.Lock()


@contextmanager
def grow_cut_slot(user: str):
    """One grow-cut per user, and MAX_CONCURRENT_GROWS on the server: each
    run holds a request thread and up to ~150 MB for seconds, so repeated
    clicks, or several annotators at once, would otherwise tie the server up."""
    with _growing_lock:
        if user in _growing:
            raise ToolBusy("your last Grow is still running; wait for it to finish")
        _growing.add(user)
    try:
        if not _grow_slots.acquire(blocking=False):
            raise ToolBusy("the server is growing other labels; try again in a moment")
        try:
            yield
        finally:
            _grow_slots.release()
    finally:
        with _growing_lock:
            _growing.discard(user)


def otsu_threshold(values: np.ndarray) -> float:
    """Otsu's threshold for the finite values: the cut that maximises the
    between-class variance of a 256-bin histogram."""
    return otsu_split(values)[0]


def otsu_split(values: np.ndarray) -> Tuple[float, float]:
    """``(threshold, explained)``: Otsu's cut and the share of the values'
    variance the two classes explain (between-class / total)."""
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise ToolError("the box holds no values")
    low, high = float(finite.min()), float(finite.max())
    if high <= low:
        raise ToolError("every value in the box is the same, so there is nothing to split")
    counts, edges = np.histogram(finite, bins=256, range=(low, high))
    centres = (edges[:-1] + edges[1:]) / 2
    weight1 = np.cumsum(counts)
    weight2 = weight1[-1] - weight1
    sum1 = np.cumsum(counts * centres)
    mean1 = sum1 / np.maximum(weight1, 1)
    mean2 = (sum1[-1] - sum1) / np.maximum(weight2, 1)
    between = weight1 * weight2 * (mean1 - mean2) ** 2
    cut = int(np.argmax(between[:-1]))
    total = float(finite.size) ** 2 * float(finite.var())
    return float(edges[cut + 1]), float(between[cut] / total) if total > 0 else 0.0


def threshold_region(plane: np.ndarray, box: Sequence[float]
                     ) -> Tuple[np.ndarray, Optional[float], Optional[float]]:
    """``(mask, low, high)`` for a box ``(c0, r0, c1, r1)`` on a 2D ``plane``
    (rows x columns, as the view shows it): the region holding the box's
    centre whose values are above ``low`` and at most ``high`` (None: open)."""
    from scipy import ndimage
    rows, cols = plane.shape
    c0, r0, c1, r1 = (float(v) for v in box)
    c0, c1 = sorted((c0, c1))
    r0, r1 = sorted((r0, r1))
    ca, cb = max(0, int(np.floor(c0))), min(cols, int(np.ceil(c1)))
    ra, rb = max(0, int(np.floor(r0))), min(rows, int(np.ceil(r1)))
    if cb - ca < 2 or rb - ra < 2:
        raise ToolError("draw a box at least two voxels wide and high")
    region = plane[ra:rb, ca:cb].astype(np.float64)
    centre = (min(rb - ra - 1, max(0, int((r0 + r1) / 2) - ra)),
              min(cb - ca - 1, max(0, int((c0 + c1) / 2) - ca)))
    value = region[centre]
    if not np.isfinite(value):
        raise ToolError("the box's centre is outside the volume")
    low = high = None
    current = region[np.isfinite(region)]
    for split in range(MAX_SPLITS):
        try:
            cut, explained = otsu_split(current)
        except ToolError:
            if split == 0:
                raise
            break
        if split and explained < BIMODAL:
            break
        if value > cut:
            low, current = cut, current[current > cut]
        else:
            high, current = cut, current[current <= cut]
    side = np.isfinite(region)
    if low is not None:
        side &= region > low
    if high is not None:
        side &= region <= high
    components, _count = ndimage.label(side, structure=np.ones((3, 3), dtype=bool))
    seed = components[centre]
    mask = np.zeros(plane.shape, dtype=bool)
    if seed:
        mask[ra:rb, ca:cb] = components == seed
    return mask, low, high


def grow_cut(data: np.ndarray, seeds: np.ndarray, blocked: Optional[np.ndarray] = None,
             margin: int = DEFAULT_MARGIN) -> Tuple[np.ndarray, Dict[str, object]]:
    """Grow ``seeds`` (bool, the volume's shape) through ``data``.

    ``blocked`` (bool, same shape): other labels' voxels, background seeds.
    Returns ``(mask, info)``: the grown foreground (bool, the volume's shape,
    the seeds included) and ``{"region": [[i0, i1], ...], "passes": n,
    "converged": bool}``.
    """
    if seeds.shape != data.shape[:3]:
        raise ToolError("the seeds are not on the volume's grid")
    if not seeds.any():
        raise ToolError("paint the label somewhere first: its strokes are where it grows from")
    margin = max(1, int(margin))
    found = np.nonzero(seeds)
    bounds = [(max(0, int(ax.min()) - margin), min(n, int(ax.max()) + margin + 1))
              for ax, n in zip(found, seeds.shape)]
    size = int(np.prod([hi - lo for lo, hi in bounds]))
    if size > GROW_MAX_VOXELS:
        raise ToolError(f"the strokes span {size:,} voxels with the margin, more than "
                        f"{GROW_MAX_VOXELS:,}: grow one structure at a time")
    window = tuple(slice(lo, hi) for lo, hi in bounds)
    values = np.asarray(data[window], dtype=np.float32)
    values = np.where(np.isfinite(values), values, np.nanmin(values) if np.isfinite(values).any() else 0)
    span = float(values.max() - values.min()) or 1.0

    fg = seeds[window].copy()
    bg = np.zeros_like(fg)
    if blocked is not None:
        bg |= blocked[window] & ~fg
    # The region's faces are background, except where the region is the
    # volume's own edge (nothing lies beyond it to stop the growth there).
    for axis, (lo, hi) in enumerate(bounds):
        face = [slice(None)] * 3
        if lo > 0:
            face[axis] = slice(0, 1)
            bg[tuple(face)] |= ~fg[tuple(face)]
        if hi < seeds.shape[axis]:
            face[axis] = slice(-1, None)
            bg[tuple(face)] |= ~fg[tuple(face)]

    # label: 1 foreground, 2 background, 0 none; strength in [0, 1].
    label = np.zeros(values.shape, dtype=np.uint8)
    label[fg] = 1
    label[bg] = 2
    strength = (label > 0).astype(np.float32)
    shifts = []
    for axis in range(3):
        for step in (1, -1):
            # weight[x] for the neighbour at x - step along axis attacking x.
            diff = np.abs(values - np.roll(values, step, axis=axis))
            weight = 1.0 - diff / span
            edge = [slice(None)] * 3
            edge[axis] = slice(0, 1) if step == 1 else slice(-1, None)
            weight[tuple(edge)] = 0.0          # np.roll wraps around: no attack across the edge
            shifts.append((axis, step, weight.astype(np.float32)))

    passes, converged = 0, False
    while passes < MAX_PASSES:
        passes += 1
        best = strength.copy()
        best_label = label.copy()
        moved = False
        for axis, step, weight in shifts:
            attack = np.roll(strength, step, axis=axis) * weight
            better = attack > best
            if better.any():
                moved = True
                best[better] = attack[better]
                best_label[better] = np.roll(label, step, axis=axis)[better]
        strength, label = best, best_label
        if not moved:
            converged = True
            break
    mask = np.zeros(seeds.shape, dtype=bool)
    mask[window] = label == 1
    mask |= seeds
    return mask, {"region": [[lo, hi] for lo, hi in bounds], "passes": passes,
                  "converged": converged}
