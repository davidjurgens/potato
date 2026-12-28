"""Annotators who go back to annotating after they finished.

Every move that takes an annotator from the end page or a post-study page
back to an earlier phase calls :func:`record_reentry` before the phase
changes: ``rework.reopen`` (rework, and items added later), a calibration
recall, lifting a block, and back navigation out of the post-study pages.

Each post-study page is recorded as the annotator leaves it
(:func:`note_poststudy_page_left`). For someone who had reached the end page,
those pages are not shown again (:func:`passed_poststudy_page`): when they
finish the second time they go straight to the end page. Someone who goes
back from a post-study page had not finished them, and goes through them
again.

Either way their annotations are marked, because the post-study pages may
have changed how they read the task. At the first return after any
post-study page, the answer on every item they had already annotated is
fingerprinted. An export then compares each item's answer with that
fingerprint (:func:`after_poststudy_status`): ``new`` for an item first
answered after the return, ``revised`` for one whose answer changed after
it, ``no`` for one left as it was. The fingerprint is taken over the stored
form of the user state (``to_json``), the same form the exporters read.
"""

import hashlib
import json
import time
from typing import Any, Dict, Iterable, List, Optional

from potato.server_utils.phase_flow import flow_record

#: The ``flow_record`` keys this module owns.
REENTRIES = "reentries"
POSTSTUDY_PASSED = "poststudy_pages_passed"
POSTSTUDY_SEEN = "poststudy_pages_seen"
ANSWERS_AT_RETURN = "answers_at_poststudy_return"

#: The stores that hold an annotator's answer on an item, as the exporters
#: read them (export/cli.py).
_ANSWER_STORES = ("instance_id_to_label_to_value", "instance_id_to_span_to_value",
                  "instance_id_to_link_to_value", "instance_id_to_event_to_value",
                  "instance_id_to_nothing")

#: Values of the ``after_poststudy`` export column.
NEW, REVISED, UNCHANGED = "new", "revised", "no"


def _phase_name(phase: Any) -> str:
    return str(getattr(phase, "value", phase)).split(".")[-1].lower()


def passed_poststudy_pages(user_state) -> List[str]:
    """The post-study pages this annotator has already been through."""
    pages = flow_record(user_state).get(POSTSTUDY_PASSED)
    return [str(p) for p in pages] if isinstance(pages, list) else []


def passed_poststudy_page(user_state, phase: Any, page: Optional[str]) -> bool:
    """Whether ``(phase, page)`` is a post-study page this annotator has
    already been through, and so is not shown again."""
    return (page is not None and _phase_name(phase) == "poststudy"
            and str(page) in passed_poststudy_pages(user_state))


def note_poststudy_page_left(user_state, phase: Any, page: Optional[str]) -> bool:
    """Record that the annotator is leaving post-study page ``page``.
    Returns whether the record changed."""
    if page is None or _phase_name(phase) != "poststudy":
        return False
    rec = flow_record(user_state)
    seen = [str(p) for p in rec.get(POSTSTUDY_SEEN) or []]
    if str(page) in seen:
        return False
    rec[POSTSTUDY_SEEN] = seen + [str(page)]
    return True


def _seen_poststudy_pages(user_state, inferred: Iterable[Any]) -> List[str]:
    """The post-study pages the annotator has been through. A state saved
    before pages were recorded falls back to ``inferred``."""
    rec = flow_record(user_state)
    seen = rec.get(POSTSTUDY_SEEN)
    pages = seen if isinstance(seen, list) else list(inferred or [])
    out = passed_poststudy_pages(user_state)
    out += [str(p) for p in pages if p is not None and str(p) not in out]
    return out


def _entries_in_order(value: Any) -> Any:
    """A store's entries in a fixed order. A store keeps them in the order
    they were first written, which is not part of the answer; the order
    inside an entry (a polygon's points) is, and is kept."""
    if isinstance(value, (list, tuple)):
        return sorted(value, key=lambda v: json.dumps(v, sort_keys=True, default=str))
    return value


def answer_fingerprint(state: Dict[str, Any], instance_id: str) -> Optional[str]:
    """A hash of one item's answer in a stored user state, or None when the
    annotator has no answer on it."""
    parts = {}
    for store in _ANSWER_STORES:
        value = (state.get(store) or {}).get(str(instance_id))
        if value:
            parts[store] = _entries_in_order(value)
    if not parts:
        return None
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _answered_ids(state: Dict[str, Any]) -> Iterable[str]:
    """Items with a store entry. The entry can be empty (an item whose last
    span was deleted), so callers check the fingerprint."""
    seen = set()
    for store in _ANSWER_STORES:
        for iid in (state.get(store) or {}):
            iid = str(iid)
            if iid not in seen and not iid.startswith("__phase_page__"):
                seen.add(iid)
                yield iid


def record_reentry(user_state, inferred_pages: Iterable[Any] = (), *,
                   finished: bool = True) -> None:
    """Note that an annotator is going back to an earlier phase from the end
    page (``finished``) or from a post-study page. Call it before the phase
    changes.

    For a finished annotator, the post-study pages they went through are
    added to the pages not shown again. ``inferred_pages`` stands in for
    those pages when the state predates their being recorded; it is
    ignored when not ``finished``. At the first return after any post-study
    page, the answers so far are fingerprinted for
    :func:`after_poststudy_status`.
    """
    rec = flow_record(user_state)
    phase, page = user_state.get_current_phase_and_page()
    seen = _seen_poststudy_pages(user_state, inferred_pages if finished else ())
    if _phase_name(phase) == "poststudy" and page is not None and str(page) not in seen:
        seen.append(str(page))           # the page they are on now
    rec[REENTRIES] = list(rec.get(REENTRIES) or []) + [
        {"at": time.time(), "from": _phase_name(phase), "after_poststudy": bool(seen)}]
    if not seen:
        return
    if finished:
        rec[POSTSTUDY_PASSED] = seen
    if isinstance(rec.get(ANSWERS_AT_RETURN), dict):
        return  # the first return after the post-study pages is the one that counts
    state = json.loads(json.dumps(user_state.to_json(), default=str))
    snapshot = {}
    for iid in _answered_ids(state):
        fingerprint = answer_fingerprint(state, iid)
        if fingerprint is not None:
            snapshot[iid] = fingerprint
    rec[ANSWERS_AT_RETURN] = snapshot


def after_poststudy_status(state: Dict[str, Any], instance_id: str) -> str:
    """``new``, ``revised`` or ``no`` for an item an annotator answered after
    going back to annotating from the post-study pages; empty when they
    never did."""
    before = ((state.get("flow_record") or {}).get(ANSWERS_AT_RETURN))
    if not isinstance(before, dict):
        return ""
    iid = str(instance_id)
    now = answer_fingerprint(state, iid)
    if iid not in before:
        return NEW if now is not None else ""
    return UNCHANGED if now == before[iid] else REVISED
