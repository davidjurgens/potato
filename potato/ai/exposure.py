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
        data.ai_usage.append(event)
    return exposure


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
