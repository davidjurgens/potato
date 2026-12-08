"""
A randomized no-assistance comparison group for AI-assisted studies.

Every assistance surface Potato has -- hints, option highlights,
pre-annotations, visual AI, the inline judge, critique, chat -- shows the
annotator a model's view before they answer, and an answer given after a
suggestion is pulled toward it. Whether it was pulled, and how far, can only be
measured against answers given without one, by the same kind of annotator on
the same kind of item.

`ai_support.holdout.fraction` withholds every surface from a random share of
(annotator, item) pairs. The draw is a salted hash, so it is the same on every
request and after a restart, and it is per pair rather than per item: each
item gets some assisted and some unassisted annotators, so the two groups can
be compared item by item. The comparison is by assignment, not by whether an
annotator chose to open a hint, which would confound the suggestion with the
people who ask for one.

Attention checks and gold standards are in the group too: they test the
annotator's own judgement, and an answer given beside a hint tests the hint.
They must look like every other item, so they are withheld in exactly the
state a held-out pair is in, and a study that has checks but no comparison
group gets one of ``QC_FLOOR`` of its pairs: otherwise the only items without
a hint would be the checks.

The labeling engine already does this for its own calibration requests;
`assist_withheld` is the union of the two, and it is what the assistance
routes and the page renderer consult.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, Optional, Tuple


#: The share of (annotator, item) pairs held out when a study has attention
#: checks or gold items and sets no hold-out of its own: enough that a missing
#: hint does not point at a check.
QC_FLOOR = 0.1


def quality_control_configured(config: Dict[str, Any]) -> bool:
    config = config or {}
    return any(isinstance(config.get(k), dict) and config[k].get("enabled")
               for k in ("attention_checks", "gold_standards"))


def qc_floor_applies(config: Dict[str, Any]) -> bool:
    block = ((config or {}).get("ai_support") or {}).get("holdout") or {}
    return "fraction" not in block and quality_control_configured(config)


def announce_qc_floor(config: Dict[str, Any]) -> bool:
    """Log, once at startup, that the floor is in use: it changes a study that
    never asked for a comparison group."""
    if not qc_floor_applies(config):
        return False
    import logging
    logging.getLogger(__name__).info(
        "ai_support.holdout.fraction unset; using %s so quality-control items are "
        "not the only unassisted items; set fraction: 0 to turn this off", QC_FLOOR)
    return True


def holdout_settings(config: Dict[str, Any]) -> Tuple[float, str]:
    """(fraction, salt) from ``ai_support.holdout``. Unset, the fraction is 0,
    or ``QC_FLOOR`` in a study with quality-control items."""
    block = ((config or {}).get("ai_support") or {}).get("holdout") or {}
    try:
        fraction = float(block.get("fraction", 0) or 0)
    except (TypeError, ValueError):
        fraction = 0.0
    fraction = max(0.0, min(1.0, fraction))
    if fraction == 0 and qc_floor_applies(config):
        fraction = QC_FLOOR
    return fraction, str(block.get("salt", "") or "")


def holdout_draw(salt: str, user_id: str, instance_id: str) -> float:
    """A deterministic number in [0, 1) for this annotator and item."""
    digest = hashlib.blake2b(f"{salt}:{user_id}:{instance_id}".encode("utf-8"),
                             digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2 ** 64


def is_held_out(config: Dict[str, Any], user_id: Optional[str],
                instance_id: Optional[str]) -> bool:
    """Whether this annotator gets no AI assistance on this item: a pair in
    the comparison group, or a quality-control item (always)."""
    if not user_id or instance_id is None:
        return False
    if is_quality_control_item(instance_id):
        return True
    fraction, salt = holdout_settings(config)
    if fraction <= 0:
        return False
    return holdout_draw(salt, str(user_id), str(instance_id)) < fraction


def is_quality_control_item(instance_id: Optional[str]) -> bool:
    """An attention check or gold standard: it tests the annotator."""
    if instance_id is None:
        return False
    from potato.labeling_engine.integration.hooks import is_quality_control_item as qc
    return qc(str(instance_id))


def assist_withheld(config: Dict[str, Any], user_id: Optional[str],
                    instance_id: Optional[str]) -> bool:
    """Held out by the study's comparison group (quality-control items
    included), or blind for the engine."""
    if is_held_out(config, user_id, instance_id):
        return True
    if (config or {}).get("labeling_engine", {}).get("enabled"):
        from potato.labeling_engine.integration.hooks import is_blind
        return bool(is_blind(user_id, instance_id))
    return False


def strip_holdout_fields(config: Dict[str, Any], record: Any, user_id: Optional[str],
                         instance_id: Optional[str]) -> Any:
    """``record`` without its pre-annotation field for a held-out pair.

    The page renders pre-annotations server-side, but the item record also
    reaches the browser (the instance-data routes, the page's item JSON), and a
    prediction left in it could be read off the page source. Model training's
    write-back can publish to its own ``writeback.field``, which the page reads
    when no ``pre_annotation`` block is enabled, so that field goes too.
    """
    if not isinstance(record, dict) or not is_held_out(config, user_id, instance_id):
        return record
    block = (config or {}).get("pre_annotation") or {}
    fields = {str(block.get("field") or "predictions") if isinstance(block, dict) else "predictions"}
    from potato.quality_control import writeback_prelabel_settings
    writeback = writeback_prelabel_settings(config or {})
    if writeback:
        fields.add(str(writeback.get("field") or "predictions"))
    if not fields.intersection(record):
        return record
    return {k: v for k, v in record.items() if k not in fields}
