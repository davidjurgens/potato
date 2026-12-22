"""Whether a signed-in participant may read or write one item.

A route that takes an item id from the request (a path segment, a query
argument, a JSON field) and returns that item's content, or stores an answer
on it, asks :func:`item_refusal` before touching the item. Without it, any
participant can name an item outside their queue and read it, which breaks
blinding and held-out sets (GHSA-m7j5), or write to it and push it to its
annotator cap (GHSA-x2hq).

The rule:

* the participant has reached the items: past consent, instructions and any
  screening page, and not screened out;
* the item is assigned to them, or it is their current training question, or
  the request names a live collaborative session they are in that holds it;
* a write also needs the annotation phase, and neither a training question
  nor a live session counts.
"""

from __future__ import annotations

from typing import Optional, Tuple

from flask import jsonify

from potato.phase import UserPhase

#: Phases in which a participant has not reached any item yet.
BEFORE_ITEMS = (UserPhase.LOGIN, UserPhase.CONSENT, UserPhase.PRESTUDY,
                UserPhase.INSTRUCTIONS)


def _refuse(message: str, status: int):
    return jsonify({"status": "error", "error": message, "message": message}), status


def _current_training_id(user_state) -> Optional[str]:
    try:
        item = user_state.get_current_training_instance()
    except Exception:  # noqa: BLE001 - no training phase, no training item
        return None
    if item is None:
        return None
    try:
        return str(item.get_id())
    except Exception:  # noqa: BLE001
        return None


def excluded(user_state) -> bool:
    """Whether the study has sent this participant away: a screener's exit,
    a failed training phase, or a block by attention checks. One predicate,
    so a route cannot check one and miss the others (a participant who
    failed training could walk back into annotation with Previous)."""
    from potato.server_utils.phase_flow import screened_out
    if screened_out(user_state):
        return True
    training = getattr(user_state, "training_state", None)
    try:
        if training is not None and training.is_failed() is True:
            return True
    except Exception:  # noqa: BLE001 - a state without training
        pass
    try:
        from potato.quality_control import get_quality_control_manager
        qc = get_quality_control_manager()
        user_id = getattr(user_state, "user_id", None)
        if qc is not None and isinstance(user_id, str) and user_id \
                and qc.is_user_blocked(user_id) is True:
            return True
    except Exception:  # noqa: BLE001 - quality control off
        pass
    return False


def exclusion_message(user_state) -> str:
    """What an excluded participant is told: the quality-control block
    message when a block excluded them, which says why, and otherwise that
    they have left the study."""
    try:
        from potato.quality_control import get_quality_control_manager
        qc = get_quality_control_manager()
        user_id = getattr(user_state, "user_id", None)
        if qc is not None and isinstance(user_id, str) and user_id \
                and qc.is_user_blocked(user_id) is True:
            return qc.block_message(user_id)
    except Exception:  # noqa: BLE001 - quality control off
        pass
    return "You have left this study."


def participant_problem(user_state, *, write: bool = False
                        ) -> Optional[Tuple[str, int]]:
    """``None`` when this participant has reached the items, else
    ``(message, status)``. Needs no request, for code below the routes.

    The half of :func:`item_refusal` that is about the person, not the item:
    signed in, past consent, instructions and screening, and not screened
    out. A write also needs the annotation phase.
    """
    if user_state is None:
        return ("User state not found", 404)
    if excluded(user_state):
        return (exclusion_message(user_state), 403)
    phase = user_state.get_phase()
    if phase in BEFORE_ITEMS:
        return ("Not in the annotation phase", 403)
    if write and phase != UserPhase.ANNOTATION:
        return ("Not in the annotation phase", 403)
    return None


def participant_refusal(user_state, *, write: bool = False
                        ) -> Optional[Tuple[object, int]]:
    """:func:`participant_problem` as a response, for routes that act on
    something other than one named item (joining a room, a batch of items)."""
    problem = participant_problem(user_state, write=write)
    return None if problem is None else _refuse(*problem)


def item_refusal(user_state, instance_id, *, write: bool = False
                 ) -> Optional[Tuple[object, int]]:
    """``None`` when this participant may use the item, else a response to return."""
    problem = item_problem(user_state, instance_id, write=write)
    return None if problem is None else _refuse(*problem)


def item_problem(user_state, instance_id, *, write: bool = False
                 ) -> Optional[Tuple[str, int]]:
    """:func:`item_refusal` as ``(message, status)``. Needs no request."""
    if user_state is None:
        return ("User state not found", 404)
    if instance_id is None or str(instance_id) == "":
        return ("Missing instance_id", 400)
    instance_id = str(instance_id)

    problem = participant_problem(user_state, write=write)
    if problem is not None:
        return problem

    try:
        assigned = {str(i) for i in user_state.get_assigned_instance_ids()}
    except Exception:  # noqa: BLE001 - no assignment record, no access
        assigned = set()
    if instance_id in assigned:
        return None
    if not write and instance_id == _current_training_id(user_state):
        return None

    # A live session covers reads of its items. Not writes: a write through
    # a session goes to the team user via annotation_owner, and a route that
    # writes to the session user's own record (/submit_annotation) would
    # otherwise take any item the participant put in a session (GHSA-x2hq).
    if not write:
        from potato.collab.context import session_covers
        if session_covers(instance_id):
            return None
    return ("Instance not assigned to user", 403)


def refusal_for(username, instance_id, *, write: bool = False):
    """:func:`item_refusal` for a username, for code that holds no state."""
    from potato.user_state_management import get_user_state_manager
    try:
        state = get_user_state_manager().get_user_state(username)
    except Exception:  # noqa: BLE001 - no such user
        state = None
    return item_refusal(state, instance_id, write=write)


def queue_of(username) -> list:
    """The ids assigned to ``username``, in the order they are served."""
    from potato.user_state_management import get_user_state_manager
    try:
        state = get_user_state_manager().get_user_state(username)
        assigned = {str(i) for i in state.get_assigned_instance_ids()}
        ordering = [str(i) for i in (getattr(state, "instance_id_ordering", None) or [])]
    except Exception:  # noqa: BLE001 - no state, no items
        return []
    ordered = [i for i in ordering if i in assigned]
    return ordered + sorted(assigned - set(ordered))


def items_outside_queue(username, item_ids) -> list:
    """The ids in ``item_ids`` that are not in ``username``'s queue.

    For features that let a participant start something over items (a
    collab session, a room): the items go on every member's page, so a
    participant who is not an admin may use only their own items.
    """
    from potato.user_state_management import get_user_state_manager
    try:
        state = get_user_state_manager().get_user_state(username)
        assigned = {str(i) for i in state.get_assigned_instance_ids()}
    except Exception:  # noqa: BLE001 - no state, no items
        assigned = set()
    return [str(i) for i in item_ids if str(i) not in assigned]
