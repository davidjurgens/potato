"""
A starting mask for adjudicating volume_annotation: what the readers agree on.

* **majority**: a voxel has a label when more than half of the readers who
  answered gave it that label.
* **staple**: STAPLE (Warfield et al. 2004) per label, voxels whose posterior
  probability is at least 0.5. Unlike a vote, it weighs each reader by how
  well they agree with the rest, so one careless reader moves it less. It
  runs on the box around every reader's voxels of the label (plus a voxel),
  as the agreement report does, and needs three readers: with two it cannot
  tell who is right, and it falls back to the vote.

The adjudicator edits the result; it is a starting point, not a decision.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

import numpy as np

METHODS = ("majority", "staple")


def consensus_masks(answers: List[Dict[str, Any]], shape: Sequence[int], labels: Sequence[str],
                    method: str = "majority") -> Dict[str, np.ndarray]:
    """``{label: boolean [i, j, k] mask}`` from the readers' parsed answers."""
    from potato.media.volume_masks import label_volume
    if method not in METHODS:
        raise ValueError(f"method must be one of {', '.join(METHODS)}")
    shape = tuple(int(n) for n in shape)
    out: Dict[str, np.ndarray] = {}
    posteriors: Dict[str, np.ndarray] = {}
    if not answers:
        return out
    exclusive = True                    # no reader gave a voxel two labels
    claimed = [np.zeros(shape, dtype=np.uint8) for _ in answers]
    for label in labels:
        stack = [label_volume(a, shape, label) for a in answers]
        for n, mask in enumerate(stack):
            claimed[n] += mask
        union = np.logical_or.reduce(stack)
        if not union.any():
            continue
        if method == "staple" and len(stack) >= 3:
            out[label], posteriors[label] = _staple(stack, union)
        else:
            votes = np.sum(stack, axis=0)
            out[label] = votes * 2 > len(stack)
    exclusive = all(int(c.max()) <= 1 for c in claimed)
    if posteriors and exclusive and len(posteriors) > 1:
        # STAPLE runs label by label, so two labels can both pass 0.5 at one
        # voxel although no reader ever gave a voxel two labels. Such a voxel
        # keeps the label with the higher posterior. (Readers who overlapped
        # labels on purpose keep the overlap.)
        names = list(posteriors)
        stacked = np.stack([np.where(out[n], posteriors[n], -1.0) for n in names])
        best = np.argmax(stacked, axis=0)
        for index, name in enumerate(names):
            out[name] &= best == index
    return {label: mask for label, mask in out.items() if mask.any()}


def _staple(stack: List[np.ndarray], union: np.ndarray):
    """``(mask, posterior)`` from STAPLE on the box around the readers' voxels."""
    from potato.staple import staple
    idx = np.nonzero(union)
    box = tuple(slice(max(int(i.min()) - 1, 0), int(i.max()) + 2) for i in idx)
    result = staple({str(n): mask[box].astype(np.uint8) for n, mask in enumerate(stack)})
    mask = np.zeros(union.shape, dtype=bool)
    mask[box] = result.consensus_mask(0.5).astype(bool)
    posterior = np.zeros(union.shape, dtype=float)
    posterior[box] = np.asarray(result.consensus, dtype=float).reshape(mask[box].shape)
    return mask, posterior
