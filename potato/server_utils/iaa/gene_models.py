"""
Agreement between curators on gene models (``gene_model`` schemes).

Each pair of curators who answered the same locus is compared with
:func:`potato.genomics.gene_structure.compare`, gffcompare's levels: base,
exon, intron, intron chain, transcript and locus. Between two curators
neither side is the reference, so each level reports F1 (symmetric), as the
mean over pairs and pooled over every pair's counts.

"No gene here" is an answer. Two curators who both say it agree fully at
every level; one who says it against one who draws a gene disagree fully.
``gene_presence`` is the share of pairs that agree on whether there is a
gene at all, the coarsest question and the one to read first.
"""

from __future__ import annotations

import itertools
from typing import Any, Dict, List, Optional

LEVELS = ("base", "exon", "intron", "intron_chain", "transcript", "locus")


def unwrap(stored: Any) -> Any:
    """The answer object from what the label store holds: ``{"_data":
    "<json>"}``, the JSON text, or the object itself."""
    import json
    value = stored
    if isinstance(value, dict) and "_data" in value and "decision" not in value:
        value = value["_data"]
    if isinstance(value, (bytes, str)):
        try:
            value = json.loads(value) if value.strip() else None
        except ValueError:
            return None
    return value


def parse(stored: Any) -> Optional[List[Any]]:
    """A stored answer as transcripts ([] for "no gene here"), or None when
    it is not an answer (empty, or no decision)."""
    from potato.genomics.editor import AnswerError, answer_transcripts
    value = unwrap(stored)
    if not isinstance(value, dict) or value.get("decision") not in ("accepted", "edited", "no_gene"):
        return None
    try:
        return answer_transcripts(value)
    except AnswerError:
        return None


def _pair_levels(a: List[Any], b: List[Any]) -> Dict[str, Optional[float]]:
    """F1 per level for one pair of curators who are not both "no gene".
    A level neither side has anything at (introns of two single-exon genes)
    is None: there is nothing there to agree or disagree on."""
    from potato.genomics.gene_structure import compare
    out = compare(a, b)
    return {level: (None if not out[level]["n_reference"] and not out[level]["n_query"]
                    else (out[level]["f1"] or 0.0))
            for level in LEVELS}


def gene_model_report(rows: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """``rows`` is ``{item: {user: stored answer}}``.

    Pairs where both curators answered "no gene here" agree, and count
    toward ``gene_presence``; they have no structure to compare, so they are
    left out of the per-level figures and the headline and counted in
    ``n_both_no_gene`` instead. Otherwise a study where most loci are empty
    reports near-perfect agreement whatever its curators drew elsewhere."""
    from potato.genomics.gene_structure import compare
    per_level: Dict[str, List[float]] = {level: [] for level in LEVELS}
    pooled = {level: [0, 0, 0, 0] for level in LEVELS}
    presence: List[float] = []
    annotators = set()
    n_items = n_both_empty = 0
    for per_user in rows.values():
        parsed = {uid: parse(v) for uid, v in per_user.items()}
        parsed = {uid: v for uid, v in parsed.items() if v is not None}
        if len(parsed) < 2:
            continue
        n_items += 1
        annotators.update(parsed)
        for (_ua, a), (_ub, b) in itertools.combinations(sorted(parsed.items(), key=lambda kv: kv[0]), 2):
            presence.append(1.0 if bool(a) == bool(b) else 0.0)
            if not a and not b:
                n_both_empty += 1
                continue
            for level, f1 in _pair_levels(a, b).items():
                if f1 is not None:
                    per_level[level].append(f1)
            out = compare(a, b)
            for level in LEVELS:
                c = pooled[level]
                c[0] += out[level]["matched_reference"]
                c[1] += out[level]["n_reference"]
                c[2] += out[level]["matched_query"]
                c[3] += out[level]["n_query"]
    if not presence:
        return {"n_items": 0, "n_annotators": len(annotators), "n_pairs": 0,
                "note": "No locus has answers from two or more curators yet."}
    levels = {}
    for level in LEVELS:
        mr, nr, mq, nq = pooled[level]
        sn = mr / nr if nr else None
        pr = mq / nq if nq else None
        f1 = (2 * sn * pr / (sn + pr) if sn and pr else (0.0 if sn is not None and pr is not None
                                                         else None))
        values = per_level[level]
        levels[level] = {"f1": sum(values) / len(values) if values else None,
                         "pooled_f1": f1, "n_pairs": len(values)}
    flat = {f"{level}_f1": levels[level]["f1"] for level in LEVELS}
    report = {"mean_agreement": levels["transcript"]["f1"],
              "gene_presence": sum(presence) / len(presence),
              # Flat, for the agreement page's table; `levels` has the pooled
              # figures and the pair counts.
              **flat,
              "levels": levels,
              "n_items": n_items, "n_annotators": len(annotators), "n_pairs": len(presence),
              "n_both_no_gene": n_both_empty}
    if n_both_empty:
        report["note"] = (f"{n_both_empty} of {len(presence)} pair(s) both answered no gene: they "
                          "count toward gene_presence, not toward the structure figures.")
    return report
