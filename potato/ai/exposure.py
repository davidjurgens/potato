"""
Recording what assistance an annotator was shown (rule R5 of
plans/ai-assistance-ideas.md).

Every server-side assistance feature calls ``log_exposure`` when it shows
something: what it showed, whether that was before or after the annotator's
first answer, which arm of the study's assistance experiment the pair is in,
and the model version and calibration behind it. The record goes on the
item's AI usage list (``AIUsageEvent.exposure``), beside the page's own
suggestion requests, so the export and the analyses read one list.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, Optional

SURFACES = ("second_look", "option_sets", "suggestion", "option_highlighting",
            "keywords", "rationales", "chat", "critique", "pre_annotation",
            "rationale_check", "where_to_look", "code_fit", "candidate_ranking",
            "trace_locator", "region_label", "span_snapping", "segment_proposals",
            "segment_label_sets")
TIMINGS = ("before_answer", "after_answer")

#: Records kept per item and surface. The behavioural record is rewritten in
#: full into user_state.json on every save, and a surface the page can call
#: repeatedly (candidate ranking, span snapping) would otherwise grow it
#: without bound. Later showings are still answered; they are not recorded.
MAX_EXPOSURES_PER_SURFACE = 50


def log_exposure(user_state, instance_id: str, schema: str, surface: str, timing: str,
                 shown: Iterable[Any] = (), arm: Optional[str] = None,
                 model: Optional[str] = None, calibration: Optional[str] = None,
                 **extra: Any) -> Dict[str, Any]:
    """Append an exposure record for ``instance_id`` and return it."""
    from potato.interaction_tracking import (AIUsageEvent, get_or_create_behavioral_data,
                                             normalize_instance_id)
    if surface not in SURFACES:
        raise ValueError(f"unknown assistance surface {surface!r}")
    if timing not in TIMINGS:
        raise ValueError(f"timing must be one of {TIMINGS}")
    exposure: Dict[str, Any] = {"surface": surface, "timing": timing, "arm": arm,
                                "model": model, "calibration": calibration}
    exposure.update({k: v for k, v in extra.items() if v is not None})
    now = time.time()
    event = AIUsageEvent(request_timestamp=now, schema_name=schema,
                         suggestions_shown=[str(v) for v in shown],
                         response_timestamp=now, exposure=exposure)
    data = get_or_create_behavioral_data(user_state.instance_id_to_behavioral_data,
                                         normalize_instance_id(instance_id))
    if hasattr(data, "ai_usage"):
        kept = sum(1 for e in data.ai_usage
                   if (getattr(e, "exposure", None) or {}).get("surface") == surface)
        if kept < MAX_EXPOSURES_PER_SURFACE:
            data.ai_usage.append(event)
    return exposure


def annotator_view(behavioral: Dict[str, Any]) -> Dict[str, Any]:
    """A serialized behavioural record without its exposure records.

    Exposure records hold what the model thought (its distribution, the
    probability behind a check that showed nothing, the placebo flag, the
    arm). They are for the study's analyses; the annotator's own copy must
    not carry them, or an annotator reads the model's answer before or
    instead of the assistance the study chose to show.
    """
    out = dict(behavioral)
    usage = out.get("ai_usage")
    if isinstance(usage, list):
        out["ai_usage"] = [e for e in usage
                           if not (isinstance(e, dict) and e.get("exposure"))]
    return out


def exposures(user_state, instance_id: str, surface: Optional[str] = None):
    """The exposure records for an item, oldest first."""
    from potato.interaction_tracking import normalize_instance_id
    data = user_state.instance_id_to_behavioral_data.get(normalize_instance_id(instance_id))
    out = []
    for event in getattr(data, "ai_usage", None) or []:
        record = event.exposure if hasattr(event, "exposure") else (event or {}).get("exposure")
        if record and (surface is None or record.get("surface") == surface):
            out.append(record)
    return out
