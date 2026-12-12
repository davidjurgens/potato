"""
Routes for personal API tokens (see user_tokens.py).

``/api/tokens`` is the signed-in user's own: list, create, revoke. A request
that is itself authenticated by a token may list and revoke, but not
create, so a leaked token cannot mint itself a successor. ``/admin/api/tokens``
lists and revokes anyone's. ``/account/tokens`` is the page.
"""

from __future__ import annotations

from flask import (Blueprint, g, jsonify, redirect, render_template, request,
                   session)

from . import user_tokens

user_tokens_bp = Blueprint("user_tokens", __name__)


def _config():
    from potato.server_utils.config_module import config
    return config


def _off():
    return jsonify({"error": "Personal API tokens are not enabled on this server.",
                    "hint": "Set api_tokens.enabled: true."}), 404


def _call(fn):
    try:
        return fn()
    except user_tokens.TokenError as exc:
        return jsonify({"error": str(exc)}), exc.status


@user_tokens_bp.route("/api/tokens", methods=["GET"])
def my_tokens():
    cfg = _config()
    if not user_tokens.enabled(cfg):
        return _off()
    username = session.get("username")
    if not username:
        return jsonify({"error": "Not authenticated"}), 401
    return jsonify({"tokens": user_tokens.list_tokens(cfg, username),
                    "max_days": user_tokens.settings(cfg)["max_days"]})


@user_tokens_bp.route("/api/tokens", methods=["POST"])
def create_token():
    cfg = _config()
    if not user_tokens.enabled(cfg):
        return _off()
    username = session.get("username")
    if not username:
        return jsonify({"error": "Not authenticated"}), 401
    if getattr(g, "potato_token", None) is not None:
        return jsonify({"error": "A token cannot create tokens; sign in to create one."}), 403
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object: {name, days, read_only}"}), 400
    return _call(lambda: (jsonify(user_tokens.create(
        cfg, username=username, name=data.get("name", ""), days=data.get("days"),
        read_only=bool(data.get("read_only")))), 201))


@user_tokens_bp.route("/api/tokens/<token_id>", methods=["DELETE"])
def revoke_my_token(token_id):
    cfg = _config()
    if not user_tokens.enabled(cfg):
        return _off()
    username = session.get("username")
    if not username:
        return jsonify({"error": "Not authenticated"}), 401
    return _call(lambda: jsonify(user_tokens.revoke(cfg, token_id, by=username,
                                                    owner=username)))


def _admin():
    from potato.admin import admin_dashboard
    return admin_dashboard.check_admin_access()


@user_tokens_bp.route("/admin/api/tokens", methods=["GET"])
def admin_list_tokens():
    if not _admin():
        return jsonify({"error": "Admin access required"}), 403
    cfg = _config()
    return jsonify({"enabled": user_tokens.enabled(cfg),
                    "tokens": user_tokens.list_tokens(cfg) if user_tokens.enabled(cfg) else []})


@user_tokens_bp.route("/admin/api/tokens/<token_id>", methods=["DELETE"])
def admin_revoke_token(token_id):
    if not _admin():
        return jsonify({"error": "Admin access required"}), 403
    cfg = _config()
    if not user_tokens.enabled(cfg):
        return _off()
    by = session.get("username") or "admin"
    return _call(lambda: jsonify(user_tokens.revoke(cfg, token_id, by=by)))


@user_tokens_bp.route("/account/tokens", methods=["GET"])
def tokens_page():
    cfg = _config()
    if not user_tokens.enabled(cfg):
        return ("Personal API tokens are not enabled on this server.", 404)
    if not session.get("username"):
        return redirect(request.script_root + "/")
    return render_template("account_tokens.html",
                           username=session.get("username"),
                           prefix=request.script_root,
                           max_days=user_tokens.settings(cfg)["max_days"])
