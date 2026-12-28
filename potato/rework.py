"""
Sending an item back to its annotator for rework.

A reviewer's send-back on the review board used to be a move between
columns: the board counted it (throughput's rework rate), but nothing
reached the annotator, and an annotator who had finished their queue could
not get back to the item. A rework request does three things:

1. Opens a memo **issue** on the item, assigned to the annotator, holding
   the reviewer's note. It shows in the annotator's notes panel under
   "assigned to me", with a jump to the item. The issue's status *is* the
   rework state: open means the item needs rework, resolved means done.
2. Reopens the annotator's work when they had finished their queue: back to
   the annotation phase, on that item. Otherwise their place in the queue is
   left alone, and the issue's jump link takes them there.
3. On the review board, moves the item back to *pending* (a send-back, which
   throughput already counts as rework).

Each request is recorded in ``rework_requests`` (project.sqlite) with the
issue it opened.

Needs memos (they carry the request to the annotator).
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from potato.persistence import Migration, get_db, register_migration

_MIGRATION = Migration(
    name="0001_rework_requests",
    sql="""
    CREATE TABLE IF NOT EXISTS rework_requests (
        id            TEXT PRIMARY KEY,
        project       TEXT NOT NULL,
        instance_id   TEXT NOT NULL,
        username      TEXT NOT NULL,
        memo_id       TEXT NOT NULL,
        requested_by  TEXT NOT NULL,
        reopened      INTEGER NOT NULL DEFAULT 0,
        created_at    REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rework_item ON rework_requests (project, instance_id);
    """,
)
register_migration(_MIGRATION)


class ReworkError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _db(task_dir: str):
    register_migration(_MIGRATION)
    return get_db(task_dir)


def _ctx(config: dict):
    return config.get("task_dir", "."), config.get("annotation_task_name") or "default"


def reopen(user_state, instance_id: str) -> bool:
    """Back into the annotation phase, on ``instance_id``, for an annotator
    who had finished. Returns whether anything changed."""
    from potato.phase import UserPhase
    from potato.user_state_management import get_user_state_manager
    phase = user_state.get_phase()
    if str(getattr(phase, "value", phase)).lower() == "annotation":
        return False
    if str(getattr(phase, "value", phase)).lower() != "done":
        return False                      # not yet at the items: nothing to reopen
    from potato.server_utils.item_access import excluded
    if excluded(user_state):
        return False                      # screened out, failed training, or blocked
    usm = get_user_state_manager()
    # Before the phase changes. For a state saved before post-study pages
    # were recorded, the pages they passed are worked out from where they
    # are now, the end page.
    from potato.server_utils.reentry import record_reentry
    record_reentry(user_state, usm.poststudy_pages_shown(user_state))
    pages = list((getattr(usm, "phase_type_to_name_to_page", {}) or {})
                 .get(UserPhase.ANNOTATION, {}).keys())
    page = pages[0] if pages else None
    user_state.advance_to_phase(UserPhase.ANNOTATION, page)
    ordering = [str(i) for i in getattr(user_state, "instance_id_ordering", []) or []]
    if instance_id in ordering:
        user_state.go_to_index(ordering.index(instance_id))
    return True


def request_rework(config: dict, *, instance_id: str, annotator: str,
                   note: str, requested_by: str) -> Dict[str, Any]:
    """Send ``instance_id`` back to ``annotator`` with ``note``."""
    note = (note or "").strip() if isinstance(note, str) else ""
    if not note:
        raise ReworkError("Say what needs rework: the note is what the annotator reads")
    if not instance_id or not annotator:
        raise ReworkError("instance_id and annotator are required")
    from potato.memos.api import memos_enabled
    if not memos_enabled(config):
        raise ReworkError("Rework requests reach the annotator as a memo issue; "
                          "turn memos on (annotation_ui.memos: true)", 409)
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state(annotator)
    if state is None or str(instance_id) not in {str(i) for i in state.get_annotated_instance_ids()}:
        raise ReworkError(f"{annotator} has not saved {instance_id}", 404)

    task_dir, project = _ctx(config)
    from potato.memos.service import create_memo
    memo = create_memo(task_dir, project=project, instance_id=str(instance_id),
                       body=f"Rework requested: {note}", created_by=requested_by,
                       visibility="private", issue=True, assignee=annotator)
    reopened = reopen(state, str(instance_id))
    try:
        get_user_state_manager().save_user_state(state)
    except Exception:  # noqa: BLE001 - the in-memory state still changed
        pass

    moved = False
    try:
        from potato import review_workflow as rw
        if rw.review_enabled(config):
            item = rw.get_review_item(task_dir, project, str(instance_id))
            if item is not None and item.get("state") != "pending":
                rw.move_instance(task_dir, project=project, instance_id=str(instance_id),
                                 state="pending", actor=requested_by,
                                 note=f"rework: {annotator}")
                moved = True
    except Exception:  # noqa: BLE001 - the board is extra; the request stands
        moved = False

    record = {"id": uuid.uuid4().hex, "project": project, "instance_id": str(instance_id),
              "username": annotator, "memo_id": memo["id"], "requested_by": requested_by,
              "reopened": 1 if reopened else 0, "created_at": time.time()}
    conn = _db(task_dir)
    conn.execute("INSERT INTO rework_requests (id, project, instance_id, username, memo_id, "
                 "requested_by, reopened, created_at) VALUES (:id, :project, :instance_id, "
                 ":username, :memo_id, :requested_by, :reopened, :created_at)", record)
    conn.commit()
    return {"request": dict(record, reopened=reopened), "memo_id": memo["id"],
            "reopened": reopened, "moved_to_pending": moved}


def requests_for(config: dict, instance_id: Optional[str] = None,
                 username: Optional[str] = None) -> List[Dict[str, Any]]:
    """Rework requests, newest first, each with ``open`` from its issue."""
    task_dir, project = _ctx(config)
    sql = "SELECT * FROM rework_requests WHERE project = ?"
    args: list = [project]
    if instance_id:
        sql += " AND instance_id = ?"
        args.append(str(instance_id))
    if username:
        sql += " AND username = ?"
        args.append(username)
    rows = [dict(r) for r in _db(task_dir).execute(sql + " ORDER BY created_at DESC", args)]
    from potato.memos import store as memo_store
    for row in rows:
        memo = memo_store.get(task_dir, row["memo_id"])
        row["open"] = bool(memo and memo.get("status") == "open")
        row["note"] = (memo or {}).get("body", "")
        row["reopened"] = bool(row["reopened"])
    return rows


def open_counts(config: dict) -> Dict[str, int]:
    """instance_id -> open rework requests, for the board."""
    counts: Dict[str, int] = {}
    try:
        for row in requests_for(config):
            if row["open"]:
                counts[row["instance_id"]] = counts.get(row["instance_id"], 0) + 1
    except Exception:  # noqa: BLE001 - no tables yet
        return {}
    return counts
