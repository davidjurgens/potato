"""
Reviewing model output: worst-first, and the items the model said nothing about.

The mature annotation pipeline practitioners describe is not "label everything
by hand" -- it is model pre-labels, then human QC. Potato had every part of
that and not the workflow: ``ai_prelabel`` writes predictions,
``active_learning_manager`` ranks by uncertainty, ``potato/curation`` slices
the data, and adjudication compares human to human. Nothing compared human to
*model*.

Two ideas from the same practitioner recipe, and the second is the one tools
get wrong:

**Sort by confidence and check the worst.** Cheap, and it finds the errors the
model already suspects. :class:`ReviewQueue` does this, and the
``model_review`` assignment strategy serves it.

**Sample the items the model predicted nothing on.** A wrong box is visible in
a review UI -- it is right there, wrong. A *missing* box is invisible: the
reviewer sees an empty image and moves on. So false negatives never surface
from confidence-ordered review at all, because an item with no prediction has
no confidence to be low. They only surface if you go looking for them, which
is what :func:`empty_prediction_ids` is for.

That asymmetry is also why recall is computable at all here. Precision comes
free from reviewing predictions; recall needs someone to have looked at the
items with none.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Verdicts a reviewer can give a prelabel. Stored distinctly from a fresh
#: annotation: "the model was right" and "a human independently chose this"
#: are different facts, and conflating them makes model precision
#: unmeasurable.
VERDICTS = ("accept", "correct", "reject")

#: Default share of the confidence-ordered queue to review. The recipe is
#: "check the worst 10-20%".
DEFAULT_WORST_FRACTION = 0.2

#: Keys a prediction payload has used for its confidence.
CONFIDENCE_KEYS = ("confidence", "score", "probability", "prob")


def prediction_field(config: Dict[str, Any]) -> str:
    """The item field prelabels are read from, as the annotation page reads it.

    ``model_training.writeback.field`` when write-back publishes prelabels and
    no ``pre_annotation`` block is enabled, otherwise ``pre_annotation.field``.
    The review queue, the catalog and assignment each read
    ``pre_annotation.field`` alone, so with a write-back ``field`` other than
    ``predictions`` they looked in an empty field while annotators saw
    prelabels.
    """
    pre = config.get("pre_annotation") or {}
    if not isinstance(pre, dict):
        pre = {}
    if not pre.get("enabled", False):
        from potato.quality_control import writeback_prelabel_settings
        writeback = writeback_prelabel_settings(config)
        if writeback:
            return str(writeback.get("field") or "predictions")
    return str(pre.get("field") or "predictions")


# ------------------------------------------------------------- reading them


@dataclass
class PredictionSummary:
    """What the model said about one item, across every prelabelled scheme."""

    instance_id: str
    n_predictions: int = 0
    #: Lowest confidence over this item's predictions, or None when the
    #: predictions carry no confidence at all.
    min_confidence: Optional[float] = None
    mean_confidence: Optional[float] = None
    #: Highest acquisition score over this item's predictions, or None. A
    #: trainer's ``acquisition`` parameter writes it (margin, entropy, BALD,
    #: core-set); higher means more worth a person's time.
    max_acquisition: Optional[float] = None
    schemes: List[str] = field(default_factory=list)
    #: Schemes with a prediction key at all, an empty answer included.
    present: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        """The model predicted nothing here. The false-negative pool."""
        return self.n_predictions == 0

    def to_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "n_predictions": self.n_predictions,
            "min_confidence": self.min_confidence,
            "mean_confidence": self.mean_confidence,
            "max_acquisition": self.max_acquisition,
            "schemes": list(self.schemes),
            "empty": self.empty,
        }


def _confidence_value(value: Any) -> Optional[float]:
    """A confidence as a finite float, or None.

    NaN is missing, not a score: pandas and ``json.dumps`` both write it, and
    it compares false with everything, so one NaN scrambles a sort. A
    numeric string ("0.05", from a CSV) is a score.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _confidences(payload: Any) -> List[float]:
    """Every confidence in one scheme's prediction payload."""
    found: List[float] = []

    def visit(node):
        if isinstance(node, dict):
            for key in CONFIDENCE_KEYS:
                value = _confidence_value(node.get(key))
                if value is not None:
                    found.append(value)
                    break
            for value in node.values():
                if isinstance(value, (list, dict)):
                    visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(payload)
    return found


def _acquisitions(payload: Any) -> List[float]:
    """Every ``acquisition`` score in one scheme's prediction payload: on the
    payload itself, or on the entries of a list payload."""
    entries = payload if isinstance(payload, list) else [payload]
    found = []
    for entry in entries:
        if isinstance(entry, dict):
            value = _confidence_value(entry.get("acquisition"))
            if value is not None:
                found.append(value)
    return found


def _count_predictions(payload: Any) -> int:
    """
    How many things the model asserted for one scheme.

    A list is a count of objects (boxes, spans). A bare label is one
    assertion. An empty list is a real, load-bearing answer -- "the model
    looked and found nothing" -- and is exactly what makes this item part of
    the false-negative pool, so it counts as zero rather than being skipped.
    """
    if payload is None or payload == "":
        return 0
    if isinstance(payload, str):
        # Blob schemas store their objects as a JSON string.
        stripped = payload.strip()
        if stripped.startswith(("[", "{")):
            try:
                return _count_predictions(json.loads(stripped))
            except ValueError:
                return 1
        return 1
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        return len(payload) and 1 or 0
    return 1


def summarize_predictions(instance_id: str, item_data: Dict[str, Any],
                          field_name: str = "predictions",
                          schema_names: Optional[Iterable[str]] = None
                          ) -> PredictionSummary:
    """
    Read one item's prelabels into a :class:`PredictionSummary`.

    ``schema_names`` restricts the reading to schemes the project actually
    configured; without it a stray key under ``predictions`` would count as a
    prediction and quietly keep an item out of the false-negative pool.
    """
    summary = PredictionSummary(instance_id=instance_id)
    predictions = (item_data or {}).get(field_name)
    if not isinstance(predictions, dict):
        return summary

    wanted = set(schema_names) if schema_names is not None else None
    confidences: List[float] = []
    acquisitions: List[float] = []
    for scheme, payload in predictions.items():
        if wanted is not None and scheme not in wanted:
            continue
        count = _count_predictions(payload)
        summary.present.append(str(scheme))
        summary.n_predictions += count
        if count:
            summary.schemes.append(str(scheme))
        confidences.extend(_confidences(payload))
        acquisitions.extend(_acquisitions(payload))

    if acquisitions:
        summary.max_acquisition = max(acquisitions)
    if confidences:
        summary.min_confidence = min(confidences)
        summary.mean_confidence = statistics.fmean(confidences)
    return summary


# ------------------------------------------------------------------- queues


def review_order(summaries: Sequence[PredictionSummary]) -> List[str]:
    """
    Prelabelled items, least confident first.

    Items whose predictions carry no confidence sort *after* the ones that do,
    rather than being treated as confidence 0 and jumping the queue. A model
    that does not report confidence is not a model that is unsure; assuming so
    would fill the worst-first queue with items nobody has a reason to doubt.

    Empty-prediction items are excluded entirely -- they have no confidence to
    rank and reviewing them is a different job, see
    :func:`empty_prediction_ids`.

    A prediction's ``acquisition`` score is not read here. It ranks what is
    worth labelling, not what is likely wrong: a core-set score puts the item
    farthest from the training data first however sure the model is about
    it. ``llm_confidence`` assignment orders by it.
    """
    ranked = [s for s in summaries if not s.empty]
    with_conf = [s for s in ranked if s.min_confidence is not None]
    without = [s for s in ranked if s.min_confidence is None]
    with_conf.sort(key=lambda s: (s.min_confidence, s.instance_id))
    without.sort(key=lambda s: s.instance_id)
    return [s.instance_id for s in with_conf] + [s.instance_id for s in without]


def worst_fraction(summaries: Sequence[PredictionSummary],
                   fraction: float = DEFAULT_WORST_FRACTION) -> List[str]:
    """The least-confident ``fraction`` of the queue, at least one item."""
    order = review_order(summaries)
    if not order:
        return []
    cutoff = max(1, int(round(len(order) * max(0.0, min(1.0, fraction)))))
    return order[:cutoff]


def empty_prediction_ids(summaries: Sequence[PredictionSummary]) -> List[str]:
    """
    Items the model predicted nothing on: the false-negative pool.

    Reviewing these is the only way recall is measurable. A confidence-ordered
    queue can never surface them, because an item with no prediction has no
    confidence to be low -- which is precisely why missing detections are the
    failure class that survives review.
    """
    return sorted(s.instance_id for s in summaries if s.empty)


# ----------------------------------------------------------------- verdicts


@dataclass
class ReviewVerdict:
    """One reviewer's judgement of one item's prelabels."""

    instance_id: str
    reviewer: str
    verdict: str
    schema_name: str = ""
    #: Set when the reviewer changed something, so a correction can be told
    #: apart from a rejection in the metrics.
    note: str = ""
    timestamp: Optional[float] = None
    #: Whether the item showed a prelabel when the verdict was given. A
    #: reject takes the prelabel down, so reading the item afterwards would
    #: count the reject as a label the model missed. None for verdicts stored
    #: before this was recorded.
    had_prelabel: Optional[bool] = None

    def to_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "reviewer": self.reviewer,
            "verdict": self.verdict,
            "schema_name": self.schema_name,
            "note": self.note,
            "timestamp": self.timestamp,
            "had_prelabel": self.had_prelabel,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReviewVerdict":
        return cls(
            instance_id=str(data.get("instance_id", "")),
            reviewer=str(data.get("reviewer", "")),
            verdict=str(data.get("verdict", "")),
            schema_name=str(data.get("schema_name", "")),
            note=str(data.get("note", "")),
            timestamp=data.get("timestamp"),
            had_prelabel=data.get("had_prelabel"),
        )


def review_metrics(verdicts: Sequence[ReviewVerdict],
                   reviewed_empty_ids: Sequence[str] = (),
                   found_in_empty_ids: Sequence[str] = (),
                   n_empty_total: Optional[int] = None,
                   n_prelabelled_total: Optional[int] = None) -> Dict[str, Any]:
    """
    Model precision, recall and human agreement, from review verdicts.

    Args:
        verdicts: One per reviewed prelabelled item.
        reviewed_empty_ids: Items with NO prediction that a human actually
            opened. This is the recall denominator, and it has to be the
            reviewed set rather than every empty item -- an item nobody looked
            at tells you nothing about whether the model missed something in
            it.
        found_in_empty_ids: Of those, the ones where the human found something
            the model had not. Each is a confirmed false negative.
        n_empty_total: How many items have no prediction at all. The sampled
            miss rate is scaled to this pool: one miss in 2 sampled out of
            1000 is about 500 misses, not 1.
        n_prelabelled_total: How many items have a prediction, to scale the
            reviewed hits the same way.

    Returns precision always, and recall only when the empty pool was
    sampled: ``recall: None`` with a stated reason beats a number computed
    from a denominator nobody checked.
    """
    latest: Dict[Tuple[str, str, str], ReviewVerdict] = {}
    for verdict in verdicts:
        # Last verdict per (item, scheme, reviewer) wins: a reviewer who
        # changes their mind should not be counted twice. Keyed without the
        # reviewer, a second reviewer's verdict replaced the first one's.
        latest[(verdict.instance_id, verdict.schema_name, verdict.reviewer)] = verdict

    counts = {name: 0 for name in VERDICTS}
    for verdict in latest.values():
        if verdict.verdict in counts:
            counts[verdict.verdict] += 1

    reviewed = sum(counts.values())
    # A corrected prelabel was partly wrong; counting it as a true positive
    # would let a model that is always nearly-right score a perfect
    # precision.
    true_positives = counts["accept"]
    precision = (true_positives / reviewed) if reviewed else None

    n_sampled = len(set(reviewed_empty_ids))
    n_missed = len(set(found_in_empty_ids) & set(reviewed_empty_ids))
    recall = None
    recall_note = ("The empty-prediction pool was not reviewed, so there is no "
                   "evidence about what the model missed and recall cannot be "
                   "computed. Sample it from the empty-prediction slice.")
    if n_sampled:
        # Of everything there is to find, what share had the model found?
        # Each side is a sample, so each is scaled to its own pool before
        # they are compared: the reviewed prelabelled items stand for every
        # prelabelled item, the reviewed empty items for every empty one.
        found = true_positives + counts["correct"]
        if n_empty_total and n_prelabelled_total and reviewed:
            est_found = found / reviewed * n_prelabelled_total
            est_missed = n_missed / n_sampled * n_empty_total
            scale_note = (f" Scaled to {n_prelabelled_total} prelabelled and "
                          f"{n_empty_total} empty item(s).")
        else:
            est_found, est_missed = found, n_missed
            scale_note = " Not scaled: pool sizes were not given."
        denominator = est_found + est_missed
        recall = est_found / denominator if denominator else None
        recall_note = (f"Estimated over {n_sampled} sampled item(s) with no "
                       f"prediction, {n_missed} of which turned out to contain "
                       f"something.{scale_note}")

    return {
        "n_reviewed": reviewed,
        "counts": counts,
        "precision": precision,
        "recall": recall,
        "recall_note": recall_note,
        "n_empty_reviewed": n_sampled,
        "n_false_negatives": n_missed,
        "agreement_rate": (counts["accept"] / reviewed) if reviewed else None,
    }


# ------------------------------------------------------------- persistence


_VERDICT_MIGRATION = None
_HAD_PRELABEL_MIGRATION = None


def _db(task_dir: str):
    from potato.persistence import Migration, get_db, register_migration

    global _VERDICT_MIGRATION
    if _VERDICT_MIGRATION is None:
        _VERDICT_MIGRATION = Migration(
            name="0001_model_review_verdicts",
            sql="""
            CREATE TABLE IF NOT EXISTS model_review_verdicts (
                project     TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                schema_name TEXT NOT NULL DEFAULT '',
                reviewer    TEXT NOT NULL,
                verdict     TEXT NOT NULL,
                note        TEXT NOT NULL DEFAULT '',
                updated_at  REAL NOT NULL,
                PRIMARY KEY (project, instance_id, schema_name, reviewer)
            );
            CREATE INDEX IF NOT EXISTS idx_review_project
                ON model_review_verdicts (project, updated_at DESC);
            """,
        )
    global _HAD_PRELABEL_MIGRATION
    if _HAD_PRELABEL_MIGRATION is None:
        _HAD_PRELABEL_MIGRATION = Migration(
            name="0002_model_review_had_prelabel",
            sql="ALTER TABLE model_review_verdicts ADD COLUMN had_prelabel INTEGER;",
        )
    register_migration(_VERDICT_MIGRATION)
    register_migration(_HAD_PRELABEL_MIGRATION)
    return get_db(task_dir)


def _shows_prelabel(config: Dict[str, Any], instance_id: str,
                    schema_name: str) -> Optional[bool]:
    """Whether the item has a prelabel for *schema_name* (any scheme when
    empty) right now, or None when the item cannot be read."""
    try:
        from potato.item_state_management import get_item_state_manager
        item = get_item_state_manager().find_item(instance_id)
    except Exception:
        return None
    if item is None:
        return None
    data = item.get_data() if hasattr(item, "get_data") else {}
    schemes = [schema_name] if schema_name else [
        s.get("name") for s in (config.get("annotation_schemes") or []) if s.get("name")]
    return not summarize_predictions(instance_id, data, prediction_field(config),
                                     schemes).empty


def record_verdict(config: Dict[str, Any], verdict: ReviewVerdict) -> None:
    """
    Store one review verdict, replacing this reviewer's earlier one.

    Kept in its own table rather than as an annotation. "The model was right"
    and "a human independently chose this label" are different facts, and
    storing the first as the second makes model precision unmeasurable --
    every accepted prelabel would look like human work.

    Raises:
        ValueError: On an unknown verdict. Silently storing a typo would make
            the precision denominator wrong in a way nothing surfaces.
    """
    import time

    if verdict.verdict not in VERDICTS:
        raise ValueError(
            f"Unknown verdict {verdict.verdict!r}; expected one of "
            f"{', '.join(VERDICTS)}")

    had_prelabel = verdict.had_prelabel
    if had_prelabel is None:
        had_prelabel = _shows_prelabel(config, verdict.instance_id,
                                       verdict.schema_name)
    conn = _db(config.get("task_dir", "."))
    conn.execute(
        """INSERT INTO model_review_verdicts
               (project, instance_id, schema_name, reviewer, verdict, note,
                updated_at, had_prelabel)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(project, instance_id, schema_name, reviewer)
           DO UPDATE SET verdict = excluded.verdict, note = excluded.note,
                         updated_at = excluded.updated_at,
                         -- Once a verdict saw a prelabel, it keeps that:
                         -- a reject takes the prelabel down, so the same
                         -- verdict sent again would otherwise read as one
                         -- on an empty item. A prelabel that appeared since
                         -- (a later run) does count.
                         had_prelabel = CASE
                             WHEN model_review_verdicts.had_prelabel IS NULL
                                 THEN excluded.had_prelabel
                             WHEN excluded.had_prelabel IS NULL
                                 THEN model_review_verdicts.had_prelabel
                             ELSE MAX(model_review_verdicts.had_prelabel,
                                      excluded.had_prelabel) END""",
        (config.get("annotation_task_name", "default"), verdict.instance_id,
         verdict.schema_name, verdict.reviewer, verdict.verdict, verdict.note,
         verdict.timestamp or time.time(),
         None if had_prelabel is None else int(had_prelabel)),
    )
    conn.commit()
    if verdict.verdict == "reject":
        try:
            from potato.training.writeback import withdraw_rejected
            withdraw_rejected(config, verdict.instance_id, verdict.schema_name)
        except Exception:  # noqa: BLE001 - the verdict is stored either way
            logger.debug("Could not withdraw the rejected prelabel",
                         exc_info=True)


def load_verdicts(config: Dict[str, Any]) -> List[ReviewVerdict]:
    """Every recorded verdict for this project, oldest first."""
    try:
        rows = _db(config.get("task_dir", ".")).execute(
            """SELECT instance_id, schema_name, reviewer, verdict, note,
                      updated_at, had_prelabel
               FROM model_review_verdicts WHERE project = ?
               ORDER BY updated_at ASC""",
            (config.get("annotation_task_name", "default"),),
        ).fetchall()
    except Exception:
        logger.debug("Could not read model-review verdicts", exc_info=True)
        return []

    return [ReviewVerdict(
        instance_id=row["instance_id"], schema_name=row["schema_name"],
        reviewer=row["reviewer"], verdict=row["verdict"], note=row["note"],
        timestamp=row["updated_at"],
        had_prelabel=None if row["had_prelabel"] is None else bool(row["had_prelabel"]))
        for row in rows]


def prelabel_provenance(config: Dict[str, Any], instance_ids: Sequence[str]
                        ) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Which training run wrote each prelabel, and how that run scored.

    ``{instance_id: {schema: {run_id, trainer, heldout_score,
    heldout_metric}}}`` for the ids that have a stored model-training
    prediction. Prelabels supplied with the data have no run and are left
    out. A run that retention has since deleted keeps its id, with
    ``trainer`` empty.
    """
    if not instance_ids:
        return {}
    try:
        from potato.training import store
        pairs = store.prediction_runs(config, instance_ids)
    except Exception:
        logger.debug("Could not read prediction provenance", exc_info=True)
        return {}

    runs: Dict[str, Any] = {}
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for (instance_id, schema_name), run_id in pairs.items():
        if run_id not in runs:
            runs[run_id] = store.load_run(config, run_id)
        run = runs[run_id]
        metrics = (run.metrics or {}) if run is not None else {}
        out.setdefault(instance_id, {})[schema_name] = {
            "run_id": run_id,
            "trainer": run.trainer if run is not None else "",
            "heldout_score": metrics.get("heldout_score"),
            "heldout_metric": metrics.get("heldout_metric", ""),
        }
    return out


def summarize_project(item_state_manager, config: Dict[str, Any],
                      usm=None) -> Dict[str, Any]:
    """
    The whole review picture: queue, false-negative pool, and the metrics.

    One entry point so the admin page and the API cannot disagree about what
    counts as reviewed.
    """
    field_name = prediction_field(config)
    schema_names = [s.get("name") for s in
                    (config.get("annotation_schemes") or []) if s.get("name")]

    summaries = []
    for instance_id, item in item_state_manager.iter_items():
        data = item.get_data() if hasattr(item, "get_data") else {}
        summaries.append(summarize_predictions(instance_id, data, field_name,
                                               schema_names))

    verdicts = load_verdicts(config)
    empty_ids = empty_prediction_ids(summaries)
    empty_set = set(empty_ids)
    # A verdict counts against the prelabel the reviewer saw. A reject takes
    # that prelabel down, so the item reads as empty afterwards; judged by
    # its current state, the reject became a label the model missed. Older
    # verdicts did not record what was shown: a reject on an item training
    # still has a stored prediction for was a reject of that prediction.
    stored = set()
    if any(v.had_prelabel is None and v.verdict == "reject" for v in verdicts):
        try:
            from potato.training import store
            stored = set(store.prediction_runs(config, empty_set))
        except Exception:
            logger.debug("Could not read stored predictions", exc_info=True)

    def saw_prelabel(v: ReviewVerdict) -> bool:
        if v.had_prelabel is not None:
            return v.had_prelabel
        if v.instance_id not in empty_set:
            return True
        return v.verdict == "reject" and any(
            iid == v.instance_id and (not v.schema_name or schema == v.schema_name)
            for iid, schema in stored)

    prelabelled = [v for v in verdicts if saw_prelabel(v)]
    on_empty = [v for v in verdicts if not saw_prelabel(v)]
    reviewed_empty = sorted({v.instance_id for v in on_empty} & empty_set)
    # A verdict on an item that showed NO prediction can only mean the
    # reviewer found something the model had not: there was nothing to accept.
    found_in_empty = sorted(v.instance_id for v in on_empty
                            if v.instance_id in empty_set
                            and v.verdict in ("correct", "reject"))

    metrics = review_metrics(prelabelled, reviewed_empty, found_in_empty,
                             n_empty_total=len(set(empty_ids)),
                             n_prelabelled_total=sum(1 for s in summaries if not s.empty))

    metrics["precision_note"] = (
        "Over every reviewed prelabel. Reviewers are served the least confident "
        "first, so this understates the model's precision; audit.schemes gives "
        "the estimate from the random sample.")
    try:
        settings = review_settings(config)
        sample = audit_sample(summaries, settings)
        audit = audit_report(item_state_manager, config, summaries, usm=usm)
        audit["sample"] = sample
        audit["settings"] = settings
        audit["verdicts"] = review_metrics(
            [v for v in prelabelled if v.instance_id in set(sample["prelabelled"])],
            sorted(set(reviewed_empty) & set(sample["empty"])),
            sorted(set(found_in_empty) & set(sample["empty"])),
            n_empty_total=len(set(empty_ids)),
            n_prelabelled_total=sum(1 for s in summaries if not s.empty))
        unserved = len(empty_ids) - len(sample["empty"])
        if unserved:
            # The strategy serves an item with no prediction only when it is
            # sampled; a study with few prelabels can otherwise never finish.
            audit["unserved_note"] = (
                f"{unserved} item(s) with no prediction are not in the sample, and the "
                "model_review strategy does not serve them. Raise model_review.empty_rate "
                "(1.0 serves all), or review them through the model-found-nothing slice.")
    except Exception as exc:
        logger.exception("model review: the audit could not be scored")
        audit = {"error": f"the audit could not be scored: {type(exc).__name__}"}
    try:
        disagreement: Any = disagreement_queue(item_state_manager, config, summaries, usm=usm)
    except Exception as exc:
        logger.exception("model review: the disagreement queue could not be built")
        disagreement = {"error": "the disagreement queue could not be built: "
                                 f"{type(exc).__name__}"}

    queue = review_order(summaries)
    try:
        order = serving_order(summaries, config)
    except Exception:
        logger.exception("model review: the serving order could not be built")
        order = queue
    return {
        "n_items": len(summaries),
        "n_prelabelled": sum(1 for s in summaries if not s.empty),
        "queue": queue,
        "serving_order": order,
        "provenance": prelabel_provenance(config, queue),
        "worst_first": worst_fraction(summaries),
        "empty_prediction_ids": empty_ids,
        "n_empty": len(empty_ids),
        "metrics": metrics,
        "audit": audit,
        "disagreement": disagreement,
    }


# ------------------------------------------------------------ the audit
#
# Worst-first review measures the model where it is least sure, so its
# accept rate understates precision, and it never opens an item the model
# said nothing about. The audit is a random sample of both pools, fixed by a
# seeded hash of each item's id, so every item's chance of being in it is
# known: the audit rate. People reviewing the sampled items, whatever queue
# served them, give an estimate of the model's accuracy on the whole project.

#: Families where an empty answer says "there is nothing here".
_NOTHING_IS_AN_ANSWER = ("geometry", "temporal", "span", "spatial", "multilabel")

#: ``model_review`` settings and their defaults.
REVIEW_DEFAULTS = {"audit_rate": 0.1, "empty_rate": 0.1, "audit_share": 0.25, "seed": 0}


def review_settings(config: Dict[str, Any]) -> Dict[str, Any]:
    """The settings, with the default for any that is missing, null or not a
    number: assignment reads them on every request, and a bad value must not
    stop annotators getting work (the config validator names it at boot)."""
    block = config.get("model_review") if isinstance(config.get("model_review"), dict) else {}
    out = dict(REVIEW_DEFAULTS)
    for key, default in REVIEW_DEFAULTS.items():
        value = block.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or (key != "seed" and not 0 <= value <= 1):
            logger.debug("model_review.%s = %r is not usable; using %r", key, value, default)
            continue
        out[key] = int(value) if key == "seed" else float(value)
    return out


def sample_fraction(instance_id: str, seed: Any, pool: str) -> float:
    """A number in [0, 1) fixed by the item, the seed and the pool. An item
    is in a pool's sample when it is under the pool's rate, so raising the
    rate keeps every item already sampled."""
    return _fraction(str(instance_id), str(seed), str(pool))


@functools.lru_cache(maxsize=262144)
def _fraction(instance_id: str, seed: str, pool: str) -> float:
    import hashlib
    digest = hashlib.sha256(f"{seed}\0{pool}\0{instance_id}".encode("utf-8")).digest()
    # 53 bits, so the result is exactly representable and always under 1:
    # a rate of 1.0 samples every item.
    return (int.from_bytes(digest[:8], "big") >> 11) / 2 ** 53


def audit_sample(summaries: Sequence[PredictionSummary],
                 settings: Dict[str, Any]) -> Dict[str, List[str]]:
    """``{"prelabelled": [...], "empty": [...]}``: the sampled items of each
    pool, in their random order."""
    out: Dict[str, List[Tuple[float, str]]] = {"prelabelled": [], "empty": []}
    rates = {"prelabelled": float(settings["audit_rate"]),
             "empty": float(settings["empty_rate"])}
    for s in summaries:
        pool = "empty" if s.empty else "prelabelled"
        u = sample_fraction(s.instance_id, settings["seed"], pool)
        if u < rates[pool]:
            out[pool].append((u, s.instance_id))
    return {pool: [iid for _u, iid in sorted(rows)] for pool, rows in out.items()}


def interleave(first: Sequence[str], mixed_in: Sequence[str], share: float) -> List[str]:
    """*first* with *mixed_in* spread through it at *share* of the positions
    (one in four at 0.25), and whatever is left of either at the end."""
    from collections import deque
    share = max(0.0, min(1.0, float(share)))
    a, b = deque(first), deque(mixed_in)
    out: List[str] = []
    k = 0
    while a or b:
        take_b = b and (not a or int((k + 1) * share) > int(k * share))
        out.append(b.popleft() if take_b else a.popleft())
        k += 1
    return out


def serving_order(summaries: Sequence[PredictionSummary],
                  config: Dict[str, Any]) -> List[str]:
    """What the ``model_review`` strategy serves: least confident first, with
    the audit's sampled items (from both pools) mixed in at ``audit_share``."""
    settings = review_settings(config)
    sample = audit_sample(summaries, settings)
    audited = set(sample["prelabelled"]) | set(sample["empty"])
    worst = [iid for iid in review_order(summaries) if iid not in audited]
    audit_order = interleave(sample["prelabelled"], sample["empty"],
                             len(sample["empty"]) / max(1, len(audited)))
    return interleave(worst, audit_order, float(settings["audit_share"]))


def wilson(k: float, n: float, z: float = 1.96) -> Optional[Tuple[float, float]]:
    """95% Wilson interval for k successes in n, or None when n is 0."""
    if n <= 0:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def _object_counts(fam, pred: Any, human: Any) -> Optional[Dict[str, int]]:
    """How a person's saved answer treated the model's objects: kept
    (matched, same label), relabelled (matched, other label), deleted (the
    model's, unmatched) and added (the person's, unmatched). None for a
    family without objects."""
    pred, human = list(pred or []), list(human or [])
    if fam.kind == "span":
        from potato.labeling_engine.families import span_key
        left = [span_key(h) for h in human]
        kept = 0
        for p in pred:
            key = span_key(p)
            if key in left:
                left.remove(key)
                kept += 1
        # A span the person kept with another label is a deletion and an
        # addition: spans match only exactly.
        return {"kept": kept, "relabelled": 0, "deleted": len(pred) - kept,
                "added": len(left)}
    if fam.kind not in ("geometry", "temporal"):
        return None
    from potato.server_utils.iaa.geometry import match_instances, temporal_similarity
    matches, un_pred, un_human = match_instances(
        pred, human, threshold=0.5,
        sim_fn=temporal_similarity if fam.kind == "temporal" else None)
    kept = sum(1 for i, j, _s in matches if pred[i].get("label") == human[j].get("label"))
    return {"kept": kept, "relabelled": len(matches) - kept, "deleted": len(un_pred),
            "added": len(un_human)}


def _prelabel(fam, data: Dict[str, Any], field_name: str, scheme: str) -> Any:
    blob = data.get(field_name)
    if isinstance(blob, str):
        try:
            blob = json.loads(blob)
        except ValueError:
            return None
    if not isinstance(blob, dict) or scheme not in blob:
        return None
    return fam.from_payload(blob[scheme]).value


def audit_report(item_state_manager, config: Dict[str, Any],
                 summaries: Sequence[PredictionSummary],
                 usm=None) -> Dict[str, Any]:
    """The model's accuracy on the audited items people answered, per scheme.

    Each item counts once (its people averaged). A prelabelled item counts
    as right when the person's saved answer agrees with the prelabel, by the
    labelling engine's test for the scheme; an empty one when the person
    found nothing either. The two pools are sampled at their own rates, so
    the project-wide accuracy weights each pool by its size for the scheme
    (the items with a prediction for it, and the items with none at all), and
    object counts are expanded from the answered sampled items to that size:
    an item nobody has answered yet stands neither for itself nor for others.
    """
    from potato.labeling_engine.families import SPAN_TYPES, family_for
    from potato.labeling_engine.schemes import SchemeSpec
    from potato.model_validation.report import _answer, _people
    settings = review_settings(config)
    sample = audit_sample(summaries, settings)
    pools = {iid: pool for pool, ids in sample.items() for iid in ids}
    sizes = {"prelabelled": sum(1 for s in summaries if not s.empty),
             "empty": sum(1 for s in summaries if s.empty)}
    n_empty = sizes["empty"]
    rates = {"prelabelled": float(settings["audit_rate"]),
             "empty": float(settings["empty_rate"])}
    out: Dict[str, Any] = {"rates": rates, "pool_sizes": sizes,
                           "n_sampled": {p: len(ids) for p, ids in sample.items()},
                           "schemes": {}}
    if not pools:
        return out
    if usm is None:
        from potato.user_state_management import get_user_state_manager
        usm = get_user_state_manager()
    schemes = [s for s in config.get("annotation_schemes") or [] if isinstance(s, dict)]
    from potato.server_utils.schemas.nothing_option import opt_in_nothing_names
    people = _people(usm, list(pools), [str(s.get("name")) for s in schemes
                                        if s.get("annotation_type") in SPAN_TYPES],
                     only_question=len(schemes) == 1,
                     nothing_schemes=opt_in_nothing_names(schemes))
    field_name = prediction_field(config)
    for raw in schemes:
        scheme = SchemeSpec.from_scheme(raw)
        fam = family_for(scheme)
        if fam.kind == "unsupported":
            continue
        right = {"prelabelled": [], "empty": []}
        names = ("kept", "relabelled", "deleted", "added")
        raw = {pool: dict.fromkeys(names, 0.0) for pool in right}
        has_objects = False
        # Who this scheme's figures stand for: the items with a prediction
        # for it, and, where "nothing" is an answer, the items with none.
        population = {"prelabelled": sum(1 for x in summaries
                                         if not x.empty and scheme.name in x.present),
                      "empty": n_empty if fam.kind in _NOTHING_IS_AN_ANSWER else 0}
        for iid, pool in pools.items():
            answers = [v for v in (_answer(fam, scheme, g)
                                   for g in (people.get(iid) or {}).values()) if v is not None]
            if not answers:
                continue
            item = item_state_manager.get_item(iid)
            data = item.get_data() if item is not None and hasattr(item, "get_data") else {}
            pred = _prelabel(fam, data or {}, field_name, scheme.name)
            # No prediction is "the model found nothing" only where nothing is
            # an answer (boxes, segments, spans, label sets). A question that
            # always has a label was not answered by the model: not scored,
            # as an item prelabelled for another scheme is not.
            if pred is None and (pool == "prelabelled" or fam.kind not in _NOTHING_IS_AN_ANSWER):
                continue
            scores = []
            for human in answers:
                if pred is None:
                    scores.append(1.0 if not human else 0.0)
                else:
                    scores.append(1.0 if fam.correct(pred, human) else 0.0)
                counts = _object_counts(fam, pred, human)
                if counts is not None:
                    has_objects = True
                    for k, v in counts.items():
                        raw[pool][k] += v / len(answers)
            right[pool].append(sum(scores) / len(scores))
        if not right["prelabelled"] and not right["empty"]:
            continue
        entry: Dict[str, Any] = {"family": fam.kind}
        acc = {}
        for pool, xs in right.items():
            n = len(xs)
            acc[pool] = sum(xs) / n if n else None
            entry[pool] = {"n_answered": n, "accuracy": acc[pool],
                           "interval": wilson(sum(xs), n)}
            entry[pool]["population"] = population[pool]
        known = [p for p in acc if acc[p] is not None and population[p]]
        if known:
            total = sum(population[p] for p in known)
            entry["accuracy"] = sum(acc[p] * population[p] for p in known) / total
            entry["accuracy_covers"] = known
        if has_objects:
            objects = {x: sum(raw[p][x] * population[p] / len(right[p])
                              for p in right if right[p]) for x in names}
            k, rl, d, a = (objects[x] for x in names)
            entry["objects"] = {
                "estimated_counts": {x: round(v, 1) for x, v in objects.items()},
                "precision": k / (k + rl + d) if k + rl + d else None,
                "recall": k / (k + rl + a) if k + rl + a else None}
        out["schemes"][scheme.name] = entry
    return out


def disagreement_queue(item_state_manager, config: Dict[str, Any],
                       summaries: Sequence[PredictionSummary],
                       usm=None) -> List[Dict[str, Any]]:
    """Prelabelled items where a person's saved answer disagrees with the
    prelabel, or two people disagree with each other: the items worth a
    second look or an adjudicator. Most disagreement first."""
    from potato.labeling_engine.families import SPAN_TYPES, family_for
    from potato.labeling_engine.schemes import SchemeSpec
    from potato.model_validation.report import _answer, _people
    ids = [s.instance_id for s in summaries if not s.empty]
    if not ids:
        return []
    if usm is None:
        from potato.user_state_management import get_user_state_manager
        usm = get_user_state_manager()
    schemes = [s for s in config.get("annotation_schemes") or [] if isinstance(s, dict)]
    from potato.server_utils.schemas.nothing_option import opt_in_nothing_names
    people = _people(usm, ids, [str(s.get("name")) for s in schemes
                                if s.get("annotation_type") in SPAN_TYPES],
                     only_question=len(schemes) == 1,
                     nothing_schemes=opt_in_nothing_names(schemes))
    field_name = prediction_field(config)
    out = []
    for raw in schemes:
        scheme = SchemeSpec.from_scheme(raw)
        fam = family_for(scheme)
        if fam.kind == "unsupported":
            continue
        for iid in ids:
            answers = {u: v for u, v in ((u, _answer(fam, scheme, g))
                                         for u, g in (people.get(iid) or {}).items())
                       if v is not None}
            if not answers:
                continue
            item = item_state_manager.get_item(iid)
            data = item.get_data() if item is not None and hasattr(item, "get_data") else {}
            pred = _prelabel(fam, data or {}, field_name, scheme.name)
            if pred is None:
                continue
            against = sorted(u for u, v in answers.items() if not fam.correct(pred, v))
            vals = list(answers.values())
            split = any(not fam.correct(vals[i], vals[j])
                        for i in range(len(vals)) for j in range(i + 1, len(vals)))
            if against or split:
                out.append({"instance_id": iid, "scheme": scheme.name,
                            "n_people": len(answers), "disagree_with_model": against,
                            "people_disagree": split})
    out.sort(key=lambda r: (-len(r["disagree_with_model"]) - r["people_disagree"],
                            r["instance_id"], r["scheme"]))
    return out
