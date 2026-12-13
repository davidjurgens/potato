"""Answers an annotator locks in, and the saves that would change them.

A scheme with ``lock_after_answer: true`` shows a "Lock in answer" button
under it. Once the annotator presses it, the answer on that item cannot
change: the page makes the scheme read-only, and the server refuses any save
that would change it, from the page or from any other writer. Questions whose
``display_logic`` reads a locking scheme stay hidden until it is locked, so a
second phase is revealed only after the first answer is final.

The locks are kept per annotator and item on the user state
(``instance_id_to_answer_locks``), next to the presentation order and saved
with it.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

__all__ = ["locks_answer", "locked_schemes", "lock_scheme", "refusal",
           "has_stored_answer", "UNLOCKABLE_TYPES"]

#: Types whose answers are spans, links or events. Those are written by the
#: span routes (/api/spans, span_annotations), which a label lock does not
#: cover, so the config refuses lock_after_answer on them.
UNLOCKABLE_TYPES = frozenset({"span", "span_link", "coreference", "event_annotation",
                              "multi_document_event"})


def locks_answer(scheme: Optional[Dict[str, Any]]) -> bool:
    return isinstance(scheme, dict) and scheme.get("lock_after_answer") is True


def locked_schemes(user_state, instance_id: str) -> List[str]:
    getter = getattr(user_state, "get_answer_locks", None)
    if getter is None:
        return []
    try:
        return list(getter(str(instance_id)))
    except Exception:  # pragma: no cover - defensive, like presentation_order
        logger.exception("could not read answer locks")
        return []


def has_stored_answer(user_state, instance_id: str, schema_name: str) -> bool:
    """Whether the annotator has a stored label answer for the scheme on the item."""
    labels = user_state.get_label_annotations(instance_id) or {}
    return any(label.get_schema() == schema_name and value not in (None, "")
               for label, value in labels.items())


def lock_scheme(user_state, instance_id: str, schema_name: str) -> List[str]:
    """Lock the scheme on the item for this annotator; returns every scheme
    locked there now."""
    user_state.add_answer_lock(str(instance_id), schema_name)
    return locked_schemes(user_state, instance_id)


def _pre_annotation_refusal(user_state, instance_id, per_schema, cleared,
                            complete_set) -> Optional[str]:
    from potato.quality_control import get_quality_control_manager
    qc = get_quality_control_manager()
    if qc is None:
        return None
    getter = getattr(user_state, "get_user_id", None)
    username = getter() if callable(getter) else getattr(user_state, "user_id", None)
    return qc.pre_annotation_lock_refusal(username, instance_id, per_schema or {},
                                          list(cleared or ()), complete_set)


def _comparable(labels: Dict[str, Any]) -> Dict[str, str]:
    return {str(name): str(value) for name, value in (labels or {}).items()
            if value not in (None, "")}


def refusal(user_state, instance_id: str,
            per_schema: Dict[str, Dict[str, Any]],
            cleared: Iterable[str] = (),
            complete_set: bool = True) -> Optional[str]:
    """The refusal message for a save that would change a locked answer, or
    None.

    ``per_schema`` is ``{schema_name: {label_name: value}}`` as the save would
    store it. With *complete_set* the incoming labels replace the stored ones,
    so they must equal them; otherwise (the legacy one-input format) any
    incoming label that differs from the stored one is a change.
    """
    # pre_annotation.allow_modification: false -- a model's pre-filled answer
    # is locked the same way, against the pre-filled value rather than a
    # stored one. Every save path that checks answer locks checks this too.
    pre_filled = _pre_annotation_refusal(user_state, instance_id, per_schema,
                                         cleared, complete_set)
    if pre_filled:
        return pre_filled
    locked: Set[str] = set(locked_schemes(user_state, instance_id))
    if not locked:
        return None
    stored_by_schema: Dict[str, Dict[str, Any]] = {}
    for label, value in (user_state.get_label_annotations(instance_id) or {}).items():
        stored_by_schema.setdefault(label.get_schema(), {})[label.get_name()] = value
    touched = {name for name in per_schema if name in locked}
    touched |= {name for name in cleared if name in locked}
    for name in sorted(touched):
        stored = _comparable(stored_by_schema.get(name, {}))
        incoming = per_schema.get(name, {}) if isinstance(per_schema.get(name), dict) else {}
        if complete_set:
            changed = _comparable(incoming) != stored
        else:
            # The one-input format adds or clears one label at a time: a
            # value that differs is a change, and so is an empty value for a
            # label that is stored (it clears it).
            changed = any((str(k) in stored) if v in (None, "") else stored.get(str(k)) != str(v)
                          for k, v in incoming.items())
        if changed:
            logger.warning("Refused a save that changes the locked answer to '%s' on %s",
                           name, instance_id)
            return (f"The answer to '{name}' is locked on this item and cannot "
                    f"be changed.")
    return None
