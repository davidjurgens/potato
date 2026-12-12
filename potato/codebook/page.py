"""
Codebook full-page document view.

A *second* blueprint (no /api prefix) serving the human-facing living
codebook document at ``/codebook``. Kept separate from ``codebook_bp`` so
the page route sits at the site root while the JSON API stays under
``/api/codebook``. Registered in routes.py's blueprint block — a
module-level ``@app.route`` would 404 under the served ``create_app()`` app.

The page is a shell; all content loads via the codebook content API
(``/api/codebook/document`` …), which enforces auth + mode gating. The
page itself redirects unauthenticated users to login and 404s when the
codebook feature is disabled.
"""

from __future__ import annotations

from flask import Blueprint, redirect, render_template, request, session

codebook_page_bp = Blueprint("codebook_page", __name__)


@codebook_page_bp.route("/codebook")
def codebook_document_page():
    from potato.server_utils.config_module import config
    from potato.codebook.api import codebook_enabled
    if not codebook_enabled(config):
        return ("Codebook is not enabled in this deployment.", 404)
    if not session.get("username"):
        return redirect(request.script_root + "/")
    return render_template(
        "codebook_document.html",
        project=config.get("annotation_task_name") or "default",
    )


@codebook_page_bp.route("/codebook/segments")
def codebook_segments_page():
    """Every passage coded with a code, across items: the coded-segments
    view. A shell over ``/api/codebook/segments``, which applies the
    access rules (annotators see their own work)."""
    from potato.server_utils.config_module import config
    from potato.codebook.api import codebook_enabled, _admin_or_adjudicator
    if not codebook_enabled(config):
        return ("Codebook is not enabled in this deployment.", 404)
    if not session.get("username") and not _admin_or_adjudicator():
        return redirect(request.script_root + "/")
    return render_template(
        "codebook_segments.html",
        project=config.get("annotation_task_name") or "default",
        signed_in=bool(session.get("username")),
        prefix=request.script_root,
    )


@codebook_page_bp.route("/codebook/words")
def codebook_words_page():
    """Word frequency and keyword in context over the items the viewer may
    read. A shell over /api/codebook/words and /api/codebook/kwic."""
    from potato.server_utils.config_module import config
    from potato.codebook.api import codebook_enabled, _admin_or_adjudicator
    if not codebook_enabled(config):
        return ("Codebook is not enabled in this deployment.", 404)
    if not session.get("username") and not _admin_or_adjudicator():
        return redirect(request.script_root + "/")
    return render_template(
        "codebook_words.html",
        project=config.get("annotation_task_name") or "default",
        signed_in=bool(session.get("username")),
        prefix=request.script_root,
    )
