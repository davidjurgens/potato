"""
Span agreement for Solo Mode.

One rule for whether a human's spans and the LLM's spans agree, shared by
``SoloModeManager._check_agreement`` and ``DisagreementDetector``:

    IoU = sum over labels |H_l & L_l| / sum over labels |H_l | L_l|

where ``H_l`` and ``L_l`` are the character offsets the human and the LLM
marked with label ``l``. The spans agree when the IoU is at least
``thresholds.span_overlap_threshold``. A character marked with different
labels on the two sides counts in the union and not in the intersection.

The rule is symmetric. The earlier rule measured how much of the human's span
the LLM covered, so an LLM span that ran far past the human's still agreed.

Lengths come from merged intervals, never from sets of offsets, so a span
ending at 10**10 costs no more than one ending at 10.

Edge cases:

* A zero-length span (``start == end``) marks no characters and is ignored.
  Two sides that mark no characters -- nothing at all, or only zero-length
  spans -- agree.
* An invalid entry -- not a ``{start, end}`` object, non-integer offsets, a
  negative start, an end before its start, or text that is not JSON -- never
  counts as agreement: a side holding one disagrees with everything,
  including an empty side.
"""

import json
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

Interval = Tuple[int, int]


def _parse(label: Any) -> Tuple[List[Dict[str, Any]], int]:
    """``(valid spans, number of invalid entries)`` for one side."""
    if label is None:
        return [], 0
    raw: Any = label
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return [], 0
        try:
            raw = json.loads(s)
        except (ValueError, TypeError):
            return [], 1
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return [], 1
    out, invalid = [], 0
    for item in raw:
        if not (isinstance(item, dict) and 'start' in item and 'end' in item):
            invalid += 1
            continue
        start, end = item['start'], item['end']
        if isinstance(start, bool) or isinstance(end, bool):
            invalid += 1
            continue
        try:
            start, end = int(start), int(end)
        except (ValueError, TypeError):
            invalid += 1
            continue
        if start < 0 or end < start:
            invalid += 1
            continue
        out.append({'start': start, 'end': end,
                    'label': str(item.get('label', '') or '')})
    return out, invalid


def parse_spans(label: Any) -> List[Dict[str, Any]]:
    """The valid spans of an annotation as ``[{start, end, label}]``.

    Accepts a list of dicts, one dict, or either as a JSON string. Invalid
    entries are dropped; a missing label reads as ``""`` so two unlabeled
    span sets still compare.
    """
    return _parse(label)[0]


def _merged_by_label(spans: List[Dict[str, Any]]) -> Dict[str, List[Interval]]:
    """Per label, the spans' character ranges sorted and merged.

    Merging means overlapping or duplicate spans cover each character once.
    Zero-length spans are dropped.
    """
    raw: Dict[str, List[Interval]] = defaultdict(list)
    for sp in spans:
        if sp['end'] > sp['start']:
            raw[sp['label']].append((sp['start'], sp['end']))
    merged: Dict[str, List[Interval]] = {}
    for lbl, ivs in raw.items():
        ivs.sort()
        out = [list(ivs[0])]
        for start, end in ivs[1:]:
            if start <= out[-1][1]:
                out[-1][1] = max(out[-1][1], end)
            else:
                out.append([start, end])
        merged[lbl] = [(a, b) for a, b in out]
    return merged


def _length(ivs: List[Interval]) -> int:
    return sum(b - a for a, b in ivs)


def _intersection_length(a: List[Interval], b: List[Interval]) -> int:
    """Shared length of two sorted, merged interval lists (two pointers)."""
    i = j = total = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if hi > lo:
            total += hi - lo
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _iou(human: List[Dict[str, Any]], llm: List[Dict[str, Any]]) -> Optional[float]:
    h, l = _merged_by_label(human), _merged_by_label(llm)
    inter = union = 0
    for lbl in set(h) | set(l):
        hi, li = h.get(lbl, []), l.get(lbl, [])
        shared = _intersection_length(hi, li)
        inter += shared
        union += _length(hi) + _length(li) - shared
    return inter / union if union else None


def span_iou(human_label: Any, llm_label: Any) -> Optional[float]:
    """Per-label character IoU of the valid spans on each side.

    Returns None when neither side marks any characters (nothing to
    compare), and 0.0 when only one side does. Invalid entries are left out;
    spans_agree() is what refuses them.
    """
    return _iou(parse_spans(human_label), parse_spans(llm_label))


def spans_agree(human_label: Any, llm_label: Any, threshold: float) -> bool:
    """True when the two span sets' per-label IoU is at least ``threshold``.

    Two sides that mark no characters agree. A side with an invalid entry
    never agrees.
    """
    human, h_bad = _parse(human_label)
    llm, l_bad = _parse(llm_label)
    if h_bad or l_bad:
        return False
    iou = _iou(human, llm)
    if iou is None:
        return True
    return iou >= threshold
