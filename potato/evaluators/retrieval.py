"""
Label-based retrieval metrics: set precision, set recall, nDCG@k and MRR.

They read what the agent retrieved from the trace itself (the ``retrieval``
sets the trace converters record; see ``potato/trace_converter/retrieval.py``),
not from the test case, and compare it with relevance labels in the reference:

    reference_outputs = {"relevant_ids": ["doc-warranty", "doc-x200"]}
    reference_outputs = {"relevance": {"doc-warranty": 2, "doc-faq": 1}}  # graded

or annotators' judgements from a ``retrieval_relevance`` scheme, which a
dataset curated from the task stores under the scheme's name.

A metric that cannot be computed says why and scores None rather than 0:

- no relevance labels in the reference (an unlabeled example);
- no retrieval in the trace (nothing to score, which is not the same as an
  observed empty result);
- a set recorded as ``unavailable`` (the trace did not show the results);
- for nDCG and MRR, an unranked set (its order is not a ranking).

A trace with several searches: set metrics score the union of every set
taken; rank metrics score each ranked set and report the mean.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from potato.evaluators.base import EvaluationResult, Evaluator


def _plain_labels(reference: Any) -> Optional[Dict[str, float]]:
    """Labels written into the reference by hand: ``relevant_ids`` or a
    numeric ``relevance`` map."""
    from potato.trace_converter.retrieval import parse_relevance_answer
    if not isinstance(reference, dict):
        return None
    graded = reference.get("relevance")
    # A scheme named "relevance" puts an annotator answer here, not grades.
    if isinstance(graded, dict) and parse_relevance_answer(graded) is None:
        out = {}
        for k, v in graded.items():
            if isinstance(v, bool):
                continue
            try:
                out[str(k)] = float(v)
            except (TypeError, ValueError):
                continue
        if out or not graded:
            return out
    ids = reference.get("relevant_ids")
    if isinstance(ids, list):
        return {str(i): 1.0 for i in ids}
    return None


def _labels(reference: Any, labels_key: Optional[str] = None
            ) -> Tuple[Optional[Dict[str, float]], str]:
    """Relevance grades by item id, or None and why there are none.

    Reads hand-written labels at the top of the reference, or annotators'
    ``retrieval_relevance`` answers under their scheme's name (what curating
    a dataset from the task writes). ``labels_key`` picks one scheme when
    several hold relevance answers.
    """
    from potato.trace_converter.retrieval import parse_relevance_answer

    def answer(value):
        plain = _plain_labels(value)
        if plain is not None:
            return plain
        parsed = parse_relevance_answer(value)
        return {k: float(v) for k, v in parsed.items()} if parsed is not None else None

    if not isinstance(reference, dict):
        return None, "no relevance labels"
    if labels_key:
        if labels_key not in reference:
            return None, f"no relevance labels under {labels_key!r}"
        found = answer(reference[labels_key])
        return (found, "") if found is not None else (
            None, f"{labels_key!r} holds no relevance labels")
    # Labels written into the reference by hand, or a bare answer; an answer
    # nested under one scheme is found below, with the others.
    top = _plain_labels(reference)
    if top is None and reference.get("kind") is not None:
        top = answer(reference)
    if top is not None:
        return top, ""
    nested = {name: parse_relevance_answer(value) for name, value in reference.items()}
    nested = {name: v for name, v in nested.items() if v is not None}
    if len(nested) == 1:
        return {k: float(v) for k, v in next(iter(nested.values())).items()}, ""
    if len(nested) > 1:
        return None, (f"relevance labels under several schemes ({', '.join(sorted(nested))}); "
                      f"set labels_key")
    return None, "no relevance labels"


class _RetrievalMetric(Evaluator):
    """Shared plumbing: find the sets, the labels and the reason to skip."""

    def __init__(self, kind: Optional[str] = None, stage: Optional[str] = None,
                 key: Optional[str] = None, labels_key: Optional[str] = None):
        """
        Args:
            kind: score only sets of this kind ("document", "snippet"); all by default.
            stage: score only sets at this stage ("retrieved", "reranked",
                "selected"); all by default.
            labels_key: the reference key (a ``retrieval_relevance`` scheme's
                name) holding the labels, when several schemes hold some.
        """
        self.kind = kind
        self.stage = stage
        self.labels_key = labels_key
        if key:
            self.key = key

    def _sets(self, outputs: Any) -> Tuple[Optional[List[Dict[str, Any]]], str]:
        from potato.trace_converter.retrieval import retrieval_sets
        sets = retrieval_sets(outputs)
        if sets is None:
            return None, "no retrieval in the trace"
        sets = [s for s in sets
                if (self.kind is None or s.get("kind") == self.kind)
                and (self.stage is None or s.get("stage") == self.stage)]
        if not sets:
            return None, "no retrieval of the requested kind or stage"
        if any(s.get("status", "available") != "available" for s in sets):
            return None, "a retrieval's results were not recorded"
        return sets, ""

    def _skip(self, reason: str) -> EvaluationResult:
        return EvaluationResult(key=self.key, score=None, comment=reason)

    def evaluate(self, *, outputs: Any = None, reference_outputs: Any = None,
                 inputs: Any = None, **kwargs: Any) -> EvaluationResult:
        labels, why = _labels(reference_outputs, self.labels_key)
        if labels is None:
            return self._skip(why)
        sets, reason = self._sets(outputs)
        if sets is None:
            return self._skip(reason)
        result = self.score(sets, labels)
        # Labels are usually made on one run's retrieval and used to score a
        # later run, whose new documents nobody judged. They count as not
        # relevant, so a drop can mean missing labels rather than worse
        # retrieval; the counts let a reader tell which.
        scored = self._scored_ids(sets)
        judged = sum(1 for i in scored if i in labels)
        result.metadata = {**(result.metadata or {}),
                           "judged": judged, "unjudged": len(scored) - judged}
        return result

    def _scored_ids(self, sets) -> List[str]:
        """The retrieved ids this metric reads (each once)."""
        return _union_ids(sets)

    def score(self, sets, labels) -> EvaluationResult:  # pragma: no cover - abstract
        raise NotImplementedError


def _union_ids(sets) -> List[str]:
    seen, out = set(), []
    for s in sets:
        for item in s.get("items") or []:
            item_id = str(item.get("id", ""))
            if item_id not in seen:
                seen.add(item_id)
                out.append(item_id)
    return out


class SetPrecisionEvaluator(_RetrievalMetric):
    """Share of the retrieved items that are relevant."""
    key = "set_precision"

    def score(self, sets, labels):
        retrieved = _union_ids(sets)
        relevant = {k for k, v in labels.items() if v > 0}
        if not retrieved:
            # Nothing retrieved is right only when nothing is relevant.
            value = 1.0 if not relevant else 0.0
            return EvaluationResult(key=self.key, score=value, value=value,
                                    comment="nothing retrieved",
                                    metadata={"retrieved": 0, "relevant": len(relevant)})
        hits = sum(1 for i in retrieved if i in relevant)
        return EvaluationResult(key=self.key, score=hits / len(retrieved),
                                value=f"{hits}/{len(retrieved)}",
                                metadata={"retrieved": len(retrieved), "hits": hits})


class SetRecallEvaluator(_RetrievalMetric):
    """Share of the relevant items that were retrieved."""
    key = "set_recall"

    def score(self, sets, labels):
        relevant = {k for k, v in labels.items() if v > 0}
        if not relevant:
            return self._skip("no item is labeled relevant; recall is undefined")
        retrieved = set(_union_ids(sets))
        hits = len(relevant & retrieved)
        return EvaluationResult(key=self.key, score=hits / len(relevant),
                                value=f"{hits}/{len(relevant)}",
                                metadata={"relevant": len(relevant), "hits": hits})


def _ranked(sets):
    return [s for s in sets if s.get("ranked", True)]


def _ranking(rset) -> List[str]:
    """A set's item ids in rank order, each once (its first, best rank).

    Chunks of one document can share its id; counted at every rank they would
    add the document's gain again and push nDCG past 1.
    """
    seen, out = set(), []
    for item in rset.get("items") or []:
        item_id = str(item.get("id", ""))
        if item_id not in seen:
            seen.add(item_id)
            out.append(item_id)
    return out


def _ranked_ids(sets, depth: Optional[int] = None) -> List[str]:
    seen, out = set(), []
    for s in _ranked(sets):
        for item_id in _ranking(s)[:depth]:
            if item_id not in seen:
                seen.add(item_id)
                out.append(item_id)
    return out


class NDCGEvaluator(_RetrievalMetric):
    """nDCG@k of each ranked set, averaged over the sets.

    Uses the graded labels when given (gain 2**grade - 1), binary otherwise.
    """
    key = "ndcg_at_k"

    def __init__(self, k: int = 10, kind: Optional[str] = None, stage: Optional[str] = None,
                 key: Optional[str] = None, labels_key: Optional[str] = None):
        super().__init__(kind=kind, stage=stage, key=key, labels_key=labels_key)
        self.k = int(k)

    def _scored_ids(self, sets):
        return _ranked_ids(sets, self.k)

    def score(self, sets, labels):
        ranked = _ranked(sets)
        if not ranked:
            return self._skip("no ranked retrieval: order is not a ranking")
        ideal_gains = sorted((2 ** g - 1 for g in labels.values() if g > 0), reverse=True)
        if not ideal_gains:
            return self._skip("no item is labeled relevant; nDCG is undefined")
        idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal_gains[:self.k]))
        scores = []
        for s in ranked:
            ids = _ranking(s)[:self.k]
            dcg = sum((2 ** labels.get(i, 0.0) - 1) / math.log2(rank + 2)
                      for rank, i in enumerate(ids))
            scores.append(dcg / idcg)
        value = sum(scores) / len(scores)
        return EvaluationResult(key=self.key, score=value, value=round(value, 4),
                                metadata={"k": self.k, "rankings": len(scores),
                                          "per_ranking": scores})


class MRREvaluator(_RetrievalMetric):
    """Reciprocal rank of the first relevant item, averaged over ranked sets."""
    key = "mrr"

    def _scored_ids(self, sets):
        return _ranked_ids(sets)

    def score(self, sets, labels):
        ranked = _ranked(sets)
        if not ranked:
            return self._skip("no ranked retrieval: order is not a ranking")
        relevant = {k for k, v in labels.items() if v > 0}
        if not relevant:
            return self._skip("no item is labeled relevant; MRR is undefined")
        rr = []
        for s in ranked:
            ids = _ranking(s)
            first = next((n for n, i in enumerate(ids, 1) if i in relevant), None)
            rr.append(1.0 / first if first else 0.0)
        value = sum(rr) / len(rr)
        return EvaluationResult(key=self.key, score=value, value=round(value, 4),
                                metadata={"rankings": len(rr)})
