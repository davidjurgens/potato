"""
Auto-coding: apply a code to every search match, or to every turn of one
speaker, as one reviewable, undoable run.

Flow
----
``preview`` lists what a run would code, with each match's context and
whether it is already coded, so the coder can untick items before applying.
``apply`` re-finds the matches on the server (offsets from the client are
never trusted), writes them, and records the run. ``undo`` removes what the
run added, where it is still there.

Writes go through ``/updateinstance``, dispatched in-process as the coder,
so they take the same path as a save from the page: the user's record, the
item's annotator bookkeeping, codebook links, annotation history and
persistence. A span code's matches become spans. A whole-item code on a
codebook-backed multiselect is added to the item's answer.

Scope
-----
QDA Mode only: auto-coding is a qualitative-analysis tool, and in a
crowdsourced study it would let a worker answer items wholesale. Only
items in the coder's queue are coded, plus, where search-and-claim is on,
other matching items, which are claimed into the queue first under the
same cap as Claim.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from potato.persistence import Migration, get_db, register_migration

from .corpus import (candidate_items, find_phrase, find_turns,
                     phrase_pattern)
from .segments import _ItemText

_RUNS_MIGRATION = Migration(
    name="0001_autocode_runs",
    sql="""
    CREATE TABLE IF NOT EXISTS autocode_runs (
        id          TEXT PRIMARY KEY,
        project     TEXT NOT NULL,
        username    TEXT NOT NULL,
        kind        TEXT NOT NULL,         -- 'search' | 'speaker'
        query       TEXT NOT NULL,         -- the phrase, or the speaker name
        code        TEXT NOT NULL,         -- schema::name
        created_at  REAL NOT NULL,
        undone_at   REAL,
        writes      TEXT NOT NULL          -- JSON: [{instance_id, spans:[...], label}]
    );
    CREATE INDEX IF NOT EXISTS idx_autocode_runs_user
        ON autocode_runs (project, username);
    """,
)
register_migration(_RUNS_MIGRATION)

#: Matches one run may code. A phrase that hits thousands of places is
#: almost always a mistake, and a coder can narrow it and run again.
MAX_MATCHES = 2000


class AutocodeError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _db(task_dir: str):
    register_migration(_RUNS_MIGRATION)
    return get_db(task_dir)


def _ctx(config: dict) -> Tuple[str, str]:
    return config.get("task_dir", "."), config.get("annotation_task_name") or "default"


def enabled(config: dict) -> bool:
    return bool((config.get("qda_mode") or {}).get("enabled"))


def _claim_enabled(config: dict) -> bool:
    from potato.search.service import search_settings
    return bool(search_settings(config).get("annotator_claim"))


def resolve_code(config: dict, code: str) -> Tuple[dict, str, str]:
    """``(scheme, schema name, label)`` for ``schema::name``. The scheme
    must be codebook-backed, and a span scheme or a multiselect."""
    if not code or "::" not in code:
        raise AutocodeError("code must be written scheme::name")
    schema, name = code.split("::", 1)
    for scheme in config.get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == schema:
            break
    else:
        raise AutocodeError(f"No scheme named {schema!r}", 404)
    if not scheme.get("codebook"):
        raise AutocodeError(f"Scheme {schema!r} is not backed by the codebook")
    kind = scheme.get("annotation_type")
    if kind not in ("span", "multiselect"):
        raise AutocodeError(
            "Auto-coding applies a span code or a multiselect whole-item code; "
            f"{schema!r} is a {kind} question")
    labels = [l.get("name") if isinstance(l, dict) else l
              for l in scheme.get("labels") or []]
    if name not in labels:
        raise AutocodeError(f"{name!r} is not a code of {schema!r}", 404)
    return scheme, schema, name


def _user_state(username: str):
    from potato.user_state_management import get_user_state_manager
    return get_user_state_manager().get_user_state(username)


def _matches(config: dict, username: str, kind: str, query: str,
             privileged: bool = False, only: Optional[Sequence[str]] = None
             ) -> Tuple[List[dict], int, int, int]:
    """The matches the caller may code: ``[{instance_id, start, end, text,
    before, after, in_queue}]``, how many were out of reach (not in the
    queue, claiming off), the total match count and the number of items
    matched. Past ``MAX_MATCHES + 1`` matches are counted, not built: no
    run codes that many, and a one-letter query should not cost a dict per
    hit. ``only`` limits the search to those items."""
    from potato.item_state_management import get_item_state_manager
    state = _user_state(username)
    if not privileged:
        # A participant the study has sent away, or who has not reached the
        # items, reads no item text here (the rule /api/cases follows).
        from potato.server_utils.item_access import participant_problem
        if state is None:
            raise AutocodeError(
                "No annotator record for you yet; open the annotation page first", 409)
        problem = participant_problem(state)
        if problem is not None:
            raise AutocodeError(problem[0], problem[1])
    queue = {str(i) for i in state.get_assigned_instance_ids()} if state else set()
    claim = _claim_enabled(config)
    every = [str(i) for i in get_item_state_manager().get_instance_ids()]
    reachable = every if claim else [i for i in every if i in queue]
    if only is not None:
        wanted = {str(i) for i in only}
        reachable = [i for i in reachable if i in wanted]

    if kind == "search":
        pattern = phrase_pattern(query)
        if pattern is None:
            raise AutocodeError("Give a word or phrase to search for")
        items = candidate_items(config, query, reachable)
        finder = lambda text: find_phrase(text, pattern)
    elif kind == "speaker":
        if not (query or "").strip():
            raise AutocodeError("Give the speaker's name")
        items = reachable
        finder = lambda text: find_turns(text, query)
    else:
        raise AutocodeError("kind must be 'search' or 'speaker'")

    texts = _ItemText(config)
    out: List[dict] = []
    total = 0
    matched_items = 0
    for iid in items:
        text = texts.anchor(iid, None) or ""
        hit = False
        for start, end in finder(text):
            hit = True
            total += 1
            if len(out) > MAX_MATCHES:
                continue
            out.append({"instance_id": iid, "start": start, "end": end,
                        "text": text[start:end],
                        "before": text[max(0, start - 60):start],
                        "after": text[end:end + 60],
                        "in_queue": iid in queue})
        matched_items += hit
    out_of_reach = 0
    if privileged and not claim and kind == "search":
        # Only for an admin or adjudicator, who may read every item anyway.
        # For an annotator the count would say whether a word occurs in
        # items they may not read.
        all_items = candidate_items(config, query, every)
        out_of_reach = len([i for i in all_items if i not in queue])
    return out, out_of_reach, total, matched_items


def _existing_spans(state, iid: str, schema: str, name: str) -> List[Tuple[int, int]]:
    try:
        spans = state.get_span_annotations(iid) or {}
    except Exception:  # noqa: BLE001
        return []
    out = []
    for span in spans:
        if getattr(span, "schema", None) == schema and getattr(span, "name", None) == name \
                and not getattr(span, "target_field", None):
            try:
                out.append((int(span.start), int(span.end)))
            except (TypeError, ValueError, AttributeError):
                continue
    return out


def _item_labels(state, iid: str, schema: str) -> List[str]:
    """The labels currently chosen on one multiselect for one item."""
    try:
        labels = state.get_label_annotations(iid) or {}
    except Exception:  # noqa: BLE001
        return []
    from potato.server_utils.annotation_values import group_by_schema
    by_label = group_by_schema(labels).get(schema) or {}
    out = []
    for label, value in by_label.items():
        name = getattr(label, "name", None) or (label if isinstance(label, str) else None)
        if name and value not in (None, False, "", "false", "0"):
            out.append(name)
    return out


def preview(config: dict, *, username: str, kind: str, query: str,
            code: str, limit: int = 500, privileged: bool = False) -> Dict[str, Any]:
    scheme, schema, name = resolve_code(config, code)
    matches, out_of_reach, total, n_items = _matches(config, username, kind, query, privileged)
    state = _user_state(username)
    whole_item = scheme.get("annotation_type") == "multiselect"
    for m in matches:
        if whole_item:
            m["already"] = name in _item_labels(state, m["instance_id"], schema)
        else:
            m["already"] = (m["start"], m["end"]) in _existing_spans(
                state, m["instance_id"], schema, name)
    too_many = total > MAX_MATCHES
    return {
        "kind": kind, "query": query, "code": code,
        "unit": "item" if whole_item else "span",
        "total": total, "items": n_items,
        # Of the matches built; past the cap a run is refused anyway.
        "new": sum(1 for m in matches if not m["already"]),
        "out_of_reach": out_of_reach,
        "too_many": too_many,
        "max": MAX_MATCHES,
        "matches": matches[:limit],
        "truncated": total > limit,
    }


def dispatch_save(username: str, payload: dict) -> Tuple[int, Any]:
    """POST /updateinstance in-process as ``username``: the save path a
    page uses, with its checks and bookkeeping."""
    from datetime import datetime, timezone
    from flask import current_app
    app = current_app._get_current_object()
    with app.test_request_context("/updateinstance", method="POST", json=payload):
        from flask import session
        session["username"] = username
        session["last_seen_at"] = datetime.now(timezone.utc)
        response = app.full_dispatch_request()
    body = response.get_json(silent=True) if response.is_json else None
    return response.status_code, body


_RUNNING: set = set()
_RUNNING_LOCK = threading.Lock()


def apply(config: dict, *, username: str, kind: str, query: str, code: str,
          instance_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Code every match (in ``instance_ids`` when given) and record the run.

    One run per annotator at a time: a run can save up to MAX_MATCHES
    times, and a second request would double that work, not finish sooner."""
    with _RUNNING_LOCK:
        if username in _RUNNING:
            raise AutocodeError("An auto-coding run of yours is still going; "
                                "wait for it to finish", 429)
        _RUNNING.add(username)
    try:
        return _apply(config, username=username, kind=kind, query=query,
                      code=code, instance_ids=instance_ids)
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(username)


def _apply(config: dict, *, username: str, kind: str, query: str, code: str,
           instance_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    scheme, schema, name = resolve_code(config, code)
    matches, _, total, _ = _matches(config, username, kind, query, only=instance_ids)
    if total > MAX_MATCHES:
        raise AutocodeError(
            f"{total} matches is more than one run codes ({MAX_MATCHES}); "
            f"narrow the search or untick items", 413)
    state = _user_state(username)
    if state is None:
        raise AutocodeError("No annotator record for you yet; open the annotation page first", 409)
    from potato.server_utils.item_access import participant_problem
    problem = participant_problem(state, write=True)
    if problem is not None:
        raise AutocodeError(problem[0], problem[1])

    by_item: Dict[str, List[dict]] = {}
    for m in matches:
        by_item.setdefault(m["instance_id"], []).append(m)

    whole_item = scheme.get("annotation_type") == "multiselect"
    run_id = uuid.uuid4().hex
    writes, refused, claimed, skipped_existing = [], [], 0, 0
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()
    for n_item, (iid, item_matches) in enumerate(sorted(by_item.items())):
        newly_claimed = False
        if not item_matches[0]["in_queue"]:
            problem = _claim(state, ism, iid)
            if problem:
                refused.append({"instance_id": iid, "error": problem})
                continue
            claimed += 1
            newly_claimed = True
        if whole_item:
            current = _item_labels(state, iid, schema)
            if name in current:
                skipped_existing += 1
                continue
            labels = {f"{schema}:::{label}": label for label in current + [name]}
            status, body = dispatch_save(username, {
                "instance_id": iid, "annotations": labels, "span_annotations": []})
            record = {"instance_id": iid, "spans": [], "label": name}
        else:
            existing = set(_existing_spans(state, iid, schema, name))
            spans = []
            for k, m in enumerate(item_matches):
                if (m["start"], m["end"]) in existing:
                    skipped_existing += 1
                    continue
                # target_field "" as the page sends it: SpanAnnotation
                # equality includes it, so a None here made the page's next
                # save store every auto-coded span a second time.
                spans.append({"schema": schema, "name": name, "title": name,
                              "start": m["start"], "end": m["end"],
                              "target_field": "",
                              "value": m["text"] or name,
                              "id": f"autocode_{run_id[:12]}_{n_item}_{k}"})
            if not spans:
                continue
            status, body = dispatch_save(username, {
                "instance_id": iid, "annotations": {}, "span_annotations": spans})
            record = {"instance_id": iid, "label": None,
                      "spans": [{k: s[k] for k in ("id", "start", "end")} for s in spans]}
        if status >= 400:
            refused.append({"instance_id": iid,
                            "error": (body or {}).get("message") or (body or {}).get("error")
                            or f"refused ({status})"})
            if newly_claimed:
                # Claimed only to be coded; a refused save should not leave
                # it in the coder's queue.
                try:
                    state.unassign_instance(iid)
                    claimed -= 1
                except Exception:  # noqa: BLE001
                    pass
            continue
        writes.append(record)

    task_dir, project = _ctx(config)
    if writes:
        _db(task_dir).execute(
            "INSERT INTO autocode_runs (id, project, username, kind, query, code, "
            "created_at, writes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, project, username, kind, query, code, time.time(),
             json.dumps(writes)))
        _db(task_dir).commit()
    return {
        "run_id": run_id if writes else None,
        "coded": sum(len(w["spans"]) or 1 for w in writes),
        "items": len(writes),
        "already_coded": skipped_existing,
        "claimed": claimed,
        "refused": refused,
    }


def _claim(state, ism, iid: str) -> Optional[str]:
    """Put an item in the coder's queue the way Claim does; a message when
    it cannot be."""
    try:
        item = ism.get_item(iid)
    except Exception:  # noqa: BLE001
        item = None
    if item is None:
        return "unknown item"
    from potato.search.api import claim_problem
    problem = claim_problem(state, ism, iid)
    if problem is not None:
        return problem[0]
    state.assign_instance(item)
    return None


def list_runs(config: dict, username: str, limit: int = 20) -> List[Dict[str, Any]]:
    task_dir, project = _ctx(config)
    rows = _db(task_dir).execute(
        "SELECT * FROM autocode_runs WHERE project = ? AND username = ? "
        "ORDER BY created_at DESC LIMIT ?", (project, username, int(limit))).fetchall()
    out = []
    for row in rows:
        writes = json.loads(row["writes"])
        out.append({
            "run_id": row["id"], "kind": row["kind"], "query": row["query"],
            "code": row["code"], "created_at": row["created_at"],
            "undone": row["undone_at"] is not None,
            "items": len(writes),
            "coded": sum(len(w["spans"]) or 1 for w in writes),
        })
    return out


def undo(config: dict, *, username: str, run_id: str) -> Dict[str, Any]:
    """Remove what a run added, where it is still there. A span the coder
    has since deleted is simply gone; a whole-item code they unticked
    stays unticked. Only the run's own coder can undo it."""
    task_dir, project = _ctx(config)
    row = _db(task_dir).execute(
        "SELECT * FROM autocode_runs WHERE id = ? AND project = ?",
        (run_id, project)).fetchone()
    if row is None or row["username"] != username:
        raise AutocodeError("No such run of yours", 404)
    if row["undone_at"] is not None:
        raise AutocodeError("This run was already undone", 409)
    scheme, schema, name = resolve_code(config, row["code"])
    state = _user_state(username)
    removed, refused = 0, []
    for write in json.loads(row["writes"]):
        iid = write["instance_id"]
        if write.get("label"):
            current = _item_labels(state, iid, schema)
            if name not in current:
                continue
            labels = {f"{schema}:::{l}": l for l in current if l != name}
            payload = {"instance_id": iid, "annotations": labels,
                       "span_annotations": []}
            if not labels:
                # A multiselect with nothing ticked sends no key; the save
                # clears it only when it is named here, as the page does.
                payload["cleared_schemas"] = [schema]
            status, body = dispatch_save(username, payload)
            if status < 400:
                removed += 1
        else:
            # Only spans this run made that are still stored. A delete whose
            # id is gone falls back to matching schema, label and offsets,
            # which would take a later run's span (or the coder's own) at
            # the same place.
            try:
                stored = {span.get_id() for span in (state.get_span_annotations(iid) or {})}
            except Exception:  # noqa: BLE001
                stored = set()
            spans = [{"schema": schema, "name": name, "title": name,
                      "start": s["start"], "end": s["end"], "id": s["id"],
                      "target_field": "", "value": None}
                     for s in write["spans"] if s["id"] in stored]
            if not spans:
                continue
            status, body = dispatch_save(username, {
                "instance_id": iid, "annotations": {}, "span_annotations": spans})
            if status < 400:
                removed += len(spans)
        if status >= 400:
            refused.append({"instance_id": iid,
                            "error": (body or {}).get("message") or (body or {}).get("error")})
    _db(task_dir).execute("UPDATE autocode_runs SET undone_at = ? WHERE id = ?",
                          (time.time(), run_id))
    _db(task_dir).commit()
    return {"run_id": run_id, "removed": removed, "refused": refused}
