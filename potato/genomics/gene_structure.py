"""
Comparing gene models the way gffcompare does: sensitivity and precision at
the base, exon, intron, intron-chain, transcript and locus levels.

One function, :func:`compare`, takes a reference set and a query set of
transcripts (from :func:`potato.genomics.gff.gene_models`, or the
``gene_model`` scheme's stored answer) and returns the six levels. The same
function scores a predictor against what curators decided and one curator
against another: the ceiling for a predictor is how well curators agree.

The levels are gffcompare's (Pertea & Pertea 2020); the matching rules
below are this module's, so compare figures with gffcompare's own output
only after checking a few loci by hand:

- base: nucleotides covered by an exon, per strand; a base counts once
  however many transcripts cover it.
- exon: an internal exon matches when both ends equal a reference exon's on
  the same strand. A first or last exon needs its inner (intron-side) end to
  match and its outer end within ``fuzz`` bases (100, gffcompare's ``-e``
  default), since predictors and curators place a transcript's ends
  differently. A single-exon transcript's exon matches another single
  exon's when they overlap by at least 80% of the longer.
- intron: the same start and end.
- intron chain: a multi-exon transcript whose introns all match a reference
  transcript's, in order.
- transcript: an intron-chain match, or, for single-exon transcripts, an
  overlap of at least 80% of the longer one.
- locus: a cluster of overlapping transcripts on one strand with at least one
  transcript-level match.

Sensitivity = matched reference / reference; precision = matched query /
query. Coordinates are 1-based inclusive; touching or overlapping exons of
one transcript are merged first. A transcript with neither exons nor CDS
has nothing to compare and is left out, counted in ``skipped_empty``.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Sequence, Set, Tuple

#: gffcompare's -e: how far a terminal exon's outer end may sit from the
#: reference's and still match at the exon level.
TERMINAL_FUZZ = 100
#: The share of the longer single exon two single-exon transcripts overlap.
SINGLE_EXON_SHARE = 0.8


def _key(t) -> Tuple[str, str]:
    return (t.seqid, t.strand)


def _exons(t) -> List[Tuple[int, int]]:
    """Exons (or CDS pieces), sorted, touching and overlapping ones merged."""
    out: List[Tuple[int, int]] = []
    for a, b in sorted(list(t.exons) or [(a, b) for a, b, *_ in t.cds]):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _ratio(n: int, d: int):
    return n / d if d else None


def _level(n_ref_match: int, n_ref: int, n_q_match: int, n_q: int) -> Dict[str, Any]:
    sn, pr = _ratio(n_ref_match, n_ref), _ratio(n_q_match, n_q)
    f1 = 2 * sn * pr / (sn + pr) if sn and pr else (0.0 if sn is not None and pr is not None
                                                     else None)
    return {"sensitivity": sn, "precision": pr, "f1": f1,
            "n_reference": n_ref, "n_query": n_q,
            "matched_reference": n_ref_match, "matched_query": n_q_match}


def _covered(ts) -> Dict[Tuple[str, str], List[Tuple[int, int]]]:
    """Per (seqid, strand), the merged intervals the exons cover."""
    spans: Dict[Tuple[str, str], List[Tuple[int, int]]] = {}
    for t in ts:
        spans.setdefault(_key(t), []).extend(_exons(t))
    out = {}
    for key, ivs in spans.items():
        merged: List[Tuple[int, int]] = []
        for a, b in sorted(ivs):
            if merged and a <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        out[key] = merged
    return out


def _length(cov) -> int:
    return sum(b - a + 1 for ivs in cov.values() for a, b in ivs)


def _shared(c1, c2) -> int:
    total = 0
    for key, ivs in c1.items():
        other = c2.get(key) or []
        i = j = 0
        while i < len(ivs) and j < len(other):
            lo, hi = max(ivs[i][0], other[j][0]), min(ivs[i][1], other[j][1])
            if lo <= hi:
                total += hi - lo + 1
            if ivs[i][1] < other[j][1]:
                i += 1
            else:
                j += 1
    return total


def _exon_set(ts) -> Set[Tuple[str, str, int, int, str]]:
    """Exons with their position in the transcript: first, last, single or
    internal, which decides how strictly their ends are compared."""
    out = set()
    for t in ts:
        ex = sorted(_exons(t))
        for i, (a, b) in enumerate(ex):
            where = ("single" if len(ex) == 1 else "first" if i == 0
                     else "last" if i == len(ex) - 1 else "internal")
            out.add((t.seqid, t.strand, a, b, where))
    return out


def _overlap_share(a, b, c, d) -> float:
    overlap = min(b, d) - max(a, c) + 1
    return overlap / max(b - a + 1, d - c + 1) if overlap > 0 else 0.0


def _exon_matches(e, others, fuzz: int = TERMINAL_FUZZ) -> bool:
    seqid, strand, a, b, where = e
    for s2, st2, a2, b2, w2 in others:
        if (s2, st2) != (seqid, strand):
            continue
        if where == "single" or w2 == "single":
            if where == w2 and _overlap_share(a, b, a2, b2) >= SINGLE_EXON_SHARE:
                return True
            continue
        if where == "internal" and (a, b) == (a2, b2):
            return True
        if where == "first" and b == b2 and abs(a - a2) <= fuzz:
            return True
        if where == "last" and a == a2 and abs(b - b2) <= fuzz:
            return True
    return False


def _introns(t) -> List[Tuple[int, int]]:
    ex = sorted(_exons(t))
    return [(ex[i][1] + 1, ex[i + 1][0] - 1) for i in range(len(ex) - 1)]


def _intron_set(ts) -> Set[Tuple[str, str, int, int]]:
    return {(t.seqid, t.strand, a, b) for t in ts for a, b in _introns(t)}


def _chain(t) -> Tuple:
    return (t.seqid, t.strand, tuple(_introns(t)))


def _single_overlap(t, u, share: float = SINGLE_EXON_SHARE) -> bool:
    (a, b), (c, d) = _exons(t)[0], _exons(u)[0]
    return _key(t) == _key(u) and _overlap_share(a, b, c, d) >= share


def _transcript_match(t, others) -> bool:
    if len(_exons(t)) > 1:
        chain = _chain(t)
        return any(len(_exons(u)) > 1 and _chain(u) == chain for u in others)
    return any(len(_exons(u)) == 1 and _single_overlap(t, u) for u in others)


def _loci(ts) -> List[List[Any]]:
    """Clusters of transcripts overlapping on one strand."""
    out: List[List[Any]] = []
    for key in sorted({_key(t) for t in ts}):
        group = sorted((t for t in ts if _key(t) == key),
                       key=lambda t: min(a for a, _b in _exons(t)))
        current, end = [], -1
        for t in group:
            start = min(a for a, _b in _exons(t))
            if current and start > end:
                out.append(current)
                current, end = [], -1
            current.append(t)
            end = max(end, max(b for _a, b in _exons(t)))
        if current:
            out.append(current)
    return out


def _unique(ts) -> List[Any]:
    return list({id(t): t for t in ts}.values())


def compare(reference: Sequence[Any], query: Sequence[Any],
            fuzz: int = TERMINAL_FUZZ) -> Dict[str, Dict[str, Any]]:
    """The six levels for *query* scored against *reference*.

    Both are transcript-like objects with ``seqid``, ``strand``, ``exons``
    and ``cds``. An empty reference and an empty query agree ("no gene
    here" from both): every level is then None, and ``agree_empty`` is True.
    """
    # A transcript with two parents is listed under both genes: count it once.
    reference, query = _unique(reference), _unique(query)
    ref = [t for t in reference if _exons(t)]
    qry = [t for t in query if _exons(t)]
    out: Dict[str, Any] = {}
    rb, qb = _covered(ref), _covered(qry)
    shared = _shared(rb, qb)
    out["base"] = _level(shared, _length(rb), shared, _length(qb))
    re_, qe = _exon_set(ref), _exon_set(qry)
    out["exon"] = _level(sum(_exon_matches(e, qe, fuzz) for e in re_), len(re_),
                         sum(_exon_matches(e, re_, fuzz) for e in qe), len(qe))
    ri, qi = _intron_set(ref), _intron_set(qry)
    out["intron"] = _level(len(ri & qi), len(ri), len(ri & qi), len(qi))
    rmulti = [t for t in ref if len(_exons(t)) > 1]
    qmulti = [t for t in qry if len(_exons(t)) > 1]
    rchains, qchains = {_chain(t) for t in rmulti}, {_chain(t) for t in qmulti}
    out["intron_chain"] = _level(sum(_chain(t) in qchains for t in rmulti), len(rmulti),
                                 sum(_chain(t) in rchains for t in qmulti), len(qmulti))
    out["transcript"] = _level(sum(_transcript_match(t, qry) for t in ref), len(ref),
                               sum(_transcript_match(t, ref) for t in qry), len(qry))
    rl, ql = _loci(ref), _loci(qry)
    out["locus"] = _level(sum(any(_transcript_match(t, qry) for t in loc) for loc in rl), len(rl),
                          sum(any(_transcript_match(t, ref) for t in loc) for loc in ql), len(ql))
    out["agree_empty"] = not ref and not qry
    out["skipped_empty"] = len(reference) - len(ref) + len(query) - len(qry)
    return out


def loss(reference: Sequence[Any], query: Sequence[Any]) -> float:
    """1 - transcript-level F1, the engine's and the report's per-item loss.
    Both empty is agreement (0); one empty is total disagreement (1)."""
    reference = [t for t in _unique(reference) if _exons(t)]
    query = [t for t in _unique(query) if _exons(t)]
    if not reference and not query:
        return 0.0
    level = compare(reference, query)["transcript"]
    return 1.0 - (level["f1"] or 0.0)
