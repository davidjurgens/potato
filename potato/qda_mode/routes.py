"""
QDA Mode Routes

Flask blueprint for QDA-Mode-specific endpoints. Mounted at `/qda` so it
never collides with the universal `/admin/api/*` or `/api/*` namespaces.

In Phase 0 this is intentionally minimal: a status endpoint to verify the
mode is wired correctly. Memos and search endpoints land in their own
universal packages (`potato/memos/api.py`, `potato/search/api.py`) — not
here — because those features are not QDA-Mode-only.

Later phases add codebook, smart-codes, and network endpoints here.
"""

from __future__ import annotations

import logging
from functools import wraps

from flask import Blueprint, jsonify

from .manager import get_qda_mode_manager
from potato.codebook import Codebook
from potato.cases import list_cases as _list_cases

logger = logging.getLogger(__name__)


qda_mode_bp = Blueprint("qda_mode", __name__, url_prefix="/qda")


def qda_mode_required(view):
    """Decorator: return 503 if QDA Mode is not enabled.

    Mirrors potato/solo_mode/routes.py:solo_mode_required, but returns 503
    (Service Unavailable) instead of 400 — the endpoint exists in the URL
    space, the mode just isn't active in this deployment. Clients can tell
    the difference between "wrong request" (400) and "wrong deployment"
    (503).
    """
    @wraps(view)
    def wrapper(*args, **kwargs):
        manager = get_qda_mode_manager()
        if manager is None:
            return jsonify({
                "error": "QDA Mode not enabled in this deployment.",
                "hint": "Set qda_mode.enabled: true in your config.yaml.",
            }), 503
        return view(*args, **kwargs)
    return wrapper


def _signed_in(view):
    """Both routes answered anonymous callers: the codebook, its cases (with
    their participant ids) and the server's task directory."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        from flask import session
        if not session.get("username"):
            return jsonify({"error": "Authentication required"}), 401
        return view(*args, **kwargs)
    return wrapper


@qda_mode_bp.route("/status", methods=["GET"])
@_signed_in
def qda_mode_status():
    """Report whether QDA Mode is enabled and the resolved config summary.

    Returns 200 to a signed-in user whether or not the mode is on (401
    with no session) — admins use this to confirm the mode is wired
    correctly. When disabled, returns ``{"enabled": false}`` so the UI
    can decide whether to render QDA panels.
    """
    manager = get_qda_mode_manager()
    if manager is None:
        return jsonify({"enabled": False})
    cfg = manager.config
    return jsonify({
        "enabled": True,
        "memos": {
            "enabled": cfg.memos.enabled,
            "show_sidebar_by_default": cfg.memos.show_sidebar_by_default,
        },
        "codebook": (
            None if cfg.codebook is None else
            {"enabled": cfg.codebook.enabled, "mode": cfg.codebook.mode}
        ),
    })


@qda_mode_bp.route("/codebook", methods=["GET"])
@_signed_in
@qda_mode_required
def qda_codebook():
    """QDA project codebook (tree + flat labels).

    First real ``/qda/*`` route behind ``qda_mode_required`` — returns
    503 on a served app where QDA Mode is not enabled (F5/T3). The
    universal codebook CRUD API lives at ``/api/codebook``; this is the
    QDA-scoped read view bound to the active QDA project.
    """
    manager = get_qda_mode_manager()
    from potato.server_utils.config_module import config
    project = config.get("annotation_task_name") or "default"
    cb = Codebook.load(manager.task_dir, project)
    return jsonify({
        "project": project,
        "labels": cb.labels(),
        "tree": cb.as_tree(),
        "cases": _list_cases(manager.task_dir, project),
    })
