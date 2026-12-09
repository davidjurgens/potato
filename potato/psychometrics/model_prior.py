"""
A calibrated prior for adaptive redundancy (AI assistance wave 2, idea 7).

Psychometrics routes labels where they reduce uncertainty most, but it starts
every item at the study-wide class prior. With ``model_prior``, each item
starts at the study's calibrated decision model's probabilities instead, so a
clear case can resolve after fewer people and a hard one draws more::

    psychometrics:
      enabled: true
      schema: sentiment
      model_prior:
        source: decision_assist
        floor_rate: 0.1
        min_annotators: 1

No machine label is ever accepted: people label every item, and the model
only changes how many people. Two rules keep it honest:

* **A disagreement is never overruled.** An item resolves with fewer than
  ``psychometrics.min_annotators_per_item`` labels (down to
  ``min_annotators``) only when every human label so far agrees with the
  model's top label. One disagreement and the item needs the usual number.
* **A random floor.** ``floor_rate`` of items (a salted hash of the item id)
  get no prior and the usual rule, so annotator ability and the model's error
  rate can still be estimated without the prior's influence.

The prior is used only for a scheme whose calibration passes the
``decision_assist`` gate; otherwise psychometrics runs as before.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional

logger = logging.getLogger(__name__)

DEFAULTS = {"source": "decision_assist", "floor_rate": 0.1, "min_annotators": 1}


def parse(raw: Dict[str, Any]) -> Dict[str, Any]:
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    try:
        out["floor_rate"] = min(1.0, max(0.0, float(out["floor_rate"])))
    except (TypeError, ValueError):
        logger.warning("psychometrics.model_prior.floor_rate %r is not a number; using 0.1",
                       raw.get("floor_rate"))
        out["floor_rate"] = 0.1
    try:
        out["min_annotators"] = max(1, int(out["min_annotators"]))
    except (TypeError, ValueError):
        out["min_annotators"] = 1
    return out


def in_floor(settings: Dict[str, Any], item_id: Any) -> bool:
    """Whether the item is in the random floor (no prior, the usual rule)."""
    from potato.assist_holdout import holdout_draw
    return holdout_draw("psychometrics-model-prior-floor", "", str(item_id)) < settings["floor_rate"]


def _assist(app_config: Dict[str, Any], schema: Optional[str]):
    from potato.ai.decision_assist import get_decision_assist
    try:
        assist = get_decision_assist(app_config)
    except Exception as exc:  # noqa: BLE001
        logger.info("model prior: no decision model: %s", exc)
        return None
    if assist is None or not schema or not assist.ready(schema):
        return None
    return assist


def priors(app_config: Dict[str, Any], settings: Optional[Dict[str, Any]], schema: Optional[str],
           item_ids: Iterable[Any], fetch: bool = True) -> Dict[Any, Dict[str, float]]:
    """``{item: {label: p}}`` for items outside the floor. With ``fetch``,
    items not yet asked about are asked in one batch; otherwise only cached
    answers are used and the rest are asked about in the background."""
    if not settings:
        return {}
    assist = _assist(app_config, schema)
    if assist is None:
        return {}
    from potato.ai.decision_assist import DecisionAssistError, answer_distribution
    scheme = assist.scheme(schema)
    wanted = [i for i in item_ids if not in_floor(settings, i)]
    out: Dict[Any, Dict[str, float]] = {}
    missing = []
    for iid in wanted:
        answers = assist.cached(str(iid), schema)
        if answers is None:
            missing.append(iid)
        else:
            out[iid] = answer_distribution(answers, scheme)
    if missing and fetch:
        try:
            batch = assist.predict_many([str(i) for i in missing], schema)
        except DecisionAssistError as exc:
            logger.info("model prior: %s", exc)
            batch = {}
        for iid in missing:
            if batch.get(str(iid)):
                out[iid] = answer_distribution(batch[str(iid)], scheme)
    elif missing:
        for iid in missing[:32]:
            assist.prefetch(str(iid), [schema])
    return out


def resolved(model, item_id: Any, threshold: float, min_annotators: int,
             settings: Optional[Dict[str, Any]]) -> bool:
    """Whether to stop spending labels on the item."""
    report = model.item_report(item_id)
    if report is None or report.prob < threshold:
        return False
    if report.n_annotators >= min_annotators:
        return True
    prior = model.item_prior(item_id) if settings else None
    if not prior or report.n_annotators < settings["min_annotators"]:
        return False
    top = max(prior, key=prior.get)
    return all(str(label) == str(top) for label in model.item_labels(item_id))
