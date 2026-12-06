"""
Cases REST API (universal).

Blueprint mounted at /api/cases. Read-only: list cases (with
attributes) and resolve the case for an instance. Cases are
created/assigned by auto-detection at server start, not via this API.
Enabled when `cases` is configured or under QDA mode.
"""

from __future__ import annotations

import logging
from functools import wraps

from flask import Blueprint, jsonify, request, session

from potato.cases import (
    attributes,
    case_for_instance,
    cases_enabled,
    list_cases,
)

logger = logging.getLogger(__name__)

cases_bp = Blueprint("cases", __name__, url_prefix="/api/cases")


def _config() -> dict:
    from potato.server_utils.config_module import config
    return config


def _ctx():
    config = _config()
    if not cases_enabled(config):
        return None, ("disabled",)
    if not session.get("username"):
        return None, ("unauth",)
    return {
        "task_dir": config.get("task_dir", "."),
        "project": config.get("annotation_task_name") or "default",
    }, None


def cases_view(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        ctx, err = _ctx()
        if err == ("disabled",):
            return jsonify({
                "error": "Cases are not enabled in this deployment.",
                "hint": "Set cases.enabled: true (on by default in "
                        "qda_mode).",
            }), 503
        if err == ("unauth",):
            return jsonify({"error": "Not authenticated"}), 401
        return view(ctx, *args, **kwargs)
    return wrapper


def _my_items():
    """The ids the caller may see, or None for an admin (all of them).

    A case's attributes describe a participant or respondent (often
    demographics), so a participant sees the cases their own items belong
    to, as with the items themselves (GHSA-m7j5).
    """
    try:
        from potato.server_utils.rbac import Permission, get_rbac_manager
        if get_rbac_manager().check(Permission.VIEW_ADMIN_DASHBOARD, request, session):
            return None
    except Exception:  # noqa: BLE001 - no RBAC state: not an admin
        pass
    from potato.server_utils.item_access import participant_problem, queue_of
    from potato.user_state_management import get_user_state_manager
    username = session.get("username")
    if participant_problem(get_user_state_manager().get_user_state(username)):
        return set()
    return set(queue_of(username))


@cases_bp.route("", methods=["GET"])
@cases_view
def list_all(ctx):
    from potato.cases.store import instances_for_case
    mine = _my_items()
    cases = list_cases(ctx["task_dir"], ctx["project"])
    if mine is not None:
        cases = [c for c in cases if mine.intersection(
            map(str, instances_for_case(ctx["task_dir"], c["id"])))]
    for c in cases:
        c["attributes"] = attributes(ctx["task_dir"], c["id"])
    return jsonify({"cases": cases})


@cases_bp.route("/instance/<path:instance_id>", methods=["GET"])
@cases_view
def for_instance(ctx, instance_id):
    mine = _my_items()
    if mine is not None and str(instance_id) not in mine:
        from potato.server_utils.item_access import refusal_for
        refused = refusal_for(session.get("username"), instance_id)
        if refused is not None:
            return refused
    case = case_for_instance(ctx["task_dir"], ctx["project"], instance_id)
    if case is None:
        return jsonify({"case": None})
    case["attributes"] = attributes(ctx["task_dir"], case["id"])
    return jsonify({"case": case})
