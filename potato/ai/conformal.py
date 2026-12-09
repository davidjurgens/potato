"""
Conformal option sets (AI assistance wave 1, idea 3).

Instead of dimming all but a fixed top-k of options, outline a *set* of
options that holds the right answer with a stated probability. The set is
small on items the model finds easy and larger on hard ones, and when it
would be every option nothing is outlined.

**Split conformal prediction** (Angelopoulos and Bates, "A gentle
introduction to conformal prediction", arXiv:2107.07511). Fit on n labelled
items the model was not shown the answer to (here: the study's unassisted
answers):

* score each item with the label people gave: LAC ``1 - p(label)``, or APS
  (the probability mass of every option at least as likely as the label);
* ``qhat`` is the ``ceil((n + 1)(1 - alpha)) / n`` quantile of those scores;
* an item's set is every option whose score is at most ``qhat``.

For a new item exchangeable with the fitted ones, the set holds the label with
probability at least ``1 - alpha`` (marginally, over items). Coverage holds
only while new items look like the fitted ones, so ``coverage_monitor``
watches it on unassisted answers with the anytime-valid confidence sequence
the labeling engine's drift audit uses, and the sets switch off when its
upper end falls below the target.

The labels are people's answers, not gold: the guarantee is about matching
the study's own annotators, which is what the outline claims.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

SCORES = ("lac", "aps")


def score(probs: Dict[str, float], label: str, method: str = "lac") -> float:
    """The nonconformity of ``label`` under ``probs`` (higher: less typical)."""
    p = float(probs.get(label, 0.0))
    if method == "lac":
        return 1.0 - p
    if method == "aps":
        return sum(float(v) for v in probs.values() if float(v) >= p)
    raise ValueError(f"score must be one of {', '.join(SCORES)}")


def fit_threshold(scores: Sequence[float], coverage: float) -> Optional[float]:
    """``qhat`` for the target ``coverage``; None when there are too few
    scores for that coverage (n must be at least 1/(1 - coverage) - 1)."""
    n = len(scores)
    if n == 0:
        return None
    rank = math.ceil((n + 1) * coverage)
    if rank > n:
        return None
    return sorted(float(s) for s in scores)[rank - 1]


def predict_set(probs: Dict[str, float], qhat: float, method: str = "lac") -> List[str]:
    """Options whose score is at most ``qhat``, most likely first, and never
    empty: an item whose top option scores above ``qhat`` gets that option
    alone (an empty outline would say "none of these"). That only adds
    coverage."""
    ranked = sorted(probs, key=lambda k: -float(probs[k]))
    chosen = [o for o in ranked if score(probs, o, method) <= qhat + 1e-12]
    return chosen or ranked[:1]


def fit(pairs: Sequence[Tuple[Dict[str, float], str]], coverage: float,
        method: str = "lac") -> Dict[str, object]:
    """``{qhat, n, coverage, method, empirical_coverage, mean_size}`` from
    (distribution, label) pairs; ``qhat`` is None with too few pairs."""
    scores = [score(p, label, method) for p, label in pairs if label in p]
    qhat = fit_threshold(scores, coverage)
    result: Dict[str, object] = {"qhat": qhat, "n": len(scores), "coverage": coverage,
                                 "method": method}
    if qhat is not None and pairs:
        sets = [(predict_set(p, qhat, method), label) for p, label in pairs]
        result["empirical_coverage"] = round(sum(label in s for s, label in sets) / len(sets), 4)
        result["mean_size"] = round(sum(len(s) for s, _ in sets) / len(sets), 3)
    return result


def coverage_monitor(hits: Sequence[int], coverage: float, alpha: float = 0.05
                     ) -> Dict[str, object]:
    """Whether new sets still cover: ``hits`` are 1 when the set held the
    annotator's unassisted answer. ``ok`` turns False once the anytime-valid
    upper bound on coverage falls below the target."""
    if not hits:
        return {"n": 0, "ok": True, "interval": [0.0, 1.0]}
    from potato.labeling_engine.audit.drift import confidence_sequence
    sequence = confidence_sequence([int(h) for h in hits], alpha)
    low, high = sequence[-1]
    return {"n": len(hits), "rate": round(sum(hits) / len(hits), 4),
            "interval": [round(low, 4), round(high, 4)], "ok": high >= coverage}
