"""
Sessions REST API + page.

Blueprint serving the ``/sessions`` review page and the ``/api/sessions``
endpoints. Auth mirrors solo-mode conventions: session login for reads,
login + same-origin for the state-changing save, admin (or X-API-Key)
for the export endpoint.
"""

from __future__ import annotations

import logging
from functools import wraps

from flask import (
    Blueprint, jsonify, redirect, render_template, request, session,
    url_for,
)

from potato.sessions.service import (
    DEFAULT_SESSION_KEYS,
    SESSION_LEVEL_SUPPORTED_TYPES,
    get_session_level_schemes,
    session_aggregates,
    sessions_enabled,
    sessions_project,
    write_session_export,
)

logger = logging.getLogger(__name__)

sessions_bp = Blueprint("sessions", __name__)


def _config() -> dict:
    from potato.server_utils.config_module import config
    return config


def _ctx():
    config = _config()
    return {
        "config": config,
        "task_dir": config.get("task_dir", "."),
        "project": sessions_project(config),
    }


def _api_guard(f):
    """JSON 503/401 guard for /api/sessions endpoints."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not sessions_enabled(_config()):
            return jsonify({
                "error": "Sessions are not enabled in this deployment.",
                "hint": "Set sessions.enabled: true",
            }), 503
        if not session.get("username"):
            return jsonify({"error": "Authentication required"}), 401
        return f(*args, **kwargs)
    return wrapper


from potato.server_utils.origin_check import same_origin_required as _same_origin_required


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

@sessions_bp.route("/sessions", methods=["GET"])
def sessions_page():
    config = _config()
    if not sessions_enabled(config):
        return redirect(url_for("home"))
    username = session.get("username")
    if not username:
        return redirect(url_for("home"))
    # Name the field sessions are ACTUALLY grouped on. The page said
    # "session_id/thread_id" whatever `sessions.key` was set to, so a project
    # grouping on its own field read a description of someone else's.
    explicit_key = (config.get("sessions") or {}).get("key")
    session_key = explicit_key or "/".join(DEFAULT_SESSION_KEYS)
    return render_template(
        "sessions.html",
        annotation_task_name=config.get(
            "annotation_task_name", "Annotation Task"),
        username=username,
        session_key=session_key,
        session_schemes=[_scheme_summary(s)
                         for s in get_session_level_schemes(config)],
    )


def _scheme_summary(scheme: dict) -> dict:
    """The scheme fields the page JS needs to render widgets."""
    labels = []
    for label in scheme.get("labels", []) or []:
        labels.append(label.get("name", "") if isinstance(label, dict)
                      else label)
    return {
        "name": scheme["name"],
        "annotation_type": scheme["annotation_type"],
        "description": scheme.get("description", scheme["name"]),
        "labels": labels,
        "size": scheme.get("size"),
        "min_label": scheme.get("min_label", ""),
        "max_label": scheme.get("max_label", ""),
        "min_value": scheme.get("min_value", 0),
        "max_value": scheme.get("max_value", 100),
    }


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def _is_admin_reader():
    try:
        from potato.server_utils.rbac import Permission, get_rbac_manager
        return bool(get_rbac_manager().check(
            Permission.VIEW_ADMIN_DASHBOARD, request, session))
    except Exception:  # noqa: BLE001 - no RBAC state: not an admin
        return False


def _my_items(username):
    """The ids this participant may see, or None for an admin (all of them).

    A session (a case) groups items; a participant reaches it through an
    item in their own queue (GHSA-m7j5). Before the items (consent,
    screening) they reach none.
    """
    if _is_admin_reader():
        return None
    from potato.server_utils.item_access import participant_refusal, queue_of
    from potato.user_state_management import get_user_state_manager
    if participant_refusal(get_user_state_manager().get_user_state(username)) is not None:
        return set()
    return set(queue_of(username))


def _shows_aggregates(mine_items, my_answers):
    """Other annotators' answers are shown to an admin, or to a participant
    who has answered this session: before that they would anchor the answer."""
    return mine_items is None or bool(my_answers)


@sessions_bp.route("/api/sessions", methods=["GET"])
@_api_guard
def list_sessions():
    ctx = _ctx()
    from potato.cases import store as case_store
    from potato.cases import annotations as case_annos

    username = session["username"]
    my_items = _my_items(username)
    out = []
    for case in case_store.list_cases(ctx["task_dir"], ctx["project"]):
        members = case_store.instances_for_case(ctx["task_dir"], case["id"])
        if my_items is not None and not my_items.intersection(map(str, members)):
            continue
        annos = case_annos.annotations_for_case(ctx["task_dir"], case["id"])
        mine = {r["schema"] for r in annos if r["annotator"] == username}
        out.append({
            "case_id": case["id"],
            "name": case["name"],
            "n_traces": len(members),
            "aggregates": (session_aggregates(annos)
                           if _shows_aggregates(my_items, mine) else None),
            "my_schemas_done": sorted(mine),
        })
    return jsonify({"sessions": out})


@sessions_bp.route("/api/sessions/<case_id>", methods=["GET"])
@_api_guard
def session_detail(case_id):
    ctx = _ctx()
    from potato.cases import store as case_store
    from potato.cases import annotations as case_annos
    from potato.item_state_management import get_item_state_manager

    case = case_store.get_case(ctx["task_dir"], case_id)
    if case is None or case["project"] != ctx["project"]:
        return jsonify({"error": "Unknown session"}), 404

    username = session["username"]
    instance_ids = case_store.instances_for_case(ctx["task_dir"], case_id)
    my_items = _my_items(username)
    if my_items is not None and not my_items.intersection(map(str, instance_ids)):
        return jsonify({"error": "Unknown session"}), 404

    # Trace previews for the member list
    ism = get_item_state_manager()
    text_key = (_config().get("item_properties") or {}).get("text_key", "text")
    from potato.server_utils.text_to_image import hides_text
    # Under text_as_image the preview would be the words the page hides.
    no_previews = hides_text(_config())
    members = []
    for iid in instance_ids:
        preview = ""
        if no_previews or (my_items is not None and str(iid) not in my_items):
            members.append({"instance_id": iid, "preview": preview})
            continue
        try:
            data = ism.get_item(iid).get_data()
            if isinstance(data, dict):
                raw = data.get(text_key) or data.get("task_description") or ""
                preview = str(raw)[:160]
        except Exception:
            pass
        members.append({"instance_id": iid, "preview": preview})

    annos = case_annos.annotations_for_case(ctx["task_dir"], case_id)
    mine = {r["schema"]: r["value"] for r in annos
            if r["annotator"] == username}
    return jsonify({
        "case_id": case_id,
        "name": case["name"],
        "attributes": case_store.attributes(ctx["task_dir"], case_id),
        "members": members,
        "my_annotations": mine,
        "aggregates": (session_aggregates(annos)
                       if _shows_aggregates(my_items, mine) else None),
    })


@sessions_bp.route("/api/sessions/<case_id>/annotate", methods=["POST"])
@_api_guard
@_same_origin_required
def annotate_session(case_id):
    ctx = _ctx()
    from potato.cases import store as case_store
    from potato.cases import annotations as case_annos

    case = case_store.get_case(ctx["task_dir"], case_id)
    if case is None or case["project"] != ctx["project"]:
        return jsonify({"error": "Unknown session"}), 404
    # An answer on a session: only one reached through the caller's own
    # items, in the annotation phase.
    from potato.server_utils.item_access import participant_refusal
    from potato.user_state_management import get_user_state_manager
    refused = participant_refusal(
        get_user_state_manager().get_user_state(session["username"]), write=True)
    if refused is not None:
        return refused
    my_items = _my_items(session["username"])
    if my_items is not None and not my_items.intersection(
            map(str, case_store.instances_for_case(ctx["task_dir"], case_id))):
        return jsonify({"error": "Unknown session"}), 404

    payload = request.get_json(silent=True) or {}
    schema = payload.get("schema")
    schemes = {s["name"]: s for s in get_session_level_schemes(ctx["config"])}
    if schema not in schemes:
        return jsonify({"error": f"Unknown session-level schema: {schema}"}), 400

    value = payload.get("value")
    if value is not None and not isinstance(value, dict):
        return jsonify({"error": "value must be an object or null"}), 400
    if value is not None:
        unknown = set(value) - {"value", "values"}
        if unknown:
            return jsonify({"error": "value accepts only 'value'/'values' keys"}), 400
        if "values" in value and not isinstance(value["values"], list):
            return jsonify({"error": "'values' must be a list"}), 400

    case_annos.set_annotation(
        ctx["task_dir"], case_id=case_id,
        annotator=session["username"], schema=schema, value=value,
    )
    export_path = write_session_export(ctx["config"])
    return jsonify({"status": "ok", "export": export_path})


@sessions_bp.route("/api/sessions/export", methods=["GET"])
def export_sessions():
    """Full session annotation dump (admin / X-API-Key)."""
    config = _config()
    if not sessions_enabled(config):
        return jsonify({"error": "Sessions not enabled"}), 503
    from potato.server_utils.rbac import get_rbac_manager, Permission
    # The full dump of every session's annotations is an export.
    if not get_rbac_manager().check(
            Permission.EXPORT_DATA, request, session):
        return jsonify({"error": "This needs the export_data permission"}), 403

    ctx = _ctx()
    from potato.cases import store as case_store
    from potato.cases import annotations as case_annos
    rows = []
    for row in case_annos.annotations_for_project(
            ctx["task_dir"], ctx["project"]):
        rows.append({
            "session": row.get("case_name"),
            "case_id": row["case_id"],
            "annotator": row["annotator"],
            "schema": row["schema"],
            "value": row.get("value"),
            "updated_at": row.get("updated_at"),
            "instance_ids": case_store.instances_for_case(
                ctx["task_dir"], row["case_id"]),
        })
    return jsonify({"session_annotations": rows})
