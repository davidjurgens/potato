"""
Where each item sits in one annotator's own queue.

``/annotate``'s ``go_to`` action takes an index into the user's
``instance_id_ordering``, not into the project's item list. Any "Go to item"
link has to be built from that ordering: the global index lands on a
different item as soon as the user's order differs (random assignment,
partial assignment, a reclaimed item).
"""

from __future__ import annotations

from typing import Dict


def user_queue_positions(username: str, config: dict) -> Dict[str, int]:
    """``{instance_id: index}`` over the user's queue, or ``{}`` when the
    user has no queue, is not in the annotation phase, or the project
    disables jumping to an item.

    Outside the annotation phase ``go_to`` moves nothing: a coder who has
    finished their queue gets the completion page, so a "Go to item" link
    would lead there."""
    if not username or (config or {}).get("jumping_to_id_disabled"):
        return {}
    try:
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state(username)
        if state is None:
            return {}
        phase = state.get_phase()
        if str(getattr(phase, "value", phase)).lower() != "annotation":
            return {}
        ordering = list(getattr(state, "instance_id_ordering", None) or [])
    except Exception:  # noqa: BLE001 - no queue: no jump links
        return {}
    return {str(iid): index for index, iid in enumerate(ordering)}
