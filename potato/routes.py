"""
Flask Routes Module

IMPORT ORDER MATTERS. The handlers below are registered with module-level
``@app.route`` decorators against ``potato.flask_server.app``, and
``create_app()`` rebinds that global to the app it builds. So importing this
module after such an app has served its first request raises Flask's

    AssertionError: The setup method 'route' can no longer be called on the
    application. It has already handled its first request.

which names nothing about Potato and reads as a Flask problem. Import
``potato.routes`` before anything serves. See the note at the ``global app``
line in ``create_app`` and ``tests/unit/test_routes_import_order.py``.

All the route handlers for the Flask server, covering:
- User authentication and session management
- Navigation between annotation phases
- Form handling and validation
- Annotation submission and processing
- User registration and management
- Admin dashboard functionality
- API endpoints for frontend integration

The routes handle the complete annotation workflow from initial login
through completion, including consent, instructions, training, annotation,
and post-study phases. They also provide admin functionality for monitoring
progress and managing the annotation system.

Key Features:
- Session-based authentication with timeout management
- Multi-phase workflow support with configurable phases
- Annotation submission with validation and persistence
- AI hint integration for improved annotation quality
- Admin dashboard with comprehensive statistics
- API endpoints for real-time frontend updates
- Error handling and user feedback
"""
from __future__ import annotations

import json
import math
import re
import logging
import traceback
import datetime
from datetime import timedelta
from flask import (Flask, Response, session, render_template, request,
                   redirect, url_for, jsonify, make_response,
                   after_this_request)
import threading
import time
import uuid

# Import from the main flask_server.py module
from potato.flask_server import (
    app, config, logger,
    get_user_state_manager, get_user_state, get_item_state_manager,
    init_user_state, UserAuthenticator, UserPhase,
    move_to_prev_instance, move_to_next_instance, go_to_id,
    get_annotations_for_user_on, get_span_annotations_for_user_on,
    _instance_meets_required_annotation_rules, _scheme_is_required,
    render_page_with_annotations, get_current_page_html,
    validate_annotation, parse_html_span_annotation, Label, SpanAnnotation,
    get_users, get_total_annotations, update_annotation_state,
    get_ai_cache_manager,
    get_users, get_total_annotations, update_annotation_state, ai_hints,
    get_training_instances, get_training_correct_answers, get_training_explanation,
    get_training_instance_categories, get_prolific_study, get_keyword_highlight_patterns,
    get_keyword_highlight_settings
)

# Import admin dashboard functionality
from potato.admin import admin_dashboard

from potato.authentication import SSO_PASSWORD_ACCOUNT_REFUSAL

# Import span color functions
from potato.ai.ai_help_wrapper import generate_ai_help_html
from potato.ai.ai_prompt import get_ai_prompt
from potato.server_utils.schemas.span import get_span_color, set_span_color, SPAN_COLOR_PALETTE
from potato.server_utils.i18n import UI_LANG_DEFAULTS, resolve_ui_language, ui_text
from potato.server_utils.public_errors import log_failure, public_error, user_message
from potato.server_utils.annotation_values import required_label_set, value_has_answer
from potato.server_utils.annotation_keys import (
    split_annotation_key, is_selection_marker, unsafe_schema_name)

# Import annotation history
from potato.annotation_history import AnnotationHistoryManager
from potato.logging_config import is_ui_debug_enabled, get_debug_log_settings

# Import quality control
from potato.quality_control import get_quality_control_manager

# Import adjudication
from potato.adjudication import (
    get_adjudication_manager, AdjudicationDecision, annotator_aliases,
    blind_item_dict, blind_annotator_signals, unblind_user_id)

# Import diversity manager
from potato.diversity_manager import get_diversity_manager

import os
from potato.item_state_management import Item
from potato.user_state_management import TrainingState
from potato.flask_server import (get_displayed_text, apply_conjoint_profiles,
                                  annotator_record)


def _qc_answer_payload(annotations: dict):
    """Flatten a `/updateinstance` annotations payload for QC and webhooks.

    Returns ``(all_annotations, final_by_schema)``. A function rather than
    inline in the route so the shape quality control grades is the one tests
    feed it.
    """
    all_annotations = {}
    final_by_schema = {}
    for key, value in (annotations or {}).items():
        # Parse schema:label format. `:::` first -- it is the form
        # this route's own refusal message asks callers to send, and
        # splitting on the first colon reads its label as "::Sincere".
        parsed = split_annotation_key(key)
        if parsed is not None:
            schema_name, label_name = parsed
            all_annotations[schema_name] = value
            # ALSO keep the label. The annotation page happens to put
            # it in the value as well, so collapsing to `schema` looked
            # lossless; anything posting what the form element holds
            # sends `{"sarcasm:Sincere": "on"}`, and this threw away
            # the only copy of the answer. Grading then compared the
            # expected label against the string "on" and failed every
            # check and gold item, however well they were answered.
            # Both keys are kept because the bare one is what the
            # webhook payload and auto-promotion have always carried.
            all_annotations[key] = value
            # What the annotator ends up with, as a LABEL. The value
            # beside it is the form's own marker ("on"), and
            # `suggestion_accepted` holds a label -- comparing the two
            # is the whole point of recording both.
            final_by_schema[schema_name] = (
                label_name if is_selection_marker(value) else value)
        else:
            all_annotations[key] = value
    return all_annotations, final_by_schema


def _chosen_labels(annotations: dict, types: Optional[dict] = None) -> dict:
    """See potato.server_utils.annotation_keys.chosen_labels."""
    from potato.server_utils.annotation_keys import chosen_labels
    return chosen_labels(annotations, types)


def _inject_quality_control_item_if_needed(username, user_state):
    """Delegates to `server_utils.quality_control_injection`.

    It moved there so `/pocket/api/batch` could call it too. A blueprint cannot
    import this module at request time -- the `@app.route` decorators re-run and
    Flask refuses -- so the shared logic has to live somewhere neither surface
    owns.
    """
    from potato.server_utils.quality_control_injection import (
        inject_quality_control_item_if_needed,
    )

    return inject_quality_control_item_if_needed(username, user_state, config)


def _has_annotated_all_assigned(user_state) -> bool:
    """Whether every item this user holds has been annotated.

    Distinct from holding nothing: a user who drained their queue still HOLDS
    those items, so a check on assignment count alone reads them as busy
    forever.
    """
    try:
        assigned = set(user_state.get_assigned_instance_ids() or ())
    except Exception:
        return False
    if not assigned:
        return False
    try:
        annotated = set(user_state.get_annotated_instance_ids() or ())
    except Exception:
        return False
    return assigned.issubset(annotated)


def _qc_blocked(username) -> bool:
    """Whether attention checks have blocked this user. False when QC is off."""
    try:
        from potato.quality_control import get_quality_control_manager
        qc_manager = get_quality_control_manager()
        return bool(qc_manager is not None and qc_manager.is_user_blocked(username))
    except Exception:
        logger.error("Could not read the quality-control block state for %s", username,
                     exc_info=True)
        return False


def _unmet_required_labels(user_state) -> list:
    """Questions on the current phase page whose required answer was not given.

    A consent question declares ``label_requirement.required_label`` (for
    example "I agree"). The page enforced it in the browser only, and the
    route advanced on any POST, so a participant who answered "I disagree"
    reached the annotation phase with one crafted request.

    A question marked ``required: true`` needs any answer. That was checked in
    the browser only, so a bare POST to /prestudy skipped a required screener
    question, and an ``exit_when`` rule on it never ran. A question hidden by
    its own ``display_logic`` is skipped, as on annotation pages.
    """
    phase, page = user_state.get_current_phase_and_page()
    schemes = (config.get("_phase_page_schemes") or {}).get(page) or []
    if not schemes:
        return []
    stored = (getattr(user_state, "phase_to_page_to_label_to_value", {}) or {}).get(phase, {}).get(page, {}) or {}
    selected = {}
    kinds = {sc.get("name"): sc.get("annotation_type") for sc in schemes if isinstance(sc, dict)}
    for label, value in stored.items():
        if value is None or value is False:
            continue
        if isinstance(value, str) and value.strip().lower() in ("", "false", "off"):
            continue
        # An empty JSON structure from a cleared widget is not an answer.
        if not value_has_answer(value, kinds.get(label.get_schema(), ""), label.get_name()):
            continue
        chosen = selected.setdefault(label.get_schema(), set())
        chosen.add(label.get_name())
        # A phase question can also be posted as {"age_consent": "I agree"},
        # with the answer in the value.
        if isinstance(value, str):
            chosen.add(value)
    hidden = set()
    if any(s.get("display_logic") for s in schemes):
        try:
            from potato.server_utils.display_logic import compute_hidden_schemas
            from potato.server_utils.phase_flow import collect_flow_answers
            hidden = compute_hidden_schemas(schemes, collect_flow_answers(config, user_state))
        except Exception:
            logger.warning("display_logic could not be evaluated on %s; every "
                           "required question there counts as visible", page,
                           exc_info=True)
    unmet = []
    # "Nothing to mark here" on this page (schemas/nothing_option.py).
    get_nothing = getattr(user_state, "get_nothing_schemas", None)
    nothing = get_nothing(f"__phase_page__:{page}") if get_nothing else set()
    from potato.server_utils.schemas.nothing_option import offers_nothing_option
    for scheme in schemes:
        name = scheme.get("name")
        if name in hidden:
            continue
        if name in nothing and offers_nothing_option(scheme):
            continue
        required = required_label_set(scheme)
        if required:
            if not (selected.get(name, set()) & required):
                unmet.append(name)
        elif _scheme_is_required(scheme) and not selected.get(name):
            unmet.append(name)
        elif scheme.get("annotation_type") == "text" and _phase_text_too_short(
                scheme, stored, name):
            unmet.append(name)
    return unmet


def _phase_text_too_short(scheme, stored, name) -> bool:
    """Whether a text question on a phase page holds text below ``min_chars``."""
    from potato.server_utils.schemas.textbox import short_text_labels
    given = {label.get_name(): value for label, value in stored.items()
             if label.get_schema() == name}
    return bool(short_text_labels(scheme, given, _scheme_is_required(scheme)))


def _drop_hidden_phase_answers(user_state) -> None:
    """Forget answers to questions the page hides from this participant.

    `display_logic` hides a question in the browser, but a POST that answered
    it anyway was stored: participants in one condition had answers to a
    question only the other condition sees. Run as the page is left, once its
    answers are final.
    """
    phase, page = user_state.get_current_phase_and_page()
    schemes = (config.get("_phase_page_schemes") or {}).get(page) or []
    if not any(isinstance(s, dict) and s.get("display_logic") for s in schemes):
        return
    try:
        from potato.server_utils.display_logic import compute_hidden_schemas
        from potato.server_utils.phase_flow import collect_flow_answers
        hidden = compute_hidden_schemas(schemes, collect_flow_answers(config, user_state))
    except Exception:
        logger.warning("display_logic could not be evaluated on %s; its answers "
                       "are kept as given", page, exc_info=True)
        return
    # A "Nothing to mark here" tick on a hidden question goes too.
    if hidden and hasattr(user_state, "get_nothing_schemas"):
        key = f"__phase_page__:{page}"
        ticked = user_state.get_nothing_schemas(key)
        if ticked & set(hidden):
            user_state.set_nothing_schemas(key, ticked - set(hidden))
    stored = (getattr(user_state, "phase_to_page_to_label_to_value", {}) or {}).get(
        phase, {}).get(page)
    if not hidden or not stored:
        return
    dropped = [label for label in list(stored) if label.get_schema() in hidden]
    for label in dropped:
        del stored[label]
    if dropped:
        logger.info("Dropped %d answer(s) to hidden question(s) %s on %s",
                    len(dropped), sorted({l.get_schema() for l in dropped}), page)


def _refuse_unmet_phase_page(username, user_state):
    """The response that keeps a participant on a page with an unmet
    required answer, or None when the page may be left."""
    # A runtime page (jsPsych, OSWeb, ...) is left only by its own finish
    # call, once the run's data is stored. Without this a bare POST to
    # /prestudy, or a leaked next_instance, would skip the task.
    from potato.runtimes.phase import is_complete, runtime_pages
    _page = user_state.get_current_phase_and_page()[1]
    if _page in runtime_pages(config) and not is_complete(user_state, _page):
        logger.warning("%s tried to leave task page %s before finishing it",
                       username, _page)
        return get_current_page_html(config, username), 400
    unmet = _unmet_required_labels(user_state)
    if not unmet:
        _drop_hidden_phase_answers(user_state)
        return None
    logger.warning("%s tried to leave %s without the required answer to %s",
                   username, user_state.get_current_phase_and_page()[1], unmet)
    return get_current_page_html(config, username), 400


def _reclaim_blocked_user_assignments(username, user_state, current_instance_id=None):
    """Release unannotated assignments after a user is blocked."""
    item_manager = get_item_state_manager()
    preserve_completed = item_manager.should_preserve_completed_annotations("quality_control_block")

    if current_instance_id:
        user_state.clear_instance_annotations(current_instance_id)

    reclaimed = item_manager.reclaim_unannotated_assignments_for_user(
        user_state,
        reason="quality_control_block",
        preserve_completed_annotations=preserve_completed,
    )

    if reclaimed:
        logger.info(
            "Reclaimed %d unannotated assignments from blocked user %s",
            len(reclaimed),
            username,
        )

    try:
        get_user_state_manager().save_user_state(user_state)
    except Exception as e:
        logger.warning("Could not persist blocked-user assignment reclaim for %s: %s", username, e)

    return reclaimed


def get_debug_phase_target(debug_phase: str) -> tuple:
    """
    Parse the debug_phase string and find the matching phase and page.

    The debug_phase can be:
    - A phase type name like "annotation", "prestudy", "poststudy"
    - A specific page name within a phase (e.g., "consent_page_1")

    Args:
        debug_phase: The debug phase string from config

    Returns:
        tuple: (UserPhase, page_name) or (None, None) if not found
    """
    if not debug_phase:
        return None, None

    usm = get_user_state_manager()

    # First, try to match as a phase type (case-insensitive)
    try:
        phase = UserPhase.fromstr(debug_phase)
        # Check if this phase exists in the config
        if phase in usm.phase_type_to_name_to_page:
            pages = list(usm.phase_type_to_name_to_page[phase].keys())
            if pages:
                return phase, pages[0]
        # Special handling for ANNOTATION phase which is always available
        if phase == UserPhase.ANNOTATION:
            return phase, "annotation"
        return None, None
    except (ValueError, KeyError):
        pass

    # If not a phase type, search for it as a page name
    for phase_type, pages_dict in usm.phase_type_to_name_to_page.items():
        for page_name in pages_dict.keys():
            if page_name.lower() == debug_phase.lower():
                return phase_type, page_name

    logger.warning(f"Debug phase '{debug_phase}' not found in configured phases")
    return None, None


def apply_debug_phase_skip(user_id: str) -> bool:
    """
    Apply debug phase skip if configured.

    Args:
        user_id: The user ID to apply the skip for

    Returns:
        bool: True if skip was applied, False otherwise
    """
    debug_phase = config.get("debug_phase")
    if not debug_phase:
        return False

    phase, page = get_debug_phase_target(debug_phase)
    if phase is None:
        logger.warning(f"Could not apply debug phase skip: '{debug_phase}' not found")
        return False

    usm = get_user_state_manager()
    user_state = usm.get_user_state(user_id)

    if user_state:
        user_state.advance_to_phase(phase, page)
        logger.info(f"Debug: Skipped user '{user_id}' to phase '{phase.value}', page '{page}'")
        return True

    return False

# Admin API key resolution — delegated to shared utility
from potato.server_utils.admin_key import (
    get_admin_api_key as _get_admin_api_key,
    validate_admin_api_key as _validate_admin_api_key,
    request_is_local,
)

def get_admin_api_key():
    """Get the admin API key. See potato.server_utils.admin_key for details."""
    return _get_admin_api_key(config)

def _caller_presented_admin_key() -> bool:
    """True when this request carried the real admin key.

    Distinguishes "authorized because they hold the key" from "authorized by
    the debug bypass or an RBAC role", which decides whether echoing the key
    back discloses anything.
    """
    import hmac as _hmac
    try:
        from potato.server_utils.admin_key import session_admin_key
        supplied = request.headers.get('X-API-Key') or session_admin_key(session, config)
    except RuntimeError:
        return False
    if not supplied:
        return False
    expected = get_admin_api_key()
    if not expected:
        return False
    return _hmac.compare_digest(str(supplied), str(expected))


def validate_admin_api_key(provided_key: str, permission: str = None) -> bool:
    """Authorize an admin request.

    ``permission`` names what the route does. It defaults to reading the
    dashboard; routes that change accounts or settings pass a stronger one, so
    a role that may only look at the dashboard cannot reset passwords.

    Backward compatible: a valid shared admin API key (or debug mode) always
    passes. Additionally, a logged-in user holding the RBAC
    ``view_admin_dashboard`` permission is authorized without the key, so
    role-based admins can use the admin endpoints. This single wrapper routes
    every inline admin guard in this module through RBAC without touching each
    call site.
    """
    if _validate_admin_api_key(provided_key, config):
        return True
    # Consult RBAC for the current logged-in user, when in a request context.
    try:
        from potato.server_utils.rbac import get_rbac_manager, Permission
        return get_rbac_manager().check(
            permission or Permission.VIEW_ADMIN_DASHBOARD, request, session
        )
    except Exception:
        return False


# -------------------------------------------------------------------
# Media endpoints that fetch a caller-supplied URL
# -------------------------------------------------------------------

#: Endpoints whose body is a whole experiment's data; they enforce their
#: own size (the page's max_data_mb) up to runtimes.routes.READ_CEILING.
_LARGE_BODY_ENDPOINTS = frozenset({"runtime_trial", "runtime_finish", "runtime_continue"})


def _raise_body_limit_for_runtime_data():
    if request.endpoint in _LARGE_BODY_ENDPOINTS:
        from potato.runtimes.routes import READ_CEILING
        try:
            request.max_content_length = READ_CEILING  # Flask 3.1+
        except AttributeError:
            pass
    return None


def _admin_frame_guard(response):
    path = request.path
    if (path == "/admin" or path.startswith("/admin/")) and \
            response.mimetype == "text/html":
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return response


def _proxied_media_type(upstream):
    """The Content-Type to send for bytes fetched from a remote host:
    the upstream's own for audio and video, octet-stream for anything else."""
    base = (upstream or "").split(";")[0].strip().lower()
    if base.startswith(("audio/", "video/")):
        return upstream
    return "application/octet-stream"


def media_login_required(f):
    """Require an authenticated session on an endpoint that fetches a URL.

    These are not covered by the global `before_request` gate: it whitelists
    the bare "/api/" prefix, so it never runs for any route under it. They were
    therefore reachable by anyone who could open the port, and each one asks
    the server to fetch a URL the caller chose.

    Answers 401 JSON rather than redirecting; every caller is XHR from the
    annotation page, and a 302 to the login HTML reads as success to a JSON
    client.
    """
    from functools import wraps

    @wraps(f)
    def decorated(*args, **kwargs):
        # Debug lets these answer without a login, as debug_grants_admin
        # does, only for requests from this machine: each one fetches a URL
        # the caller chose.
        if 'username' not in session and not (
                config.get("debug", False) and request_is_local(request)):
            return jsonify({"error": "Authentication required"}), 401
        return f(*args, **kwargs)
    return decorated


def _media_url_allowlist():
    """Hosts an operator has declared safe for server-side media fetches."""
    allow = config.get("media_url_allowlist") or []
    return list(allow) if isinstance(allow, (list, tuple)) else [allow]


# -------------------------------------------------------------------
# Local media file serving
# -------------------------------------------------------------------

def serve_media(filepath):
    """Serve a local media file from the project's media directory.

    Serves files from a ``media/`` directory (or custom path set via
    ``media_directory`` in config) relative to the task directory.  This
    lets data files reference local images, audio, and video with paths
    like ``/media/image_01.jpg`` instead of requiring external URLs.
    """
    from flask import send_from_directory, abort

    from potato.media.paths import resolve_media_path

    # One traversal guard, shared with the media proxy and the critique
    # service (potato/media/paths.py) -- it used to be written out separately
    # in each, which is how they drift.
    media_dir, requested = resolve_media_path(config, filepath, context="Media")
    if media_dir is None:
        # A server file inside the media directory (media_directory ".") is a
        # 404 like a hidden one, so a refusal does not confirm it exists; a
        # path that leaves the directory stays a 403.
        from potato.media.paths import media_root
        root = media_root(config)
        inside = (not os.path.isabs(str(filepath))) and os.path.realpath(
            os.path.join(root, str(filepath))).startswith(root + os.sep)
        abort(404 if inside else 403)

    if not os.path.isfile(requested):
        abort(404)

    # Hidden files and folders are never media: with media_directory "."
    # they would include .potato/ (the study's assistance secret, databases)
    # and .git/. Checked on the resolved path, so a link cannot get round it.
    relative = os.path.relpath(requested, media_dir)
    if any(part.startswith(".") for part in relative.split(os.sep)):
        abort(404)

    # A listening test's stimuli are heard only through their opaque slot
    # URLs; serving them here would let a participant match files by hash.
    from potato.listening.blind import is_protected_media
    if is_protected_media(config, requested):
        abort(404)

    # DICOM and NIfTI headers carry patient information that the volume
    # routes filter (display_tags); handing out the raw file would bypass
    # that. An administrator who wants downloads opts in.
    if not config.get("serve_raw_medical_files"):
        from potato.media.volumes import is_raw_medical_file
        if is_raw_medical_file(requested):
            logger.warning("Refused raw medical file %s (serve_raw_medical_files "
                           "is off)", filepath)
            abort(403)

    # A .gz file is served as the bytes on disk. Left to its guess, Flask sends
    # `Content-Encoding: gzip` for one, and the browser then inflates it before
    # the page sees it -- which breaks every reader that indexes into the
    # compressed file: a bgzipped VCF or BED read through its .tbi index takes
    # byte ranges of the compressed stream (genome_locus / igv.js), and a
    # gzipped structure is inflated by the viewer itself.
    # (.svgz keeps the header: an <img> needs it to draw one.)
    import mimetypes
    _type, encoding = mimetypes.guess_type(filepath)
    raw_bytes = bool(encoding) and not filepath.lower().endswith(".svgz")
    response = send_from_directory(
        media_dir, filepath,
        mimetype="application/octet-stream" if raw_bytes else None)
    # Range support exists and worked -- a range request gets 206 with a
    # correct Content-Range -- and was never advertised on the 200. Chrome's
    # media element probes with a range regardless, which is why seeking always
    # worked and why this went unnoticed; anything that reads the header first
    # takes its absence at its word.
    response.headers.setdefault("Accept-Ranges", "bytes")
    # Media is project data, and it can come from an import of someone
    # else's export, so it is never run as the server's own page: no type
    # sniffing, and a document type (HTML, SVG, XML) opened directly gets an
    # opaque origin with no scripts. An <img> of an SVG is unaffected; a
    # codebook page opened in a tab still renders.
    response.headers["X-Content-Type-Options"] = "nosniff"
    if os.path.splitext(filepath.lower())[1] in _ACTIVE_MEDIA_SUFFIXES:
        response.headers["Content-Security-Policy"] = "sandbox"
    return response


def _logged_keys(value):
    """What a debug line may say about a request body: its keys, never the
    values. Answers include survey responses, and a sensitive-questions page
    is designed so that no single answer is recorded in the clear."""
    if isinstance(value, dict):
        return sorted(str(k) for k in value)
    return type(value).__name__


def _media_nosniff(response):
    """nosniff on every /media response, errors included: a 403, 404 or 416
    comes from abort() or send_from_directory, and a 405 from routing, before
    serve_media sets its headers."""
    from flask import request
    if request.path.startswith("/media/"):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


#: Media types a browser runs as a document (scripts, same-origin requests).
_ACTIVE_MEDIA_SUFFIXES = {".html", ".htm", ".xhtml", ".xht", ".svg", ".svgz", ".xml",
                          ".xsl", ".xslt", ".mht", ".mhtml", ".shtml"}


def serve_plugin_static(plugin, filepath):
    """A static file from a loaded plugin's assets folder (potato/plugins.py).

    Only plugins the config loaded have a folder here; send_from_directory
    refuses paths that leave it.
    """
    from flask import send_from_directory, abort

    from potato.plugins import static_folder

    folder = static_folder(plugin)
    if folder is None:
        abort(404)
    return send_from_directory(folder, filepath)


def serve_trace_screenshot(filepath):
    """Serve a static agent-trace screenshot referenced by trace data.

    ``web_agent_trace`` / visual trace data set ``screenshot_url`` to a path
    relative to the example (e.g. ``screenshots/step_000.png``), which the
    browser requests as ``/screenshots/...``.  Without this route those
    requests 404 and every step image + filmstrip thumbnail breaks.  Files
    resolve against ``task_dir`` (the runtime CWD) with path-traversal
    containment, mirroring ``serve_media``.
    """
    from flask import send_from_directory, abort

    task_dir = config.get("task_dir", ".")
    base_dir = os.path.realpath(task_dir)
    screenshots_root = os.path.realpath(os.path.join(base_dir, "screenshots"))

    requested = os.path.realpath(os.path.join(screenshots_root, filepath))
    if not (requested == screenshots_root
            or requested.startswith(screenshots_root + os.sep)):
        logger.warning(f"Screenshot path traversal blocked: {filepath}")
        abort(403)

    if not os.path.isfile(requested):
        abort(404)

    # A trace bundle is often someone else's export, so the same rule as
    # /media: no sniffing, and an SVG or HTML file opened in a tab runs in a
    # sandbox, not as Potato with the viewer's session.
    response = send_from_directory(screenshots_root, filepath)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if os.path.splitext(filepath.lower())[1] in _ACTIVE_MEDIA_SUFFIXES:
        response.headers["Content-Security-Policy"] = "sandbox"
    return response


@app.route("/", methods=["GET", "POST"])
def home():
    """
    Handle requests to the home page.

    This route serves as the main entry point for the annotation platform.
    It handles session management, user authentication, and phase routing
    based on the user's current state in the annotation workflow.

    Features:
    - Session validation and timeout management
    - User authentication and state initialization
    - Phase-based routing to appropriate pages
    - Survey flow management
    - Progress tracking and validation
    - URL-direct login for crowdsourcing platforms (Prolific, MTurk, etc.)

    Returns:
        flask.Response: Rendered template or redirect based on user state

    Side Effects:
        - May initialize new user state
        - May advance user phases
        - May clear invalid sessions
    """
    logger.debug("Processing home page request")

    # In debug mode with debug_phase, auto-login and skip to the specified phase
    if config.get("debug") and config.get("debug_phase") and 'username' not in session:
        debug_user = "debug_user"
        logger.info(f"Debug mode: Auto-logging in as '{debug_user}' and skipping to phase '{config.get('debug_phase')}'")

        # Auto-register the debug user if needed
        user_authenticator = UserAuthenticator.get_instance()
        if not user_authenticator.is_valid_username(debug_user):
            user_authenticator.add_user(debug_user, None)

        # Set session
        session['username'] = debug_user
        session.permanent = True

        # Initialize user state and apply debug phase skip
        usm = get_user_state_manager()
        if not usm.has_user(debug_user):
            usm.add_user(debug_user)

        # Apply the debug phase skip
        apply_debug_phase_skip(debug_user)

        # Redirect to home to process the new session
        return redirect(url_for("home"))

    # Check if user has an active session
    if 'username' not in session:
        # Check for crowd-provider login (Prolific, MTurk, generic panels, etc.)
        login_config = config.get('login', {})
        login_type = login_config.get('type', 'standard')

        provider = _link_login_provider()

        if provider is not None:
            # Handle platform preview mode (e.g. MTurk worker hasn't accepted the HIT)
            if provider.is_preview(request.args):
                logger.info("Crowd platform preview mode detected - showing preview page")
                return provider.preview_response()

            identity = provider.extract_identity(request.args)
            if identity is not None:
                username = identity.worker_id
                logger.info(f"URL-direct login: user={username}, "
                            f"session_id={identity.session_id}, study_id={identity.study_id}")

                # Auto-register and login the user
                user_authenticator = UserAuthenticator.get_instance()

                # The link carries a worker id and no credential. An account
                # that signs in with a password or an identity provider (a
                # researcher, an admin) is not a crowd worker, and naming it
                # in a link must not sign in as it.
                from potato.server_utils.rbac import is_reserved_username
                if is_reserved_username(username) or (
                        user_authenticator.is_valid_username(username)
                        and user_authenticator.has_credential(username)):
                    # A name the config gives a role is never a crowd
                    # worker's: a link carries no credential, so naming it
                    # would hand the role to whoever wrote the link.
                    logger.warning("Refused URL-direct login for %r: the account "
                                   "signs in with a password or SSO, or holds a "
                                   "role", username)
                    return render_template(
                        "home.html",
                        login_error="This account signs in with a password, not a study link.",
                        title=config.get("annotation_task_name", "Annotation Platform")), 403

                # A worker id is not a secret: it shows in a participant's
                # profile, in messages and in the platform's exports. The
                # session id the platform puts in the link is per submission,
                # so the account is bound to the first one seen, and a link
                # carrying the same worker id with another session id (or
                # none) is refused instead of signing in as that worker.
                if user_authenticator.is_valid_username(username):
                    stored = (getattr(user_authenticator.auth_backend, "user_data", {})
                              or {}).get(username) or {}
                    bound = stored.get("prolific_session_id")
                    if bound and identity.session_id != bound:
                        logger.warning("Refused URL-direct login for %r: the link's "
                                       "session id differs from the account's", username)
                        return render_template(
                            "home.html",
                            login_error=("This study link does not match the one this "
                                         "account started with. Use your original link."),
                            title=config.get("annotation_task_name", "Annotation Platform")), 403

                # Add user if not exists (passwordless for URL-direct)
                if not user_authenticator.is_valid_username(username):
                    # crowd_provider records which platform the worker came
                    # from; the admin crowd tab reads it. The prolific_* keys
                    # are historical and are written for every provider.
                    result = user_authenticator.add_user(username, None,
                                                         prolific_session_id=identity.session_id,
                                                         prolific_study_id=identity.study_id,
                                                         crowd_provider=provider.name,
                                                         mturk_assignment_id=identity.extra.get('assignmentId'),
                                                         mturk_hit_id=identity.extra.get('hitId'))
                    logger.debug(f"Auto-registered URL-direct user {username}: {result}")
                    if result != "Success":
                        logger.warning("Refused URL-direct login for %r: %s", username, result)
                        return render_template(
                            "home.html", login_error=result,
                            title=config.get("annotation_task_name", "Annotation Platform")), 403

                # Set session
                session['username'] = username
                session.permanent = True

                # Generalized crowd keys plus the historical prolific_*/mturk_*
                # keys, which admin.py and older templates still read.
                session['crowd_provider'] = provider.name
                if identity.session_id:
                    session['crowd_session_id'] = identity.session_id
                    session['prolific_session_id'] = identity.session_id
                if identity.study_id:
                    session['crowd_study_id'] = identity.study_id
                    session['prolific_study_id'] = identity.study_id
                if identity.extra:
                    session['crowd_extra'] = dict(identity.extra)
                if identity.extra.get('assignmentId'):
                    session['mturk_assignment_id'] = identity.extra['assignmentId']
                if identity.extra.get('hitId'):
                    session['mturk_hit_id'] = identity.extra['hitId']
                if identity.extra.get('turkSubmitTo'):
                    session['mturk_submit_to'] = identity.extra['turkSubmitTo']

                # Initialize user state if needed
                if not get_user_state_manager().has_user(username):
                    logger.debug(f"Initializing user state for URL-direct user: {username}")
                    init_user_state(username)

                # Get the user state and set to first phase
                usm = get_user_state_manager()
                user_state = usm.get_user_state(username)

                if user_state:
                    # Record platform metadata with the user state so annotation
                    # output can be joined with the platform's submission records
                    if not hasattr(user_state, 'crowd_metadata') or user_state.crowd_metadata is None:
                        user_state.crowd_metadata = {}
                    user_state.crowd_metadata['provider'] = provider.name
                    user_state.crowd_metadata['worker_id'] = username
                    if identity.session_id:
                        user_state.crowd_metadata['session_id'] = identity.session_id
                    if identity.study_id:
                        user_state.crowd_metadata['study_id'] = identity.study_id
                    for extra_key, extra_value in identity.extra.items():
                        user_state.crowd_metadata[extra_key] = extra_value

                    # Set user to the first phase if they're in LOGIN
                    # Use advance_phase() which properly looks up the first page
                    # for the phase (fixes issue #113: page was None for phased workflows)
                    if user_state.get_phase() == UserPhase.LOGIN:
                        logger.debug(f"Advancing URL-direct user {username} past LOGIN phase")
                        usm.advance_phase(username)

                    # Assign instances if user doesn't have any
                    if not user_state.has_assignments():
                        logger.debug(f"Assigning instances to URL-direct user {username}")
                        get_item_state_manager().assign_instances_to_user(user_state)

                    # Platform-side arrival tracking (e.g. Prolific API session tracking)
                    try:
                        provider.on_arrival(identity)
                    except Exception as e:
                        logger.warning(f"Crowd provider arrival tracking failed: {e}")

                # Redirect to home to process the now-logged-in user
                return redirect(url_for("home"))

            else:
                # URL-direct login configured but no participant ID in URL
                url_argument = provider.id_param()
                logger.warning(f"URL-direct login configured but '{url_argument}' not found in URL")
                return render_template("error.html",
                                      message=f"Missing required URL parameter: {url_argument}. "
                                              f"Please access this page through your crowdsourcing platform.")

        logger.debug("No active session, rendering login page")
        return render_template("home.html",
                              title=config.get("annotation_task_name", "Annotation Platform"),
                              require_password=config.get("require_password", True),
                              **_sso_login_context())

    user_id = session['username']
    logger.debug(f"Active session for user: {user_id}")

    # Get user state and validate it exists
    user_state = get_user_state(user_id)
    if user_state is None:
        logger.warning(f"User {user_id} not found in user state")
        session.clear()
        return redirect(url_for("auth"))

    # Get the current phase of the user and route accordingly
    phase = user_state.get_phase()
    logger.debug(f"User phase: {phase}")

    # Route to appropriate phase handler based on current phase
    if phase == UserPhase.LOGIN:
        return auth() #redirect(url_for("auth"))
    elif phase == UserPhase.CONSENT:
        return consent() #redirect(url_for("consent"))
    elif phase == UserPhase.PRESTUDY:
        return prestudy() #redirect(url_for("prestudy"))
    elif phase == UserPhase.INSTRUCTIONS:
        return instructions() #redirect(url_for("instructions"))
    elif phase == UserPhase.TRAINING:
        return training() #redirect(url_for("training"))
    elif phase == UserPhase.ANNOTATION:
        return annotate() # redirect(url_for("annotate"))
    elif phase == UserPhase.POSTSTUDY:
        return poststudy() #redirect(url_for("poststudy"))
    elif phase == UserPhase.DONE:
        return done() #redirect(url_for("done"))

    logger.error(f"Invalid phase for user {user_id}: {phase}")
    return render_template("error.html", message="Invalid application state")


def _resume_authenticated_login_phase(username):
    """Resume an existing state that never advanced past authentication."""
    manager = get_user_state_manager()
    user_state = manager.get_user_state(username)
    if user_state is not None and user_state.get_phase() == UserPhase.LOGIN:
        # Use the configured flow so consent/instructions are not skipped.
        manager.advance_phase(username)
        manager.save_user_state(user_state)


@app.route("/auth", methods=["GET", "POST"])
def auth():
    """
    Handle authentication requests.

    This route manages user authentication for the annotation platform.
    It supports both password-based and passwordless authentication modes
    depending on the system configuration.

    Features:
    - Session validation and management
    - User authentication against configured backends
    - User state initialization for new users
    - Error handling and user feedback
    - Redirect logic based on authentication success

    Returns:
        flask.Response: Rendered template or redirect

    Side Effects:
        - May create new user sessions
        - May initialize new user states
        - May clear existing sessions
    """
    # Check if user is already logged in
    if 'username' in session and get_user_state_manager().has_user(session['username']):
        _resume_authenticated_login_phase(session['username'])
        logger.debug(f"User {session['username']} already logged in, redirecting to annotate")
        return redirect(url_for("annotate"))

    # Handle POST requests for user authentication
    if request.method == "POST":
        user_id = request.form.get("email")
        password = request.form.get("pass")

        logger.debug(f"Login attempt for user: {user_id}")

        # Get require_password setting
        require_password = config.get("require_password", True)

        # Validate that user ID is provided
        if not user_id:
            logger.warning("Login attempt with empty user_id")
            return render_template("home.html",
                                  login_error="User ID is required",
                                  title=config.get("annotation_task_name", "Annotation Platform"),
                                  require_password=require_password)

        # A declared machine's id is not a sign-in a person may use, with a
        # password or without one (see /register).
        from potato.annotator_origin import web_login_refused
        if web_login_refused(config, user_id):
            logger.warning("Refused sign-in as '%s': it is a declared machine "
                           "annotator", user_id)
            return render_template("home.html",
                                   login_error="That username is reserved on this task.",
                                   title=config.get("annotation_task_name", "Annotation Platform"),
                                   require_password=require_password), 403

        # A name the config gives a role (rbac.user_role_assignments,
        # adjudication.adjudicator_users, user_roles) is never signed in
        # without a password: the role is attached to the bare name, so the
        # first person to type it would hold it.
        # The account is issued by an administrator (POST
        # /admin/create_reset_token) and signs in with its password even on
        # a passwordless study; the form shows the password field for it.
        from potato.server_utils.rbac import is_reserved_username
        if not require_password and is_reserved_username(user_id):
            _auth = UserAuthenticator.get_instance()
            # The backend, not UserAuthenticator.authenticate: in passwordless
            # mode that one ignores the password, so any text signed in.
            if not (password and _auth.is_valid_username(user_id)
                    and _auth.has_credential(user_id)
                    and _auth.auth_backend.authenticate(user_id, password)):
                logger.warning("Refused passwordless sign-in as '%s': the name "
                               "holds a role", user_id)
                return render_template("home.html",
                                       login_error=("This account signs in with a password. "
                                                    "Ask the study administrator for a "
                                                    "sign-up link if you have none."),
                                       login_email=user_id,
                                       title=config.get("annotation_task_name",
                                                        "Annotation Platform"),
                                       require_password=True), 403

        # In passwordless mode, auto-register new users
        if not require_password:
            user_authenticator = UserAuthenticator.get_instance()
            if not user_authenticator.is_valid_username(user_id):
                logger.info(f"Auto-registering new user in passwordless mode: {user_id}")
                result = user_authenticator.add_user(user_id, None)
                if result != "Success":
                    return render_template("home.html",
                                          login_error=result,
                                          title=config.get("annotation_task_name", "Annotation Platform"),
                                          require_password=require_password)

        # Repeated failures back off (potato/server_utils/sign_in_throttle).
        from potato.server_utils import sign_in_throttle as _throttle
        _wait = _throttle.wait_seconds(request.remote_addr or "", user_id)
        if _wait:
            logger.warning("Sign-in for %r refused for %ss after repeated failures",
                           user_id, _wait)
            response = make_response(render_template(
                "home.html",
                login_error="Too many failed sign-ins. Try again in a few minutes.",
                title=config.get("annotation_task_name", "Annotation Platform"),
                require_password=require_password, **_sso_login_context()), 429)
            response.headers["Retry-After"] = str(_wait)
            return response

        # Authenticate the user against the configured backend
        if UserAuthenticator.authenticate(user_id, password):
            _throttle.note_success(user_id)
            session.clear()  # Clear any existing session data
            session['username'] = user_id
            session.permanent = True  # Make session persist longer
            logger.info(f"Login successful for user: {user_id}")

            # Initialize user state if needed
            if not get_user_state_manager().has_user(user_id):
                logger.debug(f"Initializing state for new user: {user_id}")
                usm = get_user_state_manager()
                usm.add_user(user_id)

                # Check for debug phase skip
                if config.get("debug") and config.get("debug_phase"):
                    if apply_debug_phase_skip(user_id):
                        return redirect(url_for("home"))
                    else:
                        # Fall back to normal phase advancement
                        usm.advance_phase(user_id)
                else:
                    usm.advance_phase(user_id)
                return redirect(url_for("annotate"))
            _resume_authenticated_login_phase(user_id)
            return redirect(url_for("annotate"))
        else:
            logger.warning(f"Login failed for user: {user_id}")
            _throttle.note_failure(request.remote_addr or "", user_id)
            error_msg = "Invalid user ID or password" if require_password else "Login failed"
            return render_template("home.html",
                                  login_error=error_msg,
                                  login_email=user_id,
                                  title=config.get("annotation_task_name", "Annotation Platform"),
                                  require_password=require_password,
                                  **_sso_login_context())

    # GET request - show the login form
    return render_template("home.html",
                         title=config.get("annotation_task_name", "Annotation Platform"),
                         require_password=config.get("require_password", True),
                         **_sso_login_context())


def _sso_login_context():
    """The SSO buttons and local-form switch every login render needs.

    `/` used to render the login page without these, so an SSO-only task
    showed annotators no sign-in button and offered the password and
    register forms instead.
    """
    oauth_providers = []
    allow_local_login = True
    try:
        authenticator = UserAuthenticator.get_instance()
        oauth_providers = authenticator.get_login_providers()
        if oauth_providers:
            allow_local_login = authenticator.auth_config.get("allow_local_login", False)
    except ValueError:
        pass  # Authenticator not yet initialized
    return {"oauth_providers": oauth_providers, "allow_local_login": allow_local_login}


@app.route("/passwordless-login", methods=["GET", "POST"])
def passwordless_login():
    """
    Legacy route for passwordless login.

    This route now redirects to the main home page, which handles
    both password and passwordless authentication based on the
    require_password config setting.

    Kept for backwards compatibility with existing links/bookmarks.
    """
    logger.debug("Redirecting from legacy passwordless-login to home")
    return redirect(url_for("home"))


@app.route("/clerk-login", methods=["GET", "POST"])
def clerk_login():
    """
    Handle Clerk SSO login process.

    This route manages authentication through Clerk's single sign-on service.
    It handles token validation and user session creation for SSO users.

    Features:
    - Clerk SSO integration
    - Token validation and verification
    - User session management
    - Error handling for SSO failures

    Returns:
        flask.Response: Rendered template or redirect

    Side Effects:
        - May create new user sessions
        - May initialize new user states
    """
    logger.debug("Processing Clerk SSO login request")

    # Only proceed if Clerk is configured
    auth_method = config.get("authentication", {}).get("method", "in_memory")
    if auth_method != "clerk":
        logger.warning("Clerk login attempted but not configured")
        return redirect(url_for("home"))

    # Get the Clerk frontend API key
    authenticator = UserAuthenticator.get_instance()
    clerk_frontend_api = authenticator.get_clerk_frontend_api()

    if not clerk_frontend_api:
        logger.error("Clerk frontend API key not configured")
        return render_template("home.html",
                             login_error="SSO configuration error",
                             title=config.get("annotation_task_name", "Annotation Platform"))

    # Handle the Clerk token verification
    if request.method == "POST":
        token = request.form.get("clerk_token")
        username = request.form.get("username")

        if not token or not username:
            logger.warning("Clerk login attempt with missing token or username")
            return render_template("clerk_login.html",
                                 login_error="Missing authentication data",
                                 title=config.get("annotation_task_name", "Annotation Platform"))

        # Authenticate with Clerk
        if UserAuthenticator.authenticate(username, token):
            # A fresh session, as the password and SSO sign-ins start: keys
            # left from an earlier visitor must not carry over to this user.
            session.clear()
            session['username'] = username
            logger.info(f"Clerk SSO login successful for user: {username}")

            # Initialize user state if needed
            if not get_user_state_manager().has_user(username):
                logger.debug(f"Initializing state for new user: {username}")
                init_user_state(username)

            return redirect(url_for("annotate"))
        else:
            logger.warning(f"Clerk SSO login failed for user: {username}")
            return render_template("clerk_login.html",
                                 login_error="Authentication failed",
                                 title=config.get("annotation_task_name", "Annotation Platform"))

    # GET request - show the Clerk login form
    return render_template("clerk_login.html",
                         clerk_frontend_api=clerk_frontend_api,
                         title=config.get("annotation_task_name", "Annotation Platform"))


# --- OAuth SSO Routes ---

@app.route("/auth/login/<provider>")
def oauth_login(provider):
    """Redirect the user to the OAuth provider's authorization page.

    Args:
        provider: The provider key (e.g. 'google', 'github', 'oidc').
    """
    authenticator = UserAuthenticator.get_instance()
    oauth_backend = authenticator.get_oauth_backend()

    if not oauth_backend:
        logger.warning("OAuth login attempted but OAuth is not configured")
        return redirect(url_for("home"))

    client = oauth_backend.get_oauth_client(provider)
    if client is None:
        logger.warning("Unknown OAuth provider: %s", provider)
        return render_template("home.html",
                             login_error=f"Unknown login provider: {provider}",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers()), 404

    return client.authorize_redirect(_oauth_callback_url(provider))


def _oauth_callback_url(provider):
    """The redirect URI sent to the provider.

    In a Hugging Face Space the app sits behind a proxy that ends TLS, so the
    URL Flask builds is ``http://`` on an internal host, which no provider
    accepts. Spaces set ``SPACE_HOST`` to the public host name, and the
    callback is built on it.
    """
    space_host = os.environ.get("SPACE_HOST", "").strip()
    if space_host:
        return f"https://{space_host}" + url_for("oauth_callback", provider=provider)
    return url_for("oauth_callback", provider=provider, _external=True)


@app.route("/auth/callback/<provider>")
def oauth_callback(provider):
    """Handle the OAuth callback after user authenticates with provider.

    Exchanges the authorization code for a token, fetches user profile,
    applies restrictions, and creates a Potato session.
    """
    authenticator = UserAuthenticator.get_instance()
    oauth_backend = authenticator.get_oauth_backend()

    if not oauth_backend:
        return redirect(url_for("home"))

    client = oauth_backend.get_oauth_client(provider)
    if client is None:
        return redirect(url_for("home"))

    # Check if the provider returned an error (e.g. user denied access)
    error = request.args.get("error")
    if error:
        error_desc = request.args.get("error_description", error)
        logger.warning("OAuth error from %s: %s - %s", provider, error, error_desc)
        return render_template("home.html",
                             login_error=f"Login cancelled: {error_desc}",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers())

    try:
        # Exchange authorization code for token
        token = client.authorize_access_token()
    except Exception as e:
        logger.error("OAuth token exchange failed for %s: %s", provider, str(e))
        return render_template("home.html",
                             login_error="Authentication failed. Please try again.",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers())

    # Get user profile
    try:
        if provider == "github":
            resp = client.get("user", token=token)
            profile = resp.json()
            # GitHub may not include email in profile — fetch from emails API
            if not profile.get("email"):
                emails_resp = client.get("user/emails", token=token)
                emails = emails_resp.json()
                primary = next((e for e in emails if e.get("primary")), None)
                if primary:
                    # A new account's primary address is unverified until
                    # its owner confirms it, so anyone can add someone
                    # else's. Marked, the identity and domain checks refuse it.
                    profile["email"] = primary["email"]
                    profile["email_verified"] = primary.get("verified") is True
        elif hasattr(token, "get") and token.get("userinfo"):
            profile = token["userinfo"]
        else:
            profile = client.userinfo()
    except Exception as e:
        logger.error("Failed to fetch user profile from %s: %s", provider, str(e))
        return render_template("home.html",
                             login_error="Failed to retrieve user profile.",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers())

    # Check domain/org restrictions
    allowed, reason = oauth_backend.check_restrictions(provider, profile)
    if not allowed:
        logger.warning("OAuth restriction denied user from %s: %s", provider, reason)
        return render_template("home.html",
                             login_error=reason,
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers())

    # SSO claims captured for RBAC sso_role_mapping (e.g. "org:acme").
    sso_claims = [f"provider:{provider}"]

    # Check GitHub org restriction (requires API call)
    allowed_org = oauth_backend.get_allowed_org(provider)
    if allowed_org and provider == "huggingface":
        org_ok, reason, user_orgs = oauth_backend.huggingface_org_check(profile, allowed_org)
        sso_claims.extend(f"org:{o}" for o in user_orgs)
        if not org_ok:
            logger.warning("Hugging Face org check failed: %s not in %s",
                           profile.get("preferred_username"), allowed_org)
            return render_template("home.html",
                                   login_error=reason,
                                   title=config.get("annotation_task_name", "Annotation Platform"),
                                   require_password=config.get("require_password", True),
                                   oauth_providers=authenticator.get_login_providers()), 403
    if allowed_org and provider == "github":
        try:
            orgs_resp = client.get("user/orgs", token=token)
            orgs = orgs_resp.json()
            user_orgs = [o.get("login", "").lower() for o in orgs]
            sso_claims.extend(f"org:{o}" for o in user_orgs if o)
            if allowed_org.lower() not in user_orgs:
                reason = (
                    f"Access restricted to members of the '{allowed_org}' "
                    f"GitHub organization."
                )
                logger.warning("GitHub org check failed: %s not in %s", profile.get("login"), allowed_org)
                return render_template("home.html",
                                     login_error=reason,
                                     title=config.get("annotation_task_name", "Annotation Platform"),
                                     require_password=config.get("require_password", True),
                                     oauth_providers=authenticator.get_login_providers())
        except Exception as e:
            logger.error("Failed to check GitHub org membership: %s", str(e))
            return render_template("home.html",
                                 login_error="Failed to verify organization membership.",
                                 title=config.get("annotation_task_name", "Annotation Platform"),
                                 require_password=config.get("require_password", True),
                                 oauth_providers=authenticator.get_login_providers())

    # Extract user identity
    try:
        user_id = oauth_backend.extract_user_id(profile, provider)
    except ValueError as e:
        logger.error("Cannot extract user ID from OAuth profile: %s", str(e))
        return render_template("home.html",
                             login_error="Could not determine your user identity.",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers())

    # Check auto_register
    if not oauth_backend.auto_register and not authenticator.is_valid_username(user_id):
        if not authenticator.is_authorized_user(user_id):
            logger.warning("OAuth user %s not pre-authorized (auto_register=false)", user_id)
            return render_template("home.html",
                                 login_error="Your account is not authorized for this task.",
                                 title=config.get("annotation_task_name", "Annotation Platform"),
                                 require_password=config.get("require_password", True),
                                 oauth_providers=authenticator.get_login_providers())

    # Register the user in the OAuth backend
    is_new = not authenticator.is_valid_username(user_id)
    result = (SSO_PASSWORD_ACCOUNT_REFUSAL
              if _password_account_holds(authenticator, user_id)
              else authenticator.add_user(user_id, None,
                                          oauth_provider=provider,
                                          oauth_profile=profile))
    if result == SSO_PASSWORD_ACCOUNT_REFUSAL:
        logger.warning("Refused OAuth sign-in as %r: a local password account "
                       "holds that name", user_id)
        return render_template("home.html",
                             login_error=SSO_PASSWORD_ACCOUNT_REFUSAL,
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers()), 403
    if is_new and result != "Success":
        logger.warning("Refused OAuth sign-in for %r: %s", user_id, result)
        return render_template("home.html",
                             login_error="Your account could not be created on this task.",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             require_password=config.get("require_password", True),
                             oauth_providers=authenticator.get_login_providers()), 403

    return _finish_sso_sign_in(user_id, sso_claims, provider)


def _password_account_holds(authenticator, user_id):
    """Whether ``user_id`` is a local account with a password.

    An identity provider vouches for its user, not for whoever registered
    that name here; signing it in would give both people one account. The
    backends refuse this too (SSO_PASSWORD_ACCOUNT_REFUSAL); checking first
    also covers a refusal earlier in add_user, which a returning name skips.
    """
    return (authenticator.is_valid_username(user_id)
            and authenticator.has_settable_password(user_id)
            and authenticator.has_credential(user_id))


def _finish_sso_sign_in(user_id, sso_claims, provider, saml_session=None):
    """Start the Potato session for an identity a provider vouched for.

    ``saml_session`` (NameID and SessionIndex) is kept so that signing out
    can end the IdP session too, and so an IdP-initiated logout can tell
    whether it names this browser's session.
    """
    session.clear()
    session['username'] = user_id
    session['sso_claims'] = sso_claims
    if saml_session:
        session['saml'] = saml_session
    session.permanent = True
    logger.info("SSO login successful: provider=%s, user=%s", provider, user_id)

    # Initialize user state if needed
    if not get_user_state_manager().has_user(user_id):
        logger.debug("Initializing state for new SSO user: %s", user_id)
        usm = get_user_state_manager()
        usm.add_user(user_id)

        # Check for debug phase skip
        if config.get("debug") and config.get("debug_phase"):
            if apply_debug_phase_skip(user_id):
                return redirect(url_for("home"))
            else:
                usm.advance_phase(user_id)
        else:
            usm.advance_phase(user_id)

    return redirect(url_for("home"))


# --- SAML SSO Routes ---

#: Cookie holding the signed AuthnRequest id between /saml/login and /saml/acs.
SAML_REQUEST_COOKIE = "potato_saml_request"
SAML_REQUEST_MAX_AGE = 600
#: Cookie holding the signed LogoutRequest id between /logout and /saml/sls.
#: The IdP returns the browser with a top-level GET, so SameSite=Lax is sent.
SAML_LOGOUT_COOKIE = "potato_saml_logout"


def _saml_cookie(secure):
    """(name, path) of the request cookie.

    Over https it is a __Host- cookie on path /: the browser then refuses a
    copy set by a sibling subdomain or with a Domain attribute, which would
    otherwise let a shared parent domain plant the attacker's own valid token
    and re-open login CSRF. Plain http (development) keeps a path-scoped name.
    """
    if secure:
        return "__Host-" + SAML_REQUEST_COOKIE, "/"
    return SAML_REQUEST_COOKIE, (request.script_root or "") + "/saml/"


def _saml_refusal(message, status=403):
    return render_template("home.html",
                           login_error=message,
                           title=config.get("annotation_task_name", "Annotation Platform"),
                           require_password=config.get("require_password", True),
                           **_sso_login_context()), status


def _saml_serializer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(app.secret_key, salt="potato-saml-request")


@app.route("/saml/login")
def saml_login():
    """Send the browser to the IdP with a new AuthnRequest.

    The request id travels in its own cookie, not the session: the IdP
    returns the browser with a cross-site POST, and the session cookie is
    SameSite=Lax, which a browser does not send on one.
    """
    from potato.auth_backends.saml_backend import request_data_from_flask
    backend = UserAuthenticator.get_instance().get_saml_backend()
    if backend is None:
        return redirect(url_for("home"))
    data, base = request_data_from_flask(request, backend.saml_config.get("sp_base_url"))
    try:
        target, request_id = backend.login_redirect(data, base)
    except Exception as exc:
        logger.error("SAML sign-in could not start: %s", exc)
        return _saml_refusal("Sign-in through your institution is unavailable right now.", 503)
    response = redirect(target)
    secure = data["https"] == "on"
    name, path = _saml_cookie(secure)
    response.set_cookie(name, _saml_serializer().dumps(request_id),
                        max_age=SAML_REQUEST_MAX_AGE, httponly=True, secure=secure,
                        samesite="None" if secure else "Lax", path=path)
    return response


@app.route("/saml/acs", methods=["POST"])
def saml_acs():
    """The IdP's response: verify it, then start the Potato session."""
    from itsdangerous import BadSignature
    from potato.auth_backends.saml_backend import SAMLError, request_data_from_flask
    authenticator = UserAuthenticator.get_instance()
    backend = authenticator.get_saml_backend()
    if backend is None:
        return redirect(url_for("home"))
    data, base = request_data_from_flask(request, backend.saml_config.get("sp_base_url"))
    cookie_name, cookie_path = _saml_cookie(data["https"] == "on")
    request_id = None
    token = request.cookies.get(cookie_name)
    if token:
        try:
            request_id = _saml_serializer().loads(token, max_age=SAML_REQUEST_MAX_AGE)
        except BadSignature:
            request_id = None
    try:
        user_id, attributes, saml_session = backend.process_response(
            data, base, request_id, with_session=True)
    except SAMLError as exc:
        return _saml_refusal(str(exc))
    except Exception as exc:
        logger.error("SAML response could not be processed: %s", exc)
        return _saml_refusal("Your institution's sign-in could not be verified.")

    if not backend.auto_register and not authenticator.is_valid_username(user_id) \
            and not authenticator.is_authorized_user(user_id):
        logger.warning("SAML user %s not pre-authorized (auto_register=false)", user_id)
        return _saml_refusal("Your account is not authorized for this task.")

    is_new = not authenticator.is_valid_username(user_id)
    result = (SSO_PASSWORD_ACCOUNT_REFUSAL
              if _password_account_holds(authenticator, user_id)
              else authenticator.add_user(user_id, None, saml_attributes=attributes))
    if result == SSO_PASSWORD_ACCOUNT_REFUSAL:
        logger.warning("Refused SAML sign-in as %r: a local password account "
                       "holds that name", user_id)
        return _saml_refusal(SSO_PASSWORD_ACCOUNT_REFUSAL)
    if is_new and result != "Success":
        logger.warning("Refused SAML sign-in for %r: %s", user_id, result)
        return _saml_refusal("Your account could not be created on this task.")

    response = _finish_sso_sign_in(user_id, backend.sso_claims(attributes), "saml",
                                   saml_session=saml_session)
    response.delete_cookie(cookie_name, path=cookie_path, secure=data["https"] == "on")
    return response


def _saml_logout_cookie(secure):
    if secure:
        return "__Host-" + SAML_LOGOUT_COOKIE, "/"
    return SAML_LOGOUT_COOKIE, (request.script_root or "") + "/saml/"


def _saml_single_logout(saml_session):
    """Send the browser to the IdP to end its session too, or None.

    Called after the Potato session is cleared, so an IdP that never answers
    still leaves the annotator signed out of Potato.
    """
    backend = UserAuthenticator.get_instance().get_saml_backend()
    if backend is None or not saml_session or not backend.slo_enabled():
        return None
    # Import only after the check: the import loads potato.auth_backends,
    # and a task without SAML can have none of the optional SSO packages.
    from potato.auth_backends.saml_backend import request_data_from_flask
    data, base = request_data_from_flask(request, backend.saml_config.get("sp_base_url"))
    try:
        target, request_id = backend.logout_redirect(data, base, saml_session)
    except Exception as exc:
        logger.error("SAML single logout could not start: %s", exc)
        return None
    response = redirect(target)
    secure = data["https"] == "on"
    name, path = _saml_logout_cookie(secure)
    response.set_cookie(name, _saml_serializer().dumps(request_id),
                        max_age=SAML_REQUEST_MAX_AGE, httponly=True, secure=secure,
                        samesite="Lax", path=path)
    return response


@app.route("/saml/sls")
def saml_sls():
    """The IdP's side of single logout: the answer to ours, or one it started."""
    from itsdangerous import BadSignature
    from potato.auth_backends.saml_backend import SAMLError, request_data_from_flask
    backend = UserAuthenticator.get_instance().get_saml_backend()
    if backend is None:
        return redirect(url_for("home"))
    data, base = request_data_from_flask(request, backend.saml_config.get("sp_base_url"))
    secure = data["https"] == "on"
    title = config.get("annotation_task_name", "Annotation Platform")
    if "SAMLResponse" in request.args:
        name, path = _saml_logout_cookie(secure)
        request_id = None
        token = request.cookies.get(name)
        if token:
            try:
                request_id = _saml_serializer().loads(token, max_age=SAML_REQUEST_MAX_AGE)
            except BadSignature:
                request_id = None
        try:
            result = backend.process_logout(data, base, request_id, None)
        except Exception as exc:
            logger.error("SAML logout response could not be processed: %s", exc)
            result = {"confirmed": False}
        detail = ("You are signed out of this task and of your institution's sign-in."
                  if result.get("confirmed") else
                  "You are signed out of this task. Your institution did not confirm "
                  "that its own sign-in ended, so close the browser if others use "
                  "this computer.")
        response = make_response(render_template(
            "logged_out.html", title=title, detail=detail, sign_in_url=url_for("home")))
        response.delete_cookie(name, path=path, secure=secure)
        return response
    def refused(message):
        # Nothing was signed out, so the page must not say so.
        still_in = bool(session.get("username"))
        return (render_template(
            "logged_out.html", title=title, heading="Logout request not accepted", refused=True,
            subtitle=("You are still signed in to this task." if still_in
                      else "Nothing was changed."),
            detail=message, sign_in_url=None if still_in else url_for("home")), 400)

    try:
        result = backend.process_logout(data, base, None, session.get("saml"))
    except SAMLError as exc:
        return refused(str(exc))
    except Exception as exc:
        logger.error("SAML logout request could not be processed: %s", exc)
        return refused("This logout request could not be verified.")
    if result.get("end_session"):
        logger.info("IdP-initiated logout ended the session of %s", session.get("username"))
        session.clear()
    if result.get("redirect"):
        return redirect(result["redirect"])
    return render_template("logged_out.html", title=title,
                           detail="You are signed out of this task.",
                           sign_in_url=url_for("home"))


@app.route("/saml/metadata")
def saml_metadata():
    """This service provider's metadata, for the IdP administrator."""
    from potato.auth_backends.saml_backend import request_data_from_flask
    backend = UserAuthenticator.get_instance().get_saml_backend()
    if backend is None:
        return ("SAML is not configured for this task.", 404)
    _data, base = request_data_from_flask(request, backend.saml_config.get("sp_base_url"))
    try:
        xml = backend.metadata(base)
    except Exception as exc:
        logger.error("SAML metadata could not be built: %s", exc)
        return ("SAML metadata could not be built; see the server log.", 500)
    return Response(xml, mimetype="application/samlmetadata+xml")


@app.route("/login", methods=["GET", "POST"])
def login():
    """
    Handle login requests - render the auth page directly

    Returns:
        flask.Response: Rendered auth template
    """
    logger.debug("Rendering auth page for /login")
    return auth()

@app.route("/logout", methods=["GET"])
def logout_page():
    """
    Handle user logout requests and redirect to login page.

    For url_direct/prolific login types, renders a standalone logged-out page
    instead of redirecting to home (which requires URL parameters like PROLIFIC_PID).

    Returns:
        flask.Response: Redirect to login page or rendered logged-out template
    """
    logger.debug("Processing logout request")

    # A link or image on another site could sign the participant out (and,
    # since logout ends every copy of the cookie, out of every tab). A GET
    # that another site started asks first; the button posts back here,
    # which the cross-site check on writes covers.
    from potato.server_utils.csrf_gate import cross_site_navigation
    if request.method == "GET" and cross_site_navigation(request):
        if not session.get("username"):
            # No cookie came with it (SameSite=Strict, or none set). Clearing
            # the empty session would send a Set-Cookie deleting the real one.
            return redirect(url_for("home"))
        return render_template(
            "logout_confirm.html",
            title=config.get("annotation_task_name", "Annotation Platform"))

    # Check login type before clearing session (config is module-level, not session-dependent)
    login_config = config.get('login', {})
    login_type = login_config.get('type', 'standard')
    saml_session = session.get('saml')

    # End this user's sessions everywhere: a copy of the cookie taken
    # earlier stopped working only when it expired. Not for a request made
    # with an API token: a token (even a read-only one) must not be able to
    # sign its owner out of every browser.
    from flask import g as _g
    if getattr(_g, "potato_token", None) is None:
        from potato.server_utils.session_revocation import revoke as _revoke
        _revoke(config, session.get('username'))

    # Clear the session
    session.clear()
    logger.info("User logged out successfully")

    # Signed in through SAML with an IdP that offers single logout: end the
    # institution's session too, which returns to /saml/sls.
    single_logout = _saml_single_logout(saml_session)
    if single_logout is not None:
        return single_logout

    if login_type in ['url_direct', 'prolific']:
        # Cannot redirect to home — it requires a URL parameter (e.g., PROLIFIC_PID)
        return render_template("logged_out.html",
                               title=config.get("annotation_task_name", "Annotation Platform"))

    return redirect(url_for("home"))  # Redirect to the login page

@app.route("/logout", methods=["POST"])
def logout():
    """
    Handle user logout requests.

    Features:
    - Session cleanup
    - State persistence
    - Progress saving

    Returns:
        flask.Response: Redirect to login page
    """
    logger.debug("Redirecting /logout to logout_page")
    return logout_page()

def _incoming_schema_names(annotations: dict) -> set:
    """Schema names present in an ``{"schema:label": value}`` payload.

    Keys use ``:::`` for the JSON-blob schemas (image/audio/video ``_data``) and a
    single ``:`` for everything else; keys with neither are malformed and skipped.
    """
    names = set()
    for key in annotations or {}:
        parsed = split_annotation_key(key)
        if parsed:
            names.add(parsed[0])
    return names


def _reconcile_opt_in_nothing(data: dict, annotations: dict, schemes, stored_nothing) -> None:
    """Keep a label and "None of these apply" from both being stored.

    For a type where the box is opt-in (multiselect, schemas/nothing_option.py)
    the box and the labels answer each other. The page unticks one when the
    other is ticked, but any writer can send both (MCP sends labels alone or
    the box alone). So, per offering scheme, in this save:

    - labels win: the scheme leaves `nothing_schemas`, and a save with labels
      and no `nothing_schemas` (MCP) drops the stored tick for it;
    - a tick with no label clears the stored labels, by naming the scheme in
      `cleared_schemas` before the lock and pre-annotation checks read it.

    Edits ``data`` in place.
    """
    from potato.server_utils.schemas.nothing_option import (
        OPT_IN_NOTHING_TYPES, offers_nothing_option)
    opt_in = {sc.get("name") for sc in (schemes or [])
              if isinstance(sc, dict) and sc.get("annotation_type") in OPT_IN_NOTHING_TYPES
              and offers_nothing_option(sc)}
    if not opt_in:
        return
    with_labels = set()
    for key, value in (annotations or {}).items():
        parsed = split_annotation_key(key)
        if parsed and parsed[0] in opt_in and value not in ("", None):
            with_labels.add(parsed[0])
    nothing = data.get("nothing_schemas")
    ticked = ({n for n in nothing if isinstance(n, str)} & opt_in
              if isinstance(nothing, list) else set())
    clear = ticked - with_labels
    if clear:
        cleared = data.get("cleared_schemas")
        cleared = [c for c in cleared if isinstance(c, str)] if isinstance(cleared, list) else []
        data["cleared_schemas"] = cleared + sorted(clear - set(cleared))
    if with_labels:
        if isinstance(nothing, list):
            data["nothing_schemas"] = [n for n in nothing if n not in with_labels]
        elif set(stored_nothing or ()) & with_labels:
            data["nothing_schemas"] = sorted(set(stored_nothing) - with_labels)


def _item_data_of(instance_id):
    """The item's fields, or {} for an id the study does not have."""
    try:
        ism = get_item_state_manager()
        if instance_id is not None and ism.has_item(str(instance_id)):
            item = ism.get_item(str(instance_id))
            data = item.get_data() if hasattr(item, "get_data") else None
            return data if isinstance(data, dict) else {}
    except Exception:  # pragma: no cover - defensive: a lookup never fails a save
        logger.debug("item lookup failed for %r", instance_id, exc_info=True)
    return {}


def _annotation_owner(instance_id=None, write=False):
    """``(owner, collab_session, refusal)``: whose annotations this request is about.

    The session user, unless the page belongs to a live collaborative session
    (see ``potato.collab.context``); then the team user, with the member's
    membership and the item checked, and a refusal to return when they fail.
    """
    from potato.collab.context import annotation_owner
    return annotation_owner(instance_id, write=write)


def _item_refusal_either_id(user_state, instance_id, decoded_instance_id=None, *, write=False):
    """``item_refusal`` for a route that accepts the id raw or URL-decoded.

    Refused only when neither spelling is one this participant may use.
    """
    from potato.server_utils.item_access import item_refusal
    refusal = item_refusal(user_state, instance_id, write=write)
    if refusal is None or not decoded_instance_id or decoded_instance_id == instance_id:
        return refusal
    if item_refusal(user_state, decoded_instance_id, write=write) is None:
        return None
    return refusal


def _collab_viewing_item(collab_session):
    from potato.collab.context import viewing_item
    return viewing_item(collab_session)


def _preclear_exclusive_schemas(user_state, username, instance_id, schema_names,
                                *, complete_set: bool) -> None:
    """Drop stale labels for schemas whose incoming state supersedes what's stored.

    Two distinct reasons to clear, deliberately kept apart (GH #167):

    * **single-select** (``radio``/``likert``/``confidence``): each option is stored
      under its own ``Label(schema, option)``, so a changed answer would otherwise
      accumulate beside the old one. Always clear, regardless of ``complete_set``.
    * **multiselect**: labels are per-checkbox and legitimately plural, but a
      *deselected* checkbox is communicated only by its absence from the payload.
      Clearing is therefore correct **only** when the caller sends the complete set.
      The legacy ``/updateinstance`` format posts one checkbox at a time, so it must
      pass ``complete_set=False`` or every save would wipe the other selections.

    Clearing goes through ``UserState.clear_schema_labels``, which routes to the
    instance's labels during the annotation phase and to the current phase page's
    labels otherwise — so consent, instructions, training, prestudy and poststudy are
    covered by the same call. (Reaching into ``instance_id_to_label_to_value``
    directly, as this code used to, both missed every phase page and raised
    AttributeError on the MySQL backend, which has no such attribute.)
    """
    from potato.server_utils.schema_exclusivity import is_multiselect, is_single_select

    for schema_name in schema_names:
        should_clear = is_single_select(schema_name, username) or (
            complete_set and is_multiselect(schema_name, username))
        if not should_clear:
            continue
        try:
            removed = user_state.clear_schema_labels(instance_id, schema_name)
        except NotImplementedError:
            logger.warning(
                f"User state {type(user_state).__name__} cannot clear schema labels; "
                f"stale labels for '{schema_name}' may persist")
            continue
        if removed:
            logger.debug(
                f"Cleared {removed} stale label(s) for schema '{schema_name}' "
                f"(user={username}, instance={instance_id})")


def _submit_annotation_rows(annotations: dict, user_id: str):
    """``/submit_annotation``'s payload as ``{schema: {label: value}}``.

    Returns ``(rows, None)``, or ``(None, message)`` when an entry cannot be
    stored. A nested entry passes through. A bare value is stored under the
    label the annotation page saves for that scheme type: ``rank_order`` for a
    ranking, the option name for a radio, ``text_box`` for a text box, and so
    on. This route used to file every bare string under ``text_box``, so a
    ranking order landed where the page, the exporters and the ranking checks
    never looked. A bare string for a scheme the config does not define keeps
    the old ``text_box`` row. Any other bare value for such a scheme is
    refused; the route used to drop it and answer 200.
    """
    from potato.mcp_server.answer_shapes import (
        SEP, WRITABLE_KINDS, AnswerError, answer_to_payload)
    from potato.server_utils.schema_exclusivity import _find_scheme

    rows: dict = {}
    for schema_name, label_data in annotations.items():
        if isinstance(label_data, dict):
            rows[schema_name] = label_data
            continue
        if isinstance(label_data, bool) or not isinstance(
                label_data, (str, int, float, list)):
            return None, (f"'{schema_name}' is a {type(label_data).__name__}; "
                          f"send a value or an object of label to value")
        scheme = _find_scheme(schema_name, user_id)
        if scheme is None:
            if not isinstance(label_data, str):
                return None, f"'{schema_name}' is not a scheme of this task"
            rows[schema_name] = {"text_box": label_data}
            continue
        atype = scheme.get("annotation_type")
        if atype == "ranking":
            if isinstance(label_data, list):
                label_data = ",".join(str(v) for v in label_data)
            rows[schema_name] = {"rank_order": str(label_data)}
            continue
        if atype not in WRITABLE_KINDS or atype == "span":
            return None, (f"'{schema_name}' is a {atype} scheme; send it as an "
                          f"object of label to value, or save it through "
                          f"/updateinstance")
        try:
            payload = answer_to_payload(scheme, label_data)
        except AnswerError as e:
            return None, str(e).replace("answers[", "annotations[")
        rows[schema_name] = {key.split(SEP, 1)[1]: value
                             for key, value in payload.items()}
    return rows, None


@app.route("/submit_annotation", methods=["POST"])
def submit_annotation():
    """
    DEPRECATED: Handle annotation submission requests.

    This route was added by Cursor and duplicates functionality from /updateinstance.
    It only handles label annotations (not span annotations) and is used primarily
    for saving annotations during navigation in newer templates.

    TODO: This route should be deprecated and all functionality moved to /updateinstance
    to reduce confusion and ensure consistent handling of both label and span annotations.

    Features:
    - Validation checking
    - Progress tracking
    - State updates
    - AI integration
    - Data persistence

    Args (from form or JSON):
        instance_id: ID of annotated instance
        annotations: ``{schema: {label: value}}``, or ``{schema: value}`` for
            a type with a bare form (see ``_submit_annotation_rows``) -
            LABEL ANNOTATIONS ONLY
        user_id: user ID (optional, defaults to session)

    Returns:
        flask.Response: JSON response with submission result
    """
    logger.debug("=== SUBMIT ANNOTATION ROUTE START ===")
    logger.debug("Session keys: %s", _logged_keys(dict(session)))
    logger.debug(f"Session username: {session.get('username', 'NOT_SET')}")
    logger.debug(f"Request content type: {request.content_type}")
    logger.debug(f"Request is JSON: {request.is_json}")
    logger.debug(f"Debug mode: {config.get('debug', False)}")


    if 'username' not in session:
        logger.warning("Annotation submission without active session")
        return jsonify({"status": "error", "message": "No active session"}), 401

    user_id = session['username']
    logger.debug(f"Using user_id: {user_id}")
    logger.debug(f"All users in state manager: {get_user_state_manager().get_user_ids()}")
    logger.debug(f"User state manager has user '{user_id}': {get_user_state_manager().has_user(user_id)}")

    # Handle both form data and JSON data
    if request.is_json:
        data = request.get_json()
        instance_id = data.get("instance_id")
        annotations = data.get("annotations", {})
        logger.debug("Received JSON keys: %s", _logged_keys(data))
        if "annotations" not in data and ("state" in data or "schema" in data):
            # The /updateinstance shape stores nothing here; a 200 with
            # annotations_processed 0 read as a save.
            return jsonify({"status": "error",
                            "message": "/submit_annotation takes {instance_id, annotations}; "
                                       "send {schema, state, type} to /updateinstance"}), 400
    else:
        instance_id = request.form.get("instance_id")
        annotation_data = request.form.get("annotation_data")
        logger.debug("Received form fields: %s", sorted(request.form.keys()))
        if annotation_data:
            annotations = json.loads(annotation_data)
            logger.debug("Parsed annotation_data for %d key(s)", len(annotations) if hasattr(annotations, "__len__") else 0)
        else:
            annotations = {}
            logger.debug("No annotation_data found in form")

    logger.debug(f"Instance ID: {instance_id}")
    logger.debug("Annotation keys: %s", _logged_keys(annotations))

    if not instance_id:
        logger.warning("Missing instance_id")
        return jsonify({"status": "error", "message": "Missing instance_id"}), 400

    try:
        logger.debug(f"Getting user state for user_id: {user_id}")
        user_state = get_user_state(user_id)
        logger.debug(f"Retrieved user state: {user_state}")
        logger.debug(f"User state phase: {user_state.get_phase() if user_state else 'No user state'}")


        # The same gate /updateinstance applies: the annotation phase, and an
        # item in this participant's queue. Without it any participant could
        # answer any item, before consent, and push it to its annotator cap
        # so it left everyone else's queue (GHSA-x2hq).
        from potato.server_utils.item_access import item_refusal
        _refusal = item_refusal(user_state, instance_id, write=True)
        if _refusal is not None:
            return _refusal

        if not isinstance(annotations, dict):
            return jsonify({"status": "error",
                            "message": "annotations must be an object of scheme to answer"}), 400
        # A bare value ({'schema': 'value'}) is turned into the label the page
        # itself saves for that scheme type, so it is stored, restored and
        # checked like a browser save. Nothing is written if any is refused.
        annotations, _bad = _submit_annotation_rows(annotations, user_id)
        if _bad:
            return jsonify({"status": "error", "message": _bad}), 400

        # max_selections and ranking orders, checked as /updateinstance checks
        # them: the payload is each scheme's complete set. Refused before
        # anything is cleared.
        from potato.server_utils.selection_caps import refusal_for_complete_sets
        _over_cap = refusal_for_complete_sets(annotations, user_id, _item_data_of(instance_id))
        if _over_cap:
            return jsonify({"status": "error", "message": _over_cap}), 400
        from potato.server_utils.answer_lock import refusal as _lock_refusal
        _locked = _lock_refusal(user_state, instance_id, annotations)
        if _locked:
            return jsonify({"status": "error", "message": _locked}), 409
        from potato.server_utils.bws_options import save_refusal as _bws_refusal
        _bad_bws = _bws_refusal(config, instance_id, annotations)
        if _bad_bws:
            return jsonify({"status": "error", "message": _bad_bws}), 400

        # Payload is {schema: {label: value}}, i.e. the complete state per schema, so
        # stale labels can be cleared the same way /updateinstance does (GH #167).
        _preclear_exclusive_schemas(
            user_state, user_id, instance_id, set(annotations), complete_set=True)

        # Process the annotations: every entry is {'schema': {'label': 'value'}} now
        annotations_processed = 0
        for schema_name, label_data in annotations.items():
            for label_name, value in label_data.items():
                label = Label(schema_name, label_name)
                logger.debug("Adding annotation: %s:%s", schema_name, label_name)
                user_state.add_label_annotation(instance_id, label, value)
                annotations_processed += 1

        logger.debug(f"Processed {annotations_processed} annotations")

        # Both sides of the record, as every other writer does it: the item's
        # annotator set, the saved user state, and the save listeners.
        from potato.annotation_commit import finish_annotation_write
        finish_annotation_write(user_state, instance_id, user_id)

        # Check if this was an ICL verification task and record the result
        _maybe_record_icl_verification(user_state, instance_id, annotations)

        # Notify diversity manager of annotation completion (for async embedding)
        _notify_diversity_manager_annotation(user_state, instance_id)

        # Log the saved annotations
        all_annotations = user_state.get_all_annotations()
        logger.debug("Instances with annotations after save: %d", len(all_annotations or {}))
        logger.debug("Annotations stored for instance %s: %s", instance_id, instance_id in (all_annotations or {}))


        logger.info(f"Successfully saved annotation for {instance_id} from {user_id}")
        logger.debug("=== SUBMIT ANNOTATION ROUTE END ===")
        return jsonify({"status": "success", "message": "Annotation saved successfully", "annotations_processed": annotations_processed})

    except Exception as e:
        logger.error(f"Error saving annotation: {type(e).__name__}: {str(e)}", exc_info=True)
        return jsonify({"status": "error", "message": "Failed to save annotation"}), 500

def _link_login_provider():
    """The crowd provider when the home page signs people in from a study
    link, else None. home() and /register must agree on this."""
    from potato.crowdsourcing import get_crowd_provider
    provider = get_crowd_provider()
    login_type = (config.get("login") or {}).get("type", "standard")
    if provider is None and login_type in ("url_direct", "prolific"):
        # Server started via a path that skipped init (e.g. some tests):
        # resolve the provider on first use.
        from potato.crowdsourcing import init_crowd_provider
        provider = init_crowd_provider(config)
    return provider


def _register_error(message: str):
    """The login page with a registration error, in the task's own form.

    These renders passed only the message, so the page fell back to the
    default title and the passwordless form: someone told to log in instead
    was shown a form with no password field.
    """
    return render_template(
        "home.html",
        login_error=message,
        title=config.get("annotation_task_name", "Annotation Platform"),
        require_password=config.get("require_password", True),
        **_sso_login_context())


def _username_owns_annotations(username: str) -> bool:
    """True when this username already has an annotation directory on disk.

    Used to refuse a registration that would adopt it, and to let an
    administrator issue the account instead (/admin/create_reset_token).
    Deliberately narrow: the existence of the stored state, nothing about
    its contents.
    On the MySQL backend the state is a database row, not a file.
    """
    usm = get_user_state_manager()
    if getattr(usm, "use_database", False) and username:
        # An error here refuses the registration rather than allowing it.
        try:
            return usm._mysql_user_state_cls.has_stored_state(username, usm.db_manager)
        except Exception:
            logger.exception("Could not check the database for '%s'", username)
            return True
    # user_dir (inside has_stored_state) refuses a name with a separator or
    # a leading dot before it touches the disk. A raw join let /register
    # report whether <any path>/user_state.json existed (CodeQL #406/#407).
    from potato.server_utils.usernames import has_stored_state
    return has_stored_state(config.get("output_annotation_dir"), username)


@app.route("/register", methods=["POST"])
def register():
    """
    Register a new user and initialize their user state.

    Args:
        username: The username to initialize state for
    """
    # Field names only: the form holds the password, and the headers the
    # session cookie, and potato.log keeps DEBUG lines in debug mode.
    logger.debug("Register request with fields: %s", sorted(request.form.keys()))

    if 'username' in session:
        logger.warning(f"User already logged in with username: {session['username']}, redirecting to annotate")
        return home()

    username = request.form.get("email")
    password = request.form.get("pass")

    logger.debug(f"Registration attempt for username: {username}")

    sso_context = _sso_login_context()
    if sso_context["oauth_providers"] and not sso_context["allow_local_login"]:
        logger.warning("Refused password registration for '%s': this task "
                       "signs in through SSO only (allow_local_login is false)",
                       username)
        return render_template(
            "home.html",
            login_error="This task signs in through single sign-on only.",
            title=config.get("annotation_task_name", "Annotation Platform"),
            require_password=config.get("require_password", True),
            **sso_context), 403

    # A study that signs workers in from their study link takes the worker id
    # from the link with no password. Registering that id first with a
    # password used to make the link land in the registrant's account; since
    # a link no longer enters an account with a password, it locks the worker
    # out instead. Nobody sees a registration form on these studies (the home
    # page asks for the link), so refuse it unless the config opts in.
    if (_link_login_provider() is not None
            and (config.get("login") or {}).get("allow_registration") is not True):
        logger.warning("Refused registration for %r: this study signs workers "
                       "in from their study link", username)
        return _register_error(
            "This study signs you in from your study link. Use the link "
            "you were given."), 403

    if not username or not password:
        logger.warning("Missing username or password")
        return _register_error("Username and password are required")

    # A declared machine annotator's id names the machine, not an account a
    # person may claim. Registering it would let that person record answers,
    # and adjudications, that the study counts as the machine's, and share
    # the state the machine's MCP token writes to.
    from potato.annotator_origin import web_login_refused
    if web_login_refused(config, username):
        logger.warning("Refused registration for '%s': it is a declared "
                       "machine annotator", username)
        return _register_error("That username is reserved on this task.")

    # A name the config gives a role is reserved too. The role is attached
    # to the bare name, so registering it first was a way to become an
    # admin or an adjudicator. The administrator issues these accounts
    # with POST /admin/create_reset_token.
    from potato.server_utils.rbac import is_reserved_username
    if is_reserved_username(username):
        logger.warning("Refused registration for '%s': the name holds a role "
                       "in the config", username)
        return _register_error("That username is reserved on this task. Ask the "
                               "study administrator for a sign-up link.")

    # Register the user with the authenticator
    logger.debug("Adding user to authenticator...")
    user_authenticator = UserAuthenticator.get_instance()

    # A known account is not a desync: the annotator pressed Register rather
    # than Log in. Asking the roster first matters, because the check below
    # used to see alice's own annotations and tell her to have her account
    # restored, and log an ERROR saying the roster was out of step.
    if user_authenticator.is_valid_username(username):
        logger.info("Registration for '%s' refused: the account already exists",
                    username)
        return _register_error("An account with that username already exists. "
                               "Log in instead.")

    # Refuse a username that already owns annotations but is not a known
    # account. That combination means the roster and the output directory have
    # gone out of step -- the roster file deleted, or the study moved without
    # it -- and registering would hand a stranger somebody else's work,
    # because an annotator's directory is keyed on the username alone.
    if _username_owns_annotations(username):
        logger.error(
            "Refused registration for '%s': %s already holds annotations "
            "but the account is not in the roster. The roster file "
            "(authentication.user_config_path) is missing or out of step with "
            "the output directory; restore it rather than re-registering. "
            "A coder whose codes were loaded from a file has no account "
            "yet: issue one with `potato reset-password`.",
            username, os.path.join(config.get("output_annotation_dir", ""),
                                   username))
        return _register_error("That username is already in use on this task. "
                               "Ask the study administrator to restore your account.")

    result = user_authenticator.add_user(username, password)

    if result != "Success":
        logger.warning(f"Registration failed for '{username}': {result}")
        return _register_error(result)

    # Persist user config if explicitly configured
    user_authenticator.save_user_config()

    logger.debug("Setting session variables...")
    session['username'] = username
    session.permanent = True

    logger.debug("Session keys after registration: %s", _logged_keys(dict(session)))
    logger.debug(f"Session ID: {session.sid if hasattr(session, 'sid') else 'No session ID'}")
    logger.debug(f"User state manager has user '{username}': {get_user_state_manager().has_user(username)}")
    logger.debug(f"All users in state manager: {get_user_state_manager().get_user_ids()}")

    # Initialize user state if needed
    if not get_user_state_manager().has_user(username):
        logger.debug(f"Initializing user state for new user: {username}")
        init_user_state(username)
        logger.debug(f"User state initialized. User exists: {get_user_state_manager().has_user(username)}")
        logger.debug(f"All users in state manager after init: {get_user_state_manager().get_user_ids()}")

    # Ensure user is in the correct starting phase
    usm = get_user_state_manager()
    user_state = usm.get_user_state(username)
    logger.debug(f"Retrieved user state for '{username}': {user_state}")
    logger.debug(f"User state phase: {user_state.get_phase() if user_state else 'No user state'}")

    # Set user to the first phase if they're in LOGIN.
    #
    # This used to read `phases.order[0]` straight out of the config and trust
    # it. A phase named in the order but never defined -- or defined but
    # unloadable -- has no entry in `phase_type_to_name_to_page`, so the
    # annotator was parked on a page that does not exist and every subsequent
    # request, `/` included, 500ed on a KeyError. `advance_phase` walks the
    # sequence the loader actually registered, which is the only sequence that
    # can be rendered.
    if user_state and user_state.get_phase() == UserPhase.LOGIN:
        usm.advance_phase(username)
        logger.debug(f"User state phase after advancement: {user_state.get_phase()}")

    # Assign instances if user doesn't have any
    if user_state and not user_state.has_assignments():
        logger.debug(f"Assigning instances to user {username}")
        get_item_state_manager().assign_instances_to_user(user_state)
        logger.debug(f"User has assignments after assignment: {user_state.has_assignments()}")

    logger.debug("=== REGISTER ROUTE END - Redirecting to home ===")
    # Redirect to home which will route to the appropriate phase
    return redirect(url_for("home"))

@app.route("/consent", methods=["GET", "POST"])
def consent():
    """
    Handle the consent phase of the annotation process.

    Returns:
        flask.Response: Rendered template or redirect
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)
    logger.debug(f'CONSENT: user_state: {user_state}')
    logger.debug(f'CONSENT: user_state.get_phase(): {user_state.get_phase()}')

    # Check that the user is still in the consent phase
    if user_state.get_phase() != UserPhase.CONSENT:
        # If not in the consent phase, redirect
        return home()

    # If the user is returning information from the page
    if request.method == 'POST':
        # The form should require that the user consent to the study
        logger.debug("POST -> CONSENT, fields: %s", sorted(request.form.keys()))

        refused = _refuse_unmet_phase_page(username, user_state)
        if refused is not None:
            return refused

        # Now that the user has consented, advance the state
        # and have the home page redirect to the appropriate next phase
        usm = get_user_state_manager()
        usm.advance_phase(session['username'])

        # Redirect to force a clean GET request (fixes POST leakage, issue #124)
        return redirect(url_for("home"))
    # Show the current consent form
    else:
        logger.debug("GET <- CONSENT")
        return get_current_page_html(config, username)

@app.route("/instructions", methods=["GET", "POST"])
def instructions():
    """
    Handle the instructions phase of the annotation process.

    Returns:
        flask.Response: Rendered template or redirect
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)

    # Check that the user is in the instructions phase
    if user_state.get_phase() != UserPhase.INSTRUCTIONS:
        # If not in the instructions phase, redirect
        return home()

    # If the user is returning information from the page
    if request.method == 'POST':
        logger.debug("POST -> INSTRUCTIONS, fields: %s", sorted(request.form.keys()))

        # Now that the user has read the instructions, advance the state
        # and have the home page redirect to the appropriate next phase
        refused = _refuse_unmet_phase_page(username, user_state)
        if refused is not None:
            return refused
        usm = get_user_state_manager()
        usm.advance_phase(session['username'])

        # Redirect to force a clean GET request (fixes POST leakage, issue #124)
        return redirect(url_for("home"))

    # Show the current set of instructions
    else:
        logger.debug(f'GET <-- INSTRUCTIONS')
        return get_current_page_html(config, username)

@app.route("/training", methods=["GET", "POST"])
def training():
    """
    Handle the training phase of the annotation process.

    This route manages the training phase where users practice annotation
    with feedback on their performance. It supports:
    - Displaying training instances with correct answers
    - Processing user annotations and providing feedback
    - Tracking training progress and performance
    - Advancing users based on training performance criteria
    - Allowing retries for failed attempts
    - Kicking out users who exceed max_mistakes threshold

    Training Configuration Options:
    - min_correct: Minimum correct answers needed to pass
    - require_all_correct: Whether all questions must be correct
    - max_mistakes: Maximum total mistakes before failure (kicked out)
    - max_mistakes_per_question: Maximum mistakes per question before failure
    - allow_retry: Whether to allow retrying incorrect answers
    - failure_action: "move_to_done" (kick out) or "repeat_training"

    Returns:
        flask.Response: Rendered template or redirect
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)

    # Check that the user is in the training phase
    if user_state.get_phase() != UserPhase.TRAINING:
        logger.debug(f'User {username} not in training phase, redirecting')
        return home()

    # Check if training is enabled in config
    training_config = config.get('training', {})
    if not training_config.get('enabled', False):
        logger.debug('Training not enabled, advancing to next phase')
        usm = get_user_state_manager()
        usm.advance_phase(username)
        return redirect(url_for("home"))

    # Get training state and initialize max_mistakes from config if not set
    training_state = user_state.get_training_state()
    passing_criteria = training_config.get('passing_criteria', {})

    # Initialize training instances if not already done
    if not training_state.training_instances:
        training_instances = get_training_instances()
        training_state.set_training_instances([item.get_id() for item in training_instances])

    # Set max_mistakes from config
    if training_state.max_mistakes == -1 and 'max_mistakes' in passing_criteria:
        training_state.set_max_mistakes(passing_criteria.get('max_mistakes', -1))
    if training_state.max_mistakes_per_question == -1 and 'max_mistakes_per_question' in passing_criteria:
        training_state.set_max_mistakes_per_question(passing_criteria.get('max_mistakes_per_question', -1))

    # Check if user has already failed due to too many mistakes
    if training_state.is_failed() or training_state.should_fail_due_to_mistakes():
        training_state.set_failed(True)
        logger.info(f'User {username} has failed training due to too many mistakes')
        # Move to DONE phase (kick out)
        user_state.set_current_phase_and_page((UserPhase.DONE, None))
        return render_template("training_failed.html",
                             message="You have exceeded the maximum number of allowed mistakes and cannot continue.",
                             total_mistakes=training_state.get_total_mistakes(),
                             max_mistakes=training_state.max_mistakes,
                             annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
                             username=username)

    # Get progress info
    total_questions = len(training_state.training_instances)
    current_question_num = training_state.get_current_question_index() + 1

    # Handle POST requests (annotation submission)
    if request.method == 'POST':
        logger.debug("POST -> TRAINING, fields: %s", sorted(request.form.keys()))

        # Persist the graded training state however this handler returns.
        #
        # Nothing saved after grading, so `total_correct`, `total_attempts`,
        # `total_mistakes`, `passed` and `failed` all stayed at their initial
        # values on disk while the in-memory object was correct. The page and
        # the log showed "Total Mistakes: 1"; the file said 0. Anything reading
        # the state -- an admin report, a restart, the DONE page deciding
        # whether this annotator failed qualification -- saw a study where
        # nobody had answered anything.
        #
        # Registered here rather than at each exit because the grading block
        # has nine of them, between the pass, fail, retry and advance paths.
        @after_this_request
        def _persist_training_state(response):
            try:
                get_user_state_manager().save_user_state(user_state)
            except Exception:
                logger.exception(
                    "Could not persist training state for %s", username)
            return response

        # Get the current training instance
        current_instance = user_state.get_current_training_instance()
        if not current_instance:
            logger.error(f'No training instance available for user {username}')
            return render_template("error.html", message="No training instance available")

        instance_id = current_instance.get_id()
        instance_text = current_instance.get_data().get('displayed_text', current_instance.get_data().get('text', ''))

        # Read the answer from STORED state, not from the form.
        #
        # Training answers arrive through the same /updateinstance autosave as every
        # other phase, keyed Label(schema, label). Reading request.form instead meant
        # grading against raw field names, and only radio and likert have a field name
        # equal to the bare schema — every other type is named "schema:::label" and so
        # never matched a correct_answers key, scoring the answer wrong no matter what
        # the user picked. dict(request.form) also keeps only the first value per key,
        # which made a multiselect impossible to grade at all.
        annotation_data = user_state.get_training_answers()

        # Get correct answers for this training instance
        correct_answers = get_training_correct_answers(instance_id)
        if not correct_answers:
            logger.error(f'No correct answers found for training instance {instance_id}')
            return render_template("error.html", message="Training data error")

        # Validate and process the annotation
        try:
            # Update user's training answer
            user_state.update_training_answer(instance_id, annotation_data)

            # Check if the answer is correct. "Nothing to mark here" ticks
            # are kept apart from the labels, under the page's key.
            _page = user_state.get_current_phase_and_page()[1]
            from potato.server_utils.training_grading import scheme_types
            is_correct = check_training_answer(
                annotation_data, correct_answers,
                nothing=user_state.get_nothing_schemas(f"__phase_page__:{_page}"),
                schema_types=scheme_types(_training_page_schemes()))

            # Track category performance for category-based assignment, from
            # the FIRST attempt at each question. Recording every attempt
            # counted a retried question twice, so wrong-then-right qualified
            # an annotator that right-first-time did not.
            instance_categories = get_training_instance_categories(instance_id)
            first_attempt = not training_state.completed_questions.get(
                instance_id, {}).get('attempts', 0)
            if instance_categories and first_attempt:
                training_state.record_category_answer(instance_categories, is_correct)

            if is_correct:
                logger.info(f'User {username} answered training question {instance_id} correctly')
                # Record correct answer
                retried = training_state.get_mistakes_for_question(instance_id) > 0
                training_state.add_answer(instance_id, True, training_state.get_mistakes_for_question(instance_id) + 1)
                training_state.clear_feedback()
                count_retries = TrainingState.counts_retries(config)
                scored = training_state.get_scored_correct_count(count_retries)

                # Pass early once min_correct is reached, unless every question
                # must be answered correctly: that cannot be decided before the
                # last one has been asked.
                min_correct = passing_criteria.get('min_correct', len(training_state.training_instances))
                if (not passing_criteria.get('require_all_correct', False)
                        and scored >= min_correct):
                    # User has passed training
                    training_state.set_passed(True)
                    logger.info(f'User {username} passed training with {scored} correct answers')

                    # Calculate category qualifications based on training performance
                    cat_config = config.get('category_assignment', {})
                    if cat_config.get('enabled', False):
                        qual_config = cat_config.get('qualification', {})
                        threshold = qual_config.get('threshold', 0.7)
                        min_questions = qual_config.get('min_questions', 1)
                        qualified = user_state.calculate_and_set_qualifications(threshold, min_questions)
                        if qualified:
                            logger.info(f'User {username} qualified for categories: {qualified}')

                    usm = get_user_state_manager()
                    usm.advance_phase(username)
                    return redirect(url_for("home"))

                if _training_is_lost(training_state, passing_criteria, training_config,
                                     total_questions, count_retries):
                    return _finish_training(username, user_state, training_state,
                                            passing_criteria, training_config, total_questions)

                # Move to next training question or complete training
                if user_state.advance_training_question():
                    # More questions available. Wipe this page's stored answers first:
                    # every training question shares one phase page key, so otherwise
                    # the next question inherits — and is graded against — this one's.
                    user_state.clear_phase_page_annotations()
                    message = ("Correct. Only first answers count toward passing, so this "
                               "one does not. Moving to the next question."
                               if retried and not count_retries
                               else "Correct! Moving to next question.")
                    training_state.set_feedback(True, message, False, "success")
                    # Redirect rather than render, matching consent/instructions/
                    # poststudy (issue #124) so a refresh cannot resubmit the answer.
                    return redirect(url_for("home"))
                else:
                    # All questions completed
                    return _finish_training(username, user_state, training_state,
                                            passing_criteria, training_config, total_questions)
            else:
                logger.info(f'User {username} answered training question {instance_id} incorrectly')
                # Record the mistake
                training_state.record_mistake(instance_id)

                # Check if user should fail due to too many mistakes
                if training_state.should_fail_due_to_mistakes():
                    training_state.set_failed(True)
                    logger.info(f'User {username} failed training - exceeded max_mistakes ({training_state.max_mistakes})')
                    user_state.set_current_phase_and_page((UserPhase.DONE, None))
                    return render_template("training_failed.html",
                                         message="You have exceeded the maximum number of allowed mistakes.",
                                         total_mistakes=training_state.get_total_mistakes(),
                                         max_mistakes=training_state.max_mistakes,
                                         annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
                                         username=username)

                # Check if user should fail due to too many mistakes on this question
                if training_state.should_fail_question_due_to_mistakes(instance_id):
                    training_state.set_failed(True)
                    logger.info(f'User {username} failed training - exceeded max_mistakes_per_question on {instance_id}')
                    user_state.set_current_phase_and_page((UserPhase.DONE, None))
                    return render_template("training_failed.html",
                                         message="You have made too many mistakes on a single question.",
                                         question_mistakes=training_state.get_mistakes_for_question(instance_id),
                                         max_mistakes_per_question=training_state.max_mistakes_per_question,
                                         annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
                                         username=username)

                # Get explanation for incorrect answer. `feedback.show_explanations`
                # and `feedback.allow_retry` are the documented spellings; they
                # were validated and then never read.
                feedback_config = training_config.get('feedback') or {}
                explanation = (get_training_explanation(instance_id)
                               if feedback_config.get('show_explanations', True) else "")

                # Check if user should be allowed to retry
                allow_retry = training_config.get('allow_retry',
                                                  feedback_config.get('allow_retry', True))

                # Once this mistake settles the result, offering a retry or the
                # next question only spends the annotator's time. A retry that
                # counts can still rescue this question, so it is not settled then.
                count_retries = TrainingState.counts_retries(config)
                if ((not allow_retry or not count_retries)
                        and _training_is_lost(training_state, passing_criteria,
                                              training_config, total_questions,
                                              count_retries)):
                    # Ended at this answer, so the explanation the retry page
                    # would have shown goes on the result page instead.
                    return _finish_training(username, user_state, training_state,
                                            passing_criteria, training_config,
                                            total_questions, explanation=explanation)

                if allow_retry:
                    # Same question again; the previous answer stays on the page so the
                    # user can see and change it.
                    training_state.set_feedback(
                        True, f"Incorrect. {explanation}", True, "error")
                    return redirect(url_for("home"))

                # No retry: move on. A wrong answer used to end the task here
                # under move_to_done whatever min_correct said, so with
                # min_correct: 2 of 3 one mistake failed a worker who could
                # still pass. Failing is decided by the passing criteria above.
                if user_state.advance_training_question():
                    user_state.clear_phase_page_annotations()
                    training_state.set_feedback(
                        True,
                        f"Previous answer was incorrect: {explanation}",
                        False, "warning")
                    return redirect(url_for("home"))
                # No more questions - check if passed
                return _finish_training(username, user_state, training_state,
                                        passing_criteria, training_config,
                                        total_questions)

        except Exception as e:
            logger.error(f'Error processing training annotation: {e}')
            import traceback
            traceback.print_exc()
            return render_template("error.html", message="Error processing training annotation")

    # Handle GET requests (display training question)
    else:
        logger.debug(f'GET <-- TRAINING for user {username}')

        # Bail out clearly if there is nothing to show; get_current_page_html would
        # otherwise render an empty question.
        if not user_state.get_current_training_instance():
            logger.error(f'No training instance available for user {username}')
            return render_template("error.html", message="No training instance available")

        # Render the generated phase page, exactly like consent/instructions/prestudy/
        # poststudy. This is what finally puts the annotation schemes on screen: the
        # standalone training.html carried a literal "{{ TASK_LAYOUT }}" that nothing
        # ever substituted, so the form was always empty.
        return get_current_page_html(config, username)


# Grading lives in server_utils/training_grading.py so the storage layer can call it
# without importing this module (which would be circular). Re-exported here because
# tests and older call sites import it from routes.
from potato.server_utils.training_grading import check_training_answer  # noqa: E402,F401


@app.route("/prestudy", methods=["GET", "POST"])
def prestudy():
    """
    Handle the prestudy phase of the annotation process.

    Returns:
        flask.Response: Rendered template or redirect
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)

    # Check that the user is in the prestudy phase
    if user_state.get_phase() != UserPhase.PRESTUDY:
        logger.debug('NOT IN PRESTUDY PHASE')
        return home()

    # If the user is returning information from the page
    if request.method == 'POST':
        logger.debug("POST -> PRESTUDY, fields: %s", sorted(request.form.keys()))

        # Advance the state and redirect to the appropriate next phase
        refused = _refuse_unmet_phase_page(username, user_state)
        if refused is not None:
            return refused
        usm = get_user_state_manager()
        usm.advance_phase(session['username'])

        # Redirect to force a clean GET request (fixes POST leakage, issue #124)
        return redirect(url_for("home"))

    # Show the current prestudy page
    else:
        logger.debug("GET <-- PRESTUDY")
        return get_current_page_html(config, username)

def _rework_open_for(username) -> bool:
    """Whether ``username`` has an open rework request (potato/rework.py)."""
    try:
        from potato.memos.api import memos_enabled
        if not memos_enabled(config):
            return False
        from potato.rework import requests_for
        return any(r["open"] for r in requests_for(config, username=username))
    except Exception:  # noqa: BLE001 - no rework table yet
        return False


def _first_item_owing_required(user_state):
    """Index of the first item that still lacks a required answer, or None.

    An item counts as annotated as soon as autosave stores any answer on it,
    so /annotate finished the study as soon as every item held something.
    The item on screen could still owe a required span or image (one answered
    question, then Next or a reload), and so could an earlier item: answer
    part of item 2, go back to item 1, jump to item 3 with go_to (which checks
    only the item being left) and finish it. The completion checks ask this
    first. The item on screen is checked first, then the others in order.
    """
    schemes = config.get("annotation_schemes", []) or []
    from potato.server_utils.annotation_values import required_label_set
    if not any(isinstance(s, dict) and (_scheme_is_required(s) or required_label_set(s))
               for s in schemes):
        return None
    current = user_state.get_current_instance_index()
    current_id = user_state.get_current_instance_id()
    if current_id and _instance_meets_required_annotation_rules(user_state, current_id):
        return current
    for index, iid in enumerate(getattr(user_state, "instance_id_ordering", []) or []):
        if index != current and _instance_meets_required_annotation_rules(user_state, iid):
            return index
    return None


def _check_required_or_block(user_state, instance_id: str):
    """Check required annotations and return a response refusing the move if
    they are not met, or None if OK."""
    unsatisfied = _instance_meets_required_annotation_rules(user_state, instance_id)
    if unsatisfied:
        msg = f"Required annotation(s) not completed: {', '.join(unsatisfied)}"
        logger.info(f"Blocking navigation: {msg} for instance {instance_id}")
        if request.is_json:
            return jsonify({"status": "validation_error", "message": msg, "unsatisfied_schemas": unsatisfied}), 400
        # A form post stays on the item: the page is rendered again, unmoved.
        # Returning None here let the move go ahead, so posting the form
        # (or /go_to) walked past every required question.
        return make_response(render_page_with_annotations(session["username"]))
    return None


def _emit_attention_block_webhook(username, instance_id, message) -> None:
    """quality.attention_check_failed: the annotator failed an attention check
    and is now blocked (wrong answer or skipped check)."""
    try:
        from potato.webhooks import get_webhook_emitter
        from potato.webhooks.events import (
            QUALITY_ATTENTION_CHECK_FAILED, build_attention_check_failed_payload)
        emitter = get_webhook_emitter()
        if emitter:
            emitter.emit(QUALITY_ATTENTION_CHECK_FAILED,
                         build_attention_check_failed_payload(
                             user_id=username, instance_id=instance_id,
                             message=message, blocked=True))
    except Exception:  # noqa: BLE001 - a webhook must not break navigation
        logger.exception("Could not emit quality.attention_check_failed")


def _emit_gold_accuracy_block_webhook(username, instance_id, qc_manager, message) -> None:
    """quality.gold_accuracy_blocked: the annotator's gold-standard accuracy
    fell under `accuracy.min_threshold` and `on_below_threshold` is block."""
    try:
        from potato.webhooks import get_webhook_emitter
        from potato.webhooks.events import (
            QUALITY_GOLD_ACCURACY_BLOCKED, build_gold_accuracy_blocked_payload)
        emitter = get_webhook_emitter()
        if emitter:
            accuracy = qc_manager.get_gold_accuracy(username)
            emitter.emit(QUALITY_GOLD_ACCURACY_BLOCKED,
                         build_gold_accuracy_blocked_payload(
                             user_id=username, instance_id=instance_id,
                             accuracy=accuracy["accuracy"],
                             evaluated=accuracy["total"],
                             threshold=qc_manager.qc_config.gold_min_accuracy,
                             message=message))
    except Exception:  # noqa: BLE001 - a webhook must not break navigation
        logger.exception("Could not emit quality.gold_accuracy_blocked")


def _webhook_annotation_body(username, instance_id):
    """What annotation.created/updated report: the annotator's stored answers
    on the item as ``{schema: {label: value}}`` (the documented shape), and
    their spans. It sent a flat merge of raw keys, which could not say which
    multiselect labels were chosen, and no spans."""
    try:
        labels = get_annotations_for_user_on(username, instance_id) or {}
        labels = {str(schema): dict(values) for schema, values in labels.items()
                  if isinstance(values, dict)}
    except Exception:  # noqa: BLE001
        labels = {}
    try:
        spans = [s.to_dict() for s in get_span_annotations_for_user_on(username, instance_id)]
    except Exception:  # noqa: BLE001
        spans = []
    return labels, spans


def _grade_leaving_attention_check(username, user_state, current_id) -> None:
    """Leaving an attention check without answering it fails it.

    Every forward move calls this: Next, a jump to an item further on, and
    jump-to-unannotated. Only Next did, so /go_to past a check left it
    ungraded, and with max_annotations_per_user the task could end with the
    check never failed.
    """
    try:
        from potato.quality_control import get_quality_control_manager
        qc_manager = get_quality_control_manager()
        # A timed trial that ran out (trial_timing) is not a skip: the
        # participant had no time left to answer. It is not graded, and
        # stays visible as a timeout in trials.csv.
        from potato.trial_timing import excuses_required_answer as _timed_out
        _trial = (getattr(user_state, "instance_id_to_trial", None) or {}).get(str(current_id))
        if qc_manager is not None and current_id and not _timed_out(_trial):
            skipped = qc_manager.record_skipped_attention_check(username, current_id)
            if skipped is not None:
                logger.warning("%s moved past attention check %s without answering",
                               username, current_id)
                if skipped.get("blocked"):
                    _reclaim_blocked_user_assignments(username, user_state,
                                                      current_instance_id=current_id)
                    # A block reached by skipping a check is the same event
                    # as one reached by answering it wrongly; it sent none.
                    if skipped.get("newly_blocked", True):
                        _emit_attention_block_webhook(username, current_id,
                                                      skipped.get("message"))
    except Exception:
        logger.error("Could not grade a skipped attention check", exc_info=True)


def _ibws_check_and_advance(user_state) -> bool:
    """Check if IBWS round is complete and advance to next round if so.

    Returns True if new tuples were added and the user was reassigned.
    """
    from potato.ibws_manager import get_ibws_manager

    ibws_mgr = get_ibws_manager()
    if not ibws_mgr or ibws_mgr.is_completed():
        return False

    ism = get_item_state_manager()
    usm = get_user_state_manager()

    # Find the BWS schema name
    bws_schema_name = None
    for scheme in config.get("annotation_schemes", []):
        if scheme.get("annotation_type") == "bws":
            bws_schema_name = scheme["name"]
            break

    if not bws_schema_name:
        return False

    if not ibws_mgr.check_round_complete(ism, bws_schema_name):
        return False

    # Round is complete — advance to next round
    logger.info(f"IBWS: Round {ibws_mgr.current_round} complete, advancing")
    new_tuples = ibws_mgr.advance_round(ism, usm, bws_schema_name)

    if not new_tuples:
        logger.info("IBWS: No more rounds needed, annotation complete")
        return False

    # Add new tuples to ISM
    id_key = config["item_properties"]["id_key"]
    from potato.server_utils.runtime_items import record_runtime_item
    for t in new_tuples:
        ism.add_item(str(t[id_key]), t)
        # Kept so a restart does not prune this round from annotators' queues.
        record_runtime_item(config, str(t[id_key]), t, "ibws")

    # Re-render displayed text for new items
    from potato.flask_server import _render_displayed_text  # noqa: cross-import
    text_key = config["item_properties"]["text_key"]
    _render_displayed_text(text_key)

    # Reassign instances to all active users
    for us in usm.get_all_users():
        ism.assign_instances_to_user(us)

    logger.info(f"IBWS: Added {len(new_tuples)} new tuples for round {ibws_mgr.current_round}")
    return True


def _active_pairs_running() -> bool:
    """Whether active_pairs is generating pairs and has not finished."""
    if not config.get("active_pairs"):
        return False
    from potato.active_pairs import get_manager
    manager = get_manager()
    return manager is not None and not manager.completed


def _active_pairs_wait_page():
    """The no-work page for an annotator whose pairs are all judged while
    others are still finishing the round."""
    return render_template(
        "no_work_available.html",
        annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
        no_work_reason="active_pairs_round",
        no_work_headline="The next round of pairs is not ready yet",
        no_work_explanation=("Every pair you were given has an answer. The next round is "
                             "chosen once the other annotators finish this one. Reload this "
                             "page in a few minutes."))


def _active_pairs_check_and_advance(user_state) -> bool:
    """When every pair of the current round has a judgment, add the next
    round's pairs (potato/active_pairs.py). True if pairs were added."""
    from potato import active_pairs
    manager = active_pairs.get_manager()
    if manager is None or manager.completed:
        return False
    ism, usm = get_item_state_manager(), get_user_state_manager()
    states = {u: usm.get_user_state(u) for u in usm.get_user_ids()}
    try:
        new_pairs = active_pairs.advance(config, manager, states)
    except Exception:  # noqa: BLE001 - keep the study running on the pairs it has
        logger.error("active_pairs: could not generate the next round", exc_info=True)
        return False
    if not new_pairs:
        return False
    id_key = config["item_properties"]["id_key"]
    from potato.server_utils.runtime_items import record_runtime_item
    for pair in new_pairs:
        ism.add_item(str(pair[id_key]), pair)
        record_runtime_item(config, str(pair[id_key]), pair, "active_pairs")
    from potato.flask_server import _render_displayed_text  # noqa: cross-import
    _render_displayed_text(config["item_properties"]["text_key"])
    for us in usm.get_all_users():
        ism.assign_instances_to_user(us)
    logger.info("active_pairs: added %d pairs for round %d", len(new_pairs), manager.round)
    return True


#: Sent by annotation.js on its navigation POSTs (Next, Previous, go-to,
#: jump-to-unannotated). Asks /annotate to answer with JSON instead of the page.
#: Only the value "1" does; "0" or anything else gets the page, as it reads.
NAVIGATION_REQUEST_HEADER = "X-Potato-Navigation"


#: Image references the grid shows as pictures rather than as text.
_GRID_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg",
                        ".tif", ".tiff", ".avif")


def _grid_tile_kind(value) -> str:
    if not isinstance(value, str):
        return "text"
    path = value.split("?", 1)[0].split("#", 1)[0].lower()
    if value.startswith("data:image/") or path.endswith(_GRID_IMAGE_SUFFIXES):
        return "image"
    return "text"


@app.route("/annotate/grid", methods=["GET"])
def annotate_grid():
    """Label a page of items at once for one radio or multiselect scheme.

    The items come from the annotator's own assignment, topped up through
    assign_instances_to_user exactly as Next does, so the assignment strategy
    and the per-item annotator cap hold. Saving goes through /updateinstance,
    one item at a time, from the page: the grid has no save path of its own,
    so both the user side and the item side are written and agreement sees
    grid labels like any others.
    """
    grid = config.get("grid_view") or {}
    if not grid.get("enabled"):
        return redirect(url_for("annotate"))
    if "username" not in session:
        return redirect(url_for("home"))
    username = session["username"]
    usm = get_user_state_manager()
    if not usm.has_user(username):
        return redirect(url_for("annotate"))
    user_state = usm.get_user_state(username)
    if user_state.get_phase() != UserPhase.ANNOTATION:
        return redirect(url_for("annotate"))
    # Blocked by attention checks: the annotation page says so and stops.
    if _qc_blocked(username):
        return redirect(url_for("annotate"))

    scheme = next((s for s in config.get("annotation_schemes") or []
                   if isinstance(s, dict) and s.get("name") == grid.get("scheme")), None)
    if scheme is None:
        return redirect(url_for("annotate"))
    page_size = int(grid.get("page_size", 24))

    ism = get_item_state_manager()
    annotated = set(user_state.get_annotated_instance_ids())

    def pending():
        return [iid for iid in user_state.instance_id_ordering
                if iid not in annotated and ism.has_item(iid)]

    items = pending()
    while len(items) < page_size:
        if not ism.assign_instances_to_user(user_state):
            break
        topped_up = pending()
        if len(topped_up) == len(items):
            break
        items = topped_up

    # Attention checks and gold items, placed in the page at the configured
    # frequency and assigned the way the single-item page assigns them, so a
    # grid save is scored like any other.
    from potato.server_utils.quality_control_injection import quality_control_page
    try:
        page_ids = quality_control_page(username, user_state, config, items[:page_size])
    except Exception:  # never refuse the page over quality control
        logger.exception("Could not place quality-control items in the grid for %s", username)
        page_ids = items[:page_size]

    tiles = []
    for iid in page_ids:
        content = ism.get_item(iid).get_text()
        kind = _grid_tile_kind(content)
        tiles.append({"id": iid, "kind": kind,
                      "content": content if isinstance(content, str) else str(content)})

    kind = scheme.get("annotation_type")
    labels = []
    if kind == "triage":
        # The triage scheme's own buttons: its labels, its keys, and the value
        # its hidden `decision` input stores, so the normal page shows a grid
        # decision as if it had been made there.
        from potato.server_utils.schemas import triage as triage_schema
        for value, default_label in (("accept", triage_schema.DEFAULT_ACCEPT_LABEL),
                                     ("reject", triage_schema.DEFAULT_REJECT_LABEL),
                                     ("skip", triage_schema.DEFAULT_SKIP_LABEL)):
            labels.append({"name": str(scheme.get(f"{value}_label", default_label)),
                           "value": value,
                           "key": str(scheme.get(f"{value}_key",
                                                 triage_schema.DEFAULT_KEYBINDINGS[value]))})
    else:
        for index, label in enumerate(scheme.get("labels") or []):
            name = str(label if isinstance(label, str) else (label or {}).get("name"))
            labels.append({"name": name, "value": name,
                           "key": str(index + 1) if index < 9 else ""})

    return render_template(
        "annotate_grid.html",
        title=config.get("annotation_task_name", "Annotation"),
        scheme_name=scheme["name"],
        scheme_description=scheme.get("description", ""),
        multiple=kind == "multiselect",
        scheme_kind=kind,
        labels=labels,
        tiles=tiles,
        n_annotated=len(annotated),
        username=username,
        # ui.theme: a forced light/dark theme applies here too, and in auto
        # mode the page carries the same toggle as the annotation page.
        ui_theme=_grid_ui_theme(),
    )


def _grid_ui_theme():
    from potato.server_utils.theme import resolve_ui_theme
    return resolve_ui_theme(config)


def _review_scope(username, user_state):
    """What a Previous/go_to review on /annotate is tied to: the user, the
    phase and page, and the IBWS round when there is one."""
    try:
        phase, page = user_state.get_current_phase_and_page()
        phase = getattr(phase, "name", str(phase))
    except Exception:
        phase, page = None, None
    ibws_round = None
    if config.get("ibws_config"):
        from potato.ibws_manager import get_ibws_manager
        mgr = get_ibws_manager()
        ibws_round = getattr(mgr, "current_round", None) if mgr else None
    return f"{username}|{phase}|{page}|{ibws_round}"


@app.route("/annotate", methods=["GET", "POST"])
def annotate():
    """
    Handle annotation page requests.
    """
    logger.debug("=== ANNOTATE ROUTE START ===")
    logger.debug("Session keys: %s", _logged_keys(dict(session)))
    logger.debug(f"Session username: {session.get('username', 'NOT_SET')}")
    logger.debug(f"Debug mode: {config.get('debug', False)}")
    logger.debug(f"Request method: {request.method}")
    logger.debug(f"Request content type: {request.content_type}")
    logger.debug(f"Request is JSON: {request.is_json}")

    # Check if user is logged in
    if 'username' not in session:
        logger.warning("Unauthorized access attempt to annotate page")
        return redirect(url_for("home"))

    username = session['username']
    logger.debug(f"Using username: {username}")
    logger.debug(f"All users in state manager: {get_user_state_manager().get_user_ids()}")

    # Ensure user state exists
    if not get_user_state_manager().has_user(username):
        logger.info(f"Creating missing user state for {username}")
        init_user_state(username)
        logger.debug(f"User state created. User exists: {get_user_state_manager().has_user(username)}")

    logger.debug("Handling annotation request")

    user_state = get_user_state(username)
    logger.debug(f"Retrieved state for user: {username}")
    logger.debug(f"User state: {user_state}")
    logger.debug(f"User state phase: {user_state.get_phase() if user_state else 'No user state'}")

    # Check user phase — guard against leaked nav button POSTs from non-annotation pages
    if not user_state or user_state.get_phase() != UserPhase.ANNOTATION:
        cur_phase = user_state.get_phase() if user_state else None
        logger.info(f"User {username} not in annotation phase (phase={cur_phase}), redirecting.")

        # If a nav POST arrived from a non-annotation page, handle it gracefully
        if request.method == 'POST':
            action = None
            if request.is_json and request.json:
                action = request.json.get('action')
            elif request.form:
                action = request.form.get('action')

            if action == 'next_instance' and cur_phase == UserPhase.TRAINING:
                # In training the Next button means "grade this practice question",
                # which advances one QUESTION, not one phase. Hand off to training()
                # rather than skipping the whole phase.
                #
                # This is also what removes the need for any training-specific
                # JavaScript: the shared Next button already flushes the debounce,
                # awaits saveAnnotations() and only then POSTs here, so the answer is
                # durably stored before it is read back for grading.
                logger.debug(f"next_instance during training for {username}, grading")
                return training()
            elif action == 'next_instance':
                # Treat as "submit current phase page" - advance to next phase
                refused = _refuse_unmet_phase_page(username, user_state)
                if refused is not None:
                    return refused
                logger.info(f"Leaked next_instance from phase {cur_phase}, advancing phase")
                get_user_state_manager().advance_phase(username)
                return redirect(url_for("home"))
            elif action == 'prev_instance':
                if get_user_state_manager().retreat_phase(username):
                    logger.info(f"Leaked prev_instance from phase {cur_phase}, moved to previous page/phase")
                    if user_state.get_phase() == UserPhase.ANNOTATION:
                        # Back from the post-study pages into items they
                        # have all done. Without this, /annotate finds
                        # nothing left and sends them straight forward
                        # again, the same as Previous within the items.
                        session["potato_reviewing"] = _review_scope(username, user_state)
                else:
                    logger.info(f"Leaked prev_instance from phase {cur_phase}, back navigation not allowed")
                return redirect(url_for("home"))

        # For non-nav POSTs (phase form submissions) and GETs, delegate to home()
        # so POST data is preserved for phase processing
        return home()

    # A user blocked by attention checks or gold accuracy gets no more work.
    # The block used to be only an overlay in the page: reloading handed out
    # the next item and its saves were stored. They go to the end of the
    # task, where a crowd participant gets the platform's failure code.
    if _qc_blocked(username):
        logger.info("%s is blocked by quality control; ending their task", username)
        user_state.advance_to_phase(UserPhase.DONE, None)
        get_user_state_manager().save_user_state(user_state)
        return redirect(url_for("done"))

    # Device routing: phones/tablets get the touch surface (/pocket) when the
    # task supports it; either way, record the device class so admins can see
    # who annotates from mobile. ?desktop=1 is the sticky opt-out ("Desktop
    # site"); opening /pocket clears it again. Tracking/redirect failures must
    # never take down the annotation page.
    if request.method == "GET":
        try:
            from potato.pocket.devices import get_device_tracker, is_touch_device
            from potato.pocket.routes import pocket_routing_state

            user_agent = request.headers.get("User-Agent", "")
            get_device_tracker().record(username, user_agent, "annotate")
            if request.args.get("desktop") == "1":
                session["force_desktop"] = True
            if (is_touch_device(user_agent)
                    and not session.get("force_desktop")
                    and pocket_routing_state()["available"]):
                logger.info(f"Touch device detected for {username}; routing to /pocket")
                # script_root, so a phone behind a URL prefix lands on this
                # study's /pocket and not on the bare host's.
                return redirect(request.script_root + "/pocket")
        except Exception:
            logger.debug("Device routing check failed", exc_info=True)

    # If the user hasn't yet been assigned anything to annotate, do so now.
    #
    # Also top up when they hold assignments and have annotated all of them.
    # The condition used to be "holds nothing", so a returning annotator was
    # permanently retired the first time they drained their queue: on a
    # `watch_data_directory` study -- a corpus that keeps arriving, which
    # implies a standing pool of annotators who come back -- they were shown
    # the completion page, with a completion code, while unassigned items sat
    # in the pool. The only way to consume the incoming stream was to keep
    # creating accounts. Assignment still respects every cap, so an annotator
    # who is genuinely finished gets nothing and falls through to completion
    # exactly as before.
    if not user_state.has_assignments() or _has_annotated_all_assigned(user_state):
        logger.debug(f"User {username} has no unannotated assignments, assigning instances")
        get_item_state_manager().assign_instances_to_user(user_state)
        logger.debug(f"User has assignments after assignment: {user_state.has_assignments()}")

        # If assignment produced nothing and user is an adjudicator,
        # redirect them to the adjudication page
        if not user_state.has_assignments():
            adj_mgr = get_adjudication_manager()
            if adj_mgr and adj_mgr.is_adjudicator(username):
                logger.info(f"Adjudicator {username} has no annotation items, redirecting to /adjudicate")
                return redirect(url_for("adjudicate"))

            # A surplus annotator: every item already has its full complement,
            # so nothing could be assigned. Falling through from here advanced
            # the phase and showed the completion page -- "You have completed
            # the annotation task and your responses are saved" to somebody who
            # never saw an item, with no annotation_output directory and not a
            # line in the log. On a pilot that reads as a broken study; in the
            # field it pays people for a page they could not work on.
            #
            # The phase is deliberately left at ANNOTATION so a reload
            # gives them work once whatever _diagnose_no_work names has
            # been dealt with -- more data, a raised cap, a group they
            # belong to, a quota above zero.
            if _engine_assigns():
                return _engine_no_work_page(username, user_state)
            reason, headline, explanation, advice = _diagnose_no_work(
                username, user_state)
            logger.warning(
                "No items could be assigned to %s (%s): %s. Showing the "
                "no-work page rather than the completion page.",
                username, reason, advice,
            )
            return render_template(
                "no_work_available.html",
                annotation_task_name=config.get(
                    "annotation_task_name", "Annotation Platform"),
                no_work_reason=reason,
                no_work_headline=headline,
                no_work_explanation=explanation,
            )

    # IBWS: Check if round is complete and advance if needed
    if config.get("ibws_config"):
        _ibws_check_and_advance(user_state)
    if config.get("active_pairs"):
        _active_pairs_check_and_advance(user_state)

    # Going back -- Previous, or a jump to an item -- starts a review, and a
    # review is not a request to finish. Without this, once every item held an
    # answer (an image item does as soon as it is visited: no shapes is an
    # answer), pressing Previous to check an earlier item ended the study, on
    # that request or on the page load after it. The review ends when Next
    # reaches the end of the list, which finishes the study as before.
    #
    # The flag names the phase, page and IBWS round it was set in, so one left
    # behind by a path that finishes without clearing it (an IBWS round, the
    # labeling engine's no-work page, a phase change outside /annotate)
    # expires instead of suppressing the next phase's completion check.
    review_scope = _review_scope(username, user_state)
    nav_action = None
    if request.method == 'POST':
        if request.is_json and isinstance(request.json, dict):
            nav_action = request.json.get('action')
        else:
            nav_action = request.form.get('action')
    if nav_action in ("prev_instance", "go_to"):
        session["potato_reviewing"] = review_scope
    reviewing = session.get("potato_reviewing") == review_scope

    # active_pairs: out of pairs while the round is still open. The next
    # round is made when everyone's pairs are judged; until then this
    # annotator waits on the no-work page rather than finishing.
    # Not while a pair owes a required answer (see _first_item_owing_required):
    # one autosaved answer made it count as judged, and the wait page left the
    # required question behind.
    if (not reviewing and not user_state.has_remaining_assignments()
            and _active_pairs_running() and _first_item_owing_required(user_state) is None):
        if not _active_pairs_check_and_advance(user_state) and _active_pairs_running():
            return _active_pairs_wait_page()

    # See if this user has finished annotating all of their assigned instances.
    # An annotator sent back for rework (potato/rework.py) has saved every item
    # already; while the request is open, opening the page shows the item rather
    # than finishing them again. Next at the end of the list still finishes.
    if (not reviewing and not user_state.has_remaining_assignments()
            and _first_item_owing_required(user_state) is None
            and not _rework_open_for(username)):
        # For IBWS, don't advance phase if more rounds are possible
        if config.get("ibws_config"):
            from potato.ibws_manager import get_ibws_manager
            ibws_mgr = get_ibws_manager()
            if ibws_mgr and not ibws_mgr.is_completed():
                # Still waiting for other annotators to finish the round
                pass
            else:
                logger.debug(f"User {username} has no remaining assignments (IBWS complete), advancing phase")
                get_user_state_manager().advance_phase(username)
                return redirect(url_for("home"))
        elif _engine_assigns():
            return _engine_no_work_page(username, user_state)
        else:
            waiting = _held_items_wait_page(username, user_state)
            if waiting is not None:
                return waiting
            logger.debug(f"User {username} has no remaining assignments, advancing phase")
            last_item = user_state.get_current_instance_id()
            get_user_state_manager().advance_phase(username)
            # Finishing leaves the last item, and its blanks count.
            if last_item:
                get_item_state_manager().reevaluate_adaptive_boost(last_item)
            return redirect(url_for("home"))

    _inject_quality_control_item_if_needed(username, user_state)

    # Handle POST requests
    if request.method == 'POST':
        logger.debug(f"POST request to annotate")
        if request.is_json:
            logger.debug("POST JSON keys: %s", _logged_keys(request.get_json(silent=True)))
        else:
            logger.debug("POST form fields: %s", sorted(request.form.keys()))

    if request.is_json and request.json and 'action' in request.json:
       logger.debug(f"Action from JSON: {request.json['action']}")
       action = request.json['action']
    else:
       logger.debug(f"Action from form: {request.form.get('action', 'init')}")
       action = request.form['action'] if 'action' in request.form else "init"

    logger.debug(f"Processing action: {action}")

    # NOTE: Annotations are saved in real-time via /updateinstance endpoint when users
    # click checkboxes, radio buttons, etc. This ensures proper timing tracking for
    # behavioral data. We do NOT save annotations during navigation - they should
    # already be saved by the time the user navigates.

    # The item this action leaves. Adaptive escalation counts a blank answer
    # only from an annotator who has gone past the item, so it is checked
    # again once they have.
    try:
        left_from = user_state.get_current_instance_id()
        left_index = user_state.get_current_instance_index()
    except Exception:
        left_from, left_index = None, -1

    if action == "prev_instance":
        logger.debug(f"Moving to previous instance for user: {username}")
        moved_back = move_to_prev_instance(username)
        if not moved_back and user_state.get_current_instance_index() <= 0:
            if get_user_state_manager().retreat_phase(username):
                logger.debug(f"User {username} at first annotation instance, moved back to previous phase/page")
                return redirect(url_for("home"))
            else:
                logger.debug(f"User {username} at first annotation instance, back navigation not allowed")
        acm = get_ai_cache_manager()
        if acm:
            acm.start_prefetch(user_state.current_instance_index,
                               getattr(acm, "prefetch_page_count_on_prev", 0),
                               instance_ids=user_state.instance_id_ordering)
    elif action == "next_instance":
        logger.debug(f"Moving to next instance for user: {username}")
        # Check required annotations before allowing forward navigation
        current_id = user_state.get_current_instance_id()
        block_response = _check_required_or_block(user_state, current_id)
        if block_response is not None:
            return block_response

        _grade_leaving_attention_check(username, user_state, current_id)

        moved_forward = move_to_next_instance(username)
        if not moved_forward and user_state.is_at_end_index():
            logger.debug(f"User {username} reached the end of assigned instances")
            # The item being left passed the check above, but an earlier one
            # can still owe a required answer (skipped with go_to): go there
            # rather than finish (see _first_item_owing_required).
            owing = (None if user_state.has_remaining_assignments()
                     else _first_item_owing_required(user_state))
            if owing is not None:
                logger.info("%s reached the end with item %s still owing a required "
                            "answer; moving them there", username, owing)
                user_state.go_to_index(owing)
                return redirect(url_for("annotate"))
            if not user_state.has_remaining_assignments():
                # IBWS: try to advance round before giving up
                if config.get("ibws_config"):
                    advanced = _ibws_check_and_advance(user_state)
                    if advanced:
                        # New tuples were added — reassign and continue
                        pass
                    else:
                        from potato.ibws_manager import get_ibws_manager
                        ibws_mgr = get_ibws_manager()
                        if ibws_mgr and ibws_mgr.is_completed():
                            logger.debug(f"User {username} completed all IBWS rounds")
                            get_user_state_manager().advance_phase(username)
                            # The last item is left too, and its blanks count.
                            get_item_state_manager().reevaluate_adaptive_boost(left_from)
                            return redirect(url_for("home"))
                elif config.get("active_pairs"):
                    # active_pairs: the next round may be ready; while the
                    # study is not finished an annotator out of pairs waits
                    # for others to finish the round.
                    from potato.active_pairs import get_manager as _pairs_manager
                    if not _active_pairs_check_and_advance(user_state):
                        manager = _pairs_manager()
                        if manager is not None and manager.completed:
                            get_user_state_manager().advance_phase(username)
                            get_item_state_manager().reevaluate_adaptive_boost(left_from)
                            return redirect(url_for("home"))
                        # The round is still open: the GET shows the wait page.
                        return redirect(url_for("annotate"))
                elif _engine_assigns():
                    return _engine_no_work_page(username, user_state)
                else:
                    if _held_items_wait_page(username, user_state) is not None:
                        # The GET renders the held page (top of this route).
                        return redirect(url_for("annotate"))
                    logger.debug(f"User {username} completed all assignments at end-of-list")
                    session.pop("potato_reviewing", None)
                    get_user_state_manager().advance_phase(username)
                    # The last item is left too, and its blanks count.
                    get_item_state_manager().reevaluate_adaptive_boost(left_from)
                    return redirect(url_for("home"))
        acm = get_ai_cache_manager()
        if acm:
            acm.start_prefetch(user_state.current_instance_index,
                               getattr(acm, "prefetch_page_count_on_next", 0),
                               instance_ids=user_state.instance_id_ordering)

    elif action == "go_to":
        # Try to get go_to from JSON first, then form
        go_to_value = None
        if request.is_json and request.json.get("go_to") is not None:
            go_to_value = request.json.get("go_to")
        elif request.form.get("go_to") is not None:
            go_to_value = request.form.get("go_to")

        logger.debug(f"go_to action with value: {go_to_value}")
        if go_to_value is not None:
            try:
                target_index = int(go_to_value)
            except (TypeError, ValueError):
                # The page only sends numbers; anything else was a 500.
                return jsonify({"status": "error",
                                "message": "go_to must be an item number"}), 400
            # Block forward go_to if required annotations aren't met
            if target_index > user_state.current_instance_index:
                current_id = user_state.get_current_instance_id()
                block_response = _check_required_or_block(user_state, current_id)
                if block_response is not None:
                    return block_response
                _grade_leaving_attention_check(username, user_state, current_id)

            go_to_id(username, target_index)
            acm = get_ai_cache_manager()
            if acm:
                ordering = user_state.instance_id_ordering
                acm.start_prefetch(user_state.current_instance_index, 1,
                                   instance_ids=ordering)
                acm.start_prefetch(user_state.current_instance_index, -1,
                                   instance_ids=ordering)

        else:
            logger.warning('go_to action requested but no go_to value provided')
    elif action == "jump_to_unannotated":
        # Check required annotations before jumping forward
        current_id = user_state.get_current_instance_id()
        block_response = _check_required_or_block(user_state, current_id)
        if block_response is not None:
            return block_response
        _grade_leaving_attention_check(username, user_state, current_id)

        # Find the next unannotated instance and jump to it
        next_idx = user_state.find_next_unannotated_index()
        if next_idx is not None:
            logger.debug(f"Jumping to next unannotated instance at index {next_idx}")
            user_state.go_to_index(next_idx)
        else:
            logger.debug(f"No unannotated instances found for user {username}")
            # Return a JSON response indicating no unannotated items
            if request.is_json:
                return jsonify({"status": "no_unannotated", "message": "All items have been annotated"})
    elif action == "jump_to_unannotated_prev":
        # Find the previous unannotated instance and jump to it
        prev_idx = user_state.find_prev_unannotated_index()
        if prev_idx is not None:
            logger.debug(f"Jumping to previous unannotated instance at index {prev_idx}")
            user_state.go_to_index(prev_idx)
        else:
            logger.debug(f"No unannotated instances found for user {username}")
            # Return a JSON response indicating no unannotated items
            if request.is_json:
                return jsonify({"status": "no_unannotated", "message": "All items have been annotated"})
    else:
        logger.debug(f'Action "{action}" - no specific handling')

    # Forward only: Previous leaves the item unfinished, not answered.
    if left_from and getattr(user_state, "get_current_instance_index", lambda: -1)() > left_index:
        get_item_state_manager().reevaluate_adaptive_boost(left_from)

    # After processing the action, check again if user has completed all assignments
    # This handles the case where the user just finished their last item
    # (not while they are reviewing earlier items; see `reviewing` above)
    owing = None
    if not reviewing and not user_state.has_remaining_assignments():
        owing = _first_item_owing_required(user_state)
        if owing is not None and owing != user_state.get_current_instance_index():
            # Every item holds something, but an earlier one still owes a
            # required answer: take the annotator there instead of finishing.
            logger.info("%s finished with item %s still owing a required answer; "
                        "moving them there", username, owing)
            user_state.go_to_index(owing)
    if (not reviewing and not user_state.has_remaining_assignments()
            and owing is None and not _rework_open_for(username)):
        if _active_pairs_running():
            # active_pairs still running: try for the next round's pairs.
            _active_pairs_check_and_advance(user_state)
        elif config.get("ibws_config"):
            from potato.ibws_manager import get_ibws_manager
            ibws_mgr = get_ibws_manager()
            if ibws_mgr and not ibws_mgr.is_completed():
                # IBWS still running — don't advance phase, try to get more tuples
                _ibws_check_and_advance(user_state)
            else:
                logger.debug(f"User {username} has completed all IBWS assignments, advancing phase")
                get_user_state_manager().advance_phase(username)
                return redirect(url_for("home"))
        elif _engine_assigns():
            return _engine_no_work_page(username, user_state)
        else:
            if _held_items_wait_page(username, user_state) is not None:
                # The GET renders the held page (top of this route).
                return redirect(url_for("annotate"))
            logger.debug(f"User {username} has completed all assignments, advancing phase")
            get_user_state_manager().advance_phase(username)
            if left_from:
                get_item_state_manager().reevaluate_adaptive_boost(left_from)
            # Use redirect to ensure next phase handler gets a GET request (fixes issue #115)
            return redirect(url_for("home"))

    # Handle GET requests with instance_id query parameter
    if request.method == 'GET' and request.args.get('instance_id'):
        instance_id = request.args.get('instance_id')
        logger.debug(f"GET request with instance_id parameter: {instance_id}")

        # Find the index of this instance in the user's assigned instances
        try:
            instance_index = user_state.instance_id_to_order.get(instance_id)
            if instance_index is None:
                instance_index = user_state.instance_id_ordering.index(instance_id)
                user_state.instance_id_to_order[instance_id] = instance_index
            logger.debug(f"Found instance {instance_id} at index {instance_index}")

            # Update the user's current instance to match the URL parameter
            if instance_index != user_state.current_instance_index:
                logger.debug(f"Updating user's current instance from index {user_state.current_instance_index} to {instance_index}")
                user_state.current_instance_index = instance_index
            else:
                logger.debug(f"User already on instance {instance_id} at index {instance_index}")
        except ValueError:
            logger.warning(f"Instance {instance_id} not found in user's assigned instances")
            # Don't change the current instance if the requested one isn't assigned to this user

    logger.debug("=== ANNOTATE ROUTE END ===")

    # A plain page load under the engine lands on the request the person
    # holds, not the last item they finished: a returning annotator otherwise
    # saw their old answer and had to press Next to reach the new request.
    if (request.method == "GET" and not request.args and _engine_assigns()):
        try:
            from potato.labeling_engine.integration.hooks import held_item_ids_for_user
            held = set(held_item_ids_for_user(user_state))
            current = user_state.get_current_instance_id()
            if held and current not in held:
                ordering = list(getattr(user_state, "instance_id_ordering", []) or [])
                target = next((i for i, iid in enumerate(ordering) if iid in held), None)
                if target is not None:
                    user_state.current_instance_index = target
        except Exception:
            logger.debug("engine: could not move to the held request", exc_info=True)

    # The annotation page's own navigation buttons load the next page with a
    # separate GET as soon as this answers, so rendering the whole page here
    # only for the browser to discard it cost a full render and a larger
    # response on every Next. They say so with this header; any other client
    # posting here still gets the page.
    if request.method == 'POST' and request.headers.get(NAVIGATION_REQUEST_HEADER) == "1":
        response = jsonify({
            "status": "ok",
            "instance_id": user_state.get_current_instance_id(),
        })
        response.headers['Cache-Control'] = 'no-store'
        return response

    # Render the page with any existing annotations
    # Prevent browser caching so window.location.reload() always gets fresh content
    # (browsers may serve stale cached GET responses after JS-triggered reloads)
    response = make_response(render_page_with_annotations(username))
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response

def _engine_blind_refusal(username, instance_id):
    """A 403 when the labeling engine has this person labeling this item blind.

    Blind requests (calibration, certification, audit) are what the engine's
    accuracy estimates and guarantees are computed from. A suggestion seen
    before answering pulls the answer toward the machine and inflates its
    measured accuracy, so the server refuses to produce one, whatever the
    page shows.
    """
    # The study's own no-assistance comparison group (ai_support.holdout)
    # is refused the same way: an assisted answer in that group would be the
    # very contamination the group exists to measure. Attention checks and
    # gold items are in that group, with the same answer, so it does not
    # tell an annotator which items are checks.
    from potato.assist_holdout import is_held_out
    if is_held_out(config, username, instance_id):
        return jsonify({
            "html": "", "error": "This item is in the study's no-assistance comparison "
                                 "group, so no AI suggestion is shown."}), 403
    from potato.labeling_engine.integration.hooks import is_blind
    if is_blind(username, instance_id):
        return jsonify({
            "html": "", "error": "This item is being labeled blind for the labeling "
                                 "engine, so no AI suggestion is shown."}), 403
    # An assistance arm that does not include this route's surface
    # (assist_experiment; potato/assist_holdout.py).
    from potato.assist_holdout import experiment_settings, surface_on
    surfaces = _route_surface(request.path)
    if isinstance(surfaces, str):
        surfaces = (surfaces,)
    if surfaces and experiment_settings(config) is not None \
            and not any(surface_on(config, username, instance_id, s) for s in surfaces):
        # A surface shown after the answer answers "nothing to show" exactly
        # as it does when it finds nothing: with adaptive per-class help, the
        # arm decision follows the model's predicted class, so a 403 here
        # would name that class to an annotator who could still change the
        # answer.
        inert = _AFTER_ANSWER_INERT.get(request.path)
        if inert is not None:
            return jsonify(inert)
        return jsonify({
            "html": "", "error": "This item's assistance arm does not include this kind "
                                 "of AI help."}), 403
    return None


#: What each after-answer route answers when it has nothing to show.
_AFTER_ANSWER_INERT = {
    "/api/second_look": {"prompt": False},
    "/api/rationale_check": {"note": False},
    "/api/code_fit_check": {"note": False},
    "/api/region_label": {},
}


#: The hint routes serve three assistants (hint, keyword, rationale), each its
#: own surface; the route is open when any is, and get_ai_suggestion checks
#: the one asked for once it knows which (_assistant_surface).
HINT_SURFACES = ("suggestion", "keywords", "rationales")


def _assistant_surface(ai_assistant: str) -> str:
    return {"keyword": "keywords", "rationale": "rationales"}.get(ai_assistant, "suggestion")


def _route_surface(path: str):
    """The assistance surface(s) an AI route serves (assist_experiment arms)."""
    if path.startswith("/api/option_highlights"):
        return "option_highlighting"
    if path.startswith("/api/option_sets"):
        return "option_sets"
    return {"/get_ai_suggestion": HINT_SURFACES, "/api/get_ai_suggestion": HINT_SURFACES,
            "/api/ai_assistant": HINT_SURFACES, "/api/chat/send": "chat",
            "/api/critique_annotations": "critique", "/api/prm/prelabel": "pre_annotation",
            "/api/second_look": "second_look",
            "/api/rationale_check": "rationale_check",
            "/api/where_to_look": "where_to_look",
            "/api/code_fit_check": "code_fit",
            "/api/rank_candidates": "candidate_ranking",
            "/api/trace_locator": "trace_locator",
            "/api/region_label": "region_label",
            "/api/span_snap": "span_snapping",
            "/api/segment_proposals": "segment_proposals"}.get(path)


#: Routes that put a model's view of the current item in front of the
#: annotator. Each calls ``_engine_blind_refusal`` first;
#: tests/server/test_labeling_engine_server.py checks every one returns 403 on
#: a blind item, so a new AI route must be listed here to ship.
ENGINE_BLIND_ROUTES = (
    ("GET", "/get_ai_suggestion"),
    ("GET", "/api/get_ai_suggestion"),
    ("GET", "/api/ai_assistant"),
    ("POST", "/api/chat/send"),
    ("POST", "/api/critique_annotations"),
    ("GET", "/api/option_highlights/0"),
    ("GET", "/api/prm/prelabel"),
    ("POST", "/api/second_look"),
    ("GET", "/api/option_sets"),
    ("POST", "/api/rationale_check"),
    ("GET", "/api/where_to_look"),
    ("POST", "/api/code_fit_check"),
    ("POST", "/api/rank_candidates"),
    ("POST", "/api/trace_locator"),
    ("POST", "/api/region_label"),
    ("POST", "/api/span_snap"),
    ("GET", "/api/segment_proposals"),
)


@app.route('/api/second_look', methods=['POST'])
def second_look_check():
    """Whether to ask the annotator to look again at the answer they just
    saved (decision_assist.second_look; potato/ai/second_look.py).

    Only for the item the annotator is on. Answers ``{prompt: false}`` unless
    the calibrated model confidently disagrees (or a placebo draw), and never
    carries the model's view unless ``reveal`` asks for it.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"prompt": False})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    data = request.get_json(silent=True) or {}
    if str(data.get("instance_id")) != str(current):
        return jsonify({"prompt": False})
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.second_look import check
    try:
        result = check(config, user_state, username, str(current), get_decision_assist(config))
    except Exception as exc:  # noqa: BLE001 - never block Next on the model
        logger.warning("second look check failed for %s/%s: %s", username, current, exc)
        return jsonify({"prompt": False})
    if result.get("prompt") or result.get("checked"):
        get_user_state_manager().save_user_state(user_state)
    if not result.get("prompt"):
        # Why there is no note (the model agrees, the rate cap, already
        # asked, ...) tells the annotator something about the model's view;
        # it stays in the server log.
        logger.debug("second look for %s/%s: %s", username, current, result.get("reason"))
        return jsonify({"prompt": False})
    return jsonify(result)


@app.route('/api/option_sets', methods=['GET'])
def option_sets_for_item():
    """The conformal option set for the current item and ``?scheme=``
    (decision_assist.option_sets; potato/ai/option_sets.py).

    ``{options: [...], coverage}``: an empty list when the set would be every
    option or sets are off. With ``show: after_answer`` the set is sent only
    once the annotator's answer to the scheme is saved.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"options": []})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.exposure import exposures, log_exposure
    from potato.ai.option_sets import eligible, get_option_sets, settings
    from potato.ai.second_look import saved_answer
    from potato.assist_holdout import assigned_arm
    name = request.args.get("scheme", "")
    scheme = next((s for s in eligible(config) if s["name"] == name), None)
    assist = get_decision_assist(config)
    sets = get_option_sets(config, assist)
    if scheme is None or sets is None:
        return jsonify({"options": []})
    s = settings(config)
    answered = saved_answer(user_state, str(current), scheme) is not None
    if s["show"] == "after_answer" and not answered:
        return jsonify({"options": [], "reason": "shown after the first answer"})
    usm = get_user_state_manager()
    try:
        chosen = sets.option_set(scheme, str(current),
                                 {uid: usm.get_user_state(uid) for uid in usm.get_user_ids()})
    except Exception as exc:  # noqa: BLE001 - no set rather than a broken page
        logger.info("option set for %s/%s failed: %s", current, name, exc)
        chosen = None
    if not chosen:
        return jsonify({"options": []})
    already = [e for e in exposures(user_state, str(current), "option_sets")
               if e.get("scheme") == name]
    if not already:
        log_exposure(user_state, str(current), name, "option_sets",
                     "after_answer" if answered else "before_answer", shown=chosen,
                     arm=assigned_arm(config, username, str(current)),
                     model=assist.model_version, calibration=assist.calibration_hash,
                     scheme=name, coverage=s["coverage"])
        usm.save_user_state(user_state)
    return jsonify({"options": chosen, "coverage": s["coverage"]})


@app.route('/api/second_look/decision', methods=['POST'])
def second_look_decision():
    """Keep my answer or Change, for a second-look note that was shown."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    data = request.get_json(silent=True) or {}
    from potato.ai.second_look import record_choice
    try:
        found = record_choice(user_state, str(data.get("instance_id")), str(data.get("token")),
                              str(data.get("choice")))
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Recording the second-look choice")}), 400
    if not found:
        return jsonify({"error": "no such second look"}), 404
    get_user_state_manager().save_user_state(user_state)
    return jsonify({"ok": True})


@app.route('/api/rationale_check', methods=['POST'])
def rationale_check_route():
    """Whether the explanation being typed contradicts the chosen label
    (decision_assist.rationale_check; potato/ai/rationale_check.py).

    Body: ``{instance_id, text_scheme, label, rationale}``. Answers
    ``{note: false}`` unless it does; then ``{note: true, message}``.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"note": False})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    data = request.get_json(silent=True) or {}
    if str(data.get("instance_id")) != str(current):
        return jsonify({"note": False})
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.rationale_check import check
    try:
        result = check(config, user_state, username, str(current),
                       str(data.get("text_scheme") or ""), str(data.get("label") or ""),
                       str(data.get("rationale") or ""), get_decision_assist(config))
    except Exception as exc:  # noqa: BLE001 - no note rather than a broken box
        logger.warning("rationale check failed for %s/%s: %s", username, current, exc)
        return jsonify({"note": False})
    if result.get("record"):
        get_user_state_manager().save_user_state(user_state)
    if not result.get("note"):
        logger.debug("rationale check for %s/%s: %s", username, current, result.get("reason"))
        return jsonify({"note": False})
    return jsonify({"note": True, "message": result["message"]})


@app.route('/api/where_to_look', methods=['GET'])
def where_to_look_route():
    """The paragraphs of the current item most likely to hold evidence for
    ``?scheme=`` (decision_assist.where_to_look; potato/ai/where_to_look.py).
    ``{marks: [{index, snippet}], paragraphs}``; no marks when off."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"marks": []})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.where_to_look import strip
    try:
        result = strip(config, user_state, username, str(current),
                       request.args.get("scheme", ""), get_decision_assist(config))
    except Exception as exc:  # noqa: BLE001 - no strip rather than a broken page
        logger.info("where to look for %s/%s failed: %s", username, current, exc)
        return jsonify({"marks": []})
    if result.pop("record", False):
        get_user_state_manager().save_user_state(user_state)
    return jsonify(result)


@app.route('/api/where_to_look/coverage', methods=['POST'])
def where_to_look_coverage():
    """How much of the document the annotator scrolled through, kept on the
    item's where_to_look record (largest value wins)."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    user_state = get_user_state(session['username'])
    data = request.get_json(silent=True) or {}
    from potato.ai.where_to_look import record_coverage
    if user_state is None or not record_coverage(user_state, str(data.get("instance_id")),
                                                 str(data.get("scheme") or ""),
                                                 data.get("coverage")):
        return jsonify({"ok": False})
    get_user_state_manager().save_user_state(user_state)
    return jsonify({"ok": True})


@app.route('/api/code_fit_check', methods=['POST'])
def code_fit_check_route():
    """Whether the excerpt just coded fits the code's current definition
    (decision_assist.code_fit_check; potato/ai/code_fit.py).

    Body: ``{instance_id, code, start, end}``. ``{note: false}``, or
    ``{note: true, message, code, token}``.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"note": False})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    data = request.get_json(silent=True) or {}
    if str(data.get("instance_id")) != str(current):
        return jsonify({"note": False})
    from potato.ai.code_fit import check
    from potato.ai.decision_assist import get_decision_assist
    try:
        result = check(config, user_state, username, str(current), str(data.get("code") or ""),
                       data.get("start"), data.get("end"), get_decision_assist(config))
    except Exception as exc:  # noqa: BLE001 - no note rather than a broken page
        logger.warning("code fit check failed for %s/%s: %s", username, current, exc)
        return jsonify({"note": False})
    if result.get("record"):
        get_user_state_manager().save_user_state(user_state)
    if not result.get("note"):
        logger.debug("code fit for %s/%s: %s", username, current, result.get("reason"))
        return jsonify({"note": False})
    return jsonify({k: result[k] for k in ("note", "message", "code", "token")})


@app.route('/api/code_fit_check/decision', methods=['POST'])
def code_fit_check_decision():
    """Keep, Recode or Revise the definition, for a code-fit note shown."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    user_state = get_user_state(session['username'])
    data = request.get_json(silent=True) or {}
    from potato.ai.code_fit import record_choice
    try:
        found = record_choice(user_state, str(data.get("instance_id")), str(data.get("token")),
                              str(data.get("choice")))
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Recording the code-check choice")}), 400
    if not found:
        return jsonify({"error": "no such note"}), 404
    get_user_state_manager().save_user_state(user_state)
    return jsonify({"ok": True})


@app.route('/api/rank_candidates', methods=['POST'])
def rank_candidates_route():
    """The decision model's order for a list of candidates: antecedents,
    knowledge-base entries or ontology terms (decision_assist.candidate_ranking;
    potato/ai/candidate_ranking.py).

    Body: ``{instance_id, kind, anchor, start, end, scheme, candidates: [{id,
    text, start, end}]}``. ``{order: [ids], chips}``; ``order`` is empty when
    ranking is off or the lists do not match what the server knows (saved
    spans, the scheme's ontology).
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"order": []})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    data = request.get_json(silent=True) or {}
    if str(data.get("instance_id")) != str(current):
        return jsonify({"order": []})
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or len(candidates) > 500:
        return jsonify({"error": "candidates must be a list of at most 500"}), 400
    from potato.ai.candidate_ranking import ranking
    from potato.ai.decision_assist import get_decision_assist
    try:
        result = ranking(config, user_state, username, str(current), str(data.get("kind") or ""),
                         str(data.get("anchor") or ""), candidates, get_decision_assist(config),
                         data.get("start"), data.get("end"), str(data.get("scheme") or ""))
    except Exception as exc:  # noqa: BLE001 - the search order rather than an error
        logger.info("candidate ranking failed for %s/%s: %s", username, current, exc)
        return jsonify({"order": []})
    if result.pop("record", False):
        get_user_state_manager().save_user_state(user_state)
    if result.get("reason"):
        logger.debug("candidate ranking refused for %s/%s: %s", username, current,
                     result.pop("reason"))
    return jsonify(result)


@app.route('/api/trace_locator', methods=['POST'])
def trace_locator_route():
    """Where the first error of the current trace probably is, once the
    annotator has said the run failed, and the next bisection question
    (decision_assist.trace_locator; potato/ai/trace_locator.py).

    Body: ``{instance_id, schema, answers: [{step, wrong}]}``.
    ``{region: [a, b], steps, bisect: {done, range, ask}}``, or
    ``{region: null}``.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    if current is None:
        return jsonify({"region": None})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    data = request.get_json(silent=True) or {}
    if str(data.get("instance_id")) != str(current):
        return jsonify({"region": None})
    answers = data.get("answers")
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.trace_locator import locate
    try:
        result = locate(config, user_state, username, str(current), str(data.get("schema") or ""),
                        get_decision_assist(config), answers if isinstance(answers, list) else [])
    except Exception as exc:  # noqa: BLE001 - no region rather than an error
        logger.info("trace locator failed for %s/%s: %s", username, current, exc)
        return jsonify({"region": None})
    if result.pop("record", False):
        get_user_state_manager().save_user_state(user_state)
    if result.get("region") is None:
        logger.debug("trace locator for %s/%s: %s", username, current, result.get("reason"))
        return jsonify({"region": None})
    return jsonify(result)


def _current_item_for_assist():
    """``(username, user_state, current item id)`` for an annotator's AI
    route, or ``(None, None, None)``."""
    if 'username' not in session:
        return None, None, None
    username = session['username']
    user_state = get_user_state(username)
    current = user_state.get_current_instance_id() if user_state else None
    return username, user_state, (str(current) if current is not None else None)


@app.route('/api/region_label', methods=['POST'])
def region_label_route():
    """A label for a shape the annotator has drawn and saved, when the study's
    region classifier is confident it is not the one drawn (region_labels;
    potato/ai/region_label.py).

    Body: ``{instance_id, schema, object_id}``. ``{label, p}``, ``{}``, or
    ``{pending: true}`` while the shape is not saved yet (the page asks again
    after the next save). Each saved shape is checked once, at most
    MAX_CHECKS_PER_ITEM per item, and every check is recorded.
    """
    username, user_state, current = _current_item_for_assist()
    if username is None:
        return jsonify({"error": "Not authenticated"}), 401
    if current is None:
        return jsonify({})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    data = request.get_json(silent=True) or {}
    schema_name = str(data.get("schema") or "")
    object_id = str(data.get("object_id") or "")
    from potato.ai import region_label
    s = region_label.settings(config)
    if str(data.get("instance_id")) != current or not s["enabled"] \
            or schema_name not in (s["schemes"] or []) or not object_id:
        return jsonify({})
    from potato.assist_holdout import assigned_arm, surface_on
    if not surface_on(config, username, current, "region_label"):
        return jsonify({})
    if not region_label.status(config, schema_name)["ready"]:
        return jsonify({})           # no classifier fitted: nothing to run
    shape = region_label.saved_shape(user_state, current, schema_name, object_id)
    if shape is None:
        return jsonify({"pending": True})
    drawn = str(shape.get("label") or "")
    refusal = region_label.may_check(user_state, username, current, object_id, drawn)
    if refusal is not None:
        logger.debug("region label for %s/%s: %s", username, current, refusal)
        return jsonify({})
    try:
        from potato.ai.critique import regions_from_objects
        from potato.ai.critique_service import load_image
        scheme = _find_scheme_by_name(schema_name)
        item_data = get_item_state_manager().get_item(current).get_data()
        from potato.server_utils.item_files import reading_item
        with reading_item(item_data):
            image = load_image(_critique_image_reference(item_data, scheme), config)
        regions = regions_from_objects([shape], image.width, image.height)
        found = region_label.chip(config, schema_name, image, regions[0]) if regions else None
    except Exception as exc:  # noqa: BLE001 - no chip rather than an error
        logger.info("region label for %s/%s failed: %s", username, current, exc)
        return jsonify({})
    # The label is chosen before drawing here, so the chip is a suggestion
    # only when the confident classifier disagrees with it. Every check is
    # recorded, shown or not.
    show = bool(found) and found["label"] != drawn
    from potato.ai.exposure import log_exposure
    log_exposure(user_state, current, schema_name, "region_label", "after_answer",
                 shown=[found["label"]] if show else [],
                 arm=assigned_arm(config, username, current), scheme=schema_name,
                 object_id=object_id, drawn=drawn, noted=show,
                 p=found["p"] if found else None)
    get_user_state_manager().save_user_state(user_state)
    return jsonify(found if show else {})


@app.route('/api/span_snap', methods=['POST'])
def span_snap_route():
    """Where a dragged span's edges should be after snapping to likely token
    boundaries (span_snapping; potato/ai/span_snap.py).

    Body: ``{instance_id, schema, start, end}``. ``{start, end, snapped}``.
    """
    username, user_state, current = _current_item_for_assist()
    if username is None:
        return jsonify({"error": "Not authenticated"}), 401
    # Whether the item is blind is the first thing a caller learns.
    if current is not None:
        blind = _engine_blind_refusal(username, current)
        if blind is not None:
            return blind
    data = request.get_json(silent=True) or {}
    try:
        start, end = int(data.get("start")), int(data.get("end"))
    except (TypeError, ValueError):
        return jsonify({"error": "start and end must be integers"}), 400
    plain = {"start": start, "end": end, "snapped": False}
    if current is None or str(data.get("instance_id")) != current:
        return jsonify(plain)
    from potato.ai.span_snap import suggest
    try:
        item = get_item_state_manager().get_item(current)
        result = suggest(config, user_state, username, current, str(data.get("schema") or ""),
                         start, end, str(item.get_text() or ""))
    except Exception as exc:  # noqa: BLE001 - the span as drawn
        logger.info("span snap for %s/%s failed: %s", username, current, exc)
        return jsonify(plain)
    if result.pop("record", False):
        get_user_state_manager().save_user_state(user_state)
    return jsonify(result)


@app.route('/api/span_snap/undo', methods=['POST'])
def span_snap_undo():
    """The annotator undid a snap; counted on the item's record."""
    username, user_state, current = _current_item_for_assist()
    if username is None:
        return jsonify({"error": "Not authenticated"}), 401
    data = request.get_json(silent=True) or {}
    from potato.ai.span_snap import record_undo
    if current is None or str(data.get("instance_id")) != current \
            or not record_undo(user_state, current, str(data.get("schema") or "")):
        return jsonify({"ok": False})
    get_user_state_manager().save_user_state(user_state)
    return jsonify({"ok": True})


@app.route('/api/segment_proposals', methods=['GET'])
def segment_proposals_route():
    """Ghost segments where speech was found in the current item's media
    (segment_proposals; potato/ai/segment_proposals.py). ``{segments}``."""
    username, user_state, current = _current_item_for_assist()
    if username is None:
        return jsonify({"error": "Not authenticated"}), 401
    if current is None:
        return jsonify({"segments": []})
    blind = _engine_blind_refusal(username, current)
    if blind is not None:
        return blind
    from potato.ai.segment_proposals import offer
    try:
        item_data = get_item_state_manager().get_item(current).get_data()
        result = offer(config, user_state, username, current, request.args.get("schema", ""),
                       item_data if isinstance(item_data, dict) else {})
    except Exception as exc:  # noqa: BLE001 - no proposals rather than an error
        logger.info("segment proposals for %s/%s failed: %s", username, current, exc)
        return jsonify({"segments": []})
    if result.pop("record", False):
        get_user_state_manager().save_user_state(user_state)
    result.pop("reason", None)
    return jsonify(result)


@app.route('/get_ai_suggestion', methods=['GET'])
def get_ai_suggestion():
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)
    blind = _engine_blind_refusal(username, user_state.get_current_instance_id())
    if blind is not None:
        return blind
    ais = get_ai_cache_manager()

    if ais is None:
        return jsonify({"error": "AI support not enabled"}), 400

    try:
        annotation_id = int(request.args.get('annotationId'))
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid annotationId"}), 400

    # Validate annotation_id is within range
    num_schemes = len(config.get("annotation_schemes", []))
    if annotation_id < 0 or annotation_id >= num_schemes:
        return jsonify({"error": "annotationId out of range"}), 400

    # `aiAssistant` is user-supplied and was the one parameter here not
    # checked: an unrecognized name reached
    # `ai_prompt[annotation_type].get(ai_assistant).get("output_format")` and
    # raised AttributeError on None -- a 500, four lines after `annotationId`
    # gets a clean 400. Valid names come from the prompt registry rather than a
    # literal list, so adding a prompt file cannot leave this behind.
    ai_assistant = request.args.get('aiAssistant')
    scheme = (config.get("annotation_schemes") or [])[annotation_id]
    annotation_type = scheme.get("annotation_type") if isinstance(scheme, dict) else None
    available = (get_ai_prompt() or {}).get(annotation_type) or {}
    if ai_assistant not in available:
        return jsonify({
            "error": f"Unknown aiAssistant {ai_assistant!r} for annotation "
                     f"type {annotation_type!r}",
            "available": sorted(available),
        }), 400

    # The item, by id. `get_current_instance_index()` is the annotator's
    # POSITION in their own ordering, and the AI cache resolved it against the
    # corpus in file order -- the same item only under `fixed_order`. Under
    # `random` or any reordering strategy the hint was about a different item
    # than the one on screen, and its answer was stamped onto the visible one.
    instance_id = user_state.get_current_instance_id()
    if instance_id is None:
        return jsonify({"error": "No current instance"}), 400

    # The keyword assistant answers with phrases copied out of the item, the
    # words text_as_image draws as a picture, and the page has no text to
    # highlight them on.
    from potato.server_utils import text_to_image
    if ai_assistant == "keyword" and text_to_image.hides_text(config):
        return jsonify({
            "error": "Keyword suggestions are off while text_as_image is on: "
                     "they quote the item text the picture hides."}), 409

    # The assistant asked for must be in this pair's arm (assist_experiment).
    from potato.assist_holdout import experiment_settings, surface_on
    if experiment_settings(config) is not None and not surface_on(
            config, username, instance_id, _assistant_surface(ai_assistant)):
        return jsonify({
            "html": "", "error": "This item's assistance arm does not include this kind "
                                 "of AI help."}), 403

    # assist_policy escalation: no generative help on an item the calibrated
    # decision model is already sure of (potato/ai/assist_router.py).
    from potato.ai.assist_router import provenance, withhold_generative
    if withhold_generative(config, user_state, username, instance_id,
                           scheme.get("name") if isinstance(scheme, dict) else None,
                           _assistant_surface(ai_assistant)):
        return jsonify({"skipped": "Hints are not offered on this item."})

    res = ais.get_ai_help(instance_id, annotation_id, ai_assistant)
    logger.debug(f"AI suggestion result: {res}")

    # Ensure proper JSON response with correct content-type
    if isinstance(res, dict):
        where = provenance(config)
        if where and "provenance" not in res:
            res = {**res, "provenance": where}
        return jsonify(res)
    elif isinstance(res, str):
        # If it's an error message string, wrap it
        return jsonify({"error": res})
    else:
        return jsonify(res)


def _trained_step_ratings(trained, n_steps):
    """A written-back step-model rating as prelabel suggestions, keeping only
    steps that exist with a reward the scheme stores (-1, 0, 1). Item data
    can be edited by hand or come from another tool, and the widget would
    drop a bad entry without saying so."""
    import math

    if not isinstance(trained, dict) or not isinstance(trained.get("steps"), list):
        return []
    out, seen = [], set()
    for step in trained["steps"]:
        if not isinstance(step, dict):
            continue
        index, reward = step.get("index"), step.get("reward")
        if isinstance(index, bool) or not isinstance(index, int) \
                or not 0 <= index < n_steps or index in seen:
            continue
        if isinstance(reward, bool) or reward not in (-1, 0, 1):
            continue
        confidence = step.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) \
                or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            confidence = None
        seen.add(index)
        out.append({"index": index, "reward": int(reward),
                    "confidence": confidence,
                    "reasoning": "Rated by the project's trained step model"})
    return out


# Per-(instance, schema) cache of LLM step pre-labels so repeated clicks on the
# "AI pre-label" button don't re-query the model. Keyed by (instance_id, schema).
_PRM_PRELABEL_CACHE: dict = {}


@app.route('/api/prm/prelabel', methods=['GET'])
def prm_prelabel():
    """Return LLM-suggested per-step process rewards for one process_reward schema.

    Query params: ``instance_id`` and ``schema`` (the process_reward scheme
    name). Response: ``{"steps": [{index, reward, reasoning, confidence}],
    "cached": bool}``. The human verifies each suggestion in the UI.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    instance_id = request.args.get('instance_id')
    schema_name = request.args.get('schema')
    if not instance_id or not schema_name:
        return jsonify({"error": "instance_id and schema are required"}), 400
    # The judge's reasoning quotes the item, and each new item is a paid
    # call: only the caller's own items.
    _refusal = _item_refusal_either_id(get_user_state(session['username']), str(instance_id))
    if _refusal is not None:
        return _refusal
    blind = _engine_blind_refusal(session['username'], str(instance_id))
    if blind is not None:
        return blind

    # Resolve the process_reward scheme by name.
    scheme = None
    for s in config.get("annotation_schemes", []):
        if s.get("name") == schema_name:
            scheme = s
            break
    if scheme is None or scheme.get("annotation_type") != "process_reward":
        return jsonify({"error": f"No process_reward schema named '{schema_name}'"}), 404
    if not scheme.get("ai_prelabel"):
        return jsonify({"error": "AI pre-labeling is not enabled for this schema"}), 400

    ism = get_item_state_manager()
    if not ism.has_item(str(instance_id)):
        return jsonify({"error": f"Unknown instance '{instance_id}'"}), 404
    item = ism.get_item(str(instance_id))
    data = item.get_data()
    steps_key = scheme.get("steps_key", "steps")
    steps = data.get(steps_key) if isinstance(data, dict) else None
    if not isinstance(steps, list) or not steps:
        return jsonify({"steps": [], "error": f"No steps found under '{steps_key}'"}), 200

    # A prm-reward run's written-back rating comes first: it was trained on
    # this project's own step labels, and it costs no judge call.
    try:
        from potato.model_review import prediction_field
        trained = (data.get(prediction_field(config)) or {}).get(schema_name)
    except AttributeError:
        trained = None
    rated = _trained_step_ratings(trained, len(steps))
    if rated:
        return jsonify({"steps": rated, "cached": False, "source": "model"})

    cache_key = (str(instance_id), schema_name)
    cached = _PRM_PRELABEL_CACHE.get(cache_key)
    if cached is not None:
        return jsonify({"steps": cached, "cached": True})

    try:
        from potato.ai.judge import JudgeService
        suggestions = JudgeService(config).judge_steps(str(instance_id), scheme, steps)
    except Exception as exc:  # noqa: BLE001
        logger.error("PRM prelabel failed for %s/%s: %s", instance_id, schema_name, exc)
        return jsonify({"error": "AI pre-labeling failed"}), 500

    if suggestions is None:
        return jsonify({
            "error": "AI judge unavailable — check ai_support / judge_alignment config"
        }), 503

    _PRM_PRELABEL_CACHE[cache_key] = suggestions
    return jsonify({"steps": suggestions, "cached": False})


@app.route('/api/option_highlights/<int:annotation_id>', methods=['GET'])
def get_option_highlights(annotation_id):
    """Get AI-suggested option highlights for a specific annotation.

    Returns the top-k most likely correct options for dimming non-highlighted options.

    Args:
        annotation_id: The annotation scheme index

    Returns:
        JSON with highlighted options and configuration:
        {
            "highlighted": ["option1", "option2"],
            "top_k": 3,
            "confidence": 0.85,
            "config": {...}
        }
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    user_state = get_user_state(username)
    blind = _engine_blind_refusal(username, user_state.get_current_instance_id())
    if blind is not None:
        return blind
    ais = get_ai_cache_manager()

    if ais is None:
        return jsonify({"error": "AI support not enabled"}), 400

    instance_id = user_state.get_current_instance_id()
    if instance_id is None:
        return jsonify({"error": "No current instance"}), 400

    # Get option highlights
    result = ais.get_option_highlights(instance_id, annotation_id)

    # Add only frontend-needed configuration info (exclude internal schema details)
    full_config = ais.get_option_highlighting_config()
    result["config"] = {
        "enabled": full_config.get("enabled", False),
        "top_k": full_config.get("top_k", 3),
        "dim_opacity": full_config.get("dim_opacity", 0.3),
        "auto_apply": full_config.get("auto_apply", False),
    }

    return jsonify(result)


@app.route('/api/option_highlights/config', methods=['GET'])
def get_option_highlighting_config():
    """Get the option highlighting configuration.

    Returns:
        JSON with option highlighting configuration:
        {
            "enabled": true,
            "top_k": 3,
            "dim_opacity": 0.4,
            "auto_apply": true,
            "schemas": null,
            "prefetch_count": 20
        }
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    ais = get_ai_cache_manager()

    if ais is None:
        return jsonify({
            "enabled": False,
            "top_k": 3,
            "dim_opacity": 0.4,
            "auto_apply": True,
            "schemas": None,
            "prefetch_count": 20
        })

    return jsonify(ais.get_option_highlighting_config())


@app.route('/api/option_highlights/prefetch', methods=['POST'])
def trigger_option_highlight_prefetch():
    """Trigger prefetching of option highlights for upcoming items.

    Request body (optional):
        {
            "count": 20  // Number of items to prefetch (uses config default if not provided)
        }

    Returns:
        JSON with prefetch status
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    user_state = get_user_state(username)
    ais = get_ai_cache_manager()

    if ais is None:
        return jsonify({"error": "AI support not enabled"}), 400

    if not ais.option_highlighting_enabled:
        return jsonify({"error": "Option highlighting not enabled"}), 400

    # Get prefetch count from request or use default
    prefetch_count = None
    if request.is_json and request.json:
        prefetch_count = request.json.get("count")

    index = user_state.get_current_instance_index()
    # No model calls for items this annotator will see unassisted.
    from potato.assist_holdout import assist_withheld
    ais.start_option_highlight_prefetch(
        index, prefetch_count,
        instance_ids=user_state.instance_id_ordering,
        skip=lambda instance_id: assist_withheld(config, username, instance_id))

    return jsonify({"status": "prefetch_started",
                    "from_instance": user_state.get_current_instance_id()})


@app.route("/health", methods=["GET"])
def health():
    """Unauthenticated liveness probe for containers and load balancers.

    Deliberately says almost nothing. It is reachable without a session (the
    path is whitelisted in ``check_session_validity``), so anything it reports
    is public: no task name, no item or annotator counts, no config. Callers
    that need those use ``/admin/health`` with an API key.

    Returns 200 once the state managers exist, 503 while the server is still
    coming up. A container HEALTHCHECK and the deploy provider's post-create
    poll both key on that transition.
    """
    try:
        get_user_state_manager()
        get_item_state_manager()
    except Exception:
        return jsonify({"status": "starting"}), 503
    return jsonify({"status": "ok"}), 200


# Admin routes for system inspection (read-only)
@app.route("/admin/health", methods=["GET"])
def admin_health():
    """
    Health check endpoint for administrators.

    Returns:
        flask.Response: JSON response with server status
    """
    # Check API key
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({
            "error": "Health check only available in debug mode or with valid API key"
        }), 403

    try:
        # Check if core managers are accessible
        usm = get_user_state_manager()
        ism = get_item_state_manager()

        return jsonify({
            "status": "healthy",
            "timestamp": str(datetime.datetime.now()),
            "managers": {
                "user_state_manager": "available",
                "item_state_manager": "available"
            },
            "config": {
                "debug_mode": config.get("debug", False),
                "annotation_task_name": config.get("annotation_task_name", "Unknown")
            }
        })
    except Exception:
        logger.exception("Health check failed")
        return jsonify({
            "status": "unhealthy",
            "error": "Health check failed; see the server log",
            "timestamp": str(datetime.datetime.now())
        }), 500


@app.route("/admin/system_state", methods=["GET"])
def admin_system_state():
    """
    Get overall system state including user and item statistics.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with system state
    """
    # Check API key
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({
            "error": "System state only available in debug mode or with valid API key"
        }), 403

    try:
        usm = get_user_state_manager()
        ism = get_item_state_manager()

        # Get all users
        users = get_users()
        user_stats = {}
        total_annotations = 0

        for username in users:
            user_state = usm.get_user_state(username)
            if user_state:
                user_annotations = len(user_state.get_all_annotations())
                total_annotations += user_annotations
                user_stats[username] = {
                    "phase": str(user_state.get_phase()),
                    "annotations_count": user_annotations,
                    "has_assignments": user_state.has_assignments(),
                    "remaining_assignments": user_state.has_remaining_assignments()
                }

        # Get item statistics
        items = ism.items()
        item_stats = {
            "total_items": len(items),
            "items_with_annotations": 0,
            "items_by_annotator_count": {}
        }

        for item in items:
            item_id = item.get_id()
            annotators = ism.get_annotators_for_item(item_id)
            if annotators:
                item_stats["items_with_annotations"] += 1
                annotator_count = len(annotators)
                item_stats["items_by_annotator_count"][annotator_count] = item_stats["items_by_annotator_count"].get(annotator_count, 0) + 1

        return jsonify({
            "system_state": {
                "total_users": len(users),
                "total_items": item_stats["total_items"],
                "total_annotations": total_annotations,
                "items_with_annotations": item_stats["items_with_annotations"],
                "items_by_annotator_count": item_stats["items_by_annotator_count"]
            },
            "users": user_stats,
            "config": {
                "debug_mode": config.get("debug", False),
                "annotation_task_name": config.get("annotation_task_name", "Unknown"),
                "max_annotations_per_user": config.get("max_annotations_per_user", "Unlimited"),
                "annotation_schemes": config.get("annotation_schemes", []),
                "ui": config.get("ui", {})
            }
        })
    except Exception as e:
        logger.exception("Failed to get system state")
        return jsonify({
            "error": "Failed to get system state; see the server log"
        }), 500


@app.route("/admin/all_instances", methods=["GET"])
def admin_all_instances():
    """
    Get all available instances for navigation purposes.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with all instances
    """
    # Check API key
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({
            "error": "All instances only available in debug mode or with valid API key"
        }), 403

    try:
        ism = get_item_state_manager()
        items = ism.items()

        all_instances = []
        for item in items:
            all_instances.append({
                "id": item.get_id(),
                "text": item.get_text(),
                "displayed_text": item.get_displayed_text()
            })

        return jsonify({
            "total_items": len(all_instances),
            "items": all_instances
        })
    except Exception as e:
        logger.exception("Failed to get all instances")
        return jsonify({
            "error": "Failed to get all instances; see the server log"
        }), 500





@app.route("/admin/user_state/<user_id>", methods=["GET"])
def admin_user_state(user_id):
    """
    Get detailed state for a specific user.
    Admin-only endpoint requiring API key.

    Args:
        user_id: The user ID to get state for

    Returns:
        flask.Response: JSON response with user state
    """
    logger.debug("=== ADMIN USER STATE ROUTE START ===")
    logger.debug(f"Requested user_id: {user_id}")
    logger.debug(f"Debug mode: {config.get('debug', False)}")

    # Check API key
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        logger.warning("Access denied to admin endpoint - invalid API key")
        return jsonify({
            "error": "User state only available in debug mode or with valid API key"
        }), 403
    try:
        logger.debug(f"Getting user state manager")
        usm = get_user_state_manager()
        logger.debug(f"All users in state manager: {usm.get_user_ids()}")
        logger.debug(f"Looking for user: {user_id}")
        logger.debug(f"User exists: {usm.has_user(user_id)}")

        user_state = usm.get_user_state(user_id)
        logger.debug(f"Retrieved user state: {user_state}")

        if not user_state:
            logger.warning(f"User '{user_id}' not found in state manager")
            return jsonify({
                "error": f"User '{user_id}' not found"
            }), 404

        # Get current instance
        current_instance = user_state.get_current_instance()
        current_instance_data = None
        if current_instance:
            # Get the base text
            base_text = current_instance.get_text()

            # Get span annotations for this instance and user
            span_annotations = get_span_annotations_for_user_on(user_id, current_instance.get_id())

            # Render the text with span annotations
            from potato.server_utils.schemas.span import render_span_annotations
            displayed_text = render_span_annotations(base_text, span_annotations)


            current_instance_data = {
                "id": current_instance.get_id(),
                "text": base_text,
                "displayed_text": displayed_text
            }

        # Helper to recursively convert all dict keys to strings
        def stringify_keys(obj):
            if isinstance(obj, dict):
                return {str(k): stringify_keys(v) for k, v in obj.items()}
            elif isinstance(obj, list):
                return [stringify_keys(i) for i in obj]
            else:
                return obj

        # Get all annotations
        all_annotations = user_state.get_all_annotations()

        # Convert all keys to strings for JSON serialization
        serializable_annotations = {}
        for instance_id, annotations in all_annotations.items():
            instance_id_str = str(instance_id)
            serializable_annotations[instance_id_str] = {}

            # Process labels
            if "labels" in annotations:
                for label, value in annotations["labels"].items():
                    if hasattr(label, 'schema_name') and hasattr(label, 'label_name'):
                        label_str = f"{label.schema_name}:{label.label_name}"
                    else:
                        label_str = str(label)
                    serializable_annotations[instance_id_str][label_str] = value

            # Process spans
            if "spans" in annotations:
                for span, value in annotations["spans"].items():
                    span_str = str(span)
                    serializable_annotations[instance_id_str][span_str] = value

        serializable_annotations = stringify_keys(serializable_annotations)

        # Get assignments
        assignments = []
        if user_state.has_assignments():
            for instance_id in user_state.get_assigned_instance_ids():
                instance = get_item_state_manager().get_item(instance_id)
                if instance:
                    assignments.append({
                        "id": instance.get_id(),
                        "text": instance.get_text(),
                        "displayed_text": instance.get_displayed_text(),
                        "has_annotation": instance_id in all_annotations
                    })

        return jsonify({
            "user_id": user_id,
            "phase": str(user_state.get_phase()),
            "current_instance": current_instance_data,
            "max_assignments": user_state.get_max_assignments(),
            "assignments": {
                "total": len(assignments),
                "annotated": len([a for a in assignments if a["has_annotation"]]),
                "remaining": len([a for a in assignments if not a["has_annotation"]]),
                "items": assignments
            },
            "annotations": {
                "total_count": len(all_annotations),
                "by_instance": serializable_annotations
            },
            "hints": {
                "cached_hints": list(user_state.get_cached_hints().keys()) if hasattr(user_state, 'get_cached_hints') else []
            }
        })
    except Exception as e:
        logger.exception(f"Failed to get user state for '{user_id}'")
        return jsonify({
            "error": "Failed to get user state; see the server log"
        }), 500


@app.route("/admin/item_state", methods=["GET"])
def admin_item_state():
    """
    Get state for all items in the system.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with item state
    """
    # Check API key
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({
            "error": "Item state only available in debug mode or with valid API key"
        }), 403

    try:
        ism = get_item_state_manager()
        items = ism.items()

        item_states = []
        for item in items:
            item_id = item.get_id()
            annotators = ism.get_annotators_for_item(item_id)

            item_states.append({
                "id": item_id,
                "text": item.get_text(),
                "displayed_text": item.get_displayed_text(),
                "annotators": list(annotators) if annotators else [],
                "annotation_count": len(annotators) if annotators else 0
            })

        # Sort by annotation count for easier analysis
        item_states.sort(key=lambda x: x["annotation_count"], reverse=True)

        return jsonify({
            "total_items": len(item_states),
            "items": item_states,
            "summary": {
                "items_with_annotations": len([i for i in item_states if i["annotation_count"] > 0]),
                "items_without_annotations": len([i for i in item_states if i["annotation_count"] == 0]),
                "average_annotations_per_item": sum(i["annotation_count"] for i in item_states) / len(item_states) if item_states else 0
            }
        })
    except Exception as e:
        logger.exception("Failed to get item state")
        return jsonify({
            "error": "Failed to get item state; see the server log"
        }), 500


def _plain_annotations(value):
    """``{schema: {label: value}}`` from a state keyed by Label objects.

    jsonify sorts keys, and Label objects cannot be ordered: the endpoint
    answered "'<' not supported between instances of 'Label' and 'Label'"
    for any item someone had annotated.
    """
    if not isinstance(value, dict):
        return value
    out = {}
    for key, inner in value.items():
        if hasattr(key, "get_schema") and hasattr(key, "get_name"):
            out.setdefault(str(key.get_schema()), {})[str(key.get_name())] = inner
        else:
            out[str(key)] = _plain_annotations(inner) if isinstance(inner, dict) else inner
    return out


@app.route("/admin/item_state/<item_id>", methods=["GET"])
def admin_item_state_detail(item_id):
    """
    Get detailed state for a specific item.
    Admin-only endpoint requiring API key.

    Args:
        item_id: The item ID to get state for

    Returns:
        flask.Response: JSON response with item state
    """
    # Check API key
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({
            "error": "Item state detail only available in debug mode or with valid API key"
        }), 403
    try:
        ism = get_item_state_manager()
        item = ism.get_item(item_id)

        if not item:
            return jsonify({
                "error": f"Item '{item_id}' not found"
            }), 404

        annotators = ism.get_annotators_for_item(item_id)

        # Get annotations from all users for this item
        usm = get_user_state_manager()
        item_annotations = {}

        for username in get_users():
            user_state = usm.get_user_state(username)
            if user_state:
                user_annotations = user_state.get_all_annotations()
                if item_id in user_annotations:
                    item_annotations[username] = _plain_annotations(
                        user_annotations[item_id])

        return jsonify({
            "item_id": item_id,
            "text": item.get_text(),
            "displayed_text": item.get_displayed_text(),
            "annotators": list(annotators) if annotators else [],
            "annotation_count": len(annotators) if annotators else 0,
            "annotations": item_annotations
        })
    except Exception as e:
        logger.exception(f"Failed to get item state for '{item_id}'")
        return jsonify({
            "error": "Failed to get item state; see the server log"
        }), 500


# Test Support Endpoints (only available in debug mode)

@app.route("/admin/api/test/reset_state", methods=["POST"])
def admin_api_test_reset_state():
    """
    Reset server state for testing purposes.
    Only available in debug mode.

    This endpoint clears user state and reloads data, allowing tests
    to start with a fresh state without restarting the server.

    Returns:
        flask.Response: JSON response with reset status
    """
    if not config.get('debug', False):
        return jsonify({'error': 'This endpoint is only available in debug mode'}), 403
    # Wipes every annotator's state: debug alone is not enough when the port is
    # reachable from other machines.
    if not validate_admin_api_key(request.headers.get('X-API-Key')):
        return jsonify({'error': 'Admin authentication required'}), 403

    try:
        from potato.user_state_management import clear_user_state_manager, init_user_state_manager
        from potato.item_state_management import clear_item_state_manager, init_item_state_manager
        from potato.flask_server import load_all_data  # noqa: cross-import
        from potato.authentication import UserAuthenticator

        # Clear existing state
        clear_user_state_manager()
        clear_item_state_manager()

        # Clear ICL labeler if it exists
        try:
            from potato.ai.icl_labeler import clear_icl_labeler
            clear_icl_labeler()
        except ImportError:
            pass

        # Reinitialize state
        UserAuthenticator.init_from_config(config)
        init_user_state_manager(config)
        init_item_state_manager(config)
        load_all_data(config)

        logger.info("Server state reset successfully for testing")
        return jsonify({
            'status': 'success',
            'message': 'Server state reset successfully'
        })

    except Exception as e:
        logger.exception("Failed to reset server state")
        return jsonify({
            'status': 'error',
            'message': 'Failed to reset state; see the server log'
        }), 500


# New Admin Dashboard API Endpoints

@app.route("/admin/api/overview", methods=["GET"])
def admin_api_overview():
    """
    Get dashboard overview data.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with overview statistics
    """
    result = admin_dashboard.get_dashboard_overview()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/annotators", methods=["GET"])
def admin_api_annotators():
    """
    Get detailed annotator data including timing information.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with annotator data
    """
    result = admin_dashboard.get_annotators_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/instances", methods=["GET"])
def admin_api_instances():
    """
    Get paginated instances data with sorting and filtering.
    Admin-only endpoint requiring API key.

    Query Parameters:
        page: Page number (default: 1)
        page_size: Items per page (default: 25)
        sort_by: Sort field (annotation_count, completion_percentage, disagreement, id, average_time)
        sort_order: Sort order (asc, desc)
        filter_completion: Filter by completion (completed, incomplete, all)

    Returns:
        flask.Response: JSON response with paginated instances data
    """
    # Get query parameters
    try:
        page = max(1, int(request.args.get('page', 1)))
        page_size = max(1, int(request.args.get('page_size', 25)))
    except ValueError:
        return jsonify({"error": "page and page_size must be whole numbers"}), 400
    sort_by = request.args.get('sort_by', 'annotation_count')
    sort_order = request.args.get('sort_order', 'desc')
    filter_completion = request.args.get('filter_completion')
    try:
        min_disagreement = float(request.args['min_disagreement']) \
            if request.args.get('min_disagreement') not in (None, '') else None
    except ValueError:
        return jsonify({"error": "min_disagreement must be a number from 0 to 1"}), 400

    result = admin_dashboard.get_instances_data(
        filter_annotator=request.args.get('annotator') or None,
        filter_label=request.args.get('label') or None,
        min_disagreement=min_disagreement,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_order=sort_order,
        filter_completion=filter_completion
    )
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/config", methods=["GET", "POST"])
def admin_api_config():
    """
    Get or update system configuration.
    Admin-only endpoint requiring API key.

    GET: Returns current configuration
    POST: Updates configuration with provided data

    Returns:
        flask.Response: JSON response with configuration data or update result
    """
    # The POST branch is authorized inside admin_dashboard.update_config(), but
    # the GET branch read straight from `config` and returned it to anyone.
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    if request.method == "GET":
        # What assignment is using now. The config dict held the startup
        # values (and max_annotations_per_item even when the cap came from
        # num_annotators_per_item), so it could disagree with the server.
        response_data = admin_dashboard.effective_config()
        response_data.update({
            "annotation_task_name": config.get("annotation_task_name", "Unknown"),
            "debug_mode": config.get("debug", False),
        })

        # Add training configuration if present
        if "training" in config:
            response_data["training"] = config["training"]

        return jsonify(response_data)

    elif request.method == "POST":
        # Changing assignment settings needs more than dashboard access.
        if not validate_admin_api_key(api_key, permission="manage_assignment"):
            return jsonify({"error": "The manage_assignment permission is required"}), 403
        # Update configuration
        config_updates = request.get_json(silent=True)
        if not config_updates:
            return jsonify({"error": "No configuration updates provided"}), 400

        result = admin_dashboard.update_config(config_updates)
        if isinstance(result, tuple):
            return jsonify(result[0]), result[1]
        return jsonify(result)


@app.route("/admin/api/user/<username>/set_instances", methods=["POST"])
def admin_api_set_user_instances(username):
    """
    Set the maximum number of instances for a specific user.
    Admin-only endpoint requiring API key.

    JSON Body:
        max_instances (int): New max instance count. Use -1 for unlimited.

    Returns:
        flask.Response: JSON response with updated user info
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="manage_assignment"):
        return jsonify({"error": "Admin authentication required"}), 403

    data = request.get_json()
    if not data or 'max_instances' not in data:
        return jsonify({"error": "max_instances is required"}), 400

    max_instances = int(data['max_instances'])

    usm = get_user_state_manager()
    user_state = usm.get_user_state(username)
    if not user_state:
        return jsonify({"error": f"User '{username}' not found"}), 404

    # Don't allow setting below current annotation count (can't un-annotate)
    current_count = user_state.get_annotation_count()
    if max_instances >= 0 and max_instances < current_count:
        max_instances = current_count

    user_state.set_max_assignments(max_instances)

    return jsonify({
        "success": True,
        "username": username,
        "max_instances": max_instances,
        "current_annotations": current_count
    })


@app.route("/admin/api/user/<username>/unblock", methods=["POST"])
def admin_api_unblock_user(username):
    """Lift a quality-control block (attention checks or gold accuracy).

    For a block an admin finds was wrong, most often a gold item with the
    wrong label. Before this, nothing could lift a block: it meant editing
    quality_control_results.json and the user's state by hand. The recorded
    results stay; see QualityControlManager.unblock for how counting
    restarts. An annotator the block had sent to the end of the task goes
    back to the annotation phase and is given items again; on a crowd
    platform they get the success code if they then finish.
    """
    api_key = request.headers.get("X-API-Key")
    if not validate_admin_api_key(api_key, permission="manage_users"):
        return jsonify({"error": "Admin authentication required"}), 403

    from potato.quality_control import get_quality_control_manager
    qc = get_quality_control_manager()
    if qc is None:
        return jsonify({"error": "Quality control is not configured"}), 404
    usm = get_user_state_manager()
    user_state = usm.get_user_state(username)
    if not user_state:
        return jsonify({"error": f"User '{username}' not found"}), 404
    if not qc.is_user_blocked(username):
        return jsonify({"success": True, "username": username, "lifted": [],
                        "reopened": False,
                        "message": f"{username} is not blocked."})

    result = qc.unblock(username)
    reopened = False
    phase = user_state.get_phase()
    from potato.server_utils.item_access import excluded
    if str(getattr(phase, "value", phase)).lower() == "done" and not excluded(user_state):
        pages = list((getattr(usm, "phase_type_to_name_to_page", {}) or {})
                     .get(UserPhase.ANNOTATION, {}).keys())
        # Only the post-study pages recorded as they left them: a block can
        # send someone to the end page without their seeing any, so the
        # pages are not worked out from where they are, as rework does.
        from potato.server_utils.reentry import record_reentry
        record_reentry(user_state)
        user_state.advance_to_phase(UserPhase.ANNOTATION, pages[0] if pages else None)
        reopened = True
    if reopened or str(getattr(user_state.get_phase(), "value", "")).lower() == "annotation":
        # The block gave their unfinished items to others; give them work
        # again and put them on the first item they have not done.
        get_item_state_manager().assign_instances_to_user(user_state)
        ordering = [str(i) for i in getattr(user_state, "instance_id_ordering", []) or []]
        for index, iid in enumerate(ordering):
            if not user_state.has_annotated(iid):
                user_state.go_to_index(index)
                break
    usm.save_user_state(user_state)
    logger.info("Admin unblocked %s (%s); reopened=%s",
                username, ", ".join(result["lifted"]) or "nothing", reopened)
    return jsonify({"success": True, "username": username,
                    "lifted": result["lifted"], "reopened": reopened})


@app.route("/admin/api/stale_assignments", methods=["GET"])
def admin_api_stale_assignments():
    """
    Get a list of stale instance assignments (assigned but not annotated past timeout).

    Returns:
        flask.Response: JSON with stale assignment info
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    import time
    ism = get_item_state_manager()
    usm = get_user_state_manager()
    timeout_hours = ism.reclaim_timeout_hours
    cutoff = time.time() - (timeout_hours * 3600)
    stale = []

    for iid, user_timestamps in ism.assignment_timestamps.items():
        for username, timestamp in user_timestamps.items():
            user_state = usm.get_user_state(username)
            if user_state and user_state.has_annotated(iid):
                continue
            hours_ago = (time.time() - timestamp) / 3600
            stale.append({
                'instance_id': iid,
                'username': username,
                'assigned_hours_ago': round(hours_ago, 1),
                'is_stale': timestamp < cutoff
            })

    stale.sort(key=lambda x: x['assigned_hours_ago'], reverse=True)
    return jsonify({
        'stale_assignments': stale,
        'timeout_hours': timeout_hours,
        'reclaim_enabled': ism.reclaim_enabled
    })


@app.route("/admin/api/reclaim_instance", methods=["POST"])
def admin_api_reclaim_instance():
    """
    Manually reclaim a specific instance assignment from a user.

    JSON Body:
        instance_id (str): The instance to reclaim
        username (str): The user to reclaim from
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="manage_assignment"):
        return jsonify({"error": "Admin authentication required"}), 403

    data = request.get_json()
    if not data or 'instance_id' not in data or 'username' not in data:
        return jsonify({"error": "instance_id and username are required"}), 400

    iid = data['instance_id']
    username = data['username']

    ism = get_item_state_manager()
    usm = get_user_state_manager()
    user_state = usm.get_user_state(username)

    if not user_state:
        return jsonify({"error": f"User '{username}' not found"}), 404

    if user_state.has_annotated(iid):
        return jsonify({"error": "Cannot reclaim: user has already annotated this instance"}), 400

    reclaimed = ism._reclaim_unannotated_assignment(
        user_state,
        iid,
        reason="manual_admin_reclaim",
    )
    if not reclaimed:
        return jsonify({"error": "Instance is not assigned to this user"}), 400

    get_user_state_manager().save_user_state(user_state)

    return jsonify({"success": True, "instance_id": iid, "username": username})


@app.route("/admin/api/questions", methods=["GET"])
def admin_api_questions():
    """
    Get aggregate analysis data for all annotation schemas/questions.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with questions data and visualizations
    """
    result = admin_dashboard.get_questions_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/annotation_history", methods=["GET"])
def admin_api_annotation_history():
    """
    Get detailed annotation history data with filtering options.
    Admin-only endpoint requiring API key.

    Query Parameters:
        user_id: Optional user ID to filter by
        instance_id: Optional instance ID to filter by
        minutes: Optional time window in minutes

    Returns:
        flask.Response: JSON response with annotation history data
    """
    user_id = request.args.get('user_id')
    instance_id = request.args.get('instance_id')
    minutes = request.args.get('minutes')

    if minutes:
        try:
            minutes = int(minutes)
        except ValueError:
            return jsonify({"error": "Invalid minutes parameter"}), 400

    result = admin_dashboard.get_annotation_history_data(
        user_id=user_id,
        instance_id=instance_id,
        minutes=minutes
    )
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/suspicious_activity", methods=["GET"])
def admin_api_suspicious_activity():
    """
    Get comprehensive suspicious activity analysis.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with suspicious activity data
    """
    result = admin_dashboard.get_suspicious_activity_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/crowdsourcing", methods=["GET"])
def admin_api_crowdsourcing():
    """
    Get crowdsourcing platform statistics (MTurk, Prolific).
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with crowdsourcing data including:
        - summary: Overall worker counts by platform
        - prolific: Prolific-specific statistics and worker list
        - mturk: MTurk-specific statistics and worker list
        - other: Non-crowdsourcing workers
    """
    result = admin_dashboard.get_crowdsourcing_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/agreement", methods=["GET"])
def admin_api_agreement():
    """
    Get inter-annotator agreement metrics.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with agreement metrics including:
        - overall: Average Krippendorff's alpha across schemas
        - by_schema: Per-schema agreement metrics
        - interpretation: Human-readable interpretation
    """
    result = admin_dashboard.get_agreement_metrics()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/agent_rollup", methods=["GET"])
def admin_api_agent_rollup():
    """
    Per-agent aggregation of turn-level annotations across the dataset.

    For every turn-level scheme (``turn_level: true``), rolls up annotated
    turns by the ``agent_id`` snapshot stored with each value: counts,
    numeric means (likert/slider/number), and categorical value counts
    (radio/multiselect/select). Admin-only endpoint requiring API key.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato.server_utils.turn_annotations import compute_agent_rollup
        report = compute_agent_rollup(
            get_item_state_manager(), get_user_state_manager(), config,
        )
    except Exception as exc:
        logger.exception("Failed to compute agent rollup")
        return jsonify({"error": "Failed to compute agent rollup; see the server log"}), 500
    return jsonify(report)


def _agreement_drift():
    """
    The agreement-over-time report for ``/admin/iaa``, or None.

    Returns None rather than raising: the drift section is an addition to a
    page that already worked, and a project with no timestamps -- or with
    ``calibration.enabled: false`` -- must still get its IAA table.
    """
    settings = (config.get("calibration") or {})
    if settings.get("enabled") is False:
        return None
    try:
        from potato.server_utils.iaa.drift import (codebook_markers,
                                                   compute_agreement_over_time)

        markers = codebook_markers(
            config.get("task_dir", "."),
            config.get("annotation_task_name", "default"),
        )
        return compute_agreement_over_time(
            get_item_state_manager(), get_user_state_manager(), config,
            n_windows=int(settings.get("windows", 6)),
            by=str(settings.get("window_by", "count")),
            markers=markers,
        )
    except Exception:
        logger.exception("Agreement-over-time report failed; "
                         "showing the IAA table without it")
        return None


@app.route("/admin/iaa/drift", methods=["GET"])
def admin_iaa_drift():
    """
    Agreement per time window, with codebook markers and a drift verdict.

    Separate from ``/admin/iaa`` because it costs one extra IAA pass per
    window: a script polling the agreement numbers should not pay for the
    timeline unless it wants it.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    report = _agreement_drift()
    if report is None:
        return jsonify({"error": "Agreement drift tracking is unavailable. "
                                 "Check the server log, or calibration.enabled"}), 503

    from potato.server_utils.iaa.dispatcher import json_safe
    return jsonify(json_safe(report))


@app.route("/admin/calibration", methods=["GET"])
def admin_calibration():
    """Past calibration rounds, who is eligible, and how a live round is going."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    from potato import calibration

    usm = get_user_state_manager()
    history = calibration.round_history(config)
    latest = history[0] if history else None
    progress = (calibration.round_progress(usm, latest["usernames"])
                if latest else [])
    # The round is over once nobody recalled is still working through it.
    calibration.close_if_finished(config, latest, progress)
    return jsonify({
        "training_enabled": bool((config.get("training") or {}).get("enabled")),
        "eligible": calibration.eligible_users(usm),
        "rounds": history,
        "progress": progress,
    })


@app.route("/admin/calibration/start", methods=["POST"])
def admin_calibration_start():
    """
    Send annotators back through the training exercise.

    Body: ``{"usernames": [...], "reason": "..."}``. Omitting ``usernames``
    recalls everyone eligible, which is the usual case -- drift is a property
    of the guidelines, so it affects the whole team, not one person.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    from potato import calibration

    payload = request.get_json(silent=True) or {}
    usm = get_user_state_manager()
    usernames = payload.get("usernames")
    if not usernames:
        usernames = calibration.eligible_users(usm)

    try:
        result = calibration.start_round(
            config, usm, usernames,
            started_by=session.get("username", "admin"),
            reason=str(payload.get("reason") or ""),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("Failed to start calibration round")
        return jsonify({"error": "Failed to start calibration round; see the server log"}), 500

    return jsonify(result)


def _admin_wants_html() -> bool:
    """Whether an admin report route should render its page or return JSON.

    ``?format=html`` / ``?format=json`` decide when given. Otherwise the
    Accept header does: a browser navigating to ``/admin/iaa`` asks for
    ``text/html`` first and gets the page, while ``fetch()``, ``requests``
    and curl send ``*/*`` (or nothing) and keep getting the JSON every
    analysis script reads. Before this, a researcher who typed the URL got a
    wall of JSON and had to know the ``?format=html`` incantation.
    """
    fmt = (request.args.get("format") or "").lower()
    if fmt:
        return fmt == "html"
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "text/html"


@app.route("/admin/iaa", methods=["GET"])
def admin_iaa():
    """
    Inter-annotator agreement over the overlap-sample items.

    Computes a schema-appropriate set of metrics (nominal: Cohen/Fleiss kappa,
    Krippendorff alpha; ordinal: weighted kappa, Spearman rho; continuous:
    Pearson, ICC; span: token kappa, span F1, positional alpha, gamma; etc.).
    Restricted to items whose per-item annotator cap is >= 2 and that have
    reached that cap.

    Pass ``?format=html`` for a rendered table (default: JSON).
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato.server_utils.iaa import compute_overlap_iaa
        report = compute_overlap_iaa(
            get_item_state_manager(), get_user_state_manager(), config,
        )
    except Exception as exc:
        logger.exception("Failed to compute overlap IAA")
        return jsonify({"error": "Failed to compute overlap IAA; see the server log"}), 500

    if _admin_wants_html():
        try:
            # Only the HTML path is presented. The JSON body stays the nested
            # report every downstream analysis script reads; flattening it for
            # the benefit of a table would be a breaking API change.
            from potato.server_utils.iaa.presentation import present

            return render_template("admin/iaa.html", report=present(report),
                                   drift=_agreement_drift())
        except Exception:
            # Template optional; fall back to JSON if missing.
            logger.exception("Falling back to JSON: IAA page failed to render")
    # NaN is not valid JSON, and an undefined metric is genuinely common here
    # (fewer than two annotators, no overlap items yet). Emit null instead, or
    # the browser's JSON.parse rejects the whole response.
    from potato.server_utils.iaa.dispatcher import json_safe
    return jsonify(json_safe(report))


@app.route("/admin/api/iaa_summary", methods=["GET"])
def admin_api_iaa_summary():
    """One headline agreement number per schema, for the dashboard overview.

    The full report stays on ``/admin/iaa``; this is the row a researcher
    checks first, with the metric chosen by
    :func:`potato.server_utils.iaa.presentation.headlines`.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    try:
        from potato.server_utils.iaa import compute_overlap_iaa
        from potato.server_utils.iaa.dispatcher import json_safe
        from potato.server_utils.iaa.presentation import headlines
        report = compute_overlap_iaa(
            get_item_state_manager(), get_user_state_manager(), config,
        )
    except Exception as exc:
        logger.exception("Failed to compute overlap IAA summary")
        return jsonify({"error": "Failed to compute overlap IAA summary; see the server log"}), 500
    return jsonify(json_safe({
        "schemas": headlines(report),
        "n_overlap_items": report.get("n_overlap_items"),
    }))


@app.route("/admin/api/alt-test", methods=["GET"])
def admin_api_alt_test():
    """The alt-test: can a declared machine annotator replace a human here?

    ``annotator`` is the machine's user id, ``schema`` the scheme, ``epsilon``
    the cost-benefit allowance (paper: 0.2 experts, 0.15 skilled, 0.1 crowd).
    Without ``annotator`` the response lists the machines to choose from.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    from potato.server_utils import alt_test_report
    from potato.server_utils.iaa.dispatcher import json_safe
    annotator = request.args.get("annotator")
    schema = request.args.get("schema")
    if not annotator or not schema:
        return jsonify({
            "error": "Pass annotator=<machine user id> and schema=<scheme name>",
            "machine_annotators": alt_test_report.declared_machines(
                get_user_state_manager()),
            "schemas": [s.get("name") for s in config.get("annotation_schemes", [])],
        }), 400
    try:
        epsilon = float(request.args.get("epsilon", 0.2))
    except ValueError:
        return jsonify({"error": "epsilon must be a number"}), 400
    try:
        report = alt_test_report.build_report(
            get_item_state_manager(), get_user_state_manager(), config,
            annotator, schema, epsilon=epsilon)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("Failed to compute the alt-test")
        return jsonify({"error": "Failed to compute the alt-test; see the server log"}), 500
    return jsonify(json_safe(report))


def _record_judge_comparison_if_enabled(username, instance_id):
    """On human save, log the human↔judge comparison if inline mode is on."""
    ja = config.get("judge_alignment", {}) or {}
    if not (ja.get("inline", {}) or {}).get("enabled"):
        return
    try:
        from potato.server_utils import judge_alignment as ja_mod
        schemas = ja_mod.judge_scoped_schemas(config)
        allow = set((ja.get("inline", {}) or {}).get("schemas", []) or [])
        if allow:
            schemas = [s for s in schemas if s.get("name") in allow]
        preds = ja_mod.load_predictions(config)
        for schema_info in schemas:
            schema_name = schema_info.get("name")
            # Each schema has its own prompt versions.
            version = ja_mod.latest_prompt_version(config, schema_name)
            version_preds = preds.get(version, {}) if version else {}
            pred = version_preds.get(f"{instance_id}::{schema_name}")
            if not pred:
                continue
            human_label = ja_mod.human_label_for(instance_id, schema_name, username)
            if human_label is None:
                continue
            ja_mod.record_comparison(
                config, instance_id, schema_name, human_label,
                pred.get("predicted_label"), version or "",
                username=username,
            )
    except Exception as e:
        logger.warning(f"Judge comparison recording failed for {instance_id}: {e}")


@app.route("/admin/rater-accuracy", methods=["GET"])
def admin_rater_accuracy():
    """Each annotator and machine rater scored against the adjudicated labels.

    Accuracy and a confusion table per scheme, over the items an adjudicator
    decided, plus how often an audit overturned an agreement. JSON by
    default; a browser, or ?format=html, gets the page.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    from potato.adjudication import get_adjudication_manager
    adj_mgr = get_adjudication_manager()
    if adj_mgr is None or not adj_mgr.adj_config.enabled:
        return jsonify({"error": "Adjudication is not enabled in this study"}), 404
    try:
        report = adj_mgr.rater_accuracy()
    except Exception:
        logger.exception("Failed to compute rater accuracy")
        return jsonify({"error": "Failed to compute rater accuracy; see the server log"}), 500
    if _admin_wants_html():
        return render_template("admin/rater_accuracy.html", report=report,
                               annotation_task_name=config.get("annotation_task_name", ""))
    return jsonify(report)


#: Bootstrap replicates the model validation page computes per request. The
#: report's own default is 1000; a page load is kept cheaper, and ?n_boot
#: may ask for more up to the cap.
MODEL_VALIDATION_PAGE_BOOT = 400
MODEL_VALIDATION_MAX_BOOT = 2000


@app.route("/admin/model-validation", methods=["GET"])
def admin_model_validation():
    """A model run scored against the annotators, with the annotators'
    agreement with each other as the ceiling (potato/model_validation).

    ?run=<key> (default ``field:<the pre-annotation field>``), ?compare=<key>,
    ?slice=<item field>, ?scheme=<name> (repeatable), ?n_boot=<n>. JSON by
    default; a browser, or ?format=html, gets the page.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    from potato.model_review import prediction_field
    from potato.model_validation import build_report, list_runs
    ism = get_item_state_manager()
    run_key = (request.args.get("run") or "").strip() or f"field:{prediction_field(config)}"
    try:
        n_boot = int(request.args.get("n_boot", MODEL_VALIDATION_PAGE_BOOT))
    except ValueError:
        return jsonify({"error": "n_boot must be a whole number"}), 400
    n_boot_used = max(0, min(n_boot, MODEL_VALIDATION_MAX_BOOT))
    compare_key = (request.args.get("compare") or "").strip() or None
    schemes = request.args.getlist("scheme") or None
    known = {s.get("name") for s in config.get("annotation_schemes") or [] if isinstance(s, dict)}
    runs, report, error, status = [], None, None, 200
    try:
        runs = list_runs(config, ism)
    except Exception:
        logger.exception("Failed to list model runs")
    unknown = [s for s in (schemes or []) if s not in known]
    malformed = [k for k in (run_key, compare_key) if k and not _model_run_key_ok(k)]
    if unknown:
        error, status = f"no scheme named {', '.join(map(repr, unknown))} in this config", 400
    elif malformed:
        error, status = (f"{malformed[0]!r} is not a run: use field:<name>, "
                         f"training:<run id>, engine:<source version> or "
                         f"gene_model:<scheme>:<source>"), 400
    else:
        try:
            report = build_report(config, get_user_state_manager(), ism, run_key, schemes=schemes,
                                  slice_field=(request.args.get("slice") or "").strip() or None,
                                  compare_key=compare_key, n_boot=n_boot_used)
            report["n_boot"] = n_boot_used
            if n_boot_used != n_boot:
                report["n_boot_note"] = (f"n_boot {n_boot} is outside 0-{MODEL_VALIDATION_MAX_BOOT}; "
                                         f"{n_boot_used} was used")
        except ValueError as exc:
            error, status = str(exc), 404
        except Exception:
            logger.exception("Failed to build the model validation report")
            return jsonify({"error": "Failed to build the model validation report; see the server log"}), 500
    if _admin_wants_html():
        return render_template("admin/model_validation.html", report=report, error=error,
                               runs=runs, run_key=run_key, args=request.args,
                               annotation_task_name=config.get("annotation_task_name", "")), status
    if error:
        return jsonify({"error": error, "runs": runs}), status
    return jsonify(report)


def _model_run_key_ok(key: str) -> bool:
    kind, _, name = key.partition(":")
    if kind == "gene_model":
        parts = name.split(":")
        return len(parts) == 2 and all(parts)
    return (kind == "field") or (kind in ("training", "engine") and bool(name))


@app.route("/admin/api/model-validation/runs", methods=["GET"])
def admin_model_validation_runs():
    """The model runs this study has, for the model validation page."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    from potato.model_validation import list_runs
    try:
        return jsonify({"runs": list_runs(config, get_item_state_manager())})
    except Exception:
        logger.exception("Failed to list model runs")
        return jsonify({"error": "Failed to list model runs; see the server log"}), 500


_SPATIAL_CHECKS_LOCK = threading.Lock()
_SPATIAL_CHECKS_RUNNING: set = set()


def _spatial_scheme(name: str) -> Optional[dict]:
    for scheme in config.get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == name \
                and scheme.get("annotation_type") == "spatial_annotation":
            return scheme
    return None


def _spatial_findings(instance_id: str, scheme: dict, objects, with_points: bool):
    """Automatic-check findings for one sequence answer (potato/spatial_checks)."""
    from potato.export.spatial_sequences import sequence_frames
    from potato.media.poses import PoseError, frame_poses
    from potato.spatial_checks import check_sequence, cloud_reader
    item = get_item_state_manager().find_item(instance_id)
    data = item.get_data() if item is not None else {}
    cloud = (data or {}).get(scheme.get("source_field") or "point_cloud")
    frames = sequence_frames(cloud)
    if not frames:
        return None
    try:
        poses = frame_poses(cloud, data, scheme.get("pose_field"))
    except PoseError:
        poses = None
    return check_sequence(objects, n_frames=len(frames), poses=poses,
                          points_of=cloud_reader(config, frames) if with_points else None)


@app.route("/api/spatial_checks", methods=["POST"])
def spatial_checks_api():
    """Automatic checks on a point-cloud sequence answer, for the viewer's
    "Check tracks" panel: the boxes posted (the page's current, possibly
    unsaved answer) against the item's clouds."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400
    instance_id, schema = str(data.get("instance_id") or ""), str(data.get("schema") or "")
    objects = data.get("objects")
    scheme = _spatial_scheme(schema)
    if scheme is None:
        return jsonify({"error": f"{schema!r} is not a spatial_annotation scheme"}), 400
    if not isinstance(objects, list):
        return jsonify({"error": "objects must be a list of boxes"}), 400
    user_state = get_user_state_manager().get_user_state(session['username'])
    # The annotator's own items only: anything else would tell them which
    # item ids exist, and which are sequences.
    if (user_state is None or instance_id not in user_state.get_assigned_instance_ids()
            or get_item_state_manager().find_item(instance_id) is None):
        return jsonify({"error": "unknown instance"}), 404
    from potato.spatial_checks import MAX_OBJECTS
    if len(objects) > MAX_OBJECTS:
        return jsonify({"error": f"at most {MAX_OBJECTS} boxes are checked"}), 400
    # One check at a time per annotator: each reads every keyframe's cloud.
    username = session['username']
    with _SPATIAL_CHECKS_LOCK:
        if username in _SPATIAL_CHECKS_RUNNING:
            return jsonify({"error": "a check is already running"}), 429
        _SPATIAL_CHECKS_RUNNING.add(username)
    try:
        findings = _spatial_findings(instance_id, scheme, objects, with_points=True)
    except Exception:
        logger.exception("Spatial checks failed for %s", instance_id)
        return jsonify({"error": "The checks failed; see the server log"}), 500
    finally:
        with _SPATIAL_CHECKS_LOCK:
            _SPATIAL_CHECKS_RUNNING.discard(username)
    if findings is None:
        return jsonify({"error": "this item is not a sequence"}), 400
    return jsonify({"findings": findings})


def _gene_model_scheme(name: str) -> Optional[dict]:
    for scheme in config.get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == name \
                and scheme.get("annotation_type") == "gene_model":
            return scheme
    return None


def _gene_model_request(schema: str, instance_id: str):
    """``(scheme, item data, None)`` for a gene_model request on one of the
    annotator's own items, or ``(None, None, response)``."""
    if 'username' not in session:
        return None, None, (jsonify({"error": "Not authenticated"}), 401)
    scheme = _gene_model_scheme(schema)
    if scheme is None:
        return None, None, (jsonify({"error": f"{schema!r} is not a gene_model scheme"}), 400)
    user_state = get_user_state_manager().get_user_state(session['username'])
    item = get_item_state_manager().find_item(instance_id) if instance_id else None
    # The annotator's own items only: anything else would tell them which
    # item ids exist.
    if (user_state is None or item is None
            or instance_id not in user_state.get_assigned_instance_ids()):
        return None, None, (jsonify({"error": "unknown instance"}), 404)
    return scheme, (item.get_data() or {}), None


@app.route("/api/gene_model/models", methods=["GET"])
def gene_model_models():
    """The candidate gene models for the current item, its locus, and the
    reference bases around it (for splice-site snapping)."""
    scheme, data, refusal = _gene_model_request(str(request.args.get("schema") or ""),
                                                str(request.args.get("instance_id") or ""))
    if refusal is not None:
        return refusal
    from potato.genomics import editor
    warnings: list = []
    try:
        found = editor.candidates(config, scheme, data, warnings)
        fasta = editor.reference(config, scheme)
    except Exception:
        logger.exception("gene_model candidates failed")
        return jsonify({"error": "The candidate models could not be read; see the server log"}), 500
    found["sequence"] = editor.window_sequence(fasta, found.get("locus"))
    try:
        found["junctions"] = editor.junctions(config, scheme, data, found.get("locus"), warnings)
    except Exception:
        logger.exception("gene_model junctions failed")
        found["junctions"] = []
    found["reference"] = fasta is not None
    found["warnings"] = warnings
    return jsonify(found)


@app.route("/api/gene_model/check", methods=["POST"])
def gene_model_check():
    """Checks on the page's current (possibly unsaved) gene model: splice
    sites, start and stop codons, the reading frame, the protein."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Expected a JSON object"}), 400
    scheme, data, refusal = _gene_model_request(str(body.get("schema") or ""),
                                                str(body.get("instance_id") or ""))
    if refusal is not None:
        return refusal
    from potato.genomics import editor
    try:
        fasta = editor.reference(config, scheme)
        locus = editor.item_locus(scheme, data)
        result = editor.check_answer(body.get("answer") or {}, fasta,
                                     {"seqid": locus[0]} if locus else None)
    except editor.AnswerError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("gene_model checks failed")
        return jsonify({"error": "The checks failed; see the server log"}), 500
    return jsonify(result)


@app.route("/admin/api/spatial_checks", methods=["GET"])
def admin_spatial_checks():
    """The automatic checks over every saved sequence answer, for review:
    one row per annotator, item and scheme that has findings. ``?points=1``
    also reads the clouds for the empty-box check, which is slower."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    from potato.server_utils.annotation_values import _parse_blob
    schemes = [s for s in config.get("annotation_schemes") or []
               if isinstance(s, dict) and s.get("annotation_type") == "spatial_annotation"]
    with_points = request.args.get("points") in ("1", "true", "yes")
    rows = []
    try:
        for user in get_user_state_manager().get_all_users():
            for instance_id in sorted(user.get_annotated_instance_ids()):
                labels = user.get_label_annotations(instance_id) or {}
                for scheme in schemes:
                    stored = {lab.get_name(): v for lab, v in labels.items()
                              if lab.get_schema() == scheme.get("name")}
                    objects = [o for o in _parse_blob(stored) if isinstance(o, dict)]
                    if not objects:
                        continue
                    try:
                        findings = _spatial_findings(instance_id, scheme, objects,
                                                     with_points)
                    except ValueError as exc:      # more boxes than one check reads
                        rows.append({"user": user.get_user_id(), "instance_id": instance_id,
                                     "schema": scheme.get("name"), "error": str(exc)})
                        continue
                    if findings:
                        counts = {}
                        for f in findings:
                            counts[f["check"]] = counts.get(f["check"], 0) + 1
                        rows.append({"user": user.get_user_id(), "instance_id": instance_id,
                                     "schema": scheme.get("name"), "counts": counts,
                                     "findings": findings})
    except Exception:
        logger.exception("Spatial checks over the study failed")
        return jsonify({"error": "The checks failed; see the server log"}), 500
    return jsonify({"answers": rows, "points_checked": with_points})


@app.route("/admin/judge-alignment", methods=["GET"])
def admin_judge_alignment():
    """LLM-judge ↔ human alignment report: Cohen's κ, confusion, disagreements.

    Mirrors /admin/iaa. Pass ?format=html for the rendered page (default JSON),
    and ?prompt_version=<v> to view a specific judge prompt version.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato.server_utils.judge_alignment import (
            compute_judge_alignment, gather_pairs, judge_scoped_schemas, latest_prompt_version)
        users = get_users()
        pv = request.args.get("prompt_version")
        report = compute_judge_alignment(config, users, prompt_version=pv)
        # E4: judge bias + robustness eval cards (the axis beyond κ).
        try:
            from potato.server_utils.judge_bias import eval_cards_from_pairs

            def _text_len(iid):
                from potato.item_state_management import get_item_state_manager
                ism = get_item_state_manager()
                try:
                    return len(str(ism.get_item(iid).get_data())) if ism else 0
                except Exception:
                    return 0
            schemas = [s.get("name") for s in judge_scoped_schemas(config)]
            # pv or None: with no explicit version each schema uses its own
            # latest; one global version left the others with no pairs.
            pairs = gather_pairs(config, users, schemas, pv or None)
            from potato.server_utils.judge_alignment import load_position_bias

            stored = load_position_bias(config)
            report["eval_cards"] = eval_cards_from_pairs(
                pairs, report.get("per_schema", {}), _text_len,
                position_by_schema={name: probe.get("swap")
                                    for name, probe in stored.items()
                                    if probe.get("swap")},
                prompt_version=report.get("prompt_version") or "")
        except Exception:
            logger.exception("eval-card computation failed (non-fatal)")
    except Exception as exc:
        logger.exception("Failed to compute judge alignment")
        return jsonify({"error": "Failed to compute judge alignment; see the server log"}), 500

    if _admin_wants_html():
        try:
            return render_template("admin/judge_alignment.html", report=report)
        except Exception:
            pass
    return jsonify(report)


@app.route("/admin/labeling-engine", methods=["GET"])
def admin_labeling_engine():
    """The labeling engine's page: contracts, calibration, requests, calls.

    The page reads ``/api/engine/v1``; this route only checks access and
    hands it each scheme's selective-risk target for the chart's reference
    line.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        # An HTML page: a browser without an admin session (a bookmark, a
        # shared link) goes to the dashboard's key form, not a JSON error.
        return redirect(url_for("admin"))
    from potato.labeling_engine.integration.hooks import get_engine
    eng = get_engine()
    task_name = config.get("annotation_task_name", "Annotation Platform")
    if eng is None:
        return render_template("admin/labeling_engine.html", engine_off=True, targets={},
                               annotation_task_name=task_name), 404
    targets = {}
    for c in eng.cfg.contracts:
        if c.kind == "selective_risk" and c.error is not None:
            targets[c.schema] = min(float(c.error), targets.get(c.schema, 1.0))
    return render_template("admin/labeling_engine.html", targets=targets,
                           annotation_task_name=task_name)


@app.route("/admin/api/judge-alignment/run", methods=["POST"])
def admin_judge_alignment_run():
    """Run/re-run the judge over human-annotated instances.

    Optional JSON body: {"rubrics": {schema_name: rubric}, "max_per_schema": N}.
    Editing a rubric creates a new prompt version so κ can be tracked across
    calibration rounds. Returns a run summary.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    body = request.get_json(silent=True) or {}
    try:
        from potato.ai.cost import SpendCapExceeded
        from potato.server_utils.judge_alignment import run_judge_batch
        summary = run_judge_batch(
            config, get_users(),
            rubric_overrides=body.get("rubrics"),
            max_per_schema=body.get("max_per_schema"),
        )
    except SpendCapExceeded as exc:
        # 402, not 500: nothing failed. The run was refused before it started,
        # which is the point -- halting halfway would leave a part-judged
        # project and a bill for it.
        return jsonify({"error": str(exc), "cap_usd": exc.cap,
                        "spent_usd": exc.spent,
                        "estimate": exc.estimate.to_dict() if exc.estimate else None,
                        "ran": False}), 402
    except Exception as exc:
        logger.exception("Failed to run judge batch")
        return jsonify({"error": "Failed to run judge batch; see the server log"}), 500
    return jsonify(summary)


@app.route("/admin/model-review", methods=["GET"])
def admin_model_review():
    """
    The human-QC picture over model prelabels.

    Reports the confidence-ordered queue, the items the model predicted
    nothing on (the false-negative pool), and the precision/recall computed
    from review verdicts.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato import model_review
        report = model_review.summarize_project(get_item_state_manager(), config)
    except Exception as exc:
        logger.exception("Model-review summary failed")
        return jsonify({"error": "Model-review summary failed; see the server log"}), 500
    return jsonify(report)


@app.route("/admin/active-learning/stats", methods=["GET"])
def admin_active_learning_stats():
    """
    Active learning state and training history.

    Which schemas have a fitted model, where the schema cycler is, and the
    recorded training runs. Previously reachable only by importing the manager
    in a Python REPL, which is what the guide told administrators to do.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato.active_learning_manager import get_active_learning_manager
        manager = get_active_learning_manager()
    except Exception as exc:
        logger.exception("Could not reach the active learning manager")
        return jsonify({"error": "Could not reach the active learning manager; see the server log"}), 500

    if manager is None:
        return jsonify({"enabled": False,
                        "reason": "Active learning is not configured"})

    try:
        return jsonify(manager.get_stats())
    except Exception as exc:
        logger.exception("Active learning stats failed")
        return jsonify({"error": "Active learning stats failed; see the server log"}), 500


@app.route("/api/model-review/verdict", methods=["POST"])
def model_review_verdict():
    """
    Record a reviewer's verdict on one item's prelabels.

    Body: ``{"instance_id": ..., "verdict": "accept"|"correct"|"reject",
    "schema_name": ..., "note": ...}``.

    Stored separately from annotations on purpose: "the model was right" and
    "a human independently chose this label" are different facts, and storing
    the first as the second makes model precision unmeasurable.

    A ``correct`` verdict moves the item into every later training run's
    train split, so a verdict is accepted only from the annotator the item
    is assigned to (or an admin with ``X-API-Key``), and only same-origin.
    """
    from potato.server_utils.origin_check import is_same_origin

    if not is_same_origin():
        return jsonify({"error": "Cross-origin request rejected"}), 403
    # A verdict on any item is an admin write, not a dashboard read: a
    # view-only role must not move items into the training split.
    as_admin = validate_admin_api_key(request.headers.get('X-API-Key'),
                                      permission="manage_study")
    if 'username' not in session and not as_admin:
        return jsonify({"error": "Not authenticated"}), 401

    body = request.get_json(silent=True) or {}
    instance_id = body.get("instance_id")
    if not instance_id:
        return jsonify({"error": "instance_id is required"}), 400
    if not as_admin:
        user_state = get_user_state(session['username'])
        if user_state is None or str(instance_id) not in {
                str(i) for i in user_state.get_assigned_instance_ids()}:
            return jsonify({"error": "Item %s is not assigned to you"
                            % instance_id}), 403

    from potato import model_review

    try:
        model_review.record_verdict(config, model_review.ReviewVerdict(
            instance_id=str(instance_id),
            reviewer=session['username'] if not as_admin else
            session.get('username') or "admin",
            verdict=str(body.get("verdict") or ""),
            schema_name=str(body.get("schema_name") or ""),
            note=str(body.get("note") or ""),
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("Could not record a model-review verdict")
        return jsonify({"error": "Could not record a model-review verdict; see the server log"}), 500

    return jsonify({"status": "ok"})


@app.route("/admin/api/ai-cost", methods=["GET"])
def admin_ai_cost():
    """
    What AI has cost this project, and what the next judge run would cost.

    The complaint about the commercial platforms is not the price, it is the
    surprise: credits consumed by auto-labelling and discovered at export
    time. This is the number that has to exist BEFORE the button is pressed.

    Query: ``?max_per_schema=N`` to price a smaller run.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato.ai import cost
        from potato.item_state_management import get_item_state_manager
        from potato.server_utils.judge_alignment import (
            _judge_batch_work, estimate_batch_cost)

        max_per_schema = request.args.get("max_per_schema")
        work = _judge_batch_work(
            config, get_users(), get_item_state_manager(),
            int(max_per_schema) if max_per_schema else None)
        projected = estimate_batch_cost(config, [text for _iid, text in work])
        spent = cost.total_spend(config)
    except Exception as exc:
        logger.exception("AI cost report failed")
        return jsonify({"error": "AI cost report failed; see the server log"}), 500

    return jsonify({
        "spent": spent,
        "next_judge_run": dict(projected.to_dict(),
                               summary=projected.summary()),
    })


@app.route("/admin/api/judge-position-bias", methods=["POST"])
def admin_judge_position_bias():
    """
    Is the judge judging, or just picking whatever is listed first?

    Runs every sampled item twice -- once with the allowed labels in
    configured order, once reversed -- and reports how often the verdict
    changed. A judge that reads the item answers the same either way.

    Body: ``{"schema": "<name>", "max_items": 50}``. This makes TWO model
    calls per item, so it samples rather than covering the project, and the
    response says how many items it actually used.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    body = request.get_json(silent=True) or {}
    from potato.ai.cost import SpendCapExceeded

    try:
        from potato.ai import position_bias
        from potato.ai.judge import JudgeService
        from potato.server_utils.judge_alignment import judge_scoped_schemas

        schemas = judge_scoped_schemas(config)
        wanted = body.get("schema")
        if wanted:
            schemas = [s for s in schemas if s.get("name") == wanted]
        if not schemas:
            return jsonify({"error": "No categorical schema is in scope for "
                                     "the judge"}), 400

        max_items = int(body.get("max_items") or 50)
        ism = get_item_state_manager()
        text_key = (config.get("item_properties") or {}).get("text_key", "text")

        items = []
        for instance_id, item in ism.iter_items():
            data = item.get_data() if hasattr(item, "get_data") else {}
            text = (data or {}).get(text_key)
            if isinstance(text, str) and text:
                items.append({"instance_id": instance_id, "text": text})
            if len(items) >= max_items:
                break

        from potato.server_utils.judge_alignment import (
            check_batch_against_cap, estimate_batch_cost, record_batch_spend,
            save_position_bias)

        # This is the most expensive action in the tool: TWO model calls per
        # item per schema. Pricing it at one call would understate it by half,
        # which is exactly the surprise the budget feature exists to prevent.
        projected = estimate_batch_cost(
            config, [i["text"] for i in items] * len(schemas),
            calls_per_item=2)
        check_batch_against_cap(config, projected, "position_bias_probe")

        service = JudgeService(config)
        report = {}
        n_probed = 0
        try:
            for scheme in schemas:
                results = position_bias.probe_batch(service, scheme, items)
                n_probed += len(results)
                summary = position_bias.summarize(results)
                # Stored WITHOUT the per-item results: the eval card needs the
                # rates, and keeping every verdict pair would grow the file by
                # a row per item on every re-run.
                save_position_bias(config, scheme.get("name"), summary)
                summary["results"] = [r.to_dict() for r in results]
                report[scheme.get("name")] = summary
        finally:
            # Charged for the schemes that ran, not the ones the projection
            # covered. A probe that dies on the second of three schemes has
            # spent a third of the money, not all of it.
            record_batch_spend(config, projected, "position_bias_probe",
                               n_probed)
    except SpendCapExceeded as exc:
        return jsonify({"error": str(exc), "cap_usd": exc.cap,
                        "spent_usd": exc.spent,
                        "estimate": exc.estimate.to_dict() if exc.estimate else None,
                        "ran": False}), 402
    except Exception as exc:
        logger.exception("Position-bias probe failed")
        return jsonify({"error": "Position-bias probe failed; see the server log"}), 500

    return jsonify({"schemas": report, "n_items_sampled": len(items),
                    "estimated_cost": projected.rescaled(n_probed).to_dict()})


@app.route("/admin/api/rollout/judge-batch", methods=["POST"])
def admin_rollout_judge_batch():
    """Run the rollout judge over every rollout item in the project.

    Optional JSON body: {"schemas": [name], "max_items": N, "streams": [id],
    "prompt_version": "v2"}.

    Costs one model call per stream and an ffmpeg seek per sampled frame, so
    ``max_items`` exists and the summary names everything it skipped —
    an alignment number computed over a silently truncated sample is worse
    than no number.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    body = request.get_json(silent=True) or {}
    try:
        from potato.rollouts.batch import run_judge_batch

        summary = run_judge_batch(
            config,
            schema_names=body.get("schemas"),
            max_items=body.get("max_items"),
            stream_ids=body.get("streams"),
            prompt_version=body.get("prompt_version", ""),
        )
    except Exception as exc:
        logger.exception("Failed to run the rollout judge batch")
        return jsonify({"error": "Failed to run the rollout judge batch; see the server log"}), 500
    return jsonify(summary)


@app.route("/admin/api/rollout/alignment", methods=["GET"])
def admin_rollout_alignment():
    """Score the recorded rollout-judge predictions against the human consensus.

    Query: ?schema=<name>&tolerance=0.5&prompt_version=<v>.

    Separate from the batch so the alignment can be recomputed at a different
    tolerance, or after more people annotate, without paying for the model
    calls again.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        tolerance = float(request.args.get("tolerance") or 0.5)
    except ValueError:
        return jsonify({"error": "tolerance must be a number of seconds"}), 400

    try:
        from potato.rollouts.batch import alignment_report
        from potato.server_utils.iaa.dispatcher import json_safe

        report = alignment_report(
            config, schema_name=request.args.get("schema"),
            tolerance=tolerance, version=request.args.get("prompt_version"))
    except Exception as exc:
        logger.exception("Failed to compute rollout judge alignment")
        return jsonify({"error": "Failed to compute rollout judge alignment; see the server log"}), 500
    return jsonify(json_safe(report))


@app.route("/admin/api/judge-alignment/autocalibrate", methods=["POST"])
def admin_judge_alignment_autocalibrate():
    """Auto-calibrate the judge: re-run with human corrections injected as
    few-shot examples, creating a new prompt version, and report base vs new κ.

    Optional JSON body: {"max_corrections": N, "max_per_schema": N}.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    body = request.get_json(silent=True) or {}
    try:
        from potato.server_utils.judge_autocalibrate import autocalibrate
        report = autocalibrate(
            config, get_users(),
            max_corrections=int(body.get("max_corrections", 5)),
            max_per_schema=body.get("max_per_schema"),
        )
    except Exception as exc:
        logger.exception("Failed to auto-calibrate judge")
        return jsonify({"error": "Failed to auto-calibrate judge; see the server log"}), 500
    return jsonify(report)


def _build_annotation_observations(users, schemas):
    """(worker, item::schema, label) observations from stored annotations (E2)."""
    from potato.server_utils.judge_alignment import human_label_for
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()
    if ism is None:
        return []
    obs = []
    for iid in ism.get_instance_ids():
        for schema in schemas:
            key = f"{iid}::{schema}"
            for u in users:
                lab = human_label_for(str(iid), schema, u)
                if lab is not None:
                    obs.append((u, key, lab))
    return obs


@app.route("/admin/annotation-integrity", methods=["GET"])
def admin_annotation_integrity():
    """Per-annotator LLM-cheating / low-effort detection (E2), no ground truth.

    ?format=html for the dashboard. Uses the judge to supply reference LLM labels
    when available (for the LLM-echo signal); otherwise Correlated-Agreement only.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    try:
        from potato.server_utils.cheating_detection import detect_llm_cheating
        from potato.server_utils.judge_alignment import judge_scoped_schemas, run_judge_batch
        # schemas: prefer judge-scoped (categorical) schemes; fall back to all radio/multiselect names
        schemas = [s.get("name") for s in judge_scoped_schemas(config)]
        if not schemas:
            schemas = [s.get("name") for s in (config.get("annotation_schemes") or [])
                       if s.get("annotation_type") in ("radio", "multiselect", "multiple_choice")]
        users = get_users()
        obs = _build_annotation_observations(users, schemas)
        # Optional reference LLM labels from cached judge predictions (best-effort).
        llm_labels = None
        try:
            from potato.server_utils.judge_alignment import load_predictions, latest_prompt_version
            # Each schema's own latest version: one global version held only
            # one schema's predictions.
            all_preds = load_predictions(config)
            preds = {}
            for schema_name in schemas:
                version = latest_prompt_version(config, schema_name) or ""
                preds.update({k: v for k, v in (all_preds.get(version) or {}).items()
                              if k.endswith(f"::{schema_name}")})
            llm_labels = {f"{k.split('::')[0]}::{k.split('::')[1]}": v.get("predicted_label")
                          for k, v in preds.items()
                          if isinstance(v, dict) and v.get("predicted_label") and "::" in k}
            llm_labels = llm_labels or None
        except Exception:
            llm_labels = None
        reports = [r.to_dict() for r in detect_llm_cheating(obs, llm_labels=llm_labels)]
    except Exception as exc:
        logger.exception("Failed to compute annotation integrity")
        return jsonify({"error": "Failed to compute annotation integrity; see the server log"}), 500

    payload = {"reports": reports, "n_annotators": len(reports),
               "used_llm_labels": bool(llm_labels)}
    if _admin_wants_html():
        try:
            return render_template("admin/annotation_integrity.html", **payload)
        except Exception:
            pass
    return jsonify(payload)


@app.route("/admin/api/perspectivist", methods=["GET"])
def admin_perspectivist_export():
    """Soft-label / perspectivist export (E3): per-item label distributions,
    ambiguity flags, and per-annotator perspectives — preserves disagreement
    instead of collapsing to one answer. ?schema=<name> to restrict; default all.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="export_data"):
        return jsonify({"error": "Admin API key required"}), 403
    try:
        from potato.server_utils.perspectivist import perspectivist_export, annotator_perspectives
        from potato.server_utils.judge_alignment import judge_scoped_schemas
        wanted = request.args.get("schema")
        schemas = ([wanted] if wanted else
                   [s.get("name") for s in (config.get("annotation_schemes") or [])
                    if s.get("annotation_type") in ("radio", "multiselect", "multiple_choice")]
                   or [s.get("name") for s in judge_scoped_schemas(config)])
        obs = _build_annotation_observations(get_users(), schemas)
        try:
            thr = float(request.args.get("ambiguity_threshold", 0.5))
        except (TypeError, ValueError):
            thr = 0.5
        items = perspectivist_export(obs, ambiguity_threshold=thr)
        ambiguous = sum(1 for it in items if it["ambiguous"])
        return jsonify({"items": items, "n_items": len(items),
                        "n_ambiguous": ambiguous,
                        "perspectives": annotator_perspectives(obs)})
    except Exception as exc:
        logger.exception("Failed to build perspectivist export")
        return jsonify({"error": "Failed to build perspectivist export; see the server log"}), 500


@app.route("/admin/api/induce-metrics", methods=["GET"])
def admin_induce_metrics():
    """Agent-metric induction (E11): mine recurring evaluation metrics from the
    free-text annotations on a scheme, for a human to confirm into a rubric.

    ?schema=<free-text scheme name> (required), ?min_support=N (default 2).
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403
    schema = request.args.get("schema")
    if not schema:
        return jsonify({"error": "schema query param is required"}), 400
    try:
        from potato.server_utils.metric_induction import induce_metrics
        from potato.ai.judge import JudgeService
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        comments = []
        if ism is not None:
            for iid in ism.get_instance_ids():
                for u in get_users():
                    anns = get_annotations_for_user_on(u, str(iid)) or {}
                    val = anns.get(schema)
                    text = None
                    if isinstance(val, dict):
                        text = val.get("text") or (next(iter(val.keys())) if val else None)
                    elif isinstance(val, str):
                        text = val
                    if text and len(str(text).strip()) > 3:
                        comments.append(str(text).strip())
        llm = JudgeService(config)._get_endpoint()
        if llm is None:
            return jsonify({"error": "no LLM endpoint configured for induction"}), 400
        min_support = int(request.args.get("min_support", 2))
        cands = [c.to_dict() for c in induce_metrics(comments, llm, min_support=min_support)]
    except Exception as exc:
        logger.exception("Failed to induce metrics")
        return jsonify({"error": "Failed to induce metrics; see the server log"}), 500
    return jsonify({"schema": schema, "n_comments": len(comments),
                    "candidate_metrics": cands})


@app.route("/admin/triage-queue", methods=["GET"])
def admin_triage_queue():
    """Signal-based triage queue: items ranked by their quality signal.

    Shows the remaining (incomplete) items ordered by the triage priority that
    was assigned at load/ingestion time (errors / thumbs-down / low score
    first), with the reason that flagged each one. Pass ?format=html for the
    rendered page (default JSON).
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin API key required"}), 403

    try:
        from potato.server_utils.triage import compute_triage_queue
        report = compute_triage_queue(config)
    except Exception as exc:
        logger.exception("Failed to compute triage queue")
        return jsonify({"error": "Failed to compute triage queue; see the server log"}), 500

    if _admin_wants_html():
        try:
            return render_template("admin/triage_queue.html", report=report)
        except Exception:
            pass
    return jsonify(report)


@app.route("/admin/api/code_cooccurrence", methods=["GET"])
def admin_api_code_cooccurrence():
    """
    Get pairwise code co-occurrence across instances.

    Query params:
        schema (optional): Restrict to a single schema name.
        min_count (optional): Minimum co-occurrence count to include (default 1).
        mode (optional): "item" (default) counts codes applied to the same
            item; "overlap" counts span codes whose spans overlap.

    Returns:
        JSON with codes, pairs ({code_a, code_b, count}), code_counts,
        n_instances, mode.
    """
    schema = request.args.get("schema")
    try:
        min_count = int(request.args.get("min_count", "1"))
    except ValueError:
        min_count = 1
    result = admin_dashboard.get_code_cooccurrence_matrix(
        schema_filter=schema, min_count=min_count,
        mode=request.args.get("mode") or "item",
    )
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/code_crosstab", methods=["GET"])
def admin_api_code_crosstab():
    """
    Get a codes-by-instance-attribute crosstab.

    Query params:
        attribute (required): The instance metadata field to pivot on
            (e.g. "site", "condition", "language").
        schema (optional): Restrict to a single schema name.

    Returns:
        JSON with codes, values, cells ({code, value, count}), value_totals,
        code_totals, n_instances.
    """
    attribute = request.args.get("attribute")
    if not attribute:
        return jsonify({"error": "attribute query param is required"}), 400
    schema = request.args.get("schema")
    result = admin_dashboard.get_code_crosstab(
        attribute_key=attribute, schema_filter=schema
    )
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/code_agreement", methods=["GET"])
def admin_api_code_agreement():
    """
    Intercoder agreement per code.

    Query params:
        schema (optional): one scheme only.
        coder (optional, repeatable): compare only these coders; two names
            give that pair's numbers.

    Returns:
        JSON with codes ({code, kind, unit, kappa, alpha, percent_agreement,
        overlap, items_coded, coders}), coders, n_items_compared.
    """
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.codebook.agreement import code_agreement
    try:
        result = code_agreement(
            config, usernames=list(get_users()),
            schema=request.args.get("schema") or None,
            coders=request.args.getlist("coder") or None)
    except Exception:
        logger.exception("Error computing per-code agreement")
        return jsonify({"error": "Failed to compute agreement; see the server log"}), 500
    return jsonify(result)


@app.route("/admin/api/code_comparison", methods=["GET"])
def admin_api_code_comparison():
    """
    Where two coders differ, by code.

    Query params:
        coder_a, coder_b (required): the two coders.
        schema (optional): one scheme only.
        instance_id (optional): one item's text and the ranges each coder
            coded alone or both coded. Without it, the items both saved,
            most different first.
    """
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    coder_a = request.args.get("coder_a")
    coder_b = request.args.get("coder_b")
    if not coder_a or not coder_b or coder_a == coder_b:
        return jsonify({"error": "coder_a and coder_b must name two different coders"}), 400
    users = set(get_users())
    if coder_a not in users or coder_b not in users:
        return jsonify({"error": "Unknown coder"}), 404
    from potato.codebook.agreement import coding_comparison
    try:
        result = coding_comparison(
            config, coder_a=coder_a, coder_b=coder_b,
            schema=request.args.get("schema") or None,
            instance_id=request.args.get("instance_id") or None)
    except Exception:
        logger.exception("Error computing coding comparison")
        return jsonify({"error": "Failed to compare coders; see the server log"}), 500
    if result.get("error"):
        return jsonify(result), 404
    return jsonify(result)


@app.route("/admin/api/step_agreement", methods=["GET"])
def admin_api_step_agreement():
    """
    Get step-level inter-annotator agreement metrics for agent traces.
    Admin-only endpoint.

    Query params:
        scheme: Annotation scheme name (required)
        metric: "krippendorff_alpha" or "cohens_kappa" (default: krippendorff_alpha)
        level: "nominal", "ordinal" or "interval" for alpha (default: nominal)

    Returns:
        JSON with overall, per_step, and per_instance agreement.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        from potato.step_agreement import compute_step_agreement
        from potato.item_state_management import get_item_state_manager

        scheme_name = request.args.get("scheme", "")
        metric = request.args.get("metric", "krippendorff_alpha")
        level = request.args.get("level", "nominal")

        if not scheme_name:
            return jsonify({"error": "scheme parameter is required"}), 400
        if level not in ("nominal", "ordinal", "interval"):
            return jsonify({"error": "level must be nominal, ordinal or interval"}), 400

        ism = get_item_state_manager()
        # Collect step-level annotations from all instances
        annotations = {}
        for instance_id, item in ism.iter_items():
            annotator_data = {}
            for annotator_id, ann in item.get_annotations().items():
                if scheme_name in ann:
                    annotator_data[annotator_id] = ann
            if annotator_data:
                annotations[instance_id] = annotator_data

        if not annotations:
            return jsonify({
                "error": "No step-level annotations found",
                "scheme": scheme_name,
            }), 404

        result = compute_step_agreement(
            annotations, scheme_name=scheme_name, metric=metric,
            level_of_measurement=level,
        )
        return jsonify(result)

    except ImportError as e:
        logger.exception("Step agreement needs a missing dependency")
        return jsonify({"error": f"Missing dependency: {e.name or 'unknown module'}"}), 500
    except Exception:
        return jsonify({"error": log_failure("Computing step agreement", logger)}), 500


@app.route("/admin/api/step_quality", methods=["GET"])
def admin_api_step_quality():
    """
    Get step-level quality control metrics.
    Admin-only endpoint.

    Returns:
        JSON with gold standard results and attention check stats.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        step_qc_config = config.get("quality_control", {}).get("step_level", {})
        if not step_qc_config.get("enabled", False):
            return jsonify({"enabled": False, "message": "Step-level QC not configured"})

        from potato.step_quality_control import StepQualityControlManager
        from potato.item_state_management import get_item_state_manager
        task_dir = config.get("task_dir", ".")
        manager = StepQualityControlManager(step_qc_config, task_dir)
        annotations = {}
        for instance_id, item in get_item_state_manager().iter_items():
            stored = item.get_annotations()
            if stored:
                annotations[instance_id] = stored
        manager.score_annotations(annotations)
        return jsonify(manager.get_quality_summary())

    except Exception:
        return jsonify({"error": log_failure("Scoring step quality", logger)}), 500


@app.route("/admin/api/quality_control", methods=["GET"])
def admin_api_quality_control():
    """
    Get quality control metrics (attention checks, gold standards).
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with quality control data including:
        - attention_checks: Statistics on attention check pass/fail rates
        - gold_standards: Statistics on gold standard accuracy
        - by_user: Per-user quality metrics
    """
    result = admin_dashboard.get_quality_control_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/expertise", methods=["GET"])
def admin_api_expertise():
    """
    Per-annotator, per-category expertise scores for dynamic category routing.

    Admin-only. Returns ``enabled: False`` when the dynamic router is off.

    There was no way to read these at all: the scores lived in memory, nothing
    persisted them, and no route reported them, so a router that had recorded
    36 agreements and no disagreement in a run with a flat dissenter could only
    be caught by running the server with -v and reading DEBUG lines. A router
    whose state cannot be looked at cannot be checked against the suspicion
    that one of your annotators is being routed oddly.
    """
    result = admin_dashboard.get_expertise_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/writing_process", methods=["GET"])
def admin_api_writing_process():
    """
    Per-annotator typing-dynamics rollup: how free-text responses were produced.

    Admin-only. Returns ``enabled: False`` when keystroke_logging is off, so the
    dashboard can hide the panel rather than render an error.

    Also available as the ``writing_process`` key of /admin/api/behavioral_analytics;
    this route exists so the panel can refresh on its own without recomputing the
    whole behavioral rollup.
    """
    result = admin_dashboard.get_writing_process_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/annotation_process", methods=["GET"])
def admin_api_annotation_process():
    """
    Per-annotator drawing-dynamics rollup: how geometry annotations were made.

    Admin-only. Returns ``enabled: False`` when annotation_telemetry is off, so
    the dashboard can hide the panel rather than render an error.

    Also available as the ``annotation_process`` key of
    /admin/api/behavioral_analytics; this route exists so the panel can refresh
    on its own without recomputing the whole behavioral rollup.
    """
    result = admin_dashboard.get_annotation_process_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


def _ai_holdout_fraction() -> float:
    from potato.assist_holdout import holdout_settings
    return holdout_settings(config)[0]


@app.route("/admin/api/ai_influence", methods=["GET"])
def admin_api_ai_influence():
    """
    Whether AI assistance changed the answers: the assisted group against the
    study's no-assistance comparison group (ai_support.holdout), per scheme.
    Admin-only endpoint requiring API key. See potato/assist_effect.py.
    """
    result = admin_dashboard.get_ai_influence_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/assist_arms", methods=["GET"])
def admin_api_assist_arms():
    """
    The study's assistance arms (assist_experiment) compared per scheme: model
    matching split by whether the model was right, accuracy against the
    unassisted majority, time per item, and second-look flips. Admin-only.
    See potato/assist_arms.py.
    """
    result = admin_dashboard.get_assist_arms_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/reference_monitor", methods=["GET"])
def admin_api_reference_monitor():
    """
    Each annotator's rate of confident disagreement with the study's fixed
    reference model, with an anytime-valid interval and flags. A flag means
    "look at these items", never pass or fail. Admin-only.
    See potato/reference_monitor.py.
    """
    result = admin_dashboard.get_reference_monitor_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/decision_assist", methods=["GET"])
def admin_api_decision_assist():
    """
    The page-level decision model: its calibration and, per scheme, whether
    the calibration gate is open. ``?live=1`` also checks the calibrated model
    against the study's unassisted answers (ECE and a reliability curve), which
    asks the model about up to 300 items a scheme. Admin-only.
    See potato/ai/decision_assist.py.
    """
    live = request.args.get("live") in ("1", "true", "yes")
    result = admin_dashboard.get_decision_assist_data(live=live)
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/code_fit", methods=["GET", "POST"])
def admin_api_code_fit():
    """The code-definition check's calibration: GET its status and the
    excerpts that fit no definition well; POST fits it again from the
    study's coded excerpts (potato/ai/code_fit.py). Admin-only."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.ai import code_fit
    if not code_fit.settings(config)["enabled"]:
        return jsonify({"enabled": False,
                        "note": "decision_assist.code_fit_check is off"})
    if request.method == "GET":
        return jsonify({"enabled": True, **code_fit.status(config)})
    from potato.ai.decision_assist import get_decision_assist
    assist = get_decision_assist(config)
    if assist is None:
        return jsonify({"error": "decision_assist is off"}), 400
    usm = get_user_state_manager()
    try:
        result = code_fit.fit(config, {u: usm.get_user_state(u) for u in usm.get_user_ids()},
                              assist)
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Fitting the code-definition check")}), 400
    return jsonify({"enabled": True, **result})


@app.route("/admin/api/trace_locator", methods=["GET", "POST"])
def admin_api_trace_locator():
    """The first-error locator's calibration: GET its status; POST fits it
    from the study's marked first errors (potato/ai/trace_locator.py)."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.ai import trace_locator
    if not trace_locator.settings(config)["enabled"]:
        return jsonify({"enabled": False, "note": "decision_assist.trace_locator is off"})
    if request.method == "GET":
        return jsonify({"enabled": True, **trace_locator.status(config)})
    from potato.ai.decision_assist import get_decision_assist
    assist = get_decision_assist(config)
    if assist is None:
        return jsonify({"error": "decision_assist is off"}), 400
    usm = get_user_state_manager()
    try:
        result = trace_locator.fit(config, {u: usm.get_user_state(u) for u in usm.get_user_ids()},
                                   assist)
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Fitting the first-error locator")}), 400
    return jsonify({"enabled": True, **result})


@app.route("/admin/api/decision_assist/promotion", methods=["GET", "POST"])
def admin_api_decision_promotion():
    """The study-adapted decision model (decision_assist.adapt;
    potato/ai/decision_promotion.py). GET compares the current model with the
    newest laya-finetune run on held-out unassisted answers (it asks both
    models about up to 600 items); POST promotes it when it is better, or
    with ``{"force": true}`` whatever the numbers. Admin-only."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.ai import decision_promotion as dp
    if not dp.settings(config)["enabled"]:
        return jsonify({"enabled": False, "note": "decision_assist.adapt is off"})
    usm = get_user_state_manager()
    states = {u: usm.get_user_state(u) for u in usm.get_user_ids()}
    pointer = dp.read_pointer(config)
    try:
        if request.method == "GET":
            result = dp.compare(config, states)
            result.pop("_entry", None)
            result.pop("_run", None)
        else:
            data = request.get_json(silent=True) or {}
            result = dp.promote(config, states, force=bool(data.get("force")))
            pointer = dp.read_pointer(config)
    except Exception:  # noqa: BLE001 - logged; the current model stays
        return jsonify({"error": log_failure("Comparing the decision models")}), 500
    return jsonify({"enabled": True, "current": pointer.get("current"),
                    "rejected": pointer.get("rejected", []), **result})


@app.route("/admin/api/region_labels", methods=["GET", "POST"])
def admin_api_region_labels():
    """The region classifier for ``?scheme=`` (GET: its status; POST: fit it
    on the study's labelled regions). potato/ai/region_label.py."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.ai import region_label
    s = region_label.settings(config)
    name = request.args.get("scheme") or (request.get_json(silent=True) or {}).get("scheme") \
        or ((s["schemes"] or [None])[0])
    if not s["enabled"] or name not in (s["schemes"] or []):
        return jsonify({"enabled": False, "note": "region_labels is off for this scheme"})
    if request.method == "GET":
        return jsonify({"enabled": True, "scheme": name, **region_label.status(config, name)})
    from potato.ai.critique_service import load_image
    scheme = _find_scheme_by_name(name)
    ism = get_item_state_manager()
    usm = get_user_state_manager()

    def image_for(iid):
        return _critique_image_reference(ism.get_item(iid).get_data(), scheme)

    try:
        result = region_label.fit(config, name, {u: usm.get_user_state(u) for u in usm.get_user_ids()},
                                  image_for, lambda ref: load_image(ref, config))
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Fitting the region classifier")}), 400
    return jsonify({"enabled": True, **result})


@app.route("/admin/api/segment_label_sets", methods=["GET", "POST"])
def admin_api_segment_label_sets():
    """Label sets for proposed segments (segment_proposals.label_sets;
    potato/ai/segment_labels.py): GET the fit for ``?scheme=``; POST fits it on
    the study's labelled segments. Admin-only."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.ai import segment_labels, segment_proposals
    s = segment_proposals.settings(config)
    name = request.args.get("scheme") or (request.get_json(silent=True) or {}).get("scheme") \
        or ((s["schemes"] or [None])[0])
    if not segment_labels.settings(config)["enabled"] or name not in (s["schemes"] or []):
        return jsonify({"enabled": False, "note": "segment_proposals.label_sets is off"})
    if request.method == "GET":
        return jsonify({"enabled": True, "scheme": name, **segment_labels.status(config, name)})
    from potato.ai.decision_assist import get_decision_assist
    assist = get_decision_assist(config)
    if assist is None:
        return jsonify({"error": "decision_assist is off"}), 400
    scheme = _find_scheme_by_name(name)
    ism, usm = get_item_state_manager(), get_user_state_manager()

    def media_for(iid):
        item = ism.get_item(iid)
        data = item.get_data() if item is not None else None
        return segment_proposals.media_path(config, scheme, data) if isinstance(data, dict) else None

    try:
        result = segment_labels.fit(config, name, {u: usm.get_user_state(u) for u in usm.get_user_ids()},
                                    assist, media_for)
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Fitting the segment label sets")}), 400
    return jsonify({"enabled": True, "scheme": name, **result})


@app.route("/admin/api/active_pairs", methods=["GET"])
def admin_api_active_pairs():
    """Rounds, pairs asked and the ranking on human judgments
    (potato/active_pairs.py)."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato import active_pairs
    manager = active_pairs.get_manager()
    if manager is None:
        return jsonify({"enabled": False, "note": "active_pairs is not configured"})
    usm = get_user_state_manager()
    judgments, _judged = active_pairs.judgments_from(
        manager, manager.s["scheme"], {u: usm.get_user_state(u) for u in usm.get_user_ids()})
    return jsonify({"enabled": True, **manager.describe(judgments)})


@app.route("/admin/api/assist_adaptive", methods=["GET"])
def admin_api_assist_adaptive():
    """Per annotator and surface: reference-match with the surface on and off
    on exploration pairs, and the policy (potato/assist_adaptive.py)."""
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato import assist_adaptive
    usm = get_user_state_manager()
    return jsonify(assist_adaptive.report(
        config, {u: usm.get_user_state(u) for u in usm.get_user_ids()}))


def _reference_monitor_enabled() -> bool:
    block = config.get("decision_assist") or {}
    return bool(block.get("enabled") and (block.get("reference_monitor") or {}).get("enabled"))


def _assist_experiment_enabled() -> bool:
    from potato.assist_holdout import experiment_settings
    return experiment_settings(config) is not None


def _snapshot_config_path():
    path = config.get("__config_file__")
    if not path:
        raise LookupError("The server does not know its config file path")
    return path


def _snapshot_row(manifest):
    return {k: v for k, v in manifest.items() if k != "bundle_contents"}


@app.route("/admin/api/snapshots", methods=["GET"])
def admin_api_snapshots():
    """
    The project's citable snapshots, newest first (potato/snapshots).
    Admin-only endpoint requiring API key or an admin session.
    """
    if not validate_admin_api_key(request.headers.get('X-API-Key')):
        return jsonify({"error": "Admin authentication required"}), 403
    from potato.snapshots.store import list_snapshots
    try:
        snapshots = list_snapshots(_snapshot_config_path())
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 500
    return jsonify({"snapshots": [_snapshot_row(m) for m in snapshots]})


@app.route("/admin/api/snapshots", methods=["POST"])
def admin_api_create_snapshot():
    """
    Freeze the project as it is now (`potato snapshot create`).

    JSON Body (optional):
        note (str): what the snapshot is for
        tag (str): a name to point at it
        force (bool): write one even if nothing changed

    Returns 201 with the manifest, or 200 with ``unchanged: true`` and the
    existing snapshot when nothing changed since the latest one.
    """
    if not validate_admin_api_key(request.headers.get('X-API-Key'), permission="export_data"):
        return jsonify({"error": "Admin authentication required"}), 403
    from potato.snapshots.build import SnapshotUnchanged, create_snapshot
    data = request.get_json(silent=True) or {}
    try:
        manifest = create_snapshot(_snapshot_config_path(), note=str(data.get("note") or ""),
                                   tag=(str(data["tag"]).strip() or None) if data.get("tag") else None,
                                   force=bool(data.get("force")))
    except SnapshotUnchanged as unchanged:
        return jsonify({"unchanged": True, "snapshot": _snapshot_row(unchanged.existing)})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except FileExistsError as exc:
        return jsonify({"error": str(exc)}), 409
    except (LookupError, OSError) as exc:
        logger.exception("Snapshot failed")
        return jsonify({"error": "Snapshot failed; see the server log"}), 500
    return jsonify({"unchanged": False, "snapshot": _snapshot_row(manifest)}), 201


@app.route("/admin/api/throughput", methods=["GET"])
def admin_api_throughput():
    """
    Throughput per annotator: items per active hour, median active time per
    item, by day, and first-pass approval / rework when the review workflow is
    on. Admin-only endpoint requiring API key. See potato/throughput.py.
    """
    result = admin_dashboard.get_throughput_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/admin/api/memo_issues", methods=["GET"])
def admin_api_memo_issues():
    """
    Issues raised from the Notes panel, across the project, newest first.
    ``?status=open|resolved`` filters. Admins see every issue, private ones
    included, as adjudicators do. Admin-only endpoint requiring API key.
    """
    if not validate_admin_api_key(request.headers.get('X-API-Key')):
        return jsonify({"error": "Admin authentication required"}), 403
    from potato.memos import MemoError, list_issues
    from potato.memos.api import memos_enabled
    if not memos_enabled(config):
        return jsonify({"enabled": False, "issues": []})
    try:
        issues = list_issues(config.get("task_dir", "."),
                             project=config.get("annotation_task_name") or "default",
                             requester="__admin__", is_privileged=True,
                             status=request.args.get("status") or None)
    except MemoError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"enabled": True, "issues": issues})


@app.route("/admin/api/trace_writeback", methods=["GET"])
def admin_api_trace_writeback():
    """
    Langfuse / LangSmith write-back: how many scores are pending, sent and
    failed, and the latest errors (trace_ingestion/writeback.py).
    Admin-only endpoint requiring API key or an admin session.
    """
    if not validate_admin_api_key(request.headers.get('X-API-Key')):
        return jsonify({"error": "Admin authentication required"}), 403
    from potato.trace_ingestion.writeback import get_queue
    queue = get_queue(config, start=False)
    if queue is None:
        return jsonify({"enabled": False})
    return jsonify({"enabled": True, **queue.status()})


@app.route("/admin/api/behavioral_analytics", methods=["GET"])
def admin_api_behavioral_analytics():
    """
    Get behavioral analytics data for all annotators.
    Admin-only endpoint requiring API key.

    Returns:
        flask.Response: JSON response with behavioral analytics including:
        - aggregate_stats: Overall statistics (total users, instances, avg time)
        - ai_usage: AI assistance usage statistics
        - quality_summary: Quality indicators and suspicious activity flags
        - interaction_types: Breakdown of interaction types
        - change_sources: Sources of annotation changes
        - users: Per-user behavioral metrics sorted by suspicion score
    """
    result = admin_dashboard.get_behavioral_analytics_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


# === ICL Verification Helper ===

def _maybe_record_icl_verification(user_state, instance_id: str, annotations: dict) -> bool:
    """
    Check if an annotation was for an ICL verification task and record the result.

    This is called after a user submits an annotation. If the instance was assigned
    as a verification task (blind labeling), we compare their label to the LLM's
    prediction and record the verification result.

    Args:
        user_state: The user's state object
        instance_id: The annotated instance ID
        annotations: The user's annotation data

    Returns:
        True if verification was recorded, False otherwise
    """
    # Check if this instance is a verification task
    if not hasattr(user_state, 'is_verification_task'):
        return False

    if not user_state.is_verification_task(instance_id):
        return False

    try:
        from potato.ai.icl_labeler import get_icl_labeler

        icl_labeler = get_icl_labeler()
        if icl_labeler is None:
            return False

        # Get the schema being verified
        schema_name = user_state.get_verification_schema(instance_id)
        if not schema_name:
            return False

        # Extract the human's label for this schema
        human_label = None
        if schema_name in annotations:
            label_data = annotations[schema_name]
            if isinstance(label_data, dict):
                # For radio/multiselect, find the selected value
                for label_name, value in label_data.items():
                    if value == 'true' or value is True:
                        human_label = label_name
                        break
                    elif isinstance(value, str) and value not in ('false', ''):
                        human_label = value
                        break
            elif isinstance(label_data, str):
                human_label = label_data

        if human_label is None:
            logger.warning(f"Could not extract human label for verification of {instance_id}")
            return False

        # Record the verification
        user_id = user_state.get_user_id()
        success = icl_labeler.record_verification(
            instance_id=instance_id,
            schema_name=schema_name,
            human_label=human_label,
            verified_by=user_id
        )

        if success:
            # Remove from user's verification task tracking
            user_state.complete_verification_task(instance_id)
            logger.info(f"Recorded ICL verification for {instance_id} by {user_id}: {human_label}")

        return success

    except ImportError:
        # ICL labeler module not available
        return False
    except Exception as e:
        logger.warning(f"Error recording ICL verification: {e}")
        return False


# === Diversity Manager Helper ===

def _notify_diversity_manager_annotation(user_state, instance_id: str) -> None:
    """
    Notify the diversity manager that an annotation was completed.

    This triggers async embedding computation if needed and checks if
    reclustering should occur. Also triggers AI prefetch after reordering.

    Args:
        user_state: The user's state object
        instance_id: The annotated instance ID
    """
    dm = get_diversity_manager()
    if not dm or not dm.enabled:
        return

    try:
        user_id = getattr(user_state, 'user_id', 'anonymous')

        # Get the item text for embedding
        ism = get_item_state_manager()
        item = ism.get_item(instance_id)
        if not item:
            return

        text_key = config.get("item_properties", {}).get("text_key", "text")
        item_data = item.get_data()
        text = item_data.get(text_key, item.get_text())

        # Notify diversity manager (triggers async embedding if needed)
        dm.on_annotation_complete(user_id, instance_id, text)

        # Check if reclustering is needed
        if dm.should_recluster(user_id):
            dm.trigger_recluster(user_id)

            # Trigger AI prefetch for reordered items
            if dm.config.trigger_ai_prefetch:
                _trigger_ai_prefetch_after_reorder(user_state)

    except Exception as e:
        logger.warning(f"Error notifying diversity manager: {e}")


def _trigger_ai_prefetch_after_reorder(user_state) -> None:
    """
    Trigger AI cache prefetch after diversity reordering.

    Args:
        user_state: The user's state object
    """
    try:
        acm = get_ai_cache_manager()
        if acm is None:
            return

        # Get current instance index
        current_index = getattr(user_state, 'current_instance_index', 0)

        # Prefetch count from AI cache config
        prefetch_count = getattr(acm, 'prefetch_page_count_on_next', 5)

        acm.start_prefetch(current_index, prefetch_count,
                           instance_ids=getattr(user_state, "instance_id_ordering", None))
        logger.debug(f"Triggered AI prefetch after diversity reorder from index {current_index}")

    except Exception as e:
        logger.warning(f"Error triggering AI prefetch after reorder: {e}")


# === ICL Labeling Admin API ===

@app.route("/admin/api/icl/status", methods=["GET"])
def admin_api_icl_status():
    """
    Get ICL labeler status and statistics.
    Admin-only endpoint.

    Returns:
        JSON with ICL labeler status including:
        - enabled: Whether ICL labeling is enabled
        - total_examples: Number of high-confidence examples
        - total_predictions: Number of LLM predictions made
        - accuracy_metrics: Verification-based accuracy
        - labeling_paused: Whether labeling is currently paused
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        from potato.ai.icl_labeler import get_icl_labeler
        icl_labeler = get_icl_labeler()

        if icl_labeler is None:
            return jsonify({
                'enabled': False,
                'message': 'ICL labeling not initialized'
            })

        return jsonify(icl_labeler.get_status())

    except Exception as e:
        logger.exception("Error getting ICL status")
        return jsonify({"error": "Error getting ICL status; see the server log"}), 500


@app.route("/admin/api/icl/examples", methods=["GET"])
def admin_api_icl_examples():
    """
    Get current high-confidence examples.

    Query params:
        schema: Optional schema name to filter by

    Returns:
        JSON with examples grouped by schema
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        from potato.ai.icl_labeler import get_icl_labeler
        icl_labeler = get_icl_labeler()

        if icl_labeler is None:
            # Return empty results when ICL is not initialized (graceful degradation)
            schema_filter = request.args.get('schema')
            return jsonify({
                'examples': {},
                'total_count': 0,
                'schema': schema_filter
            })

        schema_filter = request.args.get('schema')

        examples = {}
        for schema_name, schema_examples in icl_labeler.schema_to_examples.items():
            if schema_filter and schema_name != schema_filter:
                continue
            examples[schema_name] = [ex.to_dict() for ex in schema_examples]

        response_data = {
            'examples': examples,
            'total_count': sum(len(ex) for ex in examples.values())
        }
        if schema_filter:
            response_data['schema'] = schema_filter
        return jsonify(response_data)

    except Exception as e:
        logger.exception("Error getting ICL examples")
        return jsonify({"error": "Error getting ICL examples; see the server log"}), 500


@app.route("/admin/api/icl/predictions", methods=["GET"])
def admin_api_icl_predictions():
    """
    Get LLM predictions with filtering.

    Query params:
        schema: Optional schema name to filter by
        status: Optional verification status filter
        limit: Maximum number of predictions to return (default 100)

    Returns:
        JSON with predictions list
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        from potato.ai.icl_labeler import get_icl_labeler
        icl_labeler = get_icl_labeler()

        if icl_labeler is None:
            # Return empty results when ICL is not initialized (graceful degradation)
            return jsonify({
                'predictions': [],
                'total_count': 0
            })

        schema_filter = request.args.get('schema')
        status_filter = request.args.get('status')
        limit = int(request.args.get('limit', 100))

        predictions_list = []
        for inst_id, schemas in icl_labeler.predictions.items():
            for schema_name, prediction in schemas.items():
                if schema_filter and schema_name != schema_filter:
                    continue
                if status_filter and prediction.verification_status != status_filter:
                    continue

                predictions_list.append(prediction.to_dict())

                if len(predictions_list) >= limit:
                    break
            if len(predictions_list) >= limit:
                break

        # Sort by timestamp descending
        predictions_list.sort(key=lambda x: x['timestamp'], reverse=True)

        return jsonify({
            'predictions': predictions_list[:limit],
            'total_count': len(predictions_list)
        })

    except Exception as e:
        logger.exception("Error getting ICL predictions")
        return jsonify({"error": "Error getting ICL predictions; see the server log"}), 500


@app.route("/admin/api/icl/accuracy", methods=["GET"])
def admin_api_icl_accuracy():
    """
    Get accuracy metrics.

    Query params:
        schema: Optional schema name to filter by

    Returns:
        JSON with accuracy metrics
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        from potato.ai.icl_labeler import get_icl_labeler
        icl_labeler = get_icl_labeler()

        if icl_labeler is None:
            # Return empty metrics when ICL is not initialized (graceful degradation)
            schema_filter = request.args.get('schema')
            return jsonify({
                'total_predictions': 0,
                'total_verified': 0,
                'verified_correct': 0,
                'verified_incorrect': 0,
                'pending_verification': 0,
                'accuracy': 0.0,
                'schema_name': schema_filter
            })

        schema_filter = request.args.get('schema')
        metrics = icl_labeler.get_accuracy_metrics(schema_filter)

        return jsonify(metrics)

    except Exception as e:
        logger.exception("Error getting ICL accuracy")
        return jsonify({"error": "Error getting ICL accuracy; see the server log"}), 500


@app.route("/admin/api/icl/trigger", methods=["POST"])
def admin_api_icl_trigger():
    """
    Manually trigger ICL operations.

    JSON body:
        action: "refresh_examples" | "batch_label" | "save_state"
        schema: Optional schema name for batch_label

    Returns:
        JSON with operation result
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin authentication required"}), 403

    try:
        from potato.ai.icl_labeler import get_icl_labeler
        icl_labeler = get_icl_labeler()

        if icl_labeler is None:
            return jsonify({'error': 'ICL labeling not initialized'}), 400

        data = request.get_json() or {}
        action = data.get('action', '')

        # Support shorthand: if schema_name is provided without action, default to batch_label
        if not action and data.get('schema_name'):
            action = 'batch_label'
            # Use schema_name as the schema for backwards compatibility
            if 'schema' not in data:
                data['schema'] = data['schema_name']

        if action == 'refresh_examples':
            examples = icl_labeler.refresh_high_confidence_examples()
            return jsonify({
                'action': 'refresh_examples',
                'success': True,
                'example_counts': {k: len(v) for k, v in examples.items()}
            })

        elif action == 'batch_label':
            schema = data.get('schema')
            if not schema:
                return jsonify({'error': 'schema required for batch_label'}), 400

            predictions = icl_labeler.batch_label_instances(schema)
            icl_labeler.save_state()

            return jsonify({
                'action': 'batch_label',
                'success': True,
                'predictions_count': len(predictions),
                'schema': schema,
                'message': f'Labeled {len(predictions)} instances for schema {schema}'
            })

        elif action == 'save_state':
            icl_labeler.save_state()
            return jsonify({
                'action': 'save_state',
                'success': True
            })

        else:
            return jsonify({'error': f'Unknown action: {action}'}), 400

    except Exception as e:
        logger.exception("Error triggering ICL action")
        return jsonify({"error": "Error triggering ICL action; see the server log"}), 500


@app.route("/api/icl/record_verification", methods=["POST"])
def api_icl_record_verification():
    """
    Record human verification of an LLM prediction.

    This is called when an annotator completes labeling an instance
    that was selected for verification.

    JSON body:
        instance_id: The instance ID
        schema_name: The schema name
        human_label: The human's label

    Returns:
        JSON with verification result
    """
    try:
        if 'username' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        from potato.ai.icl_labeler import get_icl_labeler
        icl_labeler = get_icl_labeler()

        if icl_labeler is None:
            return jsonify({'error': 'ICL labeling not initialized'}), 400

        data = request.get_json() or {}
        instance_id = data.get('instance_id')
        schema_name = data.get('schema_name')
        human_label = data.get('human_label')

        if not all([instance_id, schema_name, human_label]):
            return jsonify({'error': 'Missing required fields'}), 400

        username = session['username']
        # A verification is the caller's answer on the item: only their own
        # items, and never over another verifier's.
        _refusal = _item_refusal_either_id(get_user_state(username), str(instance_id),
                                           write=True)
        if _refusal is not None:
            return _refusal
        success = icl_labeler.record_verification(
            instance_id, schema_name, human_label, username
        )

        if success:
            icl_labeler.save_state()
            return jsonify({'success': True, 'message': 'Verification recorded'})
        else:
            return jsonify({'success': False, 'message': 'No prediction found to verify'})

    except Exception as e:
        logger.error("Error recording verification: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


########################################################################
# Agent Chat Routes
########################################################################

def _get_agent_sandbox():
    """Get the safety sandbox for agent interactions."""
    from potato.agent_proxy import SafetySandbox
    agent_config = config.get("agent_proxy", {})
    return SafetySandbox(agent_config)


def _get_or_create_agent_session(username, instance_id):
    """Get an existing agent session or create a new one."""
    from potato.agent_proxy import (
        get_agent_session_manager, AgentProxyFactory
    )
    mgr = get_agent_session_manager()
    session_obj = mgr.get_session(username, instance_id)
    if session_obj:
        return session_obj

    # Create a new session
    proxy = AgentProxyFactory.create(config)
    item = get_item_state_manager().get_item(instance_id)
    task_desc = ""
    if item:
        data = item.get_data()
        # Look for task_description in item data
        task_desc = data.get("task_description", data.get("text", ""))
        if isinstance(task_desc, list):
            task_desc = " ".join(str(t) for t in task_desc)

    return mgr.create_session(username, instance_id, proxy, str(task_desc))


@app.route("/agent_chat/send", methods=["POST"])
def agent_chat_send():
    """Send a message to the agent and get a response."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    user_state = get_user_state(username)

    if user_state.get_phase() != UserPhase.ANNOTATION:
        return jsonify({"error": "Not in annotation phase"}), 400

    data = request.get_json(silent=True) or {}
    message = data.get("message", "").strip()
    if not message:
        return jsonify({"error": "Empty message"}), 400

    item = user_state.get_current_instance()
    instance_id = item.get_id()

    try:
        sandbox = _get_agent_sandbox()

        # A chat finished before a restart has no in-memory session left, but
        # its transcript is stored; starting a new one would overwrite it.
        from potato import agent_chat_store
        from potato.agent_proxy import get_agent_session_manager
        if get_agent_session_manager().get_session(username, instance_id) is None:
            task_dir, project = agent_chat_store.store_location(config)
            if agent_chat_store.get_transcript(task_dir, project, username, instance_id):
                return jsonify({"error": "Chat session already finished"}), 400

        # Get or create session
        agent_session = _get_or_create_agent_session(username, instance_id)

        if agent_session.finished:
            return jsonify({"error": "Chat session already finished"}), 400

        # Safety checks
        sandbox.check_step_limit(agent_session.step_count)
        sandbox.check_session_timeout(agent_session.started_at)
        sandbox.check_rate_limit(username)

        # Record user message
        from potato.agent_proxy import AgentMessage
        user_msg = AgentMessage(role="user", content=message)
        agent_session.messages.append(user_msg)

        # Send to agent (blocking)
        response = agent_session.proxy.send_message(
            message, agent_session.proxy_context
        )
        agent_session.messages.append(response.message)
        agent_session.step_count += 1

        return jsonify({
            "content": response.message.content,
            "role": response.message.role,
            "step_count": agent_session.step_count,
            "max_steps": sandbox.max_steps,
            "error": response.error,
        })

    except Exception as e:
        # Surface sandbox violations (step limit, timeout, rate limit) directly
        from potato.agent_proxy.sandbox import SandboxViolation
        if isinstance(e, SandboxViolation):
            return jsonify({"error": str(e)}), 400
        logger.error("Agent chat send error: %s", traceback.format_exc())
        # A misconfigured proxy never gets past _initialize, and "An internal
        # error occurred" sent the person who could fix it looking in the wrong
        # place -- the real message was in the log and the page said nothing.
        # A ValueError from the factory is a config error, not a runtime one.
        if isinstance(e, (ValueError, ImportError)):
            return jsonify({
                "error": "The agent is not configured correctly: %s" % public_error(e),
            }), 400
        return jsonify({"error": "An internal error occurred"}), 400


@app.route("/agent_chat/finish", methods=["POST"])
def agent_chat_finish():
    """Finish the chat and store the conversation for this user and item."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    user_state = get_user_state(username)

    if user_state.get_phase() != UserPhase.ANNOTATION:
        return jsonify({"error": "Not in annotation phase"}), 400

    item = user_state.get_current_instance()
    instance_id = item.get_id()

    try:
        from potato.agent_proxy import get_agent_session_manager
        mgr = get_agent_session_manager()
        agent_session = mgr.get_session(username, instance_id)

        if not agent_session:
            return jsonify({"error": "No active chat session"}), 400

        if agent_session.finished:
            return jsonify({"error": "Chat session already finished"}), 400

        # Convert messages to conversation data (agent_trace format)
        conversation = []
        for msg in agent_session.messages:
            speaker = "User" if msg.role == "user" else "Agent"
            if msg.role == "error":
                speaker = "System (Error)"
            conversation.append({
                "speaker": speaker,
                "text": msg.content,
                "timestamp": msg.timestamp,
            })

        # Store the conversation against THIS user and item. It used to be
        # written into the shared item's data, so every other annotator of the
        # item was shown this conversation in place of a chat of their own,
        # and the transcript was lost on restart and absent from exports. The
        # page render overlays it for this user only
        # (agent_chat_store.with_user_transcript).
        from potato import agent_chat_store
        task_dir, project = agent_chat_store.store_location(config)
        agent_chat_store.save_transcript(
            task_dir,
            project=project,
            user_id=username,
            instance_id=instance_id,
            field_key=agent_chat_store.chat_field_key(config) or "conversation",
            conversation=conversation,
            step_count=agent_session.step_count,
            started_at=agent_session.started_at,
            proxy_type=(config.get("agent_proxy") or {}).get("type"),
        )

        # Mark session as finished
        agent_session.finished = True

        logger.info(
            f"Agent chat finished for user={username}, instance={instance_id}, "
            f"steps={agent_session.step_count}, messages={len(conversation)}"
        )

        return jsonify({"success": True, "message_count": len(conversation)})

    except Exception as e:
        logger.error("Agent chat finish error: %s", traceback.format_exc())
        return jsonify({"error": "An internal error occurred"}), 500


@app.route("/agent_chat/status", methods=["GET"])
def agent_chat_status():
    """Get the current agent chat session status (for page refresh recovery)."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    user_state = get_user_state(username)

    if user_state.get_phase() != UserPhase.ANNOTATION:
        return jsonify({"active": False})

    item = user_state.get_current_instance()
    instance_id = item.get_id()

    try:
        from potato.agent_proxy import get_agent_session_manager
        mgr = get_agent_session_manager()
        agent_session = mgr.get_session(username, instance_id)

        if not agent_session or agent_session.finished:
            return jsonify({"active": False})

        sandbox = _get_agent_sandbox()

        messages = [
            {"role": msg.role, "content": msg.content}
            for msg in agent_session.messages
        ]

        return jsonify({
            "active": True,
            "messages": messages,
            "step_count": agent_session.step_count,
            "max_steps": sandbox.max_steps,
        })

    except Exception:
        return jsonify({"active": False})


@app.route("/go_to", methods=["GET", "POST"])
def go_to():
    """
    Handle requests to go to a specific instance.
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)

    # Check that the user is in the annotation phase
    if user_state.get_phase() != UserPhase.ANNOTATION:
        # If not in the annotation phase, redirect
        return home()

    if request.method == 'POST':
        logger.debug("POST -> GO_TO, fields: %s", sorted(request.form.keys()))
        try:
            target_index = int(request.form.get("go_to"))
        except (TypeError, ValueError):
            return jsonify({"status": "error",
                            "message": "go_to must be an item number"}), 400
        # A forward jump leaves the current item, as Next does: its required
        # answers and an attention check on it apply.
        if target_index > user_state.current_instance_index:
            current_id = user_state.get_current_instance_id()
            block_response = _check_required_or_block(user_state, current_id)
            if block_response is not None:
                return block_response
            _grade_leaving_attention_check(username, user_state, current_id)
        go_to_id(username, target_index)

    # Prevent browser caching so window.location.reload() always gets fresh content
    response = make_response(render_page_with_annotations(username))
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response

@app.route('/get_annotations', methods=['GET'])
def get_annotations():
    """Get annotations for the current user and instance."""
    try:
        # Get user from session
        if 'username' not in session:
            return jsonify({"error": "No user session"}), 401

        username = session['username']

        # Get instance ID from query parameters
        instance_id = request.args.get('instance_id')
        if not instance_id:
            return jsonify({"error": "No instance_id provided"}), 400
        # On a live session page this is the team's answer (potato/collab).
        username, _collab, _refusal = _annotation_owner(instance_id)
        if _refusal is not None:
            return _refusal

        # Get user state
        user_state = get_user_state_manager().get_user_state(username)
        if not user_state:
            return jsonify({"error": "User not found"}), 404

        # Get annotations for the instance
        label_annotations = user_state.get_label_annotations(instance_id)
        span_annotations = user_state.get_span_annotations(instance_id)

        # label_annotations is keyed by Label objects (schema, name) ->
        # value; that is not JSON-serializable. Flatten to
        # {schema: [selected label names]} (skip falsy/unset values).
        # A value of 0 is an answer (a slider at its minimum), so it is kept;
        # only an unset or unticked entry is skipped. `label_values` carries
        # the stored values beside the names: a text, number or slider answer
        # IS its value, and the names alone could not show it.
        serializable_label_annotations = {}
        label_values = {}
        for lbl, value in (label_annotations or {}).items():
            if value is False or value is None or value == "":
                continue
            schema = getattr(lbl, "schema", None)
            name = getattr(lbl, "name", None)
            if schema is None or name is None:
                # Already-serialized or unexpected shape; keep as-is.
                serializable_label_annotations.setdefault(
                    str(lbl), value)
                continue
            serializable_label_annotations.setdefault(
                schema, []).append(name)
            label_values.setdefault(schema, {})[name] = value

        # Convert span annotations to serializable format
        serializable_span_annotations = {}
        for span, value in span_annotations.items():
            serializable_span_annotations[str(span)] = value

        # Combine annotations
        annotations = {
            "label_annotations": serializable_label_annotations,
            "label_values": label_values,
            "span_annotations": serializable_span_annotations
        }

        return jsonify(annotations)

    except Exception as e:
        logger.error(f"Error getting annotations: {e}")
        return jsonify({"error": "Internal server error"}), 500


@app.route('/api/image_annotations/previous', methods=['GET'])
def get_previous_image_annotations():
    """
    Return this user's image annotations for the item BEFORE their current one.

    Backs "copy from previous image" (V7's carry-over). It matters most for
    image sequences where the scene barely changes -- video frames, satellite
    time series, microscopy z-stacks -- where redrawing the same twenty boxes
    per frame is the bulk of the work.

    Reads only the requesting user's own state, so it exposes nothing they
    cannot already see by pressing Previous.

    Query params:
        schema: the image_annotation schema name (required)

    Returns:
        {"instance_id", "schema", "objects": [...], "count"} on success, or
        {"objects": [], "reason": "no_previous"} at the start of the queue --
        an empty result, not an error, because "nothing to copy" is a normal
        state the button has to render.
    """
    try:
        if 'username' not in session:
            return jsonify({"error": "No user session"}), 401

        schema = request.args.get('schema')
        if not schema:
            return jsonify({"error": "No schema provided"}), 400

        _owner, _collab, _refusal = _annotation_owner()
        if _refusal is not None:
            return _refusal
        user_state = get_user_state_manager().get_user_state(_owner)
        if not user_state:
            return jsonify({"error": "User not found"}), 404

        if _collab is not None:
            # The member's own place in the session's items, not the team's.
            ordering = list(_collab.item_ids)
            _viewing = _collab_viewing_item(_collab)
            index = (ordering.index(_viewing.get_id())
                     if _viewing is not None and _viewing.get_id() in ordering else None)
        else:
            index = user_state.get_current_instance_index()
            ordering = getattr(user_state, 'instance_id_ordering', []) or []
        if index is None or index <= 0 or index > len(ordering):
            return jsonify({"instance_id": None, "schema": schema,
                            "objects": [], "count": 0,
                            "reason": "no_previous"})

        previous_id = ordering[index - 1]
        labels = user_state.get_label_annotations(previous_id) or {}

        # Image annotations live under a single "_data" label per schema,
        # holding the JSON blob ImageAnnotationManager serializes.
        raw = None
        for label_obj, value in labels.items():
            if (getattr(label_obj, 'get_schema', None)
                    and label_obj.get_schema() == schema
                    and label_obj.get_name() == "_data"):
                raw = value
                break

        objects = []
        if raw:
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, list):
                    objects = parsed
            except (ValueError, TypeError):
                logger.warning(
                    "Previous image annotations for %s/%s are not valid JSON; "
                    "returning empty", previous_id, schema)

        return jsonify({"instance_id": previous_id, "schema": schema,
                        "objects": objects, "count": len(objects)})

    except Exception as e:
        logger.error(f"Error getting previous image annotations: {e}")
        return jsonify({"error": "Internal server error"}), 500


def _calibration_fields():
    """The item fields the config names as calibration: the default, and
    each scheme's ``calibration_field``."""
    fields = {"calibration"}
    for scheme in config.get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("calibration_field"):
            fields.add(str(scheme["calibration_field"]))
    return fields


@app.route('/api/calibration', methods=['GET'])
def get_item_calibration():
    """
    Camera calibration for one item, so 3D boxes can be drawn onto its images.

    The 3D viewer fetches this once per item and renders a verification panel
    per camera: the annotator edits the cuboid in the point cloud and watches
    it land on the car in the photograph. Without it, placing an oriented box
    on a few dozen lidar returns is close to guessing.

    Query params:
        field: the item field holding the calibration (default "calibration")

    Returns ``{"cameras": [...], "warnings": [...]}``, or ``{"cameras": [],
    "reason": ...}`` with a 200 when the item simply has no calibration --
    that is a normal state for a lidar-only project, not an error, and the
    panel has to render it. A calibration that exists but cannot be read is a
    400 carrying the parser's message, because that one an admin must fix.
    """
    from potato.media.calibration import CalibrationError, parse_calibration

    try:
        if 'username' not in session:
            return jsonify({"error": "No user session"}), 401

        field = request.args.get('field') or 'calibration'
        # Only a field the config names for calibration. The value of any
        # other field came back in the parse error ("calibration file not
        # found: <value>"), so this route read the fields that are stripped
        # from the page: cloze answers, test keys, incentive outcomes.
        if field not in _calibration_fields():
            return jsonify({"error": f"'{field}' is not a calibration field "
                                     "in this study's config"}), 400
        instance_id = request.args.get('instance_id')
        if not instance_id:
            user_state = get_user_state_manager().get_user_state(
                session['username'])
            instance_id = user_state.get_current_instance_id() if user_state \
                else None
        if not instance_id:
            return jsonify({"cameras": [], "reason": "no_instance"})
        # Only for items in this participant's queue (GHSA-m7j5).
        from potato.server_utils.item_access import item_refusal
        _refusal = item_refusal(get_user_state(session['username']), instance_id)
        if _refusal is not None:
            return _refusal

        try:
            item = get_item_state_manager().get_item(instance_id)
        except (KeyError, AttributeError):
            item = None
        data = item.get_data() if item is not None else None
        if not isinstance(data, dict):
            return jsonify({"cameras": [], "reason": "no_instance"})

        raw = data.get(field)
        if raw is None or raw == "":
            return jsonify({"cameras": [], "reason": "no_calibration",
                            "field": field})

        # Relative paths in a calibration resolve against the media directory,
        # the same root serve_media uses -- so an admin writes one path that
        # works for the image, the cloud and the calibration alike.
        #
        # Resolved through resolve_media_path rather than a plain join: this
        # path comes out of a project's data file and is handed to open(), so
        # without the containment guard a crafted data file could read any file
        # the server can. Same guard, one implementation, per potato/media/paths.
        from potato.media.paths import resolve_media_path

        def resolve(path):
            _root, target = resolve_media_path(config, path,
                                               context="Calibration")
            return target

        try:
            calibration = parse_calibration(raw, resolve=resolve)
        except CalibrationError as exc:
            return jsonify({"error": str(exc), "field": field}), 400

        cameras = []
        for cam in calibration.cameras:
            entry = cam.to_dict()
            entry["image_url"] = _media_url_for(cam.image)
            if cam.frame_images:
                # A sequence's cameras: the viewer shows the frame's picture.
                entry["image_urls"] = [_media_url_for(p) for p in cam.frame_images]
            cameras.append(entry)

        return jsonify({"instance_id": instance_id, "cameras": cameras,
                        "warnings": calibration.warnings})

    except Exception as e:
        logger.error(f"Error reading calibration: {e}")
        return jsonify({"error": "Internal server error"}), 500


def _media_url_for(path):
    """
    A URL the browser can fetch for a media path named inside an item.

    Routed through /media/proxy rather than /media so that a camera stream in a
    format browsers cannot display -- 16-bit TIFF, HEIC -- still renders in the
    verification panel. The proxy passes JPEG and PNG straight through, so this
    costs nothing for the common case.
    """
    import re
    import urllib.parse

    if not path:
        return None
    if re.match(r'^(https?:)?//', str(path)) or str(path).startswith('data:'):
        return str(path)
    return '/media/proxy/' + urllib.parse.quote(str(path).lstrip('/'))


# Per-(instance, schema, annotation-state) cache of critique passes. Keyed on a
# hash of the annotations themselves rather than just the instance, so editing a
# box invalidates its critique while re-opening an unchanged image does not
# re-run 24 model calls.
_CRITIQUE_CACHE: dict = {}
_CRITIQUE_CACHE_LIMIT = 64


def _find_scheme_by_name(schema_name: str):
    """Return the annotation scheme dict with this name, or None."""
    for scheme in config.get("annotation_schemes", []):
        if scheme.get("name") == schema_name:
            return scheme
    return None


def _spans_matching_delete(stored_spans, requested_id, span,
                           format_coords=None, any_field=False):
    """The stored spans a delete request names.

    The id names one span, so it is tried first. When no stored span has it,
    the request is matched on schema, label, offsets, field and discontinuous
    parts instead, plus the anchor kind and page from `format_coords`, which
    keep zero-length PDF region anchors on different pages apart. Two cases
    reach the fallback:

    - a span saved before span ids named their field (`alignment_MATCH_4_7`).
      The page rebuilds it as `alignment_MATCH_premise_4_7`, and re-adding it
      keeps the stored key, because span equality ignores the id. Deleting by
      the new id answered 200, removed nothing, and the span came back on
      reload.
    - a request with no id. The two `/updateinstance` formats and the client
      build the default id differently, so an id rebuilt here need not be the
      one stored.

    `any_field` keeps the legacy format's rule that a request without a
    `target_field` matches the span in whichever field it is in, and a request
    that lists no discontinuous parts matches whatever parts are stored.
    """
    stored_spans = list(stored_spans)
    if requested_id:
        by_id = [s for s in stored_spans if s.get_id() == requested_id]
        if by_id:
            return by_id
    fc = format_coords or {}
    parts = [(p.get("start"), p.get("end")) for p in (span.get_additional_parts() or [])]
    matches = []
    for s in stored_spans:
        s_fc = s.get_format_coords() or {}
        if (s.get_schema() == span.get_schema()
                and s.get_name() == span.get_name()
                and s.get_start() == span.get_start()
                and s.get_end() == span.get_end()
                and ((any_field and span.get_target_field() is None)
                     or s.get_target_field() == span.get_target_field())
                and (not parts or [(p.get("start"), p.get("end"))
                                   for p in (s.get_additional_parts() or [])] == parts)
                and s_fc.get("anchor_kind") == fc.get("anchor_kind")
                and s_fc.get("page") == fc.get("page")):
            matches.append(s)
    return matches


def _span_attributes_from_payload(schema_name, label, span_payload, username,
                                  instance_id, stored=None):
    """A saved span's attribute values, checked against its scheme, or None.

    None means the payload said nothing usable and the span keeps what it
    has. That covers a missing ``attributes`` key (older pages and other
    writers post spans without one), ``null``, and anything that is not an
    object. A dict, ``{}`` included, is the span's complete set of values, and
    a blank value (None, "", []) in it clears that attribute.

    A value that does not fit the scheme (an undeclared name, an option not in
    the list, the wrong type) keeps the span's stored value for that
    attribute, ``stored``, with a warning. Refusing the whole save would also
    lose the span's offsets and every other answer on the page, and dropping
    the value wiped what the annotator had chosen before.
    """
    if not isinstance(span_payload, dict):
        return None
    sent = span_payload.get("attributes")
    if not isinstance(sent, dict):
        if sent is not None:
            logger.warning("Ignored span attributes on %s (%s, %s): expected an "
                           "object, got %s", instance_id, schema_name, label,
                           type(sent).__name__)
        return None
    from potato.server_utils.schema_exclusivity import _find_scheme
    from potato.server_utils.schemas.object_attributes import (
        clean_values, drop_hidden, scheme_definitions)
    definitions = scheme_definitions(_find_scheme(schema_name, username))
    cleaned, problems = clean_values(definitions, label, sent)
    if problems:
        stored = stored or {}
        for name, value in sent.items():
            if (name not in cleaned and name in stored
                    and not (value is None or value == "" or value == [])):
                cleaned[name] = stored[name]
        # A stored value put back must still be one the panel shows.
        cleaned, _ = drop_hidden(definitions, cleaned)
        logger.warning("Kept stored span attribute values on %s (%s, %s) in "
                       "place of: %s", instance_id, schema_name, label,
                       "; ".join(problems))
    return cleaned


def _stored_span_attributes(user_state, instance_id, span):
    """The attribute values already stored on the span equal to ``span``."""
    stored = (getattr(user_state, "instance_id_to_span_to_value", {})
              .get(instance_id) or {})
    for existing in stored:
        if existing == span:
            return dict(existing.get_attributes() or {})
    return {}


def _span_history_data(start, end, title, attributes):
    """``span_data`` for a span's history action; attributes only when sent."""
    data = {"start": start, "end": end, "title": title}
    if attributes is not None:
        data["attributes"] = attributes
    return data


def _scheme_label_names(scheme: dict) -> list:
    """Label names for a scheme, whether declared as strings or dicts."""
    names = []
    for label in scheme.get("labels", []) or []:
        if isinstance(label, dict):
            name = label.get("name")
        else:
            name = label
        if name:
            names.append(str(name))
    return names


def _critique_image_reference(item_data, scheme: dict):
    """Work out which field of an item holds the image being annotated.

    ``source_field`` on the scheme wins, because a project that sets it has
    said explicitly which field the canvas renders. Otherwise fall back to the
    configured ``text_key`` and then to the usual field names -- the same order
    the client uses to decide what to display, so the model is shown the image
    the annotator is looking at rather than a different one from the same row.
    """
    if not isinstance(item_data, dict):
        return str(item_data or "")

    source_field = scheme.get("source_field")
    if source_field and item_data.get(source_field):
        return str(item_data[source_field])

    text_key = config.get("item_properties", {}).get("text_key")
    if text_key and item_data.get(text_key):
        return str(item_data[text_key])

    for field in ("image_url", "image", "img", "url", "path", "src", "text"):
        value = item_data.get(field)
        if isinstance(value, str) and value.strip():
            return value
    return ""


@app.route('/api/track/propagate', methods=['POST'])
def propagate_video_track():
    """
    Track one object forward from a prompted frame.

    SAM 2 keeps a memory bank of what the object looked like on earlier frames
    and conditions each new frame on it, which is what makes this different
    from carrying a mask forward by re-prompting: the model can lose sight of
    an object behind an occluder and pick it up again, and it says which
    frames those were rather than guessing a mask for them.

    Request JSON::

        {"schema": "<video_annotation scheme name>",
         "video": "<media path>",          # optional: defaults to the item
         "points": [[x, y, 1], ...],       # ORIGINAL frame pixels
         "start_frame": 0,
         "frames": 30}

    Responds with one entry per frame carrying a Potato RLE mask, the model's
    own visibility score, and — when the frame budget cut the run short —
    `truncated: true` with the numbers, because a short answer that reads as
    complete is worse than a refusal.

    Nothing here writes an annotation. The client shows the result for the
    annotator to accept, exactly as it does for any other model output.
    """
    from potato import video_tracking

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    # SAM 2 tracking is model assistance: refused for the study's
    # no-assistance comparison group, as every other assist route is.
    _user = get_user_state(session['username'])
    blind = _engine_blind_refusal(session['username'],
                                  _user.get_current_instance_id() if _user else None)
    if blind is not None:
        return blind

    data = request.get_json(silent=True) or {}
    points = data.get("points")
    if not isinstance(points, list) or not points:
        return jsonify({"error": "points is required"}), 400
    try:
        parsed_points = [(float(p[0]), float(p[1]),
                          int(p[2]) if len(p) > 2 else 1) for p in points]
    except (TypeError, ValueError, IndexError):
        return jsonify({"error": "points must be [[x, y, label], ...]"}), 400

    media = data.get("video")
    if not media:
        return jsonify({"error": "video is required"}), 400

    from pathlib import Path

    from potato.media.paths import resolve_media_path
    _, resolved = resolve_media_path(config, str(media), context="video")
    if not resolved:
        # The traversal guard refused it. Same answer as a missing file, on
        # purpose: distinguishing them tells a prober which paths exist.
        return jsonify({"error": "That video could not be found"}), 404
    video_path = Path(resolved)
    if not video_path.exists():
        return jsonify({"error": "That video could not be found"}), 404

    scheme = _find_scheme_by_name(data.get("schema")) if data.get("schema") else None
    options = ((scheme or {}).get("propagation") or {}) if scheme else {}
    max_frames = int(options.get("max_frames", video_tracking.DEFAULT_MAX_FRAMES))

    payload = video_tracking.PropagationRequest(
        video_path=video_path,
        points=parsed_points,
        start_frame=int(data.get("start_frame", 0) or 0),
        frames=int(data.get("frames", 30) or 30),
        fps=float(data["fps"]) if data.get("fps") else None,
        max_frames=max_frames,
    )

    try:
        result = video_tracking.propagate(payload)
    except video_tracking.TrackingUnavailable as exc:
        # 503 rather than 500: the service is fine, this capability is not
        # installed, and the message says exactly what to run.
        return jsonify({"error": public_error(exc), "available": False}), 503
    except Exception as exc:  # noqa: BLE001 - surfaced, not swallowed
        logger.exception("Video propagation failed")
        return jsonify({"error": "Propagation failed; see the server log"}), 500

    return jsonify(result)


@app.route('/api/critique_annotations', methods=['POST'])
def critique_annotations():
    """
    Ask a vision model to review this user's annotations on the current image.

    This is the check inter-annotator agreement cannot make. Agreement asks
    whether two people drew the same shape, so it is silent when both are
    confidently wrong and says nothing at all when there is only one annotator.
    A model looking at each region independently answers "is the outlined thing
    really a {label}, and does the outline fit?".

    Request JSON::

        {"schema": "<image_annotation scheme name>",
         "objects": [...],          # optional: what is on the canvas right now
         "instance_id": "..."}      # optional: defaults to the current item

    Responds with the shape of :meth:`CritiqueResult.to_dict` -- per-region
    verdicts, possibly-missed objects, and a summary carrying the caveat that
    these are a model's opinions rather than ground truth.

    Nothing here writes an annotation. A verdict is advice the annotator acts
    on or dismisses; the server never edits their work on a model's say-so.
    """
    import hashlib

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    data = request.get_json(silent=True) or {}
    username = session['username']
    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    instance_id = data.get("instance_id")
    if not instance_id:
        index = user_state.get_current_instance_index()
        ordering = getattr(user_state, 'instance_id_ordering', []) or []
        if index is None or index < 0 or index >= len(ordering):
            return jsonify({"error": "No current instance"}), 400
        instance_id = ordering[index]
    instance_id = str(instance_id)
    # Only an item in this participant's queue: the model is shown the item's
    # image and its verdicts describe it (GHSA-m7j5).
    from potato.server_utils.item_access import item_refusal
    _refusal = item_refusal(user_state, instance_id)
    if _refusal is not None:
        return _refusal
    # Before any other check, as on every AI route: whether the item is blind
    # is the first thing a caller learns, not which schema exists.
    blind = _engine_blind_refusal(username, instance_id)
    if blind is not None:
        return blind

    schema_name = data.get("schema")
    if not schema_name:
        return jsonify({"error": "schema is required"}), 400

    scheme = _find_scheme_by_name(schema_name)
    if scheme is None or scheme.get("annotation_type") != "image_annotation":
        return jsonify({
            "error": f"No image_annotation schema named '{schema_name}'"}), 404

    ai_support = scheme.get("ai_support") or {}
    options = dict(ai_support.get("critique") or {})
    if ai_support.get("enabled") is False or options.get("enabled") is False:
        return jsonify({"error": "Critique is not enabled for this schema"}), 400

    # Prefer the objects the client sent: the annotator expects a critique of
    # what is on screen, and the last edit may not have been saved yet.
    objects = data.get("objects")
    if not isinstance(objects, list):
        objects = []
        labels = user_state.get_label_annotations(instance_id) or {}
        for label_obj, value in labels.items():
            if (getattr(label_obj, 'get_schema', None)
                    and label_obj.get_schema() == schema_name
                    and label_obj.get_name() == "_data"):
                try:
                    parsed = json.loads(value) if isinstance(value, str) else value
                    if isinstance(parsed, list):
                        objects = parsed
                except (ValueError, TypeError):
                    logger.warning("Stored annotations for %s/%s are not JSON",
                                   instance_id, schema_name)
                break

    if not objects:
        # Not an error: an image with nothing drawn on it is a normal state,
        # and the missed-object pass is still worth running on it.
        logger.debug("Critique on %s/%s has no regions to review",
                     instance_id, schema_name)

    ism = get_item_state_manager()
    if not ism.has_item(instance_id):
        return jsonify({"error": f"Unknown instance '{instance_id}'"}), 404
    item_data = ism.get_item(instance_id).get_data()
    image_reference = _critique_image_reference(item_data, scheme)

    fingerprint = hashlib.sha256(
        json.dumps([instance_id, schema_name, objects], sort_keys=True,
                   default=str).encode("utf-8")).hexdigest()
    cached = _CRITIQUE_CACHE.get(fingerprint)
    if cached is not None:
        payload = dict(cached)
        payload["cached"] = True
        return jsonify(payload)

    ais = get_ai_cache_manager()
    if ais is None:
        return jsonify({"error": "AI support is not enabled for this project"}), 400

    endpoint = ais._get_visual_endpoint()
    if endpoint is None or not hasattr(endpoint, "query_with_image"):
        return jsonify({
            "error": "No vision-capable AI endpoint is configured. Critique "
                     "needs a model that can see the image."}), 503
    # A detector such as YOLO takes images, so it passes the check above, but
    # it answers with boxes and no reasons: every region came back with no
    # objection and the review read as a pass. An endpoint that declares its
    # capabilities and cannot critique is refused instead.
    _caps = getattr(endpoint, "CAPABILITIES", None)
    if _caps is not None and not _caps.supports_assistant(
            "critique", has_image_input=True):
        return jsonify({
            "error": f"The configured vision endpoint "
                     f"({type(endpoint).__name__}) cannot review annotations. "
                     "Critique needs a model that can see the image and "
                     "explain its verdict, such as ollama_vision, "
                     "openai_vision or anthropic_vision."}), 503

    from potato.ai.critique import CritiqueError
    from potato.ai.critique_service import CritiqueService

    try:
        service = CritiqueService(config, endpoint, options)
        # An item from an outside sender names no file outside media/.
        from potato.server_utils.item_files import reading_item
        with reading_item(item_data):
            result = service.critique(
                objects,
                image_reference,
                _scheme_label_names(scheme),
                description=scheme.get("description", ""),
                instance_id=instance_id,
                schema=schema_name,
            )
    except CritiqueError as exc:
        # A stated reason the annotator can act on -- missing Pillow, an image
        # that will not load -- not a stack trace.
        return jsonify({"error": public_error(exc)}), 422
    except Exception as exc:  # noqa: BLE001
        logger.error("Critique failed for %s/%s: %s", instance_id, schema_name,
                     exc, exc_info=True)
        return jsonify({"error": "Critique failed"}), 500

    payload = result.to_dict()
    if len(_CRITIQUE_CACHE) >= _CRITIQUE_CACHE_LIMIT:
        _CRITIQUE_CACHE.clear()
    _CRITIQUE_CACHE[fingerprint] = payload
    response = dict(payload)
    response["cached"] = False
    return jsonify(response)


@app.route("/api/current_instance", methods=["GET"])
def get_current_instance():
    """Get the current instance information for the current user."""
    logger.debug(f"=== GET_CURRENT_INSTANCE START ===")

    if 'username' not in session:
        logger.warning("Get current instance without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(None)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # Guard: only return instance data during annotation phase
        if user_state.get_phase() != UserPhase.ANNOTATION:
            logger.debug(f"User {username} not in annotation phase, no current instance")
            return jsonify({"error": "Not in annotation phase"}), 404

        # A session member's current item is theirs, within the team's items.
        current_instance = (_collab_viewing_item(_collab) if _collab is not None
                            else user_state.get_current_instance())
        if not current_instance:
            logger.error(f"No current instance for user: {username}")
            return jsonify({"error": "No current instance"}), 404

        instance_id = current_instance.get_id()
        logger.debug(f"Current instance ID: {instance_id}")

        # Include raw data for schemas that need access to media URLs
        from potato.server_utils import text_to_image
        from potato.labeling_engine.integration.hooks import strip_machine_fields
        from potato.assist_holdout import strip_holdout_fields
        raw_data = strip_holdout_fields(config, strip_machine_fields(
            text_to_image.record_for_annotator(config, current_instance.get_data()),
            username, instance_id), username, instance_id)
        from potato.server_utils.schemas.cloze import strip_answer_fields
        raw_data = strip_answer_fields(config, raw_data)
        # triad_test items_field images: a file name becomes /media/<name>,
        # and an image URL the page must not load is dropped.
        from potato.server_utils.schemas.triad_test import resolve_item_images
        raw_data = resolve_item_images(config, raw_data)
        from potato.geo.scheme import screen_item_basemaps
        raw_data = screen_item_basemaps(config, raw_data)
        # graph_annotation: any graph format, or a graph file in the project,
        # as node-link JSON keyed the way the page keys edges.
        from potato.server_utils.schemas.graph_annotation import convert_item_graphs
        raw_data = convert_item_graphs(config, raw_data)
        # {condition.<factor>} filled as on the page.
        from potato.server_utils.phase_flow import conditions_for, fill_condition_data
        raw_data = fill_condition_data(raw_data, conditions_for(user_state))
        # private_keys and the pairwise order, as on the page.
        raw_data = annotator_record(raw_data, user_state, username, instance_id)

        return jsonify({
            "instance_id": instance_id,
            "current_index": (list(_collab.item_ids).index(instance_id)
                              if _collab is not None and instance_id in _collab.item_ids
                              else user_state.get_current_instance_index()),
            "total_instances": (len(_collab.item_ids) if _collab is not None
                                else len(user_state.instance_id_ordering)),
            "data": raw_data  # Include full instance data
        })

    except Exception as e:
        logger.error("Error getting current instance: %s", traceback.format_exc())
        return jsonify({"error": "An internal error occurred"}), 500


@app.route("/api/instance_data", methods=["GET"])
def get_instance_data():
    """Get the full raw data for the current instance.

    Returns all fields from the original data file (e.g., audio_url, video_url, etc.)
    This is used by annotation schemas that need access to media URLs.
    """
    logger.debug(f"=== GET_INSTANCE_DATA START ===")

    if 'username' not in session:
        logger.warning("Get instance data without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(None)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # Guard: only return instance data during annotation phase
        if user_state.get_phase() != UserPhase.ANNOTATION:
            logger.debug(f"User {username} not in annotation phase, no instance data")
            return jsonify({"error": "Not in annotation phase"}), 404

        # A session member's current item is theirs, within the team's items.
        current_instance = (_collab_viewing_item(_collab) if _collab is not None
                            else user_state.get_current_instance())
        if not current_instance:
            logger.error(f"No current instance for user: {username}")
            return jsonify({"error": "No current instance"}), 404

        # Get the raw data from the instance
        from potato.server_utils import text_to_image
        from potato.labeling_engine.integration.hooks import strip_machine_fields
        from potato.assist_holdout import strip_holdout_fields
        raw_data = strip_holdout_fields(config, strip_machine_fields(
            text_to_image.record_for_annotator(config, current_instance.get_data()),
            username, current_instance.get_id()), username, current_instance.get_id())
        from potato.server_utils.schemas.cloze import strip_answer_fields
        raw_data = strip_answer_fields(config, raw_data)
        # triad_test items_field images: a file name becomes /media/<name>,
        # and an image URL the page must not load is dropped.
        from potato.server_utils.schemas.triad_test import resolve_item_images
        raw_data = resolve_item_images(config, raw_data)
        from potato.geo.scheme import screen_item_basemaps
        raw_data = screen_item_basemaps(config, raw_data)
        # graph_annotation: any graph format, or a graph file in the project,
        # as node-link JSON keyed the way the page keys edges.
        from potato.server_utils.schemas.graph_annotation import convert_item_graphs
        raw_data = convert_item_graphs(config, raw_data)
        from potato.server_utils.phase_flow import conditions_for, fill_condition_data
        raw_data = fill_condition_data(raw_data, conditions_for(user_state))
        # private_keys and the pairwise order, as on the page.
        raw_data = annotator_record(raw_data, user_state, username,
                                    current_instance.get_id())
        raw_data = apply_conjoint_profiles(dict(raw_data), user_state, username,
                                           current_instance.get_id())
        logger.debug(f"Returning instance data with keys: {list(raw_data.keys())}")

        return jsonify(raw_data)

    except Exception as e:
        logger.error("Error getting instance data: %s", traceback.format_exc())
        return jsonify({"error": "An internal error occurred"}), 500


@app.route("/api/spans/<instance_id>")
def get_span_data(instance_id):
    """
    Get span annotations as structured data for frontend rendering.

    Returns:
        JSON with instance text and span annotations in a format
        suitable for frontend DOM manipulation.
    """
    logger.debug(f"=== GET_SPAN_DATA START ===")
    logger.debug(f"Instance ID: {instance_id}")

    # Add debugging for URL decoding
    import urllib.parse
    decoded_instance_id = urllib.parse.unquote(instance_id)
    logger.debug(f"Decoded Instance ID: {decoded_instance_id}")
    logger.debug(f"Instance ID length: {len(instance_id)}")
    logger.debug(f"Decoded Instance ID length: {len(decoded_instance_id)}")

    if 'username' not in session:
        logger.warning("Get span data without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(instance_id)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    # Item text is for participants who have reached the items, and only for
    # items in their own queue: any other id read out held-out and other
    # annotators' items (GHSA-m7j5).
    _span_state = get_user_state(username)
    _refusal = _item_refusal_either_id(_span_state, instance_id, decoded_instance_id)
    if _refusal is not None:
        return _refusal

    # Get the original text for this instance
    try:
        # Get the text from the item state manager
        item_state_manager = get_item_state_manager()

        # Try with original instance_id first
        instance = item_state_manager.get_item(instance_id)
        if not instance:
            logger.debug(f"Instance not found with original ID, trying decoded ID")
            # Try with decoded instance_id
            instance = item_state_manager.get_item(decoded_instance_id)
            if instance:
                logger.debug(f"Instance found with decoded ID")
                instance_id = decoded_instance_id  # Use decoded ID for rest of function
            else:
                logger.error(f"Instance not found with either original or decoded ID")
                # Debug: list all available instance IDs
                all_instance_ids = item_state_manager.get_instance_ids()
                logger.debug(f"Available instance IDs: {all_instance_ids[:5]}...")  # Show first 5
                logger.debug(f"Total available instances: {len(all_instance_ids)}")
                return jsonify({"error": "Instance not found"}), 404
        else:
            logger.debug(f"Instance found with original ID")

        # Use configured text_key to get the right field, not generic get_text()
        text_key = config.get("item_properties", {}).get("text_key", "text")
        item_data = instance.get_data()
        original_text = item_data.get(text_key, instance.get_text()) if isinstance(item_data, dict) else instance.get_text()
        logger.debug(f"Original text (raw, text_key={text_key}): {str(original_text)[:100]}...")

        # The text span offsets index: what the browser holds after the
        # display normalizes and sanitizes it (span_text.instance_dom_text).
        # A regex tag strip ate `< y and y >` in `x < y and y > z` and left
        # `&amp;` five characters wide.
        from potato.server_utils.span_text import instance_dom_text
        displayed = get_displayed_text(original_text)
        displayed = displayed if isinstance(displayed, str) else str(displayed)
        # The page fills {condition.<factor>} and drops data-condition-only
        # elements before the browser measures the text, so do the same here.
        if _span_state is not None:
            from potato.server_utils.phase_flow import apply_condition_markup, conditions_for
            displayed = apply_condition_markup(displayed, conditions_for(_span_state))
        normalized_text = instance_dom_text(displayed)
        logger.debug(f"Normalized text: {normalized_text[:100]}...")

        # text_as_image: the response carries the text twice, as `text` and in
        # each span's `text` slice. Blank both at the source.
        from potato.server_utils import text_to_image
        if text_to_image.hides_text(config):
            normalized_text = ""
            item_data = text_to_image.record_for_annotator(config, item_data)
    except Exception as e:
        logger.error(f"Error getting instance text: {e}")
        return jsonify({"error": f"Instance not found: {instance_id}"}), 404

    # Get span annotations (returns a list of SpanAnnotation objects)
    spans = get_span_annotations_for_user_on(username, instance_id)
    from_prelabel = False
    if not spans and not (_span_state is not None
                          and _span_state.prelabels_resolved(instance_id)):
        # The page marks up a span prelabel when the annotator has no spans
        # here; hand the same spans to the span manager, or they are drawn
        # but not editable, and Next saves none of them -- every other type
        # saves its untouched prelabel as the annotator's answer. Not once
        # they have taken the prelabels over: deleting every span is an answer.
        try:
            from potato.flask_server import (  # noqa: cross-import
                _span_annotations_from_pre_annotations, visible_pre_annotations)
            pre_data, _, _ = visible_pre_annotations(username, instance_id,
                                                     instance)
            spans = _span_annotations_from_pre_annotations(pre_data, config) or []
            from_prelabel = bool(spans)
        except Exception:  # noqa: BLE001 - a prelabel must not break the page
            logger.debug("Could not read span prelabels", exc_info=True)
            spans = []
    logger.debug(f"Found {len(spans)} spans")

    # Convert to frontend-friendly format
    span_data = []
    for span in spans:
        # span is a SpanAnnotation object
        span_schema = span.get_schema() if hasattr(span, 'get_schema') else span.schema
        span_name = span.get_name() if hasattr(span, 'get_name') else span.name
        span_title = span.get_title() if hasattr(span, 'get_title') else getattr(span, 'title', span_name)
        span_start = span.get_start() if hasattr(span, 'get_start') else span.start
        span_end = span.get_end() if hasattr(span, 'get_end') else span.end
        span_id = span.get_id() if hasattr(span, 'get_id') else getattr(span, 'id', None)

        color = get_span_color(span_schema, span_name)
        hex_color = None
        if color:
            if isinstance(color, str) and color.startswith("(") and color.endswith(")"):
                try:
                    rgb_parts = color.strip("()").split(", ")
                    if len(rgb_parts) == 3:
                        r, g, b = int(rgb_parts[0]), int(rgb_parts[1]), int(rgb_parts[2])
                        hex_color = f"#{r:02x}{g:02x}{b:02x}"
                except (ValueError, IndexError):
                    hex_color = "#f0f0f0"
            else:
                hex_color = color

        span_target_field = span.get_target_field() if hasattr(span, 'get_target_field') else getattr(span, 'target_field', None)

        # Use the correct field text for extracting span text
        # In multi-field mode, each span's offsets are relative to its target field's text
        span_source_text = normalized_text  # default: text_key field
        if span_target_field and isinstance(item_data, dict) and span_target_field in item_data:
            field_data = item_data[span_target_field]

            # Check if this field is a dialogue display (offsets are DOM-based)
            from potato.server_utils.displays.base import (
                concatenate_dialogue_text,
                reconstruct_dialogue_dom_text,
            )
            display_fields = config.get("instance_display", {}).get("fields", [])
            field_cfg = next(
                (f for f in display_fields if f.get("key") == span_target_field),
                None,
            )
            is_dialogue = field_cfg and field_cfg.get("type") == "dialogue"
            is_document = field_cfg and field_cfg.get("type") == "document"

            if is_document:
                # Same contract as dialogue: the offsets index what the browser
                # holds, so reconstruct that rather than a collapsed copy of it.
                from potato.server_utils.displays.base import (
                    document_dom_text, resolve_display_options)
                payload = (field_data.get("rendered_html", "")
                           if isinstance(field_data, dict) else field_data)
                field_text = document_dom_text(
                    payload, resolve_display_options(field_cfg))
            elif is_dialogue and isinstance(field_data, list):
                from potato.server_utils.displays.base import (
                    resolve_display_options)
                opts = resolve_display_options(field_cfg)
                field_text = reconstruct_dialogue_dom_text(
                    field_data,
                    speaker_key=opts.get("speaker_key", "speaker"),
                    text_key=opts.get("text_key", "text"),
                    show_turn_numbers=opts.get("show_turn_numbers", False),
                )
            elif isinstance(field_data, list):
                field_text = concatenate_dialogue_text(field_data)
                field_text = re.sub(r'<[^>]+>', '', field_text)
                field_text = re.sub(r'\s+', ' ', field_text).strip()
            else:
                field_text = str(field_data)
                field_text = re.sub(r'<[^>]+>', '', field_text)
                field_text = re.sub(r'\s+', ' ', field_text).strip()
            span_source_text = field_text

        span_entry = {
            'id': span_id,
            'schema': span_schema,
            'label': span_name,
            'title': span_title,
            'start': span_start,
            'end': span_end,
            'text': span_source_text[span_start:span_end] if span_start < len(span_source_text) and span_end <= len(span_source_text) else "",
            'color': hex_color
        }
        if span_target_field:
            span_entry['target_field'] = span_target_field
        if from_prelabel:
            # Not stored for this annotator yet: the span manager saves it on
            # Next, or before it saves a span of their own.
            span_entry['prelabel'] = True

        # Include additional_parts for discontinuous spans
        additional_parts = span.get_additional_parts() if hasattr(span, 'get_additional_parts') else getattr(span, 'additional_parts', [])
        if additional_parts:
            span_entry['additional_parts'] = additional_parts

        # Include entity linking data if present
        kb_id = span.get_kb_id() if hasattr(span, 'get_kb_id') else getattr(span, 'kb_id', None)
        kb_source = span.get_kb_source() if hasattr(span, 'get_kb_source') else getattr(span, 'kb_source', None)
        kb_label = span.get_kb_label() if hasattr(span, 'get_kb_label') else getattr(span, 'kb_label', None)
        if kb_id and kb_source:
            span_entry['kb_id'] = kb_id
            span_entry['kb_source'] = kb_source
            if kb_label:
                span_entry['kb_label'] = kb_label

        # Include format-specific coordinates (PDF page/bbox/anchor_kind) so the
        # client can rebuild PDF anchors (text highlights + region boxes) on load.
        format_coords = span.get_format_coords() if hasattr(span, 'get_format_coords') else getattr(span, 'format_coords', None)
        if format_coords:
            span_entry['format_coords'] = format_coords

        # Per-span attribute values (a claim's stance), for the panel and chip.
        attributes = getattr(span, 'attributes', None)
        if attributes:
            span_entry['attributes'] = dict(attributes)

        span_data.append(span_entry)

    response_data = {
        'instance_id': instance_id,
        'text': normalized_text,
        # `text` is exactly the rendered text the offsets index; the client
        # uses it verbatim instead of stripping and collapsing it again.
        'text_basis': 'dom',
        'spans': span_data
    }

    logger.debug(f"=== GET_SPAN_DATA END ===", response_data)
    return jsonify(response_data)


@app.route("/updateinstance", methods=["POST"])
def update_instance():
    """
    PRIMARY ANNOTATION ENDPOINT: Handle all annotation updates for instances.
    This endpoint only updates backend state for spans and labels. It does not generate or return any HTML.

    Supports two formats:
    1. Frontend format: {"instance_id": "...", "annotations": {...}, "span_annotations": [...]}
    2. Backend format: {"instance_id": "...", "schema": "...", "state": [...], "type": "..."}

    The work is done by ``_update_instance_core``; an installed interceptor
    (see ``set_update_instance_interceptor``) may take the save first.
    """
    logger.debug("=== UPDATEINSTANCE ROUTE START ===")
    logger.debug("Session keys: %s", _logged_keys(dict(session)))
    logger.debug(f"Session username: {session.get('username', 'NOT_SET')}")
    logger.debug(f"Request content type: {request.content_type}")
    logger.debug(f"Request is JSON: {request.is_json}")
    logger.debug(f"Debug mode: {config.get('debug', False)}")

    if 'username' not in session:
        logger.warning("Update instance without active session")
        # HTTP status, not just a body. Every refusal here used to answer 200,
        # and the page only checks `response.ok` -- so a save that the server
        # threw away looked identical to one it stored. An annotator worked
        # through a ten-scheme item for six minutes against a dropped session;
        # the first sign was the login screen, and the work was gone.
        return jsonify({"status": "error", "message": "No active session"}), 401

    if request.is_json:
        username = session['username']
        data = request.json
        interceptor = _update_instance_interceptor
        if interceptor is not None:
            response = interceptor(username, data)
            if response is not None:
                return response
        return _update_instance_core(username, get_user_state(username), data)
    else:
        logger.warning("Update instance called without JSON data")
        return jsonify({"status": "error", "message": "JSON data required"})


def _update_instance_core(username, user_state, data, actor=None, collab=None,
                          allow_unassigned=False):
    """Store one ``/updateinstance`` payload for ``username``.

    The body of the route, taking the payload instead of reading the request,
    so that a live collaborative session can run the same write for its team
    user (``username``/``user_state``) on behalf of a member (``actor``).
    ``collab`` is that session's context; it is None on an ordinary save, and
    with it set, quality-control grading is skipped. ``allow_unassigned``
    takes a save for an item not in ``username``'s queue: a member's own
    answer to a team item in a blind-first session, which must not put the
    item into their solo queue.

    Called inside the request: request headers still feed the history
    metadata.
    """
    import time
    import datetime
    from potato.annotation_history import AnnotationHistoryManager

    start_time = time.time()

    logger.debug("Received JSON keys: %s", _logged_keys(data))
    raw_instance_id = data.get("instance_id")
    if raw_instance_id is None or str(raw_instance_id).strip() == "":
        logger.warning(f"Received update with null/empty instance_id from user {session.get('username')}")
        return jsonify({"status": "error", "message": "Missing instance_id"}), 400
    instance_id = str(raw_instance_id)  # Normalize to string
    if not user_state:
        logger.error(f"User state not found for user: {username}")
        return jsonify({"status": "error", "message": "User state not found"}), 401

    # The person behind the request. On an ordinary save that is the owner of
    # the annotations; on a live collaborative page the owner is the team and
    # the actor is the member, and the guards about a *person* (screened out,
    # blocked by attention checks, undeclared) are about the member.
    actor = actor or username
    actor_state = user_state if actor == username else get_user_state(actor)
    if not actor_state:
        logger.error(f"User state not found for user: {actor}")
        return jsonify({"status": "error", "message": "User state not found"}), 401

    # Synthetic phase-page saves use a sentinel instance ID from annotation.js.
    # They should be routed by the current user phase instead of assignment checks.
    is_phase_page_update = instance_id == "__phase_page__"

    # A participant an exit_when screened out has left the study; nothing
    # they post afterwards is stored.
    from potato.server_utils.phase_flow import screened_out as _screened_out
    if _screened_out(actor_state):
        return jsonify({"status": "error",
                        "message": "You have left this study."}), 403

    # A user already blocked by attention checks stores no more annotations.
    # The save that crosses the threshold is still taken and answered with
    # status "blocked" below; it is the ones after it that are refused.
    if not is_phase_page_update and _qc_blocked(actor):
        from potato.quality_control import get_quality_control_manager as _qc_manager
        return jsonify({
            "status": "blocked",
            "message": _qc_manager().block_message(actor),
        }), 403

    # machine_annotators.require_declaration: refuse dataset writes from a
    # participant who is neither a declared machine nor a listed person.
    #
    # Enforced here rather than at login, and never from a request header.
    # A header saying "I am a machine" is asserted by the caller, so
    # honouring it would let anyone opt out of being counted as human --
    # the opposite of the guarantee. Origin is declared by the study or it
    # is not declared at all.
    #
    # Phase-page saves are exempt: consent and survey answers are not
    # dataset annotations, and a rater that never reaches an item has
    # nothing to contaminate.
    if not is_phase_page_update:
        _ma = config.get("machine_annotators") or {}
        if _ma.get("enabled") and _ma.get("require_declaration"):
            from potato.annotator_origin import (
                parse_machine_annotators, undeclared_participant,
            )
            from potato.authentication import (
                UserAuthenticator, _parse_authorized_users,
            )

            try:
                _listed = list(UserAuthenticator.get_instance().authorized_users)
            except (ValueError, AttributeError):
                _listed = _parse_authorized_users(config.get("user_config") or {})

            if undeclared_participant(
                    actor, parse_machine_annotators(config), _listed):
                logger.warning(
                    "Refused an annotation from '%s': machine_annotators."
                    "require_declaration is on and this participant is "
                    "neither a declared machine rater nor a listed person. "
                    "Declare it under machine_annotators.annotators, or add "
                    "it to the human roster.", actor)
                return jsonify({
                    "status": "error",
                    "message": (
                        "This account is not declared for this study. Ask "
                        "the administrator to add it to the annotator "
                        "roster, or to declare it as a machine annotator."
                    ),
                }), 403

    # Guard: reject updates for instances not assigned to this user.
    # Skip this for synthetic phase-page updates so non-annotation page autosaves
    # do not get treated like dataset item writes.
    #
    # Every phase, not only annotation. Pages outside the annotation phase
    # post the "__phase_page__" sentinel, so a real item id from a
    # participant still on consent, training or the post-study survey is
    # never the page's own save. Links and events are written to the item
    # stores whatever the phase, and the commit then counted the
    # participant as one of the item's annotators: one account could fill
    # every item's cap from the consent page.
    # A live session's member (the actor) is held to the same phase rule as
    # the team user the answer is filed under.
    if not is_phase_page_update:
        for _who, _state in ((username, user_state), (actor, actor_state)):
            if _state.get_phase() != UserPhase.ANNOTATION:
                logger.warning(f"User {_who} tried to update {instance_id} "
                               f"in phase {_state.get_phase()}")
                return jsonify({"status": "error",
                                "message": "Not in the annotation phase"}), 403
        if not get_item_state_manager().has_item(instance_id):
            # A save to an id that is not in the dataset (the string
            # "None", say) was stored and exported as a row (potato-skill).
            logger.warning(f"User {username} tried to update unknown instance {instance_id}")
            return jsonify({"status": "error", "message": "No such instance"}), 404
        if (not allow_unassigned and instance_id
                not in {str(i) for i in user_state.get_assigned_instance_ids()}):
            logger.warning(f"User {username} tried to update unassigned instance {instance_id}")
            return jsonify({"status": "error", "message": "Instance not assigned to user"}), 403

    # If a synthetic phase-page save arrives while the backend still thinks the user
    # is in annotation, acknowledge it without writing item state. This avoids a
    # noisy warning/error path during end-of-annotation transitions.
    if user_state.get_phase() == UserPhase.ANNOTATION and is_phase_page_update:
        logger.info(
            f"Ignoring synthetic phase-page update for user {username} while still in annotation phase"
        )
        return jsonify({"status": "ok", "message": "Ignored synthetic phase-page update"})

    # Debug: Log user phase for debugging annotation storage issues
    logger.debug(f"User '{username}' phase: {user_state.get_phase()}, current_phase_and_page: {user_state.current_phase_and_page}")

    # Track session
    if not user_state.session_start_time:
        user_state.start_session(session.get('session_id', str(uuid.uuid4())))

    # Get client timestamp if provided
    client_timestamp = None
    if data.get("client_timestamp"):
        try:
            client_timestamp = datetime.datetime.fromisoformat(data["client_timestamp"])
        except ValueError:
            logger.warning(f"Invalid client timestamp format: {data['client_timestamp']}")

    # Prepare metadata
    metadata = {
        "request_id": data.get("request_id"),
        "user_agent": request.headers.get("User-Agent"),
        "ip_address": request.remote_addr,
        "content_type": request.content_type,
        "request_size": len(request.get_data()) if request.get_data() else 0
    }

    # Capture whether this instance already had annotations BEFORE we mutate
    # state, so the webhook below can correctly distinguish annotation.created
    # from annotation.updated. F-032.
    # Spans count too: a span-only item was always reported as created.
    _had_prior_annotation = bool(
        getattr(user_state, "instance_id_to_label_to_value", {}).get(instance_id)
        or getattr(user_state, "instance_id_to_span_to_value", {}).get(instance_id)
    )

    # Check if this is the frontend format (annotations, span_annotations, link_annotations, event_annotations)
    if "annotations" in data or "span_annotations" in data or "link_annotations" in data or "event_annotations" in data:
        logger.debug("Processing frontend format (annotations, span_annotations)")

        # Handle label annotations from frontend format
        annotations = data.get("annotations", {})

        # Guard against malformed payloads: `annotations` must be a mapping.
        # A non-dict (e.g. a JSON string or list) would crash the .items()
        # loop below with AttributeError → an unhandled HTTP 500 (F-046).
        # Reject cleanly instead.
        if not isinstance(annotations, dict):
            logger.warning(
                f"Rejected /updateinstance from {username}: 'annotations' is "
                f"{type(annotations).__name__}, expected object")
            return jsonify({"status": "error",
                            "message": "'annotations' must be an object"}), 400

        # Refuse a payload whose every key is unreadable, before anything
        # is cleared or recorded. Keys are `schema:::label` (or the legacy
        # `schema:label`); a key with neither names no label, so it stored
        # nothing while the route answered 200 -- and a caller who cannot
        # read the server log had no way to tell. The browser always sends
        # the right shape, so this only ever reached the MCP tools, the
        # simulator and evaluation harnesses.
        #
        # Decided here rather than after the write loop so a refusal is a
        # true no-op: the pre-clear below drops stale labels, and running
        # it for a request we are about to reject would be a half-write.
        #
        # Phase pages are exempt. A consent or survey question posts
        # `{"age_consent": "Yes"}` -- the schema name with the answer as
        # the value, because a phase question has no label to name. That
        # shape is correct there, and refusing it would break every
        # consent, instruction and post-study page.
        _unreadable = [key for key in annotations
                       if ":::" not in key and ":" not in key]
        if (annotations and not is_phase_page_update
                and len(_unreadable) == len(annotations)):
            shown = ", ".join(repr(k) for k in _unreadable[:5])
            if len(_unreadable) > 5:
                shown += f", and {len(_unreadable) - 5} more"
            logger.warning(
                "Rejected /updateinstance from %s: no annotation key named "
                "a schema and a label (%s)", username, shown)
            return jsonify({
                "status": "error",
                "message": ("No annotation was stored: every key must name "
                            "a schema and a label as 'schema:::label'. "
                            f"Got: {shown}")}), 400

        # A schema name becomes an export column and an admin-page row, so
        # one that would run as a spreadsheet formula, carries control
        # characters, or is absurdly long is refused before anything is
        # written (annotation_keys.unsafe_schema_name). Real schemas never
        # look like that, so this refuses rather than dropping keys quietly.
        _bad_names = sorted(
            {p[0] for p in map(split_annotation_key, annotations)
             if p and unsafe_schema_name(p[0])}
            | {sd.get("schema") for sd in (data.get("span_annotations") or [])
               if isinstance(sd, dict) and sd.get("schema") is not None
               and unsafe_schema_name(sd.get("schema"))}, key=repr)
        if _bad_names:
            shown = ", ".join(repr(n)[:60] for n in _bad_names[:5])
            logger.warning("Rejected /updateinstance from %s: schema names that "
                           "cannot be stored (%s)", username, shown)
            return jsonify({
                "status": "error",
                "message": ("No annotation was stored: a schema name may not "
                            "start with = + - @, contain control characters, "
                            "or exceed 128 characters. Got: " + shown)}), 400

        # max_selections (multiselect, hierarchical_multiselect): this format
        # sends each scheme's complete set, so the incoming labels are what
        # would be stored. Refused before the pre-clear below, so nothing is
        # half-written. Phase-page bare keys name no label and are skipped.
        from potato.server_utils.selection_caps import (
            group_by_schema, refusal_for_complete_sets)
        _over_cap = refusal_for_complete_sets(group_by_schema(annotations), username,
                                              _item_data_of(instance_id))
        if _over_cap:
            return jsonify({"status": "error", "message": _over_cap}), 400
        # A label and "None of these apply" on one multiselect: settle which
        # this save means before the lock check and the pre-clear read it.
        if not is_phase_page_update:
            _reconcile_opt_in_nothing(
                data, annotations, config.get("annotation_schemes") or [],
                user_state.get_nothing_schemas(instance_id)
                if hasattr(user_state, "get_nothing_schemas") else ())
        # lock_after_answer: a locked answer is never changed, by any writer.
        from potato.server_utils.answer_lock import refusal as _lock_refusal
        cleared_for_lock = data.get("cleared_schemas") or []
        _locked = _lock_refusal(
            user_state, instance_id, group_by_schema(annotations),
            [c for c in cleared_for_lock if isinstance(c, str)]
            if isinstance(cleared_for_lock, list) else [])
        if _locked:
            return jsonify({"status": "error", "message": _locked}), 409
        # bws: best and worst must name options of this item's tuple.
        from potato.server_utils.bws_options import save_refusal as _bws_refusal
        _bad_bws = _bws_refusal(config, instance_id, group_by_schema(annotations))
        if _bad_bws:
            return jsonify({"status": "error", "message": _bad_bws}), 400
        # Span offsets, and span_units boundaries, checked before anything is written.
        if data.get("span_annotations"):
            from potato.server_utils.span_units import save_problem as _span_problem
            _item = get_item_state_manager().get_item(instance_id) \
                if get_item_state_manager().has_item(instance_id) else None
            _bad_span = _span_problem(config, _item.get_data() if _item is not None else {},
                                      data.get("span_annotations"))
            if _bad_span:
                return jsonify({"status": "error", "message": _bad_span}), 400

        # Pre-clear stale labels before re-writing. The client sends the COMPLETE
        # current state for these schemas, so any label not in the incoming set
        # should be removed.
        # A multiselect with every box unticked sends no key at all, so it
        # is named in `cleared_schemas`; without that the last box to be
        # unticked could never be removed.
        cleared = data.get("cleared_schemas") or []
        cleared = {c for c in cleared if isinstance(c, str)} if isinstance(cleared, list) else set()
        _preclear_exclusive_schemas(
            user_state, username, instance_id,
            _incoming_schema_names(annotations) | cleared, complete_set=True)

        for key, value in annotations.items():
            # "schema:label" from the page, "schema:::label" for the
            # image/audio/video "_data" blobs; split_annotation_key reads
            # both and uses the configured schema names to find where the
            # schema ends.
            parsed = split_annotation_key(key)
            if parsed is None:
                logger.warning(f"Skipping annotation with no separator: {key}")
                continue
            schema_name, label_name = parsed
            label = Label(schema_name, label_name)

            # An emptied text box or number field posts "". That is the
            # absence of an answer: storing it made the item count as
            # annotated with nothing in it.
            if value == "" or value is None:
                user_state.remove_label_annotation(instance_id, label)
                continue

            # Get old value for comparison. Go through the accessor rather than
            # the dict: MysqlUserState has no instance_id_to_label_to_value.
            old_value = (user_state.get_label_annotations(instance_id) or {}).get(label)

            # Determine action type
            action_type = "add_label" if old_value is None else "update_label"

            # Create annotation action
            action = AnnotationHistoryManager.create_action(
                user_id=username,
                instance_id=instance_id,
                action_type=action_type,
                schema_name=schema_name,
                label_name=label_name,
                old_value=old_value,
                new_value=value,
                session_id=user_state.current_session_id,
                client_timestamp=client_timestamp,
                metadata=metadata
            )

            # Add to history
            user_state.add_annotation_action(action)

            # Update annotation
            user_state.add_label_annotation(instance_id, label, value)
            logger.debug("Added label annotation: %s:%s", schema_name, label_name)

        # Record human↔judge comparison for the alignment loop (inline mode).
        _record_judge_comparison_if_enabled(username, instance_id)

        # Handle span annotations from frontend format
        span_annotations = data.get("span_annotations", [])
        for span_data in span_annotations:
            if isinstance(span_data, dict) and "schema" in span_data:
                # Skip an entry that names no span: a display overlay (AI
                # keyword highlights) read off the page carries schema and
                # offsets of null. It used to raise here, after the labels
                # were applied but before the save, so the request 500'd
                # and the annotator could not move on.
                try:
                    int(span_data.get("start")), int(span_data.get("end"))
                    bad = not span_data.get("schema") or not span_data.get("name")
                except (TypeError, ValueError):
                    bad = True
                if bad:
                    logger.warning("Ignoring span entry without schema, label or "
                                   "offsets on %s: %r", instance_id, span_data)
                    continue
                _warn_if_span_exceeds_text(instance_id, span_data)
                # Format-specific coordinates (PDF page/bbox, spreadsheet cell,
                # etc). Previously dropped here, so PDF anchor geometry never
                # persisted. anchor_kind/page are folded into the deterministic
                # ID so a text span and a region anchor at the same char offsets
                # (start==end==0 for regions) don't collide.
                fc = span_data.get("format_coords") or {}
                _field = span_data.get("target_field")
                span_id = span_data.get("id") or span_data.get("span_id") or \
                          (f"{span_data['schema']}_{span_data['name']}_"
                           + (f"{_field}_" if _field else "")
                           + f"{fc.get('anchor_kind', '')}_{fc.get('page', '')}_"
                           f"{span_data['start']}_{span_data['end']}")

                span = SpanAnnotation(
                    span_data["schema"],
                    span_data["name"],
                    span_data.get("title", span_data["name"]),
                    int(span_data["start"]),
                    int(span_data["end"]),
                    id=span_id,
                    target_field=span_data.get("target_field"),
                    format_coords=span_data.get("format_coords"),
                    additional_parts=span_data.get("additional_parts"),
                )
                value = span_data.get("value")
                span_attributes = _span_attributes_from_payload(
                    span_data["schema"], span_data["name"], span_data,
                    username, instance_id,
                    stored=_stored_span_attributes(user_state, instance_id, span))

                if value is not None:
                    # Get old value for comparison
                    old_value = None
                    if instance_id in user_state.instance_id_to_span_to_value:
                        old_value = user_state.instance_id_to_span_to_value[instance_id].get(span)

                    # Determine action type
                    action_type = "add_span" if old_value is None else "update_span"

                    # Create annotation action
                    action = AnnotationHistoryManager.create_action(
                        user_id=username,
                        instance_id=instance_id,
                        action_type=action_type,
                        schema_name=span_data["schema"],
                        label_name=span_data["name"],
                        old_value=old_value,
                        new_value=value,
                        span_data=_span_history_data(
                            span_data["start"], span_data["end"],
                            span_data.get("title", span_data["name"]),
                            span_attributes),
                        session_id=user_state.current_session_id,
                        client_timestamp=client_timestamp,
                        metadata=metadata
                    )

                    # Add to history
                    user_state.add_annotation_action(action)

                    # Update annotation
                    user_state.add_span_annotation(instance_id, span, value,
                                                   attributes=span_attributes)
                    logger.debug(f"Added span annotation: {span_data}")
                else:
                    # value is None -> delete this span BY ID. PDF region
                    # anchors are zero-length (start==end==0), so matching on
                    # schema/name/offsets (as the nested-annotations path does)
                    # would delete the wrong anchor. Match on the exact id and
                    # cascade orphaned links/events, mirroring that path.
                    spans_by_id = user_state.instance_id_to_span_to_value.get(instance_id, {})
                    to_delete = _spans_matching_delete(
                        spans_by_id.keys(),
                        span_data.get("id") or span_data.get("span_id"),
                        span, span_data.get("format_coords"))
                    for s in to_delete:
                        stored_id = s.get_id()
                        del user_state.instance_id_to_span_to_value[instance_id][s]
                        if instance_id in user_state.instance_id_to_link_to_value:
                            orphaned = [
                                lid for lid, link in user_state.instance_id_to_link_to_value[instance_id].items()
                                if stored_id in link.get_span_ids()
                            ]
                            for lid in orphaned:
                                del user_state.instance_id_to_link_to_value[instance_id][lid]
                        if instance_id in user_state.instance_id_to_event_to_value:
                            orphaned = [
                                eid for eid, evt in user_state.instance_id_to_event_to_value[instance_id].items()
                                if stored_id in evt.get_all_span_ids()
                            ]
                            for eid in orphaned:
                                del user_state.instance_id_to_event_to_value[instance_id][eid]
                        logger.debug(f"Deleted span annotation: {stored_id}")

        # Handle link annotations from frontend format
        link_annotations = data.get("link_annotations", [])
        for link_data in link_annotations:
            if isinstance(link_data, dict) and "schema" in link_data and "link_type" in link_data:
                from potato.item_state_management import SpanLink
                link = SpanLink(
                    schema=link_data["schema"],
                    link_type=link_data["link_type"],
                    span_ids=link_data.get("span_ids", []),
                    direction=link_data.get("direction", "undirected"),
                    id=link_data.get("id"),
                    properties=link_data.get("properties", {})
                )

                # Add or update the link annotation
                user_state.add_link_annotation(instance_id, link)
                logger.debug(f"Added link annotation: {link}")

        # Handle event annotations from frontend format
        event_annotations = data.get("event_annotations", [])
        logger.debug(f"Processing {len(event_annotations)} event annotations")
        for event_data in event_annotations:
            logger.debug(f"Processing event data: {event_data}")
            if isinstance(event_data, dict) and "schema" in event_data and "event_type" in event_data:
                from potato.item_state_management import EventAnnotation

                # Log the incoming ID
                incoming_id = event_data.get("id")
                logger.debug(f"Incoming event ID: {incoming_id}")

                event = EventAnnotation(
                    schema=event_data["schema"],
                    event_type=event_data["event_type"],
                    trigger_span_id=event_data.get("trigger_span_id", ""),
                    arguments=event_data.get("arguments", []),
                    id=incoming_id,
                    properties=event_data.get("properties", {})
                )

                # Log the actual ID assigned
                logger.debug(f"Event object ID after creation: {event.get_id()}")

                # Add or update the event annotation
                user_state.add_event_annotation(instance_id, event)

                # Log current events count
                current_events = user_state.get_event_annotations(instance_id)
                logger.debug(f"Added event annotation. Total events for instance: {len(current_events)}")
                logger.debug(f"Current event IDs: {list(current_events.keys())}")

        # A model's spans, links and events are offered until the
        # annotator takes them over: by storing a link or event, or by
        # moving on from a page that showed them, so that deleting every
        # one of them is kept as "nothing here".
        if (data.get("prelabels_reviewed") or link_annotations
                or event_annotations):
            user_state.resolve_prelabels(instance_id)

    # Check if this is the backend format (schema, state, type)
    elif "schema" in data and "state" in data and "type" in data:
        logger.debug("Processing backend format (schema, state, type)")

        schema_name = data.get("schema")
        schema_state = data.get("state")
        annotation_type = data.get("type")

        if unsafe_schema_name(schema_name):
            logger.warning("Rejected /updateinstance from %s: schema name %r "
                           "cannot be stored", username, str(schema_name)[:60])
            return jsonify({"status": "error",
                            "message": "No annotation was stored: a schema name may "
                                       "not start with = + - @, contain control "
                                       "characters, or exceed 128 characters."}), 400

        if annotation_type == "span":
            logger.debug(f"Processing span annotation state: {schema_state}")
            user_state.resolve_prelabels(instance_id)
            for sv in schema_state:
                # Validate and correct negative offsets
                start_offset = int(sv["start"])
                end_offset = int(sv["end"])

                # Correct negative offsets to 0
                if start_offset < 0:
                    start_offset = 0
                    logger.warning(f"Corrected negative start offset {sv['start']} to 0")
                if end_offset < 0:
                    end_offset = 0
                    logger.warning(f"Corrected negative end offset {sv['end']} to 0")

                # Ensure end is not less than start
                if end_offset < start_offset:
                    end_offset = start_offset
                    logger.warning(f"Corrected end offset {sv['end']} to match start offset {start_offset}")

                # Get span_id or generate one if not provided
                # The field goes into the id when set, matching span-core.js:
                # one label at the same offsets in two fields is two spans.
                _field = sv.get("target_field")
                span_id = sv.get("span_id") or sv.get("id") or (
                    f"{schema_name}_{sv['name']}_{_field}_{start_offset}_{end_offset}"
                    if _field else
                    f"{schema_name}_{sv['name']}_{start_offset}_{end_offset}")

                # Get additional_parts for discontinuous spans
                additional_parts = sv.get("additional_parts", [])

                span = SpanAnnotation(
                    schema_name,
                    sv["name"],
                    sv.get("title", sv["name"]),
                    start_offset,
                    end_offset,
                    span_id,
                    target_field=sv.get("target_field"),
                    additional_parts=additional_parts
                )

                value = sv.get("value")
                span_attributes = (None if value is None else
                                   _span_attributes_from_payload(
                                       schema_name, sv["name"], sv,
                                       username, instance_id,
                                       stored=_stored_span_attributes(
                                           user_state, instance_id, span)))

                # Get old value for comparison
                old_value = None
                if instance_id in user_state.instance_id_to_span_to_value:
                    old_value = user_state.instance_id_to_span_to_value[instance_id].get(span)

                # Determine action type
                if value is None:
                    action_type = "delete_span"
                else:
                    action_type = "add_span" if old_value is None else "update_span"

                # Create annotation action
                action = AnnotationHistoryManager.create_action(
                    user_id=username,
                    instance_id=instance_id,
                    action_type=action_type,
                    schema_name=schema_name,
                    label_name=sv["name"],
                    old_value=old_value,
                    new_value=value,
                    span_data=_span_history_data(
                        start_offset, end_offset,
                        sv.get("title", sv["name"]), span_attributes),
                    session_id=user_state.current_session_id,
                    client_timestamp=client_timestamp,
                    metadata=metadata
                )

                # Add to history
                user_state.add_annotation_action(action)

                # Handle span deletion vs creation/update
                if value is None:
                    # Delete the span - find and remove the matching span
                    if instance_id in user_state.instance_id_to_span_to_value:
                        # Find the span to delete by matching properties
                        # The id names one span; matching on label and
                        # offsets alone also removed same-shaped spans in
                        # other fields of a multi-field page.
                        spans_to_delete = _spans_matching_delete(
                            user_state.instance_id_to_span_to_value[instance_id].keys(),
                            sv.get("span_id") or sv.get("id"), span,
                            sv.get("format_coords"), any_field=True)

                        for span_to_delete in spans_to_delete:
                            del user_state.instance_id_to_span_to_value[instance_id][span_to_delete]
                            logger.debug(f"Deleted span annotation: {span_to_delete}")

                            # Clean up orphaned links and events referencing this span
                            deleted_span_id = span_to_delete.get_id()
                            if instance_id in user_state.instance_id_to_link_to_value:
                                orphaned_links = [
                                    link_id for link_id, link in user_state.instance_id_to_link_to_value[instance_id].items()
                                    if deleted_span_id in link.get_span_ids()
                                ]
                                for link_id in orphaned_links:
                                    del user_state.instance_id_to_link_to_value[instance_id][link_id]
                                    logger.debug(f"Removed orphaned link {link_id} referencing deleted span {deleted_span_id}")
                            if instance_id in user_state.instance_id_to_event_to_value:
                                orphaned_events = [
                                    evt_id for evt_id, evt in user_state.instance_id_to_event_to_value[instance_id].items()
                                    if deleted_span_id in evt.get_all_span_ids()
                                ]
                                for evt_id in orphaned_events:
                                    del user_state.instance_id_to_event_to_value[instance_id][evt_id]
                                    logger.debug(f"Removed orphaned event {evt_id} referencing deleted span {deleted_span_id}")
                else:
                    # Add or update the span annotation
                    user_state.add_span_annotation(instance_id, span, value,
                                                   attributes=span_attributes)
                    logger.debug("Added span annotation: %s", span)
        elif annotation_type == "label":
            # Legacy v1 template posts ONE input per request (base_template.html
            # registerAnnotation), so this is not a complete-set payload: clearing
            # a multiselect here would wipe the user's other checkboxes. Only
            # single-select schemas are cleared.
            #
            # max_selections: this format adds to what is stored, so the count
            # is the stored labels with this request's applied on top.
            from potato.server_utils.selection_caps import refusal_for_increment
            _stored_here = {
                lbl.get_name(): val
                for lbl, val in (user_state.get_label_annotations(instance_id) or {}).items()
                if getattr(lbl, "get_schema", lambda: None)() == schema_name}
            _over_cap = refusal_for_increment(
                schema_name,
                [(sv.get("name"), sv.get("value")) for sv in (schema_state or [])
                 if isinstance(sv, dict)],
                _stored_here, username)
            if _over_cap:
                return jsonify({"status": "error", "message": _over_cap}), 400
            # JSON answers (tap_along, cursor_reveal, recordings, relations,
            # tier values) are checked in this format too.
            from potato.server_utils.selection_caps import JSON_ANSWER_TYPES, json_answer_problem
            from potato.server_utils.schema_exclusivity import _find_scheme as _scheme_of
            _scheme = _scheme_of(schema_name, username)
            if isinstance(_scheme, dict) and _scheme.get("annotation_type") in JSON_ANSWER_TYPES:
                _bad_json = json_answer_problem(
                    _scheme, {sv.get("name"): sv.get("value") for sv in (schema_state or [])
                              if isinstance(sv, dict)},
                    username, _item_data_of(instance_id))
                if _bad_json:
                    return jsonify({"status": "error",
                                    "message": f"'{schema_name}': {_bad_json}"}), 400
            from potato.server_utils.answer_lock import refusal as _lock_refusal
            _locked = _lock_refusal(
                user_state, instance_id,
                {schema_name: {sv.get("name"): sv.get("value") for sv in (schema_state or [])
                               if isinstance(sv, dict)}},
                complete_set=False)
            if _locked:
                return jsonify({"status": "error", "message": _locked}), 409
            from potato.server_utils.bws_options import save_refusal as _bws_refusal
            _bad_bws = _bws_refusal(
                config, instance_id,
                {schema_name: {sv.get("name"): sv.get("value") for sv in (schema_state or [])
                               if isinstance(sv, dict)}},
                {schema_name: dict(_stored_here)})
            if _bad_bws:
                return jsonify({"status": "error", "message": _bad_bws}), 400
            _preclear_exclusive_schemas(
                user_state, username, instance_id, {schema_name},
                complete_set=False)

            for sv in schema_state:
                label = Label(schema_name, sv["name"])
                value = sv["value"]

                # Get old value for comparison. Go through the accessor rather than
                # the dict: MysqlUserState has no instance_id_to_label_to_value.
                old_value = (user_state.get_label_annotations(instance_id) or {}).get(label)

                # Determine action type
                action_type = "add_label" if old_value is None else "update_label"


                # Create annotation action
                action = AnnotationHistoryManager.create_action(
                    user_id=username,
                    instance_id=instance_id,
                    action_type=action_type,
                    schema_name=schema_name,
                    label_name=sv["name"],
                    old_value=old_value,
                    new_value=value,
                    session_id=user_state.current_session_id,
                    client_timestamp=client_timestamp,
                    metadata=metadata
                )

                # Add to history
                user_state.add_annotation_action(action)

                # Update annotation
                user_state.add_label_annotation(instance_id, label, value)
    else:
        logger.warning("Unknown data format in /updateinstance")
        return jsonify({"status": "error", "message": "Unknown data format"}), 400

    # Collect all annotations for this instance. Used by both QC validation
    # and the webhook payload below — must be defined unconditionally, since
    # webhooks can be enabled without quality control (otherwise the webhook
    # emit block raises UnboundLocalError and every save 500s). F-030.
    all_annotations = {}
    #: schema -> the label the annotator settled on, for `final_annotation`.
    final_by_schema = {}
    if "annotations" in data:
        all_annotations, final_by_schema = _qc_answer_payload(
            data.get("annotations", {}))
    elif "schema" in data:
        schema_name = data.get("schema")
        schema_state = data.get("state", [])
        # Convert state list to dict for validation
        for sv in schema_state:
            if "value" in sv:
                all_annotations[schema_name] = sv.get("value")

    # Quality control validation (attention checks and gold standards)
    qc_manager = get_quality_control_manager()
    qc_result = None

    # Stamp what was actually saved onto this instance's AI usage
    # events. `final_annotation` is what the AI-usage subsystem exists to
    # answer and was never assigned -- `suggestion_accepted` records the
    # click, so an annotator who accepted a suggestion and then changed
    # their mind before saving left a record saying they accepted it and
    # nothing saying what they submitted.
    if final_by_schema:
        _bd = user_state.instance_id_to_behavioral_data.get(instance_id)
        if _bd is not None and hasattr(_bd, "record_final_annotations"):
            _bd.record_final_annotations(final_by_schema)
            # ...and what the saved answer did with each suggestion.
            _bd.record_decisions(_chosen_labels(
                data.get("annotations", {}),
                {sc.get("name"): sc.get("annotation_type")
                 for sc in config.get("annotation_schemes") or [] if isinstance(sc, dict)}))

    # A grid save carries the item's share of the page's active time; the
    # item has no interaction events of its own (see grid-view.js).
    # A timed trial's record (trial_timing): checked against the server's
    # own clock, kept beside the labels, mirrored onto behavioural data.
    trial_payload = data.get("trial")
    if isinstance(trial_payload, dict) and not is_phase_page_update:
        from potato import trial_timing as _tt
        # The item's own data, so item_overrides (a per-item deadline,
        # say) are the timing the record is checked against.
        _tt_item = None
        try:
            _tt_ism = get_item_state_manager()
            if _tt_ism.has_item(instance_id):
                _tt_item = _tt_ism.get_item(instance_id).get_data()
        except Exception:
            _tt_item = None
        _tt_cfg = _tt.client_config(config, _tt_item)
        if _tt_cfg is not None:
            _rec, _flags = _tt.validate_record(
                trial_payload, _tt.served_at(user_state, instance_id), _tt_cfg)
            if _rec is not None:
                # The label the record claims must be the one this save stores.
                if _rec.get("outcome") == "response" and _rec.get("label") is not None:
                    _schema = _tt_cfg.get("schema")
                    _saved = set()
                    for _k, _v in (data.get("annotations") or {}).items():
                        _parts = str(_k).replace(":::", ":").split(":", 1)
                        if len(_parts) == 2 and _parts[0] == _schema and _v not in (None, "", False):
                            _saved.add(_parts[1])
                    if _rec["label"] not in _saved:
                        _rec["flags"].append("label_not_saved")
                        _flags = _rec["flags"]
                _tt.store_record(user_state, instance_id, _rec)
                if _flags:
                    logger.info("Trial record for %s on %s flagged: %s",
                                username, instance_id, _flags)
                from potato.interaction_tracking import get_or_create_behavioral_data
                _bd = get_or_create_behavioral_data(
                    user_state.instance_id_to_behavioral_data, instance_id)
                _bd.trial = _rec

    # "Nothing to mark here" (schemas/nothing_option.py): the page posts the
    # full list of schemes it is ticked for, so a missing key leaves the
    # store alone and an empty list clears it. Only schemes that offer the
    # option count; a phase page keeps its answer per page.
    nothing_payload = data.get("nothing_schemas")
    if isinstance(nothing_payload, list):
        from potato.server_utils.schemas.nothing_option import offers_nothing_option
        if is_phase_page_update:
            _phase, _page = user_state.get_current_phase_and_page()
            # A training page asks the main questions (or the subset named in
            # training.annotation_schemes) and is not in _phase_page_schemes,
            # so a trainee's tick used to be dropped here.
            if _phase == UserPhase.TRAINING:
                _schemes = _training_page_schemes()
            else:
                _schemes = (config.get("_phase_page_schemes") or {}).get(_page) or []
            _key = f"__phase_page__:{_page}"
        else:
            _schemes = config.get("annotation_schemes") or []
            _key = instance_id
        _offered = {sc.get("name") for sc in _schemes
                    if isinstance(sc, dict) and offers_nothing_option(sc)}
        user_state.set_nothing_schemas(
            _key, [n for n in nothing_payload if isinstance(n, str) and n in _offered])

    grid_timing = data.get("grid_timing")
    if (isinstance(grid_timing, dict) and data.get("source_view") == "grid"
            and (config.get("grid_view") or {}).get("enabled")
            and not is_phase_page_update):
        from potato.interaction_tracking import get_or_create_behavioral_data
        get_or_create_behavioral_data(
            user_state.instance_id_to_behavioral_data, instance_id
        ).record_bulk_time(grid_timing)

    # Consent, survey and other phase pages are not items: grading them
    # as attention checks or gold, counting them toward check frequency,
    # or pooling two people's "I agree" into an auto-promoted gold item
    # (which every later participant was then scored against) is wrong.
    # Quality control grades a person, and a collaborative save is the team's.
    if qc_manager and not is_phase_page_update and collab is None:
        # How long the annotator had the item on screen, as measured by the
        # client. This used to be derived from `client_timestamp`, which is
        # the moment the request was *sent* -- so the subtraction measured
        # network latency, not reading time, and nothing on this path sent
        # the field at all, which left `min_response_time` unreachable.
        # Measured by the SERVER, from when it served the item. It used
        # to be `response_time_seconds` out of this request body -- a
        # number reported by the annotator's own client. Two annotators
        # answering identically, milliseconds apart in a scripted loop,
        # got opposite outcomes purely from what they claimed: 0.4s was
        # blocked, 600s passed, and only the honest one appeared in the
        # log. `min_response_time` exists to catch someone clicking
        # through without reading, so asking them how long they took is
        # the one thing it cannot do.
        response_time = qc_manager.measured_response_time(
            username, instance_id)

        claimed = data.get("response_time_seconds")
        if response_time is None:
            # Not served by this process -- a restart between serve and
            # save. It used to fail open in silence; an unmeasurable check
            # is not a passed one, so it says so.
            logger.warning(
                "No server-side serve time for %s on %s, so "
                "min_response_time cannot be checked for this answer.",
                username, instance_id)
        elif claimed is not None:
            try:
                claimed_seconds = float(claimed)
            except (TypeError, ValueError):
                claimed_seconds = None
            # A large gap is not proof of anything, but it is the only
            # signal that the two clocks disagree, and it costs a
            # comparison.
            if (claimed_seconds is not None
                    and abs(claimed_seconds - response_time) > 30):
                logger.warning(
                    "%s reported %.1fs on %s; the server measured %.1fs. "
                    "The server measurement is what min_response_time "
                    "uses.", username, claimed_seconds, instance_id,
                    response_time)

        # Check if this is an attention check. A timed trial that ran out
        # (trial_timing) carries no answer to grade: it is neither a pass
        # nor a failure, and stays visible as a timeout in trials.csv.
        from potato.trial_timing import excuses_required_answer as _timed_out
        _trial_rec = (getattr(user_state, "instance_id_to_trial", None) or {}).get(str(instance_id))
        if _timed_out(_trial_rec):
            attention_result = None
        else:
            attention_result = qc_manager.validate_attention_response(
                username, instance_id, all_annotations, response_time
            )

        if attention_result is not None:
            qc_result = {"type": "attention_check", **attention_result}

            # Handle blocking
            if attention_result.get("blocked"):
                logger.warning(f"User {username} blocked by attention check")
                reclaimed = _reclaim_blocked_user_assignments(
                    username,
                    user_state,
                    current_instance_id=instance_id,
                )

                if attention_result.get("newly_blocked", True):
                    _emit_attention_block_webhook(username, instance_id,
                                                  attention_result.get("message"))

                return jsonify({
                    "status": "blocked",
                    "message": attention_result.get("message", "You have been blocked."),
                    "qc_result": qc_result,
                    "reclaimed_assignments": reclaimed,
                })
        else:
            # Check if this is a gold standard
            gold_result = qc_manager.validate_gold_response(
                username, instance_id, all_annotations
            )

            if gold_result is not None:
                qc_result = {"type": "gold_standard", **gold_result}

                # gold_standards.accuracy.on_below_threshold: block
                if gold_result.get("blocked"):
                    reclaimed = _reclaim_blocked_user_assignments(
                        username, user_state, current_instance_id=instance_id)
                    if gold_result.get("newly_blocked", True):
                        _emit_gold_accuracy_block_webhook(
                            username, instance_id, qc_manager,
                            gold_result.get("message"))
                    return jsonify({
                        "status": "blocked",
                        "message": gold_result.get("message", "You have been blocked."),
                        "qc_result": qc_result,
                        "reclaimed_assignments": reclaimed,
                    })

        # Record regular item for attention check frequency tracking.
        # An auto-promoted item is served as ordinary work, so it counts
        # here; only the configured pool is injected and must not.
        if (not qc_manager.is_attention_check(instance_id)
                and not qc_manager.is_configured_gold_standard(instance_id)):
            qc_manager.record_regular_item(username, instance_id)

            # Track for gold standard auto-promotion
            promotion_result = qc_manager.record_item_annotation(
                instance_id, username, all_annotations,
                origin=getattr(user_state, "origin", None),
            )
            if promotion_result and promotion_result.get("promoted"):
                logger.info(f"Item {instance_id} auto-promoted to gold standard")

    # Calculate processing time
    processing_time_ms = int((time.time() - start_time) * 1000)

    # Update the last action's processing time
    if user_state.annotation_history:
        user_state.annotation_history[-1].server_processing_time_ms = processing_time_ms

    # Both sides of the record, the save, and the labeling engine.
    from potato.annotation_commit import finish_annotation_write
    finish_annotation_write(user_state, instance_id, username)
    logger.debug(f"User state saved for {username}")

    # Emit webhook events for annotation save
    from potato.webhooks import get_webhook_emitter
    from potato.webhooks.events import (
        ANNOTATION_CREATED, ANNOTATION_UPDATED,
        ITEM_FULLY_ANNOTATED,
        build_annotation_payload, build_item_fully_annotated_payload,
    )
    _wh = get_webhook_emitter()
    if _wh:
        _evt = ANNOTATION_UPDATED if _had_prior_annotation else ANNOTATION_CREATED
        _labels, _spans = _webhook_annotation_body(username, instance_id)
        _wh.emit(
            _evt,
            build_annotation_payload(
                event_type=_evt,
                user_id=username,
                instance_id=instance_id,
                annotations=_labels,
                spans=_spans,
            ),
        )

        # Check if item is now fully annotated. Use the canonical resolver
        # for num_annotators_per_item (int or dict.default form); the prior
        # code read annotation_task_name (a string) and always fell back to
        # 3, ignoring the configured annotator count. F-031.
        ism = get_item_state_manager()
        annotators = ism.get_annotators_for_item(instance_id)
        try:
            from potato.server_utils.config_module import resolve_num_annotators_per_item
            num_annotators = resolve_num_annotators_per_item(config)
        except Exception:
            num_annotators = config.get("num_annotators_per_item", 3)
        if not isinstance(num_annotators, int) or num_annotators < 1:
            num_annotators = 3
        if len(annotators) >= num_annotators:
            _wh.emit(
                ITEM_FULLY_ANNOTATED,
                build_item_fully_annotated_payload(
                    instance_id=instance_id,
                    annotator_count=len(annotators),
                    required_count=num_annotators,
                ),
            )

        # task.completed: once, when this save leaves the annotator with
        # nothing left to do, by the rule the done page uses. It compared
        # against the items assigned so far, and items are handed out a few
        # at a time on navigation, so under most strategies it fired on
        # every save from the third item on. A later top-up (new items)
        # re-arms it.
        try:
            from potato.webhooks.events import TASK_COMPLETED, build_task_completed_payload
            from potato.quality_control import count_dataset_items
            finished = (not user_state.has_remaining_assignments()
                        and _first_item_owing_required(user_state) is None)
            if finished and not getattr(user_state, "_task_completed_sent", False):
                _wh.emit(TASK_COMPLETED, build_task_completed_payload(
                    user_id=username,
                    # Dataset items, as the per-user limit counts them:
                    # attention checks and gold items are not counted.
                    total_annotations=count_dataset_items(
                        user_state.get_annotated_instance_ids())))
                user_state._task_completed_sent = True
            elif not finished:
                user_state._task_completed_sent = False
        except Exception as _e:
            logger.debug(f"task.completed webhook check skipped: {_e}")

    # Trigger MACE competence estimation check
    from potato.mace_manager import get_mace_manager
    mace_mgr = get_mace_manager()
    if mace_mgr and mace_mgr.mace_config.enabled:
        total = mace_mgr.count_total_annotations()
        mace_mgr.check_and_run(total)

    # Trigger active-learning retraining check. When enough new annotations
    # have accumulated, this queues a background train + reorder of the
    # unlabeled pool; never allowed to break the save. Match the startup
    # gate so a disabled feature does not import sklearn on the first save.
    if config.get('active_learning', {}).get('enabled', False):
        try:
            from potato.active_learning_manager import get_active_learning_manager
            al_mgr = get_active_learning_manager()
            if al_mgr and al_mgr.config.enabled:
                al_mgr.check_and_trigger_training()
        except Exception as e:
            logger.debug("Active learning trigger skipped: %s", e)

    # Same trigger point for the model-training subsystem's auto-retrain.
    # Kept separate from active learning on purpose: one answers "what
    # should this annotator see next", the other "what model do we have".
    # Never allowed to break the save, and cheap enough for the request
    # thread — the debounce check is a counter comparison, and the run
    # itself happens in a subprocess.
    try:
        from potato.training.manager import get_training_manager
        training_mgr = get_training_manager()
        if training_mgr is not None:
            training_mgr.maybe_auto_retrain()
    except Exception as e:
        logger.debug("Auto-retrain check skipped: %s", e)

    # Stamp this annotation with the codebook revision in effect so
    # an instance labeled before later code additions can be softly
    # flagged for review. No-op unless the project uses a codebook;
    # never allowed to break the save.
    try:
        if not is_phase_page_update:
            from potato.codebook.api import codebook_enabled
            if codebook_enabled(config):
                from potato.codebook import record_annotation
                record_annotation(
                    config.get("task_dir", "."),
                    config.get("annotation_task_name") or "default",
                    instance_id, username)
    except Exception as e:
        logger.warning(f"Codebook provenance stamp skipped: {e}")

    # Link the saved codes to their code ids. Merge, split and the
    # review restamp all read these links; with nothing writing them, a
    # merge re-pointed no codings. Never allowed to break the save.
    try:
        if not is_phase_page_update:
            from potato.codebook.saved_labels import sync_saved_annotation
            sync_saved_annotation(config, user_state, instance_id, username)
    except Exception as e:
        logger.warning(f"Codebook link sync skipped: {e}")

    # Get performance metrics for response
    performance_metrics = user_state.get_performance_metrics()

    response_data = {
        "status": "success",
        "processing_time_ms": processing_time_ms,
        "performance_metrics": performance_metrics
    }

    # Quality control reaches the page only when the page shows something:
    # a warning, or gold feedback in a study that turned feedback on. Every
    # attention-check save used to return its type and a pass/fail verdict,
    # and silent gold said `silent: true`, so a worker could find every
    # check in devtools and retry an answer until it passed.
    visible_qc = _visible_qc_result(qc_result)
    if visible_qc:
        response_data["qc_result"] = visible_qc
        if visible_qc.get("warning"):
            response_data["warning"] = True
            response_data["warning_message"] = visible_qc.get("message")

    return jsonify(response_data)


def _visible_qc_result(qc_result):
    """The part of a quality-control result the annotation page acts on.

    ``None`` unless there is something to show: a warning (with its
    message), or a gold-standard grade in a study with feedback on. The
    item's type is kept only for gold feedback, which the page renders.
    """
    if not qc_result:
        return None
    if qc_result.get("warning"):
        return {"warning": True, "message": qc_result.get("message")}
    if qc_result.get("type") == "gold_standard" and not qc_result.get("silent") \
            and ("correct" in qc_result or "gold_label" in qc_result):
        return qc_result
    return None


# A feature that owns some writes (a live collaborative session) installs
# ``interceptor(username, payload) -> response or None`` here. None means
# "not mine": the save goes through as an ordinary one.
_update_instance_interceptor = None


def set_update_instance_interceptor(interceptor):
    """Install (or, with None, remove) the /updateinstance interceptor."""
    global _update_instance_interceptor
    _update_instance_interceptor = interceptor

@app.route("/poststudy", methods=["GET", "POST"])
def poststudy():
    """
    Handle the poststudy phase of the annotation process.

    Returns:
        flask.Response: Rendered template or redirect
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)

    # Check that the user is in the poststudy phase
    if user_state.get_phase() != UserPhase.POSTSTUDY:
        # If not in the poststudy phase, redirect
        return home()

    # If the user is returning information from the page
    if request.method == 'POST':
        logger.debug("POSTSTUDY: POST, fields: %s", sorted(request.form.keys()))

        # Advance the state and move to the appropriate next phase
        refused = _refuse_unmet_phase_page(username, user_state)
        if refused is not None:
            return refused
        usm = get_user_state_manager()
        usm.advance_phase(session['username'])

        # Redirect to force a clean GET request (fixes POST leakage, issue #124)
        return redirect(url_for("home"))

    # Show the current poststudy page
    else:
        logger.debug("GET <-- POSTSTUDY")
        return get_current_page_html(config, username)

def _engine_assigns() -> bool:
    """Whether the labeling engine is serving this study's annotators."""
    from potato.labeling_engine.integration.hooks import get_engine
    strategy = config.get("assignment_strategy")
    if isinstance(strategy, dict):
        strategy = strategy.get("name")
    return str(strategy or "").lower() == "engine" and get_engine() is not None


def _engine_no_work_page(username, user_state):
    """The engine has nothing for this person now; it may later.

    Under the engine an annotator who has caught up is not finished: the
    planner opens new requests as items arrive, as contracts need more
    labels, or as audits come due. Advancing them to the completion page made
    that permanent -- a returning annotator saw "Thank You!" while 31 open
    requests waited for someone. They stay in the annotation phase, and a
    reload serves whatever has been opened since.

    Unless nothing more will come for them (``finished_for_user``): their
    per-annotator cap is reached, the human-label budget is spent, or every
    item has its final label. Then the annotation phase ends as usual.
    """
    from potato.labeling_engine.integration.hooks import finished_for_user
    done = finished_for_user(user_state)
    if done is not None:
        # Nothing more will come for this person: the normal end of the
        # annotation phase (post-study, then the thank-you page or a crowd
        # completion code), not a page telling them to come back forever.
        logger.info("Labeling engine: %s is finished (%s)", username, done)
        get_user_state_manager().advance_phase(username)
        return redirect(url_for("home"))
    reason, headline, explanation, advice = _diagnose_no_work(username, user_state)
    return render_template(
        "no_work_available.html",
        annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
        no_work_reason=reason,
        no_work_headline=headline,
        no_work_explanation=explanation,
    )


def _held_items_wait_page(username, user_state):
    """The no-work page for someone who would otherwise be finished while
    items they could take are held by others under assignment_hold_minutes.

    Moving unreached items out of an active annotator's queue meant that,
    once they saved the item on screen, they had nothing left and were
    advanced to done, the one person still working, with room for more.
    When the holds lapse nobody was left to take the items. Returns None when
    the setting is off or the user is finished.
    """
    ism = get_item_state_manager()
    if not getattr(ism, "hold_seconds", None):
        return None
    cap = _configured_annotator_cap()
    if not isinstance(cap, int) or cap < 0:
        return None
    quota = getattr(user_state, "max_assignments", -1)
    if quota is not None and quota >= 0:
        from potato.quality_control import count_dataset_items
        if count_dataset_items(user_state.get_annotated_instance_ids()) >= quota:
            return None
    try:
        pending = [iid for iid in ism.get_instance_ids()
                   if len(ism.instance_annotators.get(iid, ())) < cap
                   and not user_state.has_annotated(iid)
                   and ism.instance_assignees.get(iid, set()) - {username}]
    except Exception:
        logger.debug("held-items check failed", exc_info=True)
        return None
    if not pending:
        return None
    reason, headline, explanation, advice = _diagnose_no_work(username, user_state)
    logger.info("%s is waiting on %d held item(s): %s", username, len(pending), advice)
    return render_template(
        "no_work_available.html",
        annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
        no_work_reason=reason, no_work_headline=headline,
        no_work_explanation=explanation)


def _diagnose_no_work(username, user_state):
    """Why did assignment return nothing for this user?

    Returns ``(reason, headline, explanation, admin_advice)`` -- the last
    of which goes in the log, and the other three on the page.

    The page used to state one cause unconditionally, and by the time
    three unrelated causes had been driven to it (a used-up study, an
    annotator outside every batch group, and a study where nobody is
    qualified for any category) it named the first one every time. On
    the latter two that is not merely unhelpful: the items are
    unannotated and unsaturated, so "every item already has as many
    annotators as it needs" is false, and the advice it gives -- add
    data, raise the cap -- cannot help.

    Checks run most-specific-first. Saturation is last because it is the
    answer that is true when nothing more specific is.
    """
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()

    if _engine_assigns():
        return (
            "engine_waiting",
            "Nothing to label right now",
            "There is nothing for you to label at the moment. More items will be "
            "ready soon, so check back later.",
            "The labeling engine has no open request this annotator can take. "
            "`potato label status` shows what the contracts are waiting for.",
        )

    total_items = 0
    try:
        total_items = len(ism.get_instance_ids())
    except Exception:
        logger.debug("no-work diagnosis: item count unavailable", exc_info=True)

    if total_items == 0:
        return (
            "no_data",
            "This study has no items yet",
            "There is nothing to annotate because no data has been "
            "loaded. This is not about your account.",
            "the study has no data loaded — check data_files, or the "
            "watched directory if this study ingests data live",
        )

    quota = getattr(user_state, "max_assignments", -1)
    if quota == 0:
        return (
            "zero_quota",
            "Your account is set to zero items",
            "This study gives your account a quota of zero items, so "
            "nothing was assigned to you. Nothing has been recorded "
            "against your account.",
            f"{username} resolves to a per-annotator quota of 0 — check "
            "per_annotator_quota (by_user, by_user_role, default) and "
            "max_annotations_per_user",
        )

    strategy = str(getattr(ism, "assignment_strategy", "") or "")
    strategy = strategy.rsplit(".", 1)[-1].lower()

    if "batch" in strategy:
        try:
            group = ism.get_group_name_for_user(username)
        except Exception:
            group = None
            logger.debug("no-work diagnosis: group lookup failed",
                         exc_info=True)
        if not group:
            return (
                "no_batch_group",
                "You are not in an annotator group for this study",
                "This study hands each item to a named group of "
                "annotators, and your account is not in any of them, so "
                "nothing was assigned to you. Nothing has been recorded "
                "against your account.",
                f"{username} is in no batch_assignment group — add them to "
                "a group's `annotators` list (adding data or raising "
                "num_annotators_per_item will not help)",
            )

    if "category" in strategy and not getattr(
            ism, "dynamic_expertise_enabled", False):
        qualified = set()
        try:
            qualified = set(user_state.get_qualified_categories() or ())
        except Exception:
            logger.debug("no-work diagnosis: qualification lookup failed",
                         exc_info=True)
        if not qualified:
            return (
                "no_qualified_category",
                "You are not qualified for any category yet",
                "This study serves each annotator only the categories "
                "they have qualified for, and you have not qualified for "
                "any, so nothing was assigned to you. Nothing has been "
                "recorded against your account.",
                f"{username} has no qualified categories — static "
                "category_based assignment grants these only by passing a "
                "training phase on categorized questions. Add training, or "
                "set category_assignment.dynamic.enabled: true",
            )

    hold_seconds = getattr(ism, "hold_seconds", None)
    if hold_seconds:
        try:
            cap = _configured_annotator_cap()
            open_items = [iid for iid in ism.get_instance_ids()
                          if not isinstance(cap, int) or cap < 0
                          or len(ism.instance_annotators.get(iid, ())) < cap]
        except Exception:
            open_items = []
            logger.debug("no-work diagnosis: hold check failed", exc_info=True)
        if open_items:
            minutes = f"{hold_seconds / 60:g}"
            return (
                "held",
                "Every item is taken right now",
                "Each remaining item is with another annotator who is working "
                "on it. An item comes back if they stop working for "
                f"{minutes} minutes, so try again later.",
                f"{len(open_items)} item(s) still need annotations but are held "
                f"by annotators active within assignment_hold_minutes={minutes} "
                "— wait, add annotators later, or lower the setting",
            )

    return (
        "saturated",
        "There is no work left for you",
        "Every item in this study already has as many annotators as it "
        "needs, so nothing could be assigned to you. You have not "
        "annotated anything, and nothing has been recorded against your "
        "account.",
        f"every item is at num_annotators_per_item="
        f"{_configured_annotator_cap()} — raise it or add more data",
    )


def _configured_annotator_cap():
    """The per-item annotator cap this study is running with, for the log.

    Resolution lives in config_module (int form, dict `default`, the legacy
    `max_annotations_per_item`, then unlimited); reading one spelling here
    would have printed a number the server is not using.
    """
    try:
        from potato.server_utils.config_module import resolve_num_annotators_per_item
        cap = resolve_num_annotators_per_item(config)
    except Exception:
        return "unknown"
    return "unlimited" if cap < 0 else cap


def _finish_training(username, user_state, training_state, passing_criteria,
                     training_config, total_questions, explanation=""):
    """Decide the outcome once the last training question has been answered.

    One decision for every way of reaching the end. The path through a
    correct last answer used to skip `min_correct`, so with three questions
    and `min_correct: 3`, wrong-right-right passed while right-right-wrong
    did not.
    """
    count_retries = TrainingState.counts_retries(config)
    correct = training_state.get_scored_correct_count(count_retries)
    min_correct = passing_criteria.get('min_correct', total_questions)
    require_all = passing_criteria.get('require_all_correct', False)
    if correct >= min_correct and (not require_all or correct >= total_questions):
        training_state.set_passed(True)
        logger.info(f'User {username} completed training with {correct} correct')
        cat_config = config.get('category_assignment', {})
        if cat_config.get('enabled', False):
            qual_config = cat_config.get('qualification', {})
            qualified = user_state.calculate_and_set_qualifications(
                qual_config.get('threshold', 0.7), qual_config.get('min_questions', 1))
            if qualified:
                logger.info(f'User {username} qualified for categories: {qualified}')
        get_user_state_manager().advance_phase(username)
        return redirect(url_for("home"))

    max_attempts = passing_criteria.get('max_attempts')
    attempts_left = not max_attempts or training_state.rounds_started < max_attempts
    if training_config.get('failure_action') == 'repeat_training' and attempts_left:
        _restart_training(user_state, training_state)
        training_state.set_feedback(
            True, "You did not answer enough questions correctly"
            + ("" if count_retries else " on the first try")
            + ". The training starts again.", False, "warning")
        return redirect(url_for("home"))

    training_state.set_failed(True)
    user_state.set_current_phase_and_page((UserPhase.DONE, None))
    first_try = "" if count_retries else " on the first try"
    message = (f"You did not answer all training questions correctly{first_try}."
               if require_all
               else f"You did not answer enough training questions correctly{first_try}.")
    return render_template("training_failed.html",
                           message=message,
                           correct_count=correct,
                           total_questions=total_questions,
                           min_correct=min_correct,
                           annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
                           explanation=explanation,
                           username=username)


def _training_is_lost(training_state, passing_criteria, training_config,
                      total_questions, count_retries):
    """Whether the annotator can no longer pass and nothing follows but failing.

    With only first attempts counted, one early mistake can settle the result,
    and asking the rest of the questions only spends a paid worker's time. A
    round that will be repeated is played to the end, so a retaking annotator
    sees every question and its explanation before starting again.
    """
    unanswered = max(0, total_questions - len(training_state.completed_questions))
    reachable = training_state.get_scored_correct_count(count_retries) + unanswered
    needed = (total_questions if passing_criteria.get('require_all_correct', False)
              else passing_criteria.get('min_correct', total_questions))
    if reachable >= needed:
        return False
    max_attempts = passing_criteria.get('max_attempts')
    attempts_left = not max_attempts or training_state.rounds_started < max_attempts
    return not (training_config.get('failure_action') == 'repeat_training' and attempts_left)


def _restart_training(user_state, training_state):
    """Send an annotator back to the first training question.

    Clears answers, correct counts, category scores and the fail flag. Mistake
    counts carry over: `max_mistakes` ends the task whatever `failure_action`
    says, and resetting it each round meant a retaking annotator could never
    reach it.
    """
    training_state.completed_questions = {}
    training_state.total_correct = 0
    training_state.total_attempts = 0
    training_state.rounds_started += 1
    training_state.category_scores = {}
    training_state.passed = False
    training_state.failed = False
    training_state.set_current_question_index(0)
    user_state.clear_phase_page_annotations()


def _reopen_if_items_arrived(user_state) -> bool:
    """Back to annotating for a finished annotator who can be given an item.

    The top-up in /annotate only runs in the annotation phase, which someone
    who finished has left, so items added later never reached them. The item
    is assigned before the phase changes, because only the assignment knows
    whether there is one: has_remaining_assignments() does not see a pause or
    an exclusion, and counts an item someone took and left as gone.
    """
    from potato.quality_control import count_dataset_items
    from potato.rework import reopen
    from potato.server_utils.item_access import excluded
    answered = user_state.get_annotated_instance_ids()
    limit = user_state.get_max_assignments()
    if excluded(user_state) or 0 <= limit <= count_dataset_items(answered):
        return False
    ism = get_item_state_manager()
    # An earlier version's restart could empty the queue. Without its answered
    # items, assignment would give those out again.
    lost = answered - set(user_state.get_assigned_instance_ids())
    if lost:
        for iid in ism.get_instance_ids():
            if iid in lost:
                user_state.assign_instance(ism.get_item(iid))
    ism.assign_instances_to_user(user_state)
    waiting = next((iid for iid in user_state.instance_id_ordering
                    if ism.has_item(iid) and iid not in answered), None)
    return waiting is not None and reopen(user_state, waiting)


@app.route("/done", methods=["GET", "POST"])
def done():
    """
    Handle the done phase of the annotation process.

    This route displays the completion page with:
    - A thank you message
    - The completion code (if configured)
    - A redirect link to Prolific (if configured)

    An annotator who can be given an item added since they finished goes back
    to annotating instead, unless they have handed in their work.

    Returns:
        flask.Response: Rendered template or redirect
    """
    if 'username' not in session:
        return home()

    username = session['username']
    user_state = get_user_state(username)

    # Check that the user is in the done phase
    if user_state.get_phase() != UserPhase.DONE:
        # If not in the done phase, redirect
        return home()

    # Someone removed by the training gate is in DONE, and DONE rendered as
    # success: "You have completed the annotation task and your responses are
    # saved." They completed nothing -- they failed qualification and never saw
    # a real item. For a paid annotator that is the difference between "you did
    # not qualify" and "you finished, expect payment", and the page below hands
    # out a completion code and fires the crowd provider's completion.
    #
    # The right page already exists. The training route renders it, but the
    # client POSTs to /annotate and then calls window.location.reload(), so the
    # rendered body is discarded and the reload lands here. Deciding it from
    # the persisted state rather than from a response body is what makes it
    # actually reach the annotator.
    login_config = config.get('login', {})
    login_type = login_config.get('type', 'standard')

    from potato.crowdsourcing import CompletionOutcome, ParticipantIdentity, get_crowd_provider
    provider = get_crowd_provider()
    if provider is None and login_type in ['url_direct', 'prolific']:
        from potato.crowdsourcing import init_crowd_provider
        provider = init_crowd_provider(config)

    training_state = user_state.get_training_state()
    training_failed = training_state is not None and training_state.is_failed()

    # A participant an `exit_when` screened out did not complete the study
    # either. Same handling as failing training: the platform's screen-out
    # code with a provider, the author's message without one.
    from potato.server_utils.phase_flow import screened_out as _screened_out
    screen_out = _screened_out(user_state)

    # Outside a crowd platform there is no code to hand out, so a blocked
    # user is told why the task ended rather than shown the completion page.
    if provider is None and _qc_blocked(username):
        from potato.quality_control import get_quality_control_manager as _qc_manager
        return render_template(
            "error.html",
            title="Your part of this study has ended",
            message=_qc_manager().block_message(username),
            url_prefix=request.script_root), 403

    if screen_out and provider is None:
        try:
            get_user_state_manager().save_user_state(user_state)
        except Exception as e:
            logger.warning(f"Could not flush user state before screen-out page: {e}")
        return render_template(
            "screened_out.html",
            message=(screen_out.get("message")
                     or "You are not eligible for this study. Thank you for your time."),
            annotation_task_name=config.get("annotation_task_name",
                                            "Annotation Platform"))

    if training_failed and provider is None:
        logger.info(
            "%s reached DONE by failing training; showing the qualification "
            "page rather than the completion page.", username)
        return render_template(
            "training_failed.html",
            message=("You did not pass the qualification questions, so the "
                     "task did not start."),
            total_mistakes=training_state.get_total_mistakes(),
            max_mistakes=training_state.max_mistakes,
            annotation_task_name=config.get("annotation_task_name",
                                            "Annotation Platform"),
            username=username)

    # Get completion code from config
    completion_code = config.get("completion_code", "")

    # Legacy template variables are still passed alongside `action` so that
    # customized done.html templates keep working for one release.
    action = None
    prolific_redirect_url = None
    mturk_submit_url = None
    mturk_assignment_id = None
    auto_redirect = config.get('auto_redirect_on_completion', False)
    auto_redirect_delay = config.get('auto_redirect_delay', 5000)  # milliseconds

    # Flush the user's state to disk BEFORE rendering any completion action:
    # an auto-redirect must never race the final save. For every study, not
    # only crowd ones: nothing else saves the move to DONE, so after a restart
    # a finished annotator was back in the annotation phase, and the events
    # their last page sent on its way out were gone.
    try:
        get_user_state_manager().save_user_state(user_state)
    except Exception as e:
        logger.warning(f"Could not flush user state before completion: {e}")

    if provider is not None:
        extra = dict(session.get('crowd_extra') or {})
        if session.get('mturk_assignment_id'):
            extra.setdefault('assignmentId', session['mturk_assignment_id'])
        if session.get('mturk_submit_to'):
            extra.setdefault('turkSubmitTo', session['mturk_submit_to'])
        identity = ParticipantIdentity(
            worker_id=username,
            session_id=session.get('crowd_session_id') or session.get('prolific_session_id'),
            study_id=session.get('crowd_study_id') or session.get('prolific_study_id'),
            extra=extra,
        )

        # Participants blocked by attention checks get the provider's
        # failure/screen-out completion code instead of the success code
        # Failing the training gate is a screen-out: the platform's
        # screen-out code, never the success code.
        outcome = (CompletionOutcome.SCREENED_OUT if (training_failed or screen_out)
                   else CompletionOutcome.COMPLETED)
        try:
            from potato.quality_control import get_quality_control_manager
            qc_manager = get_quality_control_manager()
            if qc_manager is not None and qc_manager.is_user_blocked(username):
                outcome = CompletionOutcome.FAILED_CHECKS
        except Exception:
            # Left at COMPLETED: a screen-out code given because of a bug costs
            # a good worker their pay, while a wrong success code is still
            # caught in the platform's review. Logged as an error so it is.
            logger.error("Could not evaluate quality-control block state for %s; "
                         "serving the success code. Review this submission.",
                         username, exc_info=True)

        try:
            provider.on_completion(identity, outcome)
        except Exception as e:
            logger.warning(f"Crowd provider completion callback failed: {e}")

        action = provider.completion_action(identity, outcome)
        completion_code = action.code or completion_code
        if action.kind == 'redirect':
            prolific_redirect_url = action.redirect_url
            auto_redirect = action.auto_redirect
            auto_redirect_delay = action.auto_redirect_delay
        elif action.kind == 'post_form':
            mturk_submit_url = action.form_action
            mturk_assignment_id = action.form_fields.get('assignmentId')

    # Someone this page gives a code, sends back to a platform to be paid, or
    # who was credited there, has handed in their work and stays finished.
    # Read from what the page is about to show, so it also holds for workers
    # who finished before a restart or an upgrade.
    crowd_metadata = getattr(user_state, "crowd_metadata", None) or {}
    handed_in = (completion_code
                 or (action is not None and action.kind != "none")
                 or crowd_metadata.get("sona_credit_granted")
                 or crowd_metadata.get("clickworker_postback_sent"))
    if not handed_in and _reopen_if_items_arrived(user_state):
        logger.info("Items were added: %s goes back to annotating", username)
        try:
            get_user_state_manager().save_user_state(user_state)
        except Exception as e:
            logger.warning(f"Could not save the return to annotating: {e}")
        return redirect(url_for("annotate"))

    # A participant who did not finish (screened out, or failed training) is
    # told so with the platform's code: done.html said "You have completed the
    # annotation task" to them too, and the exit_when message went unshown.
    ended_early = None
    if provider is not None and screen_out:
        ended_early = (screen_out.get("message")
                       or ui_text("done_not_eligible"))
    elif provider is not None and training_failed:
        ended_early = ui_text("done_training_failed")

    # Show the completion page
    return render_template("done.html",
                          title=config.get("annotation_task_name", "Annotation Platform"),
                          # Explicit, so the page is never without its strings.
                          ui_lang=resolve_ui_language(config.get("ui_language"), UI_LANG_DEFAULTS),
                          ended_early=ended_early,
                          action=action,
                          completion_code=completion_code,
                          prolific_redirect_url=prolific_redirect_url,
                          mturk_submit_url=mturk_submit_url,
                          mturk_assignment_id=mturk_assignment_id,
                          auto_redirect=auto_redirect,
                          auto_redirect_delay=auto_redirect_delay)

def _annotator_dashboard_config():
    """Return the normalized annotator_dashboard config block.

    Disabled (returns enabled=False) unless explicitly turned on. Accepts a
    bare ``annotator_dashboard: true`` shorthand as well as a dict.
    """
    raw = config.get("annotator_dashboard", False)
    if raw is True:
        raw = {"enabled": True}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "show_project_progress": bool(raw.get("show_project_progress", True)),
        "show_personal_progress": bool(raw.get("show_personal_progress", True)),
        "show_active_annotators": bool(raw.get("show_active_annotators", False)),
    }


@app.route("/progress", methods=["GET"])
def annotator_progress():
    """
    Read-only, opt-in progress dashboard for annotators.

    Shows ONLY project-level aggregate progress and the requesting annotator's
    own stats. Never exposes other annotators' identities, admin actions, or
    configuration. Disabled by default (see annotator_dashboard config).
    """
    dash = _annotator_dashboard_config()
    if not dash["enabled"]:
        # Feature off: behave as if the route does not exist.
        return home()

    if 'username' not in session:
        return home()

    return render_template(
        "annotator_dashboard.html",
        title=config.get("annotation_task_name", "Annotation Platform"),
        annotation_task_name=config.get("annotation_task_name", "Annotation Platform"),
        dashboard_config=dash,
    )


@app.route("/progress/api/summary", methods=["GET"])
def annotator_progress_summary():
    """JSON progress numbers for the annotator dashboard (read-only)."""
    dash = _annotator_dashboard_config()
    if not dash["enabled"]:
        return jsonify({"error": "Not found"}), 404

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']

    from potato.server_utils.progress_stats import (
        compute_project_progress,
        compute_personal_progress,
    )

    result = {}

    if dash["show_project_progress"]:
        project = compute_project_progress()
        project_out = {
            "total_items": project["total_items"],
            "items_with_annotations": project["items_with_annotations"],
            "completion_percentage": project["completion_percentage"],
            "total_annotations": project["total_annotations"],
        }
        # active annotators is a COUNT only and separately gated
        if dash["show_active_annotators"]:
            project_out["active_annotators"] = project["active_annotators"]
        result["project"] = project_out

    if dash["show_personal_progress"]:
        # Only ever the requesting user's own data.
        result["personal"] = compute_personal_progress(username)

    return jsonify(result)


@app.route("/admin", methods=["GET"])
def admin():
    """
    Serve the admin dashboard page.

    This route serves the main admin dashboard interface with API key authentication.
    The dashboard provides comprehensive system monitoring and management capabilities.

    Returns:
        flask.Response: Rendered admin dashboard template or login form
    """
    # Check if admin API key is provided in session or headers
    from potato.server_utils.admin_key import remember_admin_key, session_admin_key
    api_key = request.headers.get('X-API-Key') or session_admin_key(session, config)

    from potato.server_utils import sign_in_throttle as _throttle
    _presented = request.headers.get('X-API-Key')
    if _presented and _throttle.wait_seconds(request.remote_addr or "", "__admin_key__"):
        return jsonify({"error": "Too many wrong admin keys. Try again in a few minutes."}), 429
    if not validate_admin_api_key(api_key):
        if _presented:
            _throttle.note_failure(request.remote_addr or "", "__admin_key__")
        # Show API key entry form
        from potato.server_utils.admin_key import admin_api_key_source
        # A key that was presented and refused gets a 403. The key form
        # submits by fetch() and checks response.ok, and the 200 this used to
        # return sent a wrong key straight back to the empty form with no
        # message: the "not recognized" branch could never run.
        status = 403 if request.headers.get('X-API-Key') else 200
        return render_template("admin_login.html",
                             title=config.get("annotation_task_name", "Admin Dashboard"),
                             key_source=admin_api_key_source(config)), status

    # Remember that the key was presented: a marker, never the key itself
    # (the cookie is readable by whoever holds it). Only when a key was
    # given, not when debug or an RBAC role let the request in.
    if api_key:
        remember_admin_key(session, api_key)

    # Check if embedding visualization is available
    # Read the manager only if the module is already loaded. Importing it
    # pulls in umap at module level -- 12 s on the first dashboard load of a
    # project that never enabled the feature, long enough that the key
    # form's sign-in looked like it had silently failed. A project that did
    # enable it imported the module at startup to build the manager.
    import sys as _sys
    _viz_module = _sys.modules.get("potato.embedding_visualization")
    viz_manager = _viz_module.get_embedding_viz_manager() if _viz_module else None
    embedding_viz_enabled = viz_manager is not None and viz_manager.enabled

    # Get basic context for the dashboard
    context = {
        "annotation_task_name": config.get("annotation_task_name", "Annotation Platform"),
        "debug_mode": config.get("debug", False),
        # Only echoed back to a caller who already presented the correct key,
        # which tells them nothing new. Under the debug bypass or an RBAC role
        # the caller never supplied it, and emitting it there put the real key
        # in HTML for anyone who could load this page -- in debug mode, anyone
        # at all. The dashboard's XHRs work without it: validate_admin_api_key
        # falls through to the debug and RBAC checks, which use the session.
        "admin_api_key": (get_admin_api_key() or "") if _caller_presented_admin_key() else "",
        "mace_enabled": config.get("mace", {}).get("enabled", False),
        "ai_influence_enabled": _ai_holdout_fraction() > 0,
        "assist_arms_enabled": _assist_experiment_enabled(),
        "reference_monitor_enabled": _reference_monitor_enabled(),
        "bws_enabled": bool(config.get("bws_config")) or any(
            isinstance(s, dict) and s.get("annotation_type") == "bws" and s.get("options_field")
            for s in config.get("annotation_schemes", [])),
        "embedding_viz_enabled": embedding_viz_enabled,
        "datasets_enabled": config.get("datasets", {}).get("enabled", False),
        "judge_calibration_enabled": config.get("judge_calibration", {}).get("enabled", False),
        "triage_enabled": config.get("triage", {}).get("enabled", False),
        "automation_enabled": config.get("automation", {}).get("enabled", False),
        "curation_enabled": config.get("curation", {}).get("enabled", False),
        "arena_enabled": config.get("arena", {}).get("enabled", False),
        # Publishing is always available to admins (no per-project config needed).
        "publish_enabled": True,
    }
    context["analysis_links"] = _admin_analysis_links()
    context["adjudication_enabled"] = bool((config.get("adjudication") or {}).get("enabled"))
    # agreement_metrics.refresh_interval: the Overview tab's Agreement panel
    # reloads itself this often (0: it loads once with the page).
    from potato.admin import agreement_refresh_seconds
    context["agreement_refresh_seconds"] = agreement_refresh_seconds(config)
    context.update(_admin_codes_tab_context())

    return render_template("admin.html", **context)


def _admin_codes_tab_context() -> dict:
    """What the admin Codes tab (co-occurrence and crosstab) needs: whether
    the project has codes at all, the schemes to pick from, and attribute
    keys to suggest for the crosstab."""
    schemes = [s for s in (config.get("annotation_schemes") or []) if isinstance(s, dict)]
    code_schemes = [s.get("name") for s in schemes
                    if s.get("name") and (s.get("annotation_type") in ("span", "multiselect")
                                          or s.get("codebook"))]
    qda = bool((config.get("qda_mode") or {}).get("enabled"))
    keys: set = set()
    if code_schemes or qda:
        item_props = config.get("item_properties", {}) or {}
        skip = {item_props.get("id_key", "id"), item_props.get("text_key", "text")}
        try:
            ism = get_item_state_manager()
            for item in list(ism.items())[:200]:
                data = item.get_data() if hasattr(item, "get_data") else {}
                for key, value in (data or {}).items():
                    if key not in skip and isinstance(value, (str, int, float, bool)):
                        keys.add(str(key))
        except Exception:
            pass
        try:
            from potato.cases import service as _cases
            td = config.get("task_dir", ".")
            project = config.get("annotation_task_name") or "default"
            for case in _cases.list_cases(td, project):
                keys.update(_cases.attributes(td, case["id"]).keys())
        except Exception:
            pass
    try:
        from potato.codebook.api import codebook_enabled
        cb_enabled = codebook_enabled(config)
    except Exception:
        cb_enabled = False
    return {
        "codes_tab_enabled": bool(code_schemes) or qda,
        "code_schemes": code_schemes,
        "crosstab_attribute_keys": sorted(keys)[:100],
        "codebook_enabled": cb_enabled,
    }


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    """Forget the admin key this browser session presented.

    The dashboard's Logout button used to GET /admin and reload it, which
    left the key in the session: the admin was shown the dashboard again,
    still signed in. Only the admin key is dropped -- an annotator login in
    the same browser is not this button's business.
    """
    session.pop('admin_api_key', None)
    session.pop('admin_key_marker', None)
    return jsonify({"status": "logged_out"})


def _admin_analysis_links():
    """The researcher pages the dashboard links to, each only when it works.

    These pages existed but nothing linked to them: a researcher had to know
    the URL, and ``/admin/iaa`` then answered with JSON. A link that leads to
    "not enabled" is worse than no link, so each one is gated on the same
    condition its route checks.
    """
    from potato.review_workflow import review_enabled

    schemes = config.get("annotation_schemes") or []
    categorical = any(s.get("annotation_type") in ("radio", "multiselect", "multiple_choice",
                                                  "select", "likert")
                      for s in schemes if isinstance(s, dict))
    links = [{
        "href": "/admin/iaa",
        "label": "Agreement (IAA)",
        "title": "Inter-annotator agreement per schema, over items with 2+ annotators",
    }]
    if (config.get("adjudication") or {}).get("enabled"):
        links.append({"href": "/adjudicate", "label": "Adjudication",
                      "title": "Resolve items where annotators disagreed"})
        links.append({"href": "/admin/rater-accuracy", "label": "Rater accuracy",
                      "title": "Each rater scored against the adjudicated labels"})
    if review_enabled(config):
        links.append({"href": "/admin/review", "label": "Review board",
                      "title": "Second-pass review of submitted annotations"})
    if (config.get("triage") or {}).get("enabled"):
        links.append({"href": "/admin/triage-queue", "label": "Triage queue",
                      "title": "Remaining items ranked by their quality signal"})
    if (config.get("judge_alignment") or {}).get("enabled"):
        links.append({"href": "/admin/judge-alignment", "label": "Judge alignment",
                      "title": "LLM judge versus human labels"})
    pre = config.get("pre_annotation") or {}
    training = config.get("model_training") or {}
    if (isinstance(pre, dict) and pre.get("enabled")) or (isinstance(training, dict)
                                                          and training.get("enabled")):
        links.append({"href": "/admin/model-validation", "label": "Model validation",
                      "title": "A model scored against the annotators, with their agreement "
                               "as the ceiling"})
    if (config.get("labeling_engine") or {}).get("enabled"):
        links.append({"href": "/admin/labeling-engine", "label": "Labeling engine",
                      "title": "Machine labels, the people who check them, and what is certified"})
    if categorical:
        links.append({"href": "/admin/annotation-integrity", "label": "Annotation integrity",
                      "title": "Per-annotator low-effort and LLM-copying signals"})
    return links







@app.route("/test-span-colors")
def test_span_colors():
    """
    Serve a test page for visually verifying span colors.

    The template is a local scratch page -- .gitignore carries
    potato/templates/test_*.html -- so it is absent from an installed release.
    Without this guard the route answers every user with a 500.
    """
    from jinja2 import TemplateNotFound

    try:
        return render_template("test_span_colors.html")
    except TemplateNotFound:
        return ("Span colour test page is not available in this build.", 404)

def normalize_color(color_value):
    """
    Normalize color value to a consistent format for the frontend.
    Accepts: hex (#rrggbb), rgb/rgba, named colors, or tuple format "(r, g, b)".
    Returns a CSS-compatible color string.
    """
    if not color_value:
        return None

    color_str = str(color_value).strip()

    # Already a valid CSS color (hex, rgb, rgba, named)
    if color_str.startswith('#') or color_str.startswith('rgb') or color_str.startswith('hsl'):
        return color_str

    # Tuple format "(r, g, b)" -> rgba
    if color_str.startswith("(") and color_str.endswith(")"):
        try:
            rgb_parts = color_str.strip("()").split(",")
            rgb_parts = [p.strip() for p in rgb_parts]
            if len(rgb_parts) == 3:
                r, g, b = int(rgb_parts[0]), int(rgb_parts[1]), int(rgb_parts[2])
                return f"rgba({r}, {g}, {b}, 0.8)"
            elif len(rgb_parts) == 4:
                r, g, b, a = int(rgb_parts[0]), int(rgb_parts[1]), int(rgb_parts[2]), float(rgb_parts[3])
                return f"rgba({r}, {g}, {b}, {a})"
        except (ValueError, IndexError):
            pass

    # Named color - return as-is
    return color_str


# Default color palette for labels (used when no custom color is specified)
DEFAULT_LABEL_COLORS = [
    'rgba(110, 86, 207, 0.8)',   # Purple (primary)
    'rgba(34, 197, 94, 0.8)',    # Green
    'rgba(239, 68, 68, 0.8)',    # Red
    'rgba(59, 130, 246, 0.8)',   # Blue
    'rgba(245, 158, 11, 0.8)',   # Amber
    'rgba(236, 72, 153, 0.8)',   # Pink
    'rgba(6, 182, 212, 0.8)',    # Cyan
    'rgba(249, 115, 22, 0.8)',   # Orange
    'rgba(139, 92, 246, 0.8)',   # Violet
    'rgba(16, 185, 129, 0.8)',   # Emerald
]

# Named color mappings for common label names
NAMED_LABEL_COLORS = {
    'positive': 'rgba(34, 197, 94, 0.8)',    # Green
    'negative': 'rgba(239, 68, 68, 0.8)',    # Red
    'neutral': 'rgba(156, 163, 175, 0.8)',   # Gray
    'mixed': 'rgba(245, 158, 11, 0.8)',      # Amber
    'happy': 'rgba(34, 197, 94, 0.8)',       # Green
    'sad': 'rgba(59, 130, 246, 0.8)',        # Blue
    'angry': 'rgba(220, 38, 38, 0.8)',       # Dark red
    'fear': 'rgba(139, 92, 246, 0.8)',       # Violet
    'surprise': 'rgba(249, 115, 22, 0.8)',   # Orange
    'disgust': 'rgba(132, 204, 22, 0.8)',    # Lime
    'yes': 'rgba(34, 197, 94, 0.8)',         # Green
    'no': 'rgba(239, 68, 68, 0.8)',          # Red
    'maybe': 'rgba(245, 158, 11, 0.8)',      # Amber
    'true': 'rgba(34, 197, 94, 0.8)',        # Green
    'false': 'rgba(239, 68, 68, 0.8)',       # Red
    'high': 'rgba(239, 68, 68, 0.8)',        # Red
    'medium': 'rgba(245, 158, 11, 0.8)',     # Amber
    'low': 'rgba(34, 197, 94, 0.8)',         # Green
}


def get_default_label_color(label_name, index=0):
    """
    Get a default color for a label based on its name or index.
    First checks for named colors, then falls back to palette by index.
    """
    # Check for named color match (case-insensitive).
    # F-027: YAML parses unquoted yes/no/on/off/true/false as Python bools (and
    # bare numbers as int/float), so a label "name" may not be a str — coerce
    # before string ops to avoid a 500 in /api/colors.
    lower_name = str(label_name).lower().strip()
    if lower_name in NAMED_LABEL_COLORS:
        return NAMED_LABEL_COLORS[lower_name]

    # Fall back to color from palette based on index
    return DEFAULT_LABEL_COLORS[index % len(DEFAULT_LABEL_COLORS)]


@app.route("/api/colors")
def get_span_colors():
    """
    Return the color mapping for all schemas/labels as JSON.
    Supports colors from:
    1. ui.label_colors - global color definitions by schema/label
    2. ui.spans.span_colors - legacy span-specific colors
    3. Inline 'color' property on labels in annotation_schemes
    4. Auto-generated colors from SPAN_COLOR_PALETTE
    """
    logger.debug("=== GET_COLORS START ===")

    color_map = {}

    # 1. Load colors from ui.label_colors (new unified format)
    if "ui" in config and "label_colors" in config["ui"]:
        logger.debug("Found ui.label_colors in config")
        for schema_name, label_colors in config["ui"]["label_colors"].items():
            color_map[schema_name] = {}
            for label_name, color_value in label_colors.items():
                normalized = normalize_color(color_value)
                if normalized:
                    color_map[schema_name][label_name] = normalized

    # 2. Load colors from ui.spans.span_colors (legacy format)
    if "ui" in config and "spans" in config["ui"] and "span_colors" in config["ui"]["spans"]:
        logger.debug("Found ui.spans.span_colors in config")
        span_colors = config["ui"]["spans"]["span_colors"]
        for schema_name, label_colors in span_colors.items():
            if schema_name not in color_map:
                color_map[schema_name] = {}
            for label_name, color_value in label_colors.items():
                if label_name not in color_map[schema_name]:
                    normalized = normalize_color(color_value)
                    if normalized:
                        color_map[schema_name][label_name] = normalized

    # 3. Extract colors from annotation_schemes (inline label colors)
    annotation_schemes = config.get('annotation_schemes', [])
    if isinstance(annotation_schemes, list):
        for schema in annotation_schemes:
            schema_name = schema.get('name', f"schema_{schema.get('annotation_id', 'unknown')}")
            if schema_name not in color_map:
                color_map[schema_name] = {}

            labels = schema.get('labels', [])
            for i, label in enumerate(labels):
                if isinstance(label, dict):
                    # F-027: str() so a YAML-bool/number label name (yes/no/1)
                    # doesn't become a non-str dict key (jsonify sort_keys then
                    # raises "'<' not supported between 'str' and 'bool'").
                    label_name = str(label.get('name', label))
                    # Check for inline color definition
                    if 'color' in label and label_name not in color_map[schema_name]:
                        normalized = normalize_color(label['color'])
                        if normalized:
                            color_map[schema_name][label_name] = normalized
                else:
                    label_name = str(label)

                # Generate default color if not already set
                if label_name not in color_map[schema_name]:
                    # Try to get from SPAN_COLOR_PALETTE
                    assigned_color = get_span_color(schema_name, label_name)
                    if assigned_color:
                        normalized = normalize_color(assigned_color)
                        if normalized:
                            color_map[schema_name][label_name] = normalized
                    else:
                        # Use hash-based color from default palette
                        color_map[schema_name][label_name] = get_default_label_color(label_name, i)

    logger.debug(f"Final color map: {color_map}")
    logger.debug("=== GET_COLORS END ===")
    return jsonify(color_map)


@app.route("/api/keyword_highlights/<instance_id>")
def get_keyword_highlights(instance_id):
    """
    Get keyword highlights for a specific instance.

    This endpoint finds all occurrences of admin-defined keywords in the instance text
    and returns them in the same format as AI keyword suggestions, so they can be
    displayed using the same visual system (bounding boxes around keywords).

    The endpoint supports randomization for research purposes:
    - keyword_probability: Probability of showing each matched keyword (default: 1.0)
    - random_word_probability: Probability of highlighting random words as distractors (default: 0.0)

    Highlights are cached per user+instance to ensure consistency across navigation.

    Colors are assigned based on schema/label to match the span annotation color scheme.

    Returns:
        JSON with list of keyword matches:
        {
            "keywords": [
                {
                    "label": "Economic",
                    "start": 10,
                    "end": 20,
                    "text": "employment",
                    "reasoning": "Keyword match: employ*",
                    "schema": "Issue-General",
                    "color": "rgba(110, 86, 207, 0.8)",
                    "type": "keyword"
                },
                ...
            ],
            "instance_id": "item_1",
            "from_cache": false
        }
    """
    import urllib.parse
    import random
    import hashlib
    import re

    logger.debug(f"=== GET_KEYWORD_HIGHLIGHTS START ===")
    logger.debug(f"Instance ID: {instance_id}")

    decoded_instance_id = urllib.parse.unquote(instance_id)

    if 'username' not in session:
        logger.warning("Get keyword highlights without active session")
        return jsonify({"error": "No active session"}), 401

    username = session.get('username')

    # Each highlight carries the matched words of the item, so only for items
    # in this participant's queue (GHSA-m7j5).
    _refusal = _item_refusal_either_id(get_user_state(username), instance_id,
                                       decoded_instance_id)
    if _refusal is not None:
        return _refusal

    # Admin keywords point the annotator at an answer, so they are assistance:
    # withheld, before any cache, from the study's no-assistance comparison
    # group (ai_support.holdout) and from items the labeling engine has this
    # person labeling blind. An empty list, not a refusal: the page simply
    # shows no highlights.
    # An assistance arm without keywords (assist_experiment) gets none either:
    # surface_on covers the hold-out and blind items too.
    from potato.assist_holdout import surface_on
    if not surface_on(config, username, decoded_instance_id, "keywords"):
        return jsonify({"keywords": [], "instance_id": instance_id, "withheld": True})

    # Each highlight carries the matched word. Under text_as_image the page
    # has no text to draw it on, and the words are what the picture hides.
    # The validator refuses keyword_highlights_file beside it; this covers a
    # config that reached the route anyway (random distractor words need no
    # keyword file).
    from potato.server_utils import text_to_image
    if text_to_image.hides_text(config):
        return jsonify({"keywords": [], "instance_id": instance_id, "withheld": True})

    # Get user state for caching
    user_state = get_user_state(username) if username else None

    # Check for cached state
    if user_state:
        cached_state = user_state.get_keyword_highlight_state(instance_id)
        if not cached_state:
            # Try with decoded ID
            cached_state = user_state.get_keyword_highlight_state(decoded_instance_id)
        if cached_state:
            logger.debug(f"Returning cached keyword highlights for {instance_id}")
            # A state cached before target_field existed carries none, so stamp
            # it here too -- otherwise the second visit to an item renders
            # nothing on a multi-field page while the first one worked.
            cached_field = (config.get("item_properties", {}) or {}).get(
                "text_key", "text")
            cached_keywords = cached_state.get("highlights", []) or []
            for keyword in cached_keywords:
                if isinstance(keyword, dict):
                    keyword.setdefault("target_field", cached_field)
            return jsonify({
                "keywords": cached_keywords,
                "instance_id": instance_id,
                "target_field": cached_field,
                # Derived from what is cached, so the cached and fresh
                # responses carry the same keys -- a caller should not have to
                # know which branch answered it.
                "fields_scanned": sorted({
                    k.get("target_field", cached_field)
                    for k in cached_keywords if isinstance(k, dict)}),
                "from_cache": True
            })

    # Get settings for randomization
    settings = get_keyword_highlight_settings()
    keyword_prob = settings.get('keyword_probability', 1.0)
    random_word_prob = settings.get('random_word_probability', 0.0)
    random_word_label = settings.get('random_word_label', 'distractor')
    random_word_schema = settings.get('random_word_schema', 'keyword')

    logger.debug(f"Keyword highlight settings: keyword_prob={keyword_prob}, random_word_prob={random_word_prob}")

    # Create deterministic seed from username + instance_id for reproducibility
    seed_str = f"{username}:{instance_id}" if username else instance_id
    seed = int(hashlib.md5(seed_str.encode(), usedforsecurity=False).hexdigest()[:8], 16)
    rng = random.Random(seed)

    # Check if keyword highlights are enabled
    keyword_patterns = get_keyword_highlight_patterns()

    # Get the instance text
    try:
        item_state_manager = get_item_state_manager()
        instance = item_state_manager.get_item(instance_id)
        if not instance:
            instance = item_state_manager.get_item(decoded_instance_id)
            if instance:
                instance_id = decoded_instance_id
            else:
                logger.error(f"Instance not found: {instance_id}")
                return jsonify({"error": "Instance not found"}), 404

        # Every field an annotator can draw a span on, not just text_key.
        # The scan used to read `instance.get_text()` alone, so on a page with
        # two span targets -- a conversation and a summary line -- an author who
        # configured keyword highlighting got it on the summary and none on the
        # conversation, with nothing to say the other field was never looked at.
        keyword_fields = _keyword_scan_fields(instance)
        logger.debug("Scanning %d field(s) for keywords: %s",
                     len(keyword_fields), [f for f, _ in keyword_fields])

    except Exception as e:
        logger.error(f"Error getting instance text: {e}")
        return jsonify({"error": f"Instance not found: {instance_id}"}), 404

    # Find all keyword matches in the text
    keywords = []
    # (field, start, end): the same offsets in two fields are two matches.
    seen_spans = set()

    # Track color assignments for keyword labels (schema -> label -> color)
    keyword_color_counter = 0

    for pattern_info in keyword_patterns:
        regex = pattern_info['regex']
        label = pattern_info['label']
        schema = pattern_info['schema']
        pattern_str = pattern_info['pattern']

        for field_name, field_text in keyword_fields:
          for match in regex.finditer(field_text):
            start = match.start()
            end = match.end()
            matched_text = match.group()

            # Skip if we already have a match at this exact position
            span_key = (field_name, start, end)
            if span_key in seen_spans:
                continue

            # Apply keyword probability filter
            if rng.random() > keyword_prob:
                logger.debug(f"Skipping keyword '{matched_text}' due to probability filter")
                continue

            seen_spans.add(span_key)

            # Get or assign color for this schema/label combination
            color = get_span_color(schema, label)
            if not color:
                # Auto-assign a color from the palette
                idx = keyword_color_counter % len(SPAN_COLOR_PALETTE)
                color = SPAN_COLOR_PALETTE[idx]
                keyword_color_counter += 1
                # Store it for consistency
                set_span_color(schema, label, color)

            # Convert RGB tuple string to rgba format for frontend
            # Color format is "(r, g, b)" - convert to "rgba(r, g, b, 0.8)"
            if color.startswith("(") and color.endswith(")"):
                rgba_color = f"rgba{color[:-1]}, 0.8)"
            else:
                rgba_color = color

            keywords.append({
                "label": label,
                "start": start,
                "end": end,
                "text": matched_text,
                "reasoning": f"Keyword: {pattern_str} → {label}",
                "schema": schema,
                "color": rgba_color,
                "target_field": field_name,
                "type": "keyword"
            })

    # Generate random word highlights (distractors) against the primary field.
    random_highlights = []
    if random_word_prob > 0 and keyword_fields:
        primary_field, primary_text = keyword_fields[0]
        taken = {(s, e) for f, s, e in seen_spans if f == primary_field}
        random_highlights = generate_random_word_highlights(
            primary_text, rng, random_word_prob,
            random_word_label, random_word_schema,
            taken
        )
        for highlight in random_highlights:
            highlight.setdefault("target_field", primary_field)
        keywords.extend(random_highlights)

    # Sort by start position
    keywords.sort(key=lambda k: k['start'])

    logger.debug(f"Found {len(keywords)} total highlights ({len(keywords) - len(random_highlights)} keywords, {len(random_highlights)} random)")

    # Cache the state for this user+instance
    if user_state:
        user_state.set_keyword_highlight_state(instance_id, {
            "highlights": keywords,
            "seed": seed,
            "settings": {
                "keyword_probability": keyword_prob,
                "random_word_probability": random_word_prob
            }
        })
        logger.debug(f"Cached keyword highlight state for {username}:{instance_id}")

    logger.debug("=== GET_KEYWORD_HIGHLIGHTS END ===")

    primary_field = keyword_fields[0][0] if keyword_fields else (
        (config.get("item_properties", {}) or {}).get("text_key", "text"))
    for keyword in keywords:
        keyword.setdefault("target_field", primary_field)

    return jsonify({
        "keywords": keywords,
        "instance_id": instance_id,
        "target_field": primary_field,
        "fields_scanned": [name for name, _ in keyword_fields],
        "from_cache": False
    })


def _keyword_scan_fields(instance):
    """(field_name, text) for every field keyword highlighting should scan.

    Highlights are drawn as overlays anchored to a field's own offsets, and the
    renderer can now draw on any field -- so the scan should cover any field the
    annotator can see a span on, not just `item_properties.text_key`.

    A `dialogue` field is scanned as its RENDERED text, because that is what its
    offsets index; `reconstruct_dialogue_dom_text` is the same server half of
    the contract `/api/spans` and the exporter use.

    The text_key field comes first, so it stays the default target for anything
    that has no field of its own (the distractor highlights).
    """
    from potato.server_utils.displays.base import (
        concatenate_dialogue_text,
        reconstruct_dialogue_dom_text,
        resolve_display_options,
    )

    item_data = instance.get_data()
    if not isinstance(item_data, dict):
        text = instance.get_text()
        return [("text", text)] if isinstance(text, str) and text else []

    text_key = (config.get("item_properties", {}) or {}).get("text_key", "text")
    display_fields = (config.get("instance_display", {}) or {}).get("fields", []) or []

    wanted = []
    if text_key:
        wanted.append((text_key, {}))
    for entry in display_fields:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        # Only fields an annotator can mark. A caption or an id rendered beside
        # the text is not somewhere a keyword overlay can be drawn.
        if not key or key == text_key or not entry.get("span_target"):
            continue
        wanted.append((key, entry))

    scanned = []
    for key, entry in wanted:
        value = item_data.get(key)
        if isinstance(value, str) and value:
            scanned.append((key, value))
        elif isinstance(value, list) and value:
            options = resolve_display_options(entry)
            if entry.get("type") == "dialogue":
                scanned.append((key, reconstruct_dialogue_dom_text(
                    value,
                    speaker_key=options.get("speaker_key", "speaker"),
                    text_key=options.get("text_key", "text"),
                    show_turn_numbers=options.get("show_turn_numbers", False),
                )))
            else:
                scanned.append((key, concatenate_dialogue_text(value)))
    return scanned


def generate_random_word_highlights(text: str, rng, probability: float,
                                    label: str, schema: str, excluded_spans: set) -> list:
    """
    Generate random word highlights based on probability.

    This function selects random words from the text to highlight as "distractors"
    to prevent annotators from relying solely on keyword highlights.

    Args:
        text: The instance text
        rng: Seeded random.Random instance for reproducibility
        probability: Probability of selecting each word (0.0-1.0)
        label: Label for random highlights (e.g., 'distractor')
        schema: Schema for random highlights (e.g., 'keyword')
        excluded_spans: Set of (start, end) tuples to avoid (already highlighted)

    Returns:
        List of highlight dictionaries with keys: label, start, end, text, reasoning, schema, color, type
    """
    import re

    highlights = []

    # Find all words (sequences of word characters)
    word_pattern = re.compile(r'\b\w+\b')

    # Get color for random highlights
    color = get_span_color(schema, label)
    if not color:
        # Use a gray color for distractors by default
        color = "(156, 163, 175)"
        set_span_color(schema, label, color)

    # Convert to rgba
    if color.startswith("(") and color.endswith(")"):
        color_str = f"rgba{color[:-1]}, 0.6)"
    else:
        color_str = color

    for match in word_pattern.finditer(text):
        start = match.start()
        end = match.end()
        word = match.group()

        # Skip if overlaps with existing highlight
        overlaps = False
        for ex_start, ex_end in excluded_spans:
            if start < ex_end and end > ex_start:
                overlaps = True
                break
        if overlaps:
            continue

        # Skip very short words (1-2 chars) - articles, prepositions, etc.
        if len(word) <= 2:
            continue

        # Apply probability
        if rng.random() < probability:
            highlights.append({
                "label": label,
                "start": start,
                "end": end,
                "text": word,
                "reasoning": "Random selection",
                "schema": schema,
                "color": color_str,
                "type": "random"
            })
            excluded_spans.add((start, end))

    return highlights


# =============================================================================
# Behavioral Tracking API Endpoints
# =============================================================================

def _tracked_in_current_phase(block_name, user_state, instance_id=None):
    """False when ``<block_name>.phases`` leaves out the phase a post came from.

    The page already omits the tracker there; this catches a page rendered
    before the phase changed. One exception: after annotation, a post for one
    of the annotator's items is the final flush of the last item, which
    arrives after "next" moved the annotator on. It counts as annotation, or
    that item's data would be lost. Before annotation an item id gets no such
    exception (items are assigned at registration, before consent). An
    unknown phase counts as untracked when ``phases`` is set, since the key
    exists to keep data out.
    """
    from potato.server_utils.config_module import tracker_active_in_phase
    try:
        phase, page = user_state.get_current_phase_and_page()
    except Exception:
        phase, page = None, None
    try:
        if (phase in (UserPhase.POSTSTUDY, UserPhase.DONE) and instance_id
                and instance_id in user_state.get_assigned_instance_ids()):
            phase, page = UserPhase.ANNOTATION, "annotation"
    except Exception:
        pass
    return tracker_active_in_phase(config, block_name, phase, page)


def _interaction_batch_error(data):
    """Validate the entire batch before creating or changing a user's bucket."""
    def finite_number(value):
        if type(value) not in (int, float):
            return False
        try:
            return math.isfinite(value)
        except OverflowError:
            # JSON integers are unbounded; timing arithmetic uses floats.
            return False

    # The id keys the behavioral bucket; a list or object would be str()'d
    # into a new bucket named after its repr.
    instance_id = data.get('instance_id')
    if instance_id is not None and (
            isinstance(instance_id, bool) or not isinstance(instance_id, (str, int))):
        return "'instance_id' must be a string"

    events = data.get('events', [])
    if not isinstance(events, list):
        return "'events' must be a list of objects"
    for event in events:
        if not isinstance(event, dict):
            return "'events' must be a list of objects"
        for key in ('event_type', 'target'):
            if key in event and not isinstance(event[key], str):
                return f"Event '{key}' must be a string"
        if not isinstance(event.get('metadata', {}), dict):
            return "Event 'metadata' must be an object"
        for key in ('timestamp', 'client_timestamp'):
            value = event.get(key)
            if value is not None and (not finite_number(value) or value < 0):
                return f"Event '{key}' must be a finite non-negative number"

    focus_time = data.get('focus_time', {})
    if not isinstance(focus_time, dict):
        return "'focus_time' must be an object"
    if any(not finite_number(value) or value < 0 for value in focus_time.values()):
        return "Focus durations must be finite non-negative numbers"
    if 'scroll_depth' in data and not finite_number(data['scroll_depth']):
        return "'scroll_depth' must be a finite number"
    return None


#: A behavioural record is rewritten in full into user_state.json on every
#: save, so its lists are bounded: per request, and per item.
MAX_TRACKED_EVENTS_PER_REQUEST = 500
MAX_TRACKED_EVENTS_PER_ITEM = 20000


def _tracking_refusal(user_state, instance_id, incoming=1):
    """A response refusing a tracking post, or None.

    The tracking routes stored any number of events of any size under any
    instance id, into a file rewritten on every save: one client could grow
    a participant's state without bound, or open records on items outside
    its queue. Phase pages post the "__phase_page__" sentinel.
    """
    if incoming > MAX_TRACKED_EVENTS_PER_REQUEST:
        return jsonify({"error": f"At most {MAX_TRACKED_EVENTS_PER_REQUEST} "
                                 "events per request"}), 413
    if instance_id != "__phase_page__":
        from potato.server_utils.item_access import item_refusal
        refused = item_refusal(user_state, instance_id)
        if refused is not None:
            return refused
    return None


def _tracking_is_full(bd) -> bool:
    total = 0
    for name in ("interactions", "ai_usage", "annotation_changes"):
        total += len(getattr(bd, name, None) or [])
    return total >= MAX_TRACKED_EVENTS_PER_ITEM


@app.route("/api/track_interactions", methods=["POST"])
def track_interactions():
    """
    Receive batched interaction events from the frontend.

    Expected JSON payload:
    {
        "instance_id": "...",
        "events": [...],
        "focus_time": {"element": ms, ...},
        "scroll_depth": float
    }
    """
    import time as time_module
    from potato.interaction_tracking import (
        get_or_create_behavioral_data, normalize_instance_id)

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    data = request.get_json(silent=True)

    if not isinstance(data, dict) or not data:
        return jsonify({"error": "Expected a non-empty JSON object"}), 400
    error = _interaction_batch_error(data)
    if error:
        return jsonify({"error": error}), 400

    # interaction_tracking.enabled: false is enforced here, not only in the
    # browser (a page rendered before the switch may still post the full
    # stream). What survives is what time-per-item needs -- item loads, saves,
    # navigation and content-free activity marks -- so active_time_ms() and the
    # throughput, adjudication and dashboard timings built on it stay non-zero.
    # Outside interaction_tracking.phases an item is treated the same way, and
    # a phase page (consent, surveys) keeps nothing: time per item is measured
    # on items only, and the key exists to record nothing before consent.
    from potato.server_utils.config_module import get_interaction_tracking_config
    from potato.interaction_tracking import PHASE_PAGE_SENTINEL, TIMING_EVENT_TYPES
    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404
    in_phase = _tracked_in_current_phase(
        "interaction_tracking", user_state, data.get('instance_id'))
    if not in_phase and normalize_instance_id(data.get('instance_id')) == PHASE_PAGE_SENTINEL:
        return jsonify({"status": "phase_not_tracked", "events_recorded": 0})
    tracking_on = (get_interaction_tracking_config(config).get("enabled", True)
                   and in_phase)
    if not tracking_on:
        kept = []
        for event in data.get('events') or []:
            if not isinstance(event, dict) or event.get('event_type') not in TIMING_EVENT_TYPES:
                continue
            event = dict(event)
            if event['event_type'] == 'activity':
                event['target'] = ''
                event['metadata'] = {}
            kept.append(event)
        data = {'instance_id': data.get('instance_id'), 'events': kept}

    # Unnormalized, a phase page's null id created a second behavioral-data
    # bucket keyed "null" beside the real "__phase_page__" one, and the
    # navigation events landed in it.
    instance_id = normalize_instance_id(data.get('instance_id'))
    events = data.get('events', [])
    if not isinstance(events, list):
        return jsonify({"error": "events must be a list"}), 400
    _refusal = _tracking_refusal(user_state, instance_id, len(events))
    if _refusal is not None:
        return _refusal

    # Get or create behavioral data for this instance
    bd = get_or_create_behavioral_data(
        user_state.instance_id_to_behavioral_data,
        instance_id
    )
    if _tracking_is_full(bd):
        return jsonify({"status": "capped", "events_recorded": 0})

    # Mirror the option order this annotator was shown onto the behavioural
    # record, so every consumer that reads behavioural data gets it without
    # having to know about a second store. The authoritative copy is
    # user_state.instance_id_to_presentation_order, written at render time;
    # this is the first point afterwards at which a BehavioralData object
    # exists to mirror it onto.
    shown_orders = user_state.get_presentation_order(instance_id) \
        if hasattr(user_state, "get_presentation_order") else {}
    if shown_orders and hasattr(bd, "presentation_order"):
        bd.presentation_order = dict(shown_orders)

    # Same mirror, same reason, for the room an answer was produced in. A
    # member who opens a room item in the ordinary annotation UI afterwards
    # gets a behavioural bucket created here, after the room already wrote its
    # provenance; without this the bucket would say nothing about the room.
    room_prov = user_state.get_room_provenance(instance_id) \
        if hasattr(user_state, "get_room_provenance") else {}
    if room_prov and hasattr(bd, "room_provenance"):
        bd.room_provenance = dict(room_prov)

    # Record server timestamp for each event
    server_timestamp = time_module.time()

    # Add events
    for event in events:
        # Add server timestamp if not present
        if 'timestamp' not in event or event.get('timestamp') is None:
            event['timestamp'] = server_timestamp

        # Ensure instance_id is set
        event['instance_id'] = instance_id

        # Add to behavioral data
        if hasattr(bd, 'interactions'):
            from potato.interaction_tracking import InteractionEvent
            bd.interactions.append(InteractionEvent(
                event_type=event.get('event_type', 'unknown'),
                timestamp=event.get('timestamp', server_timestamp),
                target=event.get('target', ''),
                instance_id=instance_id,
                client_timestamp=event.get('client_timestamp'),
                metadata=event.get('metadata', {}),
            ))

    # Time on this instance, from its own events. Nothing else sets it.
    bd.refresh_total_time()

    # Update focus time if provided
    focus_time = data.get('focus_time', {})
    for element, time_ms in focus_time.items():
        if hasattr(bd, 'update_focus_time'):
            bd.update_focus_time(element, time_ms)
        elif hasattr(bd, 'focus_time_by_element'):
            bd.focus_time_by_element[element] = bd.focus_time_by_element.get(element, 0) + time_ms

    # Update scroll depth
    if 'scroll_depth' in data:
        # scrollTop has subpixel precision while scrollHeight is rounded;
        # browser overscroll can also cross either edge. Keep valid events
        # and focus time, but store this observational percentage in range.
        scroll_depth = max(0, min(100, data['scroll_depth']))
        if hasattr(bd, 'update_scroll_depth'):
            bd.update_scroll_depth(scroll_depth)
        elif hasattr(bd, 'scroll_depth_max'):
            bd.scroll_depth_max = max(bd.scroll_depth_max, scroll_depth)

    return jsonify({"status": "ok", "events_recorded": len(events)})


@app.route("/api/track_ai_usage", methods=["POST"])
def track_ai_usage():
    """
    Track AI assistance request, response, and user decisions.

    Expected JSON payload:
    {
        "instance_id": "...",
        "schema_name": "...",
        "event_type": "request" | "response" | "accept" | "reject",
        "suggestions": [...],  # for response events
        "accepted_value": "..."  # for accept events
    }
    """
    import time as time_module
    from potato.interaction_tracking import (
        get_or_create_behavioral_data, normalize_instance_id, AIUsageEvent)

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    data = request.get_json()

    if not data:
        return jsonify({"error": "No data provided"}), 400

    # Same phase-page case as track_annotation_change: AI assistance offered on
    # a training or survey page has a null instance id and was dropped.
    instance_id = normalize_instance_id(data.get('instance_id'))
    schema_name = data.get('schema_name')
    event_type = data.get('event_type')  # 'request', 'response', 'accept', 'reject'

    if not schema_name or not event_type:
        return jsonify({"error": "Missing required fields"}), 400

    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404
    _refusal = _tracking_refusal(user_state, instance_id)
    if _refusal is not None:
        return _refusal

    # Get or create behavioral data
    bd = get_or_create_behavioral_data(
        user_state.instance_id_to_behavioral_data,
        instance_id
    )

    timestamp = time_module.time()

    if event_type == 'request':
        # Create new AI usage event
        ai_event = AIUsageEvent(
            request_timestamp=timestamp,
            schema_name=schema_name,
        )
        if hasattr(bd, 'ai_usage'):
            bd.ai_usage.append(ai_event)

    elif event_type == 'response':
        suggestions = data.get('suggestions', [])
        # Update the most recent AI event for this schema
        if hasattr(bd, 'ai_usage'):
            for ai_event in reversed(bd.ai_usage):
                event_schema = ai_event.schema_name if hasattr(ai_event, 'schema_name') else ai_event.get('schema_name')
                event_response = ai_event.response_timestamp if hasattr(ai_event, 'response_timestamp') else ai_event.get('response_timestamp')
                if event_schema == schema_name and not event_response:
                    if hasattr(ai_event, 'response_timestamp'):
                        ai_event.response_timestamp = timestamp
                        ai_event.suggestions_shown = suggestions
                    else:
                        ai_event['response_timestamp'] = timestamp
                        ai_event['suggestions_shown'] = suggestions
                    break

    elif event_type in ('accept', 'reject'):
        accepted_value = data.get('accepted_value') if event_type == 'accept' else None
        # Update the most recent AI event for this schema
        matched = False
        if hasattr(bd, 'ai_usage'):
            for ai_event in reversed(bd.ai_usage):
                event_schema = ai_event.schema_name if hasattr(ai_event, 'schema_name') else ai_event.get('schema_name')
                event_response = ai_event.response_timestamp if hasattr(ai_event, 'response_timestamp') else ai_event.get('response_timestamp')
                if event_schema == schema_name and event_response:
                    if hasattr(ai_event, 'suggestion_accepted'):
                        ai_event.suggestion_accepted = accepted_value
                        ai_event.accept_clicked = event_type == 'accept'
                        ai_event.time_to_decision_ms = int((timestamp - ai_event.response_timestamp) * 1000)
                    else:
                        ai_event['suggestion_accepted'] = accepted_value
                        ai_event['accept_clicked'] = event_type == 'accept'
                        ai_event['time_to_decision_ms'] = int((timestamp - ai_event['response_timestamp']) * 1000)
                    matched = True
                    break

            if not matched:
                # An accept with no open request used to be dropped and
                # answered `{"status": "ok"}` -- identical to the answer a
                # complete sequence gets. The browser saw success and the
                # researcher got a dataset where some annotators appear never
                # to have used the assistant. A reload between request and
                # accept, an expired session, or a client that only reports
                # decisions all produce that gap.
                #
                # The acceptance is recorded rather than refused, because it
                # happened. `response_timestamp` stays None, so
                # `time_to_decision_ms` is absent rather than invented, and
                # `reconstructed` says the request half was never seen.
                logger.warning(
                    "AI %s for schema %r on %s had no open request; recording "
                    "it without one.", event_type, schema_name, instance_id)
                event = AIUsageEvent(
                    request_timestamp=timestamp,
                    schema_name=schema_name,
                    suggestion_accepted=accepted_value,
                    accept_clicked=event_type == 'accept',
                )
                event.reconstructed = True
                bd.ai_usage.append(event)
                return jsonify({"status": "ok", "event_type": event_type,
                                "reconstructed": True})

    return jsonify({"status": "ok", "event_type": event_type})


@app.route("/api/track_annotation_change", methods=["POST"])
def track_annotation_change():
    """
    Track annotation changes from the frontend.

    Expected JSON payload:
    {
        "instance_id": "...",
        "schema_name": "...",
        "label_name": "...",
        "action": "select" | "deselect" | "update" | "clear",
        "old_value": ...,
        "new_value": ...,
        "source": "user" | "ai_accept" | "keyboard" | "prefill"
    }
    """
    import time as time_module
    from potato.interaction_tracking import (
        get_or_create_behavioral_data, normalize_instance_id, AnnotationChange)

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    data = request.get_json()

    if not data:
        return jsonify({"error": "No data provided"}), 400

    instance_id = data.get('instance_id')
    schema_name = data.get('schema_name')
    action = data.get('action')

    # Phase pages (consent, instructions, training, prestudy/poststudy surveys)
    # have no instance id, so every change made on one arrived with instance_id
    # null and was rejected by the guard below. The phase-stamping block further
    # down exists specifically to record which phase a change happened in, and it
    # was unreachable for the only pages it was written for.
    instance_id = normalize_instance_id(instance_id)

    if not schema_name or not action:
        return jsonify({"error": "Missing required fields"}), 400

    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404
    _refusal = _tracking_refusal(user_state, instance_id)
    if _refusal is not None:
        return _refusal

    # Get or create behavioral data
    bd = get_or_create_behavioral_data(
        user_state.instance_id_to_behavioral_data,
        instance_id
    )
    if _tracking_is_full(bd):
        return jsonify({"status": "capped"})

    # Stamp the phase/page server-side. Behavioral data is bucketed by instance id and
    # every non-annotation page posts the same "__phase_page__" sentinel, so without
    # this the trail cannot say whether a change happened in the prestudy, the training
    # or the poststudy.
    try:
        _phase, _page = user_state.get_current_phase_and_page()
        _phase_name = _phase.name.lower() if hasattr(_phase, 'name') else str(_phase)
    except Exception:
        _phase_name, _page = None, None

    # Create annotation change record
    change = AnnotationChange(
        timestamp=time_module.time(),
        schema_name=schema_name,
        label_name=data.get('label_name'),
        old_label=data.get('old_label'),
        action=action,
        old_value=data.get('old_value'),
        new_value=data.get('new_value'),
        source=data.get('source', 'user'),
        phase=_phase_name,
        page=_page,
    )

    if hasattr(bd, 'annotation_changes'):
        bd.annotation_changes.append(change)

    return jsonify({"status": "ok"})


def _keystroke_config():
    """The project's `keystroke_logging` block, with defaults applied.

    Returns a dict that is always safe to index; `enabled` is False when the
    feature was never configured.
    """
    from potato.server_utils.config_module import get_keystroke_logging_config
    return get_keystroke_logging_config(config)


@app.route("/api/track_typing", methods=["POST"])
def track_typing():
    """
    Receive completed typing sessions from the keystroke tracker.

    Expected JSON payload:
    {
        "instance_id": "...",
        "sessions": [{
            "schema_name": "...", "label_name": "...", "instance_id": "...",
            "started_at": <epoch s>, "ended_at": <epoch s>,
            "final_chars": int, "virtual_keyboard": bool,
            "events": [{"t_ms", "input_type", "key_class", "pos", "delta", "meta"}]
        }]
    }

    Each session is summarized server-side rather than trusting a client-computed
    summary, so a metric added later can be recomputed from the stored streams and
    so the numbers cannot be forged by a modified client.
    """
    from potato.interaction_tracking import get_or_create_behavioral_data
    from potato import typing_detect, typing_store
    from potato.typing_dynamics import TypingEvent, merge_summaries, summarize

    # Authentication is checked before the feature flag: an unauthenticated
    # caller gets 401 whether or not this project happens to have keystroke
    # logging switched on.
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    ks_config = _keystroke_config()
    if not ks_config.get("enabled") or ks_config.get("fidelity") == "off":
        # Answer 200 rather than an error: a stale page may still be posting
        # after the feature was switched off, and that is not a client fault.
        return jsonify({"status": "disabled", "sessions_recorded": 0})

    username = session['username']
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "No data provided"}), 400

    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    # A page rendered before the phase changed (a cached page, an old tab) can
    # still post. 200, not an error, so the tracker does not retry.
    if not _tracked_in_current_phase("keystroke_logging", user_state,
                                     data.get("instance_id")):
        return jsonify({"status": "phase_not_tracked", "sessions_recorded": 0})

    sessions = data.get('sessions') or []
    if not isinstance(sessions, list):
        return jsonify({"error": "'sessions' must be a list"}), 400

    # Same reasoning as track_annotation_change: behavioral data is bucketed by
    # instance id and every non-annotation page shares the "__phase_page__"
    # sentinel, so the phase/page must be stamped here or the trail cannot say
    # which survey a typing session belongs to.
    try:
        _phase, _page = user_state.get_current_phase_and_page()
        phase_name = _phase.name.lower() if hasattr(_phase, 'name') else str(_phase)
    except Exception:
        phase_name, _page = None, None

    task_dir = config.get("task_dir") or "."
    project = config.get("annotation_task_name") or "potato"
    fidelity = ks_config.get("fidelity", "events")
    store_events = bool(ks_config.get("store_events", True)) and fidelity == "events"
    thresholds = dict(ks_config.get("detection", {}).get("thresholds") or {})
    detection_on = ks_config.get("detection", {}).get("enabled", True)

    # Project-calibrated thresholds override the built-in defaults but lose to an
    # explicit config override, which is the most specific statement of intent.
    if detection_on and ks_config.get("detection", {}).get("calibrate"):
        try:
            fitted = typing_store.load_calibration(task_dir, project)
            for key, value in fitted.items():
                thresholds.setdefault(key, value)
        except Exception as e:
            logger.warning("Could not load typing calibration: %s", e)

    recorded = 0
    # Sessions on the same field are merged before being written to the user
    # state, so that leaving a field and coming back reads as one response
    # rather than several suspiciously short ones.
    by_field = {}

    for raw in sessions:
        if not isinstance(raw, dict):
            continue
        schema_name = raw.get('schema_name')
        label_name = raw.get('label_name')
        if not schema_name or not label_name:
            continue

        # Phase pages (training, prestudy/poststudy surveys) have no instance id
        # — the annotation template leaves it empty — so free-text answers there
        # arrive with instance_id null. Bucket them under the same
        # "__phase_page__" sentinel the rest of the behavioral system uses rather
        # than dropping them; `phase` and `page` are stamped below, which is what
        # actually identifies them.
        instance_id = str(raw.get('instance_id') or data.get('instance_id') or '')
        if not instance_id or instance_id in ('null', 'None', 'undefined'):
            instance_id = '__phase_page__'

        events = [
            TypingEvent.from_dict(e)
            for e in (raw.get('events') or []) if isinstance(e, dict)
        ]
        if not events:
            continue

        summary = summarize(
            events,
            schema_name=schema_name,
            label_name=label_name,
            final_chars=raw.get('final_chars'),
            pause_thresholds_ms=ks_config.get('pause_thresholds_ms'),
            virtual_keyboard=bool(raw.get('virtual_keyboard')),
        )

        verdict = typing_detect.evaluate(summary, thresholds=thresholds) \
            if detection_on else None

        try:
            typing_store.record_session(
                task_dir,
                project=project,
                user_id=username,
                instance_id=instance_id,
                schema_name=schema_name,
                label_name=label_name,
                summary=summary,
                events=events if store_events else None,
                started_at=raw.get('started_at'),
                ended_at=raw.get('ended_at'),
                phase=phase_name,
                page=_page,
                fidelity=fidelity,
                flags=verdict.to_dict() if verdict else None,
            )
            recorded += 1
        except Exception as e:
            logger.error("Failed to store typing session: %s", e, exc_info=True)
            continue

        by_field.setdefault((instance_id, schema_name, label_name), []).append(
            (summary, verdict))

    # Mirror the compact sketch into the user state so it travels with the
    # annotation through export and the admin dashboard. The raw streams stay in
    # SQLite: user_state.json is rewritten in full on every save.
    for (instance_id, schema_name, label_name), entries in by_field.items():
        bd = get_or_create_behavioral_data(
            user_state.instance_id_to_behavioral_data, instance_id)
        if not hasattr(bd, 'set_typing_summary'):
            continue

        existing = (bd.typing_summaries or {}).get(f"{schema_name}:::{label_name}")
        summaries = [s for s, _ in entries]
        if existing:
            from potato.typing_dynamics import TypingSummary
            summaries.insert(0, TypingSummary.from_dict(existing))

        merged = merge_summaries(summaries)
        if merged is None:
            continue
        payload = merged.to_dict()
        if detection_on:
            # Re-evaluate against the merged view: a paste that looks dominant
            # within one short session may be a small fraction of the whole
            # response once the other sessions on the field are counted.
            payload['verdict'] = typing_detect.evaluate(
                merged, thresholds=thresholds).to_dict()
        bd.set_typing_summary(schema_name, label_name, payload)

    # Unlike the other track_* handlers, this one persists. A typing session can
    # end without any annotation save (the annotator types, then navigates away),
    # so waiting for /updateinstance to flush would lose it.
    if recorded:
        try:
            get_user_state_manager().save_user_state(user_state)
        except Exception as e:
            logger.warning("Could not persist user state after typing flush: %s", e)

    return jsonify({"status": "ok", "sessions_recorded": recorded})


def _annotation_telemetry_config():
    """The project's `annotation_telemetry` block, with defaults applied.

    Returns a dict that is always safe to index; `enabled` is False when the
    feature was never configured.
    """
    from potato.server_utils.config_module import get_annotation_telemetry_config
    return get_annotation_telemetry_config(config)


@app.route("/api/track_annotation_telemetry", methods=["POST"])
def track_annotation_telemetry():
    """
    Receive completed drawing sessions from the annotation telemetry tracker.

    Expected JSON payload:
    {
        "instance_id": "...",
        "sessions": [{
            "schema_name": "...", "instance_id": "...",
            "started_at": <epoch s>, "ended_at": <epoch s>,
            "events": [{"t_ms", "action", "shape", "value", "meta"}]
        }]
    }

    Each session is summarized server-side rather than trusting a client-computed
    summary — the same reasoning as /api/track_typing. AI-accept latency in
    particular is derived here by pairing suggest/accept ids, so it cannot be
    inflated by a modified client.
    """
    from potato.interaction_tracking import get_or_create_behavioral_data
    from potato import annotation_telemetry as telemetry
    from potato import annotation_telemetry_store as telemetry_store

    # Authentication is checked before the feature flag: an unauthenticated
    # caller gets 401 whether or not this project happens to have telemetry
    # switched on.
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    at_config = _annotation_telemetry_config()
    if not at_config.get("enabled") or at_config.get("fidelity") == "off":
        # Answer 200 rather than an error: a stale page may still be posting
        # after the feature was switched off, and that is not a client fault.
        return jsonify({"status": "disabled", "sessions_recorded": 0})

    username = session['username']
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "No data provided"}), 400

    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    # Same as track_typing: drop a post from outside annotation_telemetry.phases.
    if not _tracked_in_current_phase("annotation_telemetry", user_state,
                                     data.get("instance_id")):
        return jsonify({"status": "phase_not_tracked", "sessions_recorded": 0})

    sessions = data.get('sessions') or []
    if not isinstance(sessions, list):
        return jsonify({"error": "'sessions' must be a list"}), 400

    # Same reasoning as track_typing: behavioral data is bucketed by instance id
    # and every non-annotation page shares the "__phase_page__" sentinel, so the
    # phase/page must be stamped here or the trail cannot say which training
    # item a drawing session belongs to.
    try:
        _phase, _page = user_state.get_current_phase_and_page()
        phase_name = _phase.name.lower() if hasattr(_phase, 'name') else str(_phase)
    except Exception:
        phase_name, _page = None, None

    task_dir = config.get("task_dir") or "."
    project = config.get("annotation_task_name") or "potato"
    fidelity = at_config.get("fidelity", "events")
    store_events = bool(at_config.get("store_events", True)) and fidelity == "events"
    idle_ms = int(at_config.get("idle_ms") or telemetry.DEFAULT_IDLE_MS)
    thresholds = dict(at_config.get("detection", {}).get("thresholds") or {})
    detection_on = at_config.get("detection", {}).get("enabled", True)

    include = set(at_config.get("include_schemas") or [])
    exclude = set(at_config.get("exclude_schemas") or [])

    # Project-calibrated thresholds override the built-in defaults but lose to
    # an explicit config override, which is the most specific statement of
    # intent.
    if detection_on and at_config.get("detection", {}).get("calibrate"):
        try:
            fitted = telemetry_store.load_calibration(task_dir, project)
            for key, value in fitted.items():
                thresholds.setdefault(key, value)
        except Exception as e:
            logger.warning("Could not load telemetry calibration: %s", e)

    recorded = 0
    # Sessions on the same schema are merged before being written to the user
    # state, so leaving an image and coming back reads as one piece of work
    # rather than several suspiciously short ones.
    by_schema = {}

    for raw in sessions:
        if not isinstance(raw, dict):
            continue
        schema_name = raw.get('schema_name')
        if not schema_name:
            continue
        # The client filters too, but a stale page carries the old config, so
        # the server enforces scope rather than trusting it.
        if schema_name in exclude or (include and schema_name not in include):
            continue

        # Phase pages (training items) have no instance id — the annotation
        # template leaves it empty — so sessions there arrive with instance_id
        # null. Bucket them under the same "__phase_page__" sentinel the rest of
        # the behavioral system uses rather than dropping them; `phase` and
        # `page` are stamped below, which is what actually identifies them.
        instance_id = str(raw.get('instance_id') or data.get('instance_id') or '')
        if not instance_id or instance_id in ('null', 'None', 'undefined'):
            instance_id = '__phase_page__'

        events = [
            telemetry.TelemetryEvent.from_dict(e)
            for e in (raw.get('events') or []) if isinstance(e, dict)
        ]
        if not events:
            continue
        # Enforced here rather than on the client so one vocabulary stays
        # authoritative, and so a stale page cannot reintroduce the noise.
        if not telemetry.has_substance(events):
            continue

        summary = telemetry.summarize(
            events,
            schema_name=schema_name,
            instance_id=instance_id,
            idle_ms=idle_ms,
        )

        verdict = telemetry.evaluate(summary, thresholds=thresholds) \
            if detection_on else None

        try:
            telemetry_store.record_session(
                task_dir,
                project=project,
                user_id=username,
                instance_id=instance_id,
                schema_name=schema_name,
                summary=summary,
                events=events if store_events else None,
                started_at=raw.get('started_at'),
                ended_at=raw.get('ended_at'),
                phase=phase_name,
                page=_page,
                fidelity=fidelity,
                flags=verdict.to_dict() if verdict else None,
            )
            recorded += 1
        except Exception as e:
            logger.error("Failed to store telemetry session: %s", e, exc_info=True)
            continue

        by_schema.setdefault((instance_id, schema_name), []).append(summary)

    # Mirror the compact sketch into the user state so it travels with the
    # annotation through export and the admin dashboard. The raw streams stay in
    # SQLite: user_state.json is rewritten in full on every save.
    for (instance_id, schema_name), entries in by_schema.items():
        bd = get_or_create_behavioral_data(
            user_state.instance_id_to_behavioral_data, instance_id)
        if not hasattr(bd, 'set_annotation_telemetry'):
            continue

        existing = (bd.annotation_telemetry or {}).get(schema_name)
        summaries = list(entries)
        if existing:
            summaries.insert(0, telemetry.TelemetrySummary.from_dict(existing))

        merged = telemetry.merge_summaries(summaries)
        if merged is None:
            continue
        payload = merged.to_dict()
        if detection_on:
            # Re-evaluate against the merged view: five fast accepts within one
            # short session may be a small fraction of the whole item's work
            # once the other sessions on it are counted.
            payload['verdict'] = telemetry.evaluate(
                merged, thresholds=thresholds).to_dict()
        bd.set_annotation_telemetry(schema_name, payload)

    # Same reasoning as track_typing: a drawing session can end without any
    # annotation save, so waiting for /updateinstance to flush would lose it.
    if recorded:
        try:
            get_user_state_manager().save_user_state(user_state)
        except Exception as e:
            logger.warning(
                "Could not persist user state after telemetry flush: %s", e)

    return jsonify({"status": "ok", "sessions_recorded": recorded})


@app.route("/api/track_authenticity", methods=["POST"])
def track_authenticity():
    """
    Receive an authenticity-paradata snapshot for one view of an item.

    Expected JSON payload:
    {
        "instance_id": "...",          # null on phase pages
        "view_id": "...",              # random per item view, [A-Za-z0-9_-]{1,64}
        "snapshot": {...},             # running totals; see potato/authenticity.py
        "tracker_version": 1
    }

    The snapshot replaces the previous one for the same view, so a retried post
    cannot double-count. Unknown fields are dropped and values clamped before
    anything is stored; the verdict is computed here, never on the client.
    """
    import time as time_module
    from potato import authenticity
    from potato.interaction_tracking import (
        get_or_create_behavioral_data, normalize_instance_id)
    from potato.server_utils.config_module import get_authenticity_config

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    au_config = get_authenticity_config(config)
    if not au_config.get("enabled"):
        return jsonify({"status": "disabled"})

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "No data provided"}), 400
    view_id = data.get("view_id")
    if not authenticity.valid_view_id(view_id):
        return jsonify({"error": "Invalid view_id"}), 400
    snapshot = authenticity.sanitize_snapshot(data.get("snapshot"))
    if not snapshot:
        return jsonify({"error": "Empty snapshot"}), 400

    user_state = get_user_state(session['username'])
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    # Before the instance check, so a stale consent page gets a 200 and stops,
    # not a 403. Nothing is stored and no write is scheduled.
    if not _tracked_in_current_phase("authenticity", user_state,
                                     data.get("instance_id")):
        return jsonify({"status": "phase_not_tracked", "persisted": False})

    try:
        _phase, _page = user_state.get_current_phase_and_page()
        phase_name = _phase.name.lower() if hasattr(_phase, 'name') else str(_phase)
    except Exception:
        phase_name, _page = None, None

    # Only this annotator's items and the phase-page bucket. Any other id would
    # be stored, counted and scored in the admin rollups as an item the
    # annotator worked on (potato-skill audit 93). During annotation that is
    # refused like /updateinstance refuses it; on other pages (training,
    # surveys, the moment after the last item) it folds into the phase-page
    # bucket, which is stamped with the phase and page.
    from potato.interaction_tracking import PHASE_PAGE_SENTINEL
    instance_id = normalize_instance_id(data.get('instance_id'))
    if instance_id != PHASE_PAGE_SENTINEL:
        assigned_ids = user_state.get_assigned_instance_ids()
        known = (instance_id in assigned_ids if assigned_ids
                 else get_item_state_manager().has_item(instance_id))
        if not known:
            if phase_name == "annotation":
                return jsonify({"error": "Instance not assigned to user"}), 403
            instance_id = PHASE_PAGE_SENTINEL
    bd = get_or_create_behavioral_data(
        user_state.instance_id_to_behavioral_data, instance_id)
    if not hasattr(bd, 'authenticity'):
        return jsonify({"error": "Behavioral data unavailable"}), 500

    detection = au_config.get("detection", {}) or {}
    now = time_module.time()
    previous = bd.authenticity or {}
    flags_before = authenticity.flag_names(previous)
    bd.authenticity = authenticity.record_view(
        previous, view_id, snapshot,
        now=now,
        phase=phase_name,
        page=str(_page) if _page is not None else None,
        thresholds=dict(detection.get("thresholds") or {}),
        detection=detection.get("enabled", True),
    )

    # Same reasoning as track_typing: the annotator may leave without saving
    # again, and the most informative post (leaving the page) is often the last.
    # But this route is posted every few seconds while anything changes, and a
    # save rewrites the whole of user_state.json, so ordinary posts stay in
    # memory and are written at most once a minute (authenticity.py), or with
    # the next annotation save. The last post of a view (item change, leaving
    # the page) and one that changes the flags are written straight away.
    urgent = (data.get("final") is True
              or authenticity.flag_names(bd.authenticity) != flags_before)
    persisted = authenticity.persist_throttle.should_persist(
        session['username'], now=now, urgent=urgent)
    if persisted:
        try:
            get_user_state_manager().save_user_state(user_state)
        except Exception as e:
            logger.warning("Could not persist user state after authenticity flush: %s", e)

    return jsonify({"status": "ok", "persisted": persisted})


@app.route("/admin/api/authenticity", methods=["GET"])
def admin_api_authenticity():
    """
    Per-annotator authenticity rollup (page leaves, item copies, external
    pastes, automation). Admin-only. ``enabled: False`` when the feature is off.
    Also available as the ``authenticity`` key of /admin/api/behavioral_analytics.
    """
    result = admin_dashboard.get_authenticity_data()
    if isinstance(result, tuple):
        return jsonify(result[0]), result[1]
    return jsonify(result)


@app.route("/api/annotation_telemetry/<instance_id>", methods=["GET"])
def get_annotation_telemetry(instance_id):
    """Drawing-dynamics summaries for one instance, for the current user."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    user_state = get_user_state(session['username'])
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    bd = user_state.instance_id_to_behavioral_data.get(instance_id)
    summaries = {}
    if bd is not None:
        if hasattr(bd, 'annotation_telemetry'):
            summaries = bd.annotation_telemetry or {}
        elif isinstance(bd, dict):
            summaries = bd.get('annotation_telemetry', {})

    return jsonify({"instance_id": instance_id,
                    "annotation_telemetry": summaries})


@app.route("/api/typing_summary/<instance_id>", methods=["GET"])
def get_typing_summary(instance_id):
    """Typing-dynamics summaries for one instance, for the current user."""
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    user_state = get_user_state(session['username'])
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    bd = user_state.instance_id_to_behavioral_data.get(instance_id)
    summaries = {}
    if bd is not None:
        if hasattr(bd, 'typing_summaries'):
            summaries = bd.typing_summaries or {}
        elif isinstance(bd, dict):
            summaries = bd.get('typing_summaries', {})

    return jsonify({"instance_id": instance_id, "typing_summaries": summaries})


@app.route("/api/behavioral_data/<instance_id>", methods=["GET"])
def get_behavioral_data(instance_id):
    """
    Get behavioral data for a specific instance.
    Useful for debugging and analysis.
    """
    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    user_state = get_user_state(username)

    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    bd = user_state.instance_id_to_behavioral_data.get(instance_id)

    if not bd:
        return jsonify({"error": "No behavioral data for instance"}), 404

    from potato.ai.exposure import annotator_view
    if hasattr(bd, 'to_dict'):
        return jsonify(annotator_view(bd.to_dict()))
    elif isinstance(bd, dict):
        return jsonify(annotator_view(bd))
    else:
        return jsonify({"error": "Invalid behavioral data format"}), 500


@app.route("/api/schemas")
def get_annotation_schemas():
    """
    Return the annotation schema information for all annotation types.
    This provides the schema names, types, and their labels to the frontend
    and API consumers (like the user simulator).
    """
    logger.debug("=== GET_ANNOTATION_SCHEMAS START ===")

    schemas = {}
    annotation_scheme = config.get('annotation_scheme') or config.get('annotation_schemes')

    if annotation_scheme:
        # Helper function to extract labels from a schema
        def extract_labels(schema):
            labels = []
            for label in schema.get('labels', []):
                if isinstance(label, dict):
                    labels.append(label.get('name', str(label)))
                else:
                    labels.append(str(label))
            return labels

        # Keys we surface via dedicated top-level fields above, plus
        # internal/runtime keys that should never round-trip to API
        # consumers. Anything else configured on the schema (likert.size,
        # slider.min_value, process_reward.mode, code_review.verdict_options,
        # span.labels, custom plugin keys, etc.) passes through verbatim.
        _RESERVED_SCHEMA_KEYS = frozenset({
            "name",
            "annotation_type",
            "type",
            "labels",
            "description",
            # Runtime / server-side internals
            "annotation_id",
            "sequential_key_binding",
        })

        # Helper function to process a single schema
        def process_schema(schema, schema_name=None):
            name = schema_name or schema.get('name', 'unknown')
            schema_type = schema.get('annotation_type') or schema.get('type', 'unknown')

            schema_info = {
                'name': name,
                'description': schema.get('description', ''),
                'labels': extract_labels(schema),
                'type': schema_type
            }

            # Pass through every other configured key unchanged. This keeps
            # the API forward-compatible for any schema type (built-in or
            # plugin) that carries type-specific config (e.g. likert.size,
            # process_reward.mode, code_review.verdict_options). Underscore-
            # prefixed keys are treated as internal and skipped.
            for key, value in schema.items():
                if key in _RESERVED_SCHEMA_KEYS or key.startswith('_'):
                    continue
                schema_info.setdefault(key, value)

            # A cloze passage carries its answer key inline; participants can
            # call this route, so the key is masked.
            if schema_type == 'cloze' and isinstance(schema_info.get('text'), str):
                from potato.server_utils.schemas.cloze import public_text
                schema_info['text'] = public_text(schema_info['text'])

            return schema_info

        # If dict (new style), iterate items
        if isinstance(annotation_scheme, dict):
            for schema_name, schema in annotation_scheme.items():
                schemas[schema_name] = process_schema(schema, schema_name)
        # If list (legacy style), iterate list
        elif isinstance(annotation_scheme, list):
            for schema in annotation_scheme:
                schema_name = schema.get('name', 'unknown')
                schemas[schema_name] = process_schema(schema)

    logger.debug(f"Found schemas: {schemas}")
    logger.debug("=== GET_ANNOTATION_SCHEMAS END ===")
    return jsonify(schemas)

@app.route("/api/spans/<instance_id>/clear", methods=["POST"])
def clear_span_annotations(instance_id):
    """
    Clear all span annotations for a specific instance and user.
    This is useful for debugging and fixing persistent overlay issues.
    """
    logger.debug(f"=== CLEAR_SPAN_ANNOTATIONS START ===")
    logger.debug(f"Instance ID: {instance_id}")

    if 'username' not in session:
        logger.warning("Clear span annotations without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(instance_id, write=True)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # A blocked or screened-out participant changes nothing, as on the
        # other save routes; clearing was the one that still answered 200.
        from potato.server_utils.item_access import participant_problem
        problem = participant_problem(user_state, write=True)
        if problem is not None:
            return jsonify({"status": "error", "message": problem[0]}), problem[1]

        # Normalize instance_id to string
        instance_id = str(instance_id)

        # Check if instance has span annotations
        if hasattr(user_state, 'instance_id_to_span_to_value'):
            if instance_id in user_state.instance_id_to_span_to_value:
                spans_before = len(user_state.instance_id_to_span_to_value[instance_id])
                logger.debug(f"Found {spans_before} spans for instance {instance_id}")

                # Clear the spans
                del user_state.instance_id_to_span_to_value[instance_id]
                logger.debug(f"Cleared {spans_before} spans for instance {instance_id}")

                return jsonify({
                    "status": "success",
                    "message": f"Cleared {spans_before} span annotations for instance {instance_id}",
                    "spans_cleared": spans_before
                })
            else:
                logger.debug(f"No spans found for instance {instance_id}")
                return jsonify({
                    "status": "success",
                    "message": f"No span annotations found for instance {instance_id}",
                    "spans_cleared": 0
                })
        else:
            logger.debug("User state has no span annotations")
            return jsonify({
                "status": "success",
                "message": "User state has no span annotations",
                "spans_cleared": 0
            })

    except Exception as e:
        logger.error(f"Error clearing span annotations: {e}")
        return jsonify({"error": "Failed to clear span annotations"}), 500

    finally:
        logger.debug(f"=== CLEAR_SPAN_ANNOTATIONS END ===")


def _structure_prelabels(username, user_state, instance_id, which):
    """A model's links or events on this item, as prelabels, while the
    annotator has no spans and no links or events of their own here: the
    same rule as span prelabels, whose ids these refer to."""
    if (user_state.get_span_annotations(instance_id)
            or user_state.prelabels_resolved(instance_id)):
        return []
    try:
        from potato.flask_server import visible_pre_annotations  # noqa: cross-import
        from potato.server_utils import link_prelabels
        item = get_item_state_manager().get_item(instance_id)
        if item is None:
            return []
        pre_data, _, _ = visible_pre_annotations(username, instance_id, item)
        text = item.get_text() or ""
        if which == "links":
            return link_prelabels.predicted_links(pre_data, config, text)
        return link_prelabels.predicted_events(pre_data, config, text)
    except Exception:  # noqa: BLE001 - a prelabel must not break the page
        logger.debug("Could not read %s prelabels", which, exc_info=True)
        return []


@app.route("/api/answer_locks", methods=["GET", "POST"])
def answer_locks():
    """The schemes whose answer the annotator locked in on an item
    (``lock_after_answer``).

    GET ``?instance_id=`` lists them. POST ``{"instance_id", "schema"}`` locks
    one: the scheme must set ``lock_after_answer`` and have a stored answer
    on the item. A lock cannot be undone.
    """
    from potato.server_utils import answer_lock
    from potato.server_utils.schema_exclusivity import _find_scheme
    if 'username' not in session:
        return jsonify({"error": "No active session"}), 401
    body = (request.get_json(silent=True) or {}) if request.method == "POST" else {}
    if not isinstance(body, dict):
        body = {}
    instance_id = (body.get("instance_id") if request.method == "POST"
                   else request.args.get("instance_id"))
    if not isinstance(instance_id, str) or not instance_id:
        return jsonify({"error": "instance_id is required"}), 400
    owner, _collab, _refusal = _annotation_owner(instance_id, write=request.method == "POST")
    if _refusal is not None:
        return _refusal
    user_state = get_user_state_manager().get_user_state(owner)
    if user_state is None:
        return jsonify({"error": "No user state"}), 404
    if request.method == "GET":
        return jsonify({"instance_id": instance_id,
                        "locked": answer_lock.locked_schemes(user_state, instance_id)})

    schema_name = body.get("schema")
    scheme = _find_scheme(schema_name, owner) if isinstance(schema_name, str) else None
    if not answer_lock.locks_answer(scheme):
        return jsonify({"error": f"'{schema_name}' is not a scheme with lock_after_answer"}), 400
    if not answer_lock.has_stored_answer(user_state, instance_id, schema_name):
        return jsonify({"error": f"'{schema_name}' has no saved answer on this item to lock"}), 409
    if not hasattr(user_state, "add_answer_lock"):
        return jsonify({"error": "This storage backend cannot keep answer locks"}), 501
    locked = answer_lock.lock_scheme(user_state, instance_id, schema_name)
    get_user_state_manager().save_user_state(user_state)
    return jsonify({"instance_id": instance_id, "locked": locked})


@app.route("/api/links/<instance_id>")
def get_link_annotations(instance_id):
    """
    Get link annotations (span relationships) for a specific instance.

    Returns:
        JSON with link annotations for the instance.
    """
    logger.debug(f"=== GET_LINK_ANNOTATIONS START ===")
    logger.debug(f"Instance ID: {instance_id}")

    if 'username' not in session:
        logger.warning("Get link annotations without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # QC pre-annotations carry span text: only the caller's own items, or
    # a live session's (GHSA-m7j5).
    _refusal = _item_refusal_either_id(get_user_state(username), instance_id)
    if _refusal is not None:
        return _refusal
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(instance_id)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # Normalize instance_id to string
        instance_id = str(instance_id)

        # Get link annotations for this instance
        links = user_state.get_link_annotations(instance_id)

        # Convert to serializable format
        links_data = []
        for link_id, link in links.items():
            links_data.append(link.to_dict())
        if not links_data:
            links_data = _structure_prelabels(username, user_state, instance_id,
                                              "links")

        logger.debug(f"Found {len(links_data)} link annotations for instance {instance_id}")

        return jsonify({
            "status": "success",
            "instance_id": instance_id,
            "links": links_data
        })

    except Exception as e:
        logger.error(f"Error getting link annotations: {e}")
        return jsonify({"error": "Failed to get link annotations"}), 500

    finally:
        logger.debug(f"=== GET_LINK_ANNOTATIONS END ===")


@app.route("/api/links/<instance_id>/<link_id>", methods=["DELETE"])
def delete_link_annotation(instance_id, link_id):
    """
    Delete a specific link annotation.

    Args:
        instance_id: The instance ID
        link_id: The link ID to delete

    Returns:
        JSON with success/failure status.
    """
    logger.debug(f"=== DELETE_LINK_ANNOTATION START ===")
    logger.debug(f"Instance ID: {instance_id}, Link ID: {link_id}")

    if 'username' not in session:
        logger.warning("Delete link annotation without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(instance_id, write=True)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # Normalize instance_id to string
        instance_id = str(instance_id)

        # Try to remove the link
        success = user_state.remove_link_annotation(instance_id, link_id)

        if success:
            user_state.resolve_prelabels(instance_id)
            logger.debug(f"Deleted link annotation: {link_id} from instance {instance_id}")
            return jsonify({
                "status": "success",
                "message": f"Link {link_id} deleted successfully"
            })
        else:
            logger.warning(f"Link not found: {link_id} in instance {instance_id}")
            return jsonify({
                "status": "error",
                "message": f"Link {link_id} not found"
            }), 404

    except Exception as e:
        logger.error(f"Error deleting link annotation: {e}")
        return jsonify({"error": "Failed to delete link annotation"}), 500

    finally:
        logger.debug(f"=== DELETE_LINK_ANNOTATION END ===")


# ============================================================================
# Event Annotation API Routes
# ============================================================================

@app.route("/api/events/<instance_id>")
def get_event_annotations(instance_id):
    """
    Get event annotations for a specific instance.

    Returns:
        JSON with event annotations for the instance.
    """
    logger.debug(f"=== GET_EVENT_ANNOTATIONS START ===")
    logger.debug(f"Instance ID: {instance_id}")

    if 'username' not in session:
        logger.warning("Get event annotations without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(instance_id)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # Normalize instance_id to string
        instance_id = str(instance_id)

        # Verify the user is assigned this instance
        if instance_id not in user_state.get_assigned_instance_ids():
            logger.warning(f"User {username} not assigned to instance {instance_id}")
            return jsonify({"error": "Instance not assigned to user"}), 403

        # Get event annotations for this instance
        events = user_state.get_event_annotations(instance_id)

        # Convert to serializable format
        events_data = []
        for event_id, event in events.items():
            event_dict = event.to_dict()
            events_data.append(event_dict)
            logger.debug(f"  Event ID: {event_id}, data: {event_dict}")

        if not events_data:
            events_data = _structure_prelabels(username, user_state, instance_id,
                                               "events")
        logger.debug(f"Found {len(events_data)} event annotations for instance {instance_id}")
        logger.debug(f"Event IDs in storage: {list(events.keys())}")

        return jsonify({
            "status": "success",
            "instance_id": instance_id,
            "events": events_data
        })

    except Exception as e:
        logger.error(f"Error getting event annotations: {e}")
        return jsonify({"error": "Failed to get event annotations"}), 500

    finally:
        logger.debug(f"=== GET_EVENT_ANNOTATIONS END ===")


@app.route("/api/events/<instance_id>/<event_id>", methods=["DELETE"])
def delete_event_annotation(instance_id, event_id):
    """
    Delete a specific event annotation.

    Args:
        instance_id: The instance ID
        event_id: The event ID to delete

    Returns:
        JSON with success/failure status.
    """
    logger.debug(f"=== DELETE_EVENT_ANNOTATION START ===")
    logger.debug(f"Instance ID: {instance_id}, Event ID: {event_id}")

    if 'username' not in session:
        logger.warning("Delete event annotation without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']
    # On a live session page this is the team's answer (potato/collab).
    username, _collab, _refusal = _annotation_owner(instance_id, write=True)
    if _refusal is not None:
        return _refusal
    logger.debug(f"Username: {username}")

    try:
        user_state = get_user_state(username)
        if not user_state:
            logger.error(f"User state not found for user: {username}")
            return jsonify({"error": "User state not found"}), 404

        # Normalize instance_id to string
        instance_id = str(instance_id)

        # Verify the user is assigned this instance
        if instance_id not in user_state.get_assigned_instance_ids():
            logger.warning(f"User {username} not assigned to instance {instance_id}")
            return jsonify({"error": "Instance not assigned to user"}), 403

        # Try to remove the event
        success = user_state.remove_event_annotation(instance_id, event_id)

        if success:
            user_state.resolve_prelabels(instance_id)
            logger.debug(f"Deleted event annotation: {event_id} from instance {instance_id}")
            return jsonify({
                "status": "success",
                "message": f"Event {event_id} deleted successfully"
            })
        else:
            logger.warning(f"Event not found: {event_id} in instance {instance_id}")
            return jsonify({
                "status": "error",
                "message": f"Event {event_id} not found"
            }), 404

    except Exception as e:
        logger.error(f"Error deleting event annotation: {e}")
        return jsonify({"error": "Failed to delete event annotation"}), 500

    finally:
        logger.debug(f"=== DELETE_EVENT_ANNOTATION END ===")


# ============================================================================
# Entity Linking API Routes
# ============================================================================

@app.route("/api/entity_linking/search")
def entity_linking_search():
    """
    Search a knowledge base for entities matching a query.

    Query parameters:
        q: Search query string (required)
        kb: Knowledge base name (required, e.g., "wikidata", "umls")
        limit: Maximum number of results (default: 10)

    Returns:
        JSON with list of matching entities.
    """
    logger.debug(f"=== ENTITY_LINKING_SEARCH START ===")

    if 'username' not in session:
        logger.warning("Entity linking search without active session")
        return jsonify({"error": "No active session"}), 401

    query = request.args.get('q', '').strip()
    kb_name = request.args.get('kb', '').strip()
    limit = request.args.get('limit', 10, type=int)

    logger.debug(f"Query: '{query}', KB: '{kb_name}', Limit: {limit}")

    if not query:
        return jsonify({"error": "Search query 'q' is required"}), 400

    if not kb_name:
        return jsonify({"error": "Knowledge base 'kb' is required"}), 400

    try:
        from potato.knowledge_base import get_kb_manager

        kb_manager = get_kb_manager()
        results = kb_manager.search(query, kb_name, limit=limit)

        # Convert to serializable format
        entities = [entity.to_dict() for entity in results]

        logger.debug(f"Found {len(entities)} entities for query '{query}'")

        return jsonify({
            "status": "success",
            "query": query,
            "kb": kb_name,
            "results": entities
        })

    except Exception as e:
        logger.error(f"Error in entity linking search: {e}")
        return jsonify({"error": "Search failed"}), 500

    finally:
        logger.debug(f"=== ENTITY_LINKING_SEARCH END ===")


@app.route("/api/entity_linking/entity/<kb_name>/<entity_id>")
def entity_linking_get_entity(kb_name, entity_id):
    """
    Get detailed information about a specific entity.

    Args:
        kb_name: Knowledge base name (e.g., "wikidata", "umls")
        entity_id: Entity ID within the knowledge base (e.g., "Q937")

    Returns:
        JSON with entity details.
    """
    logger.debug(f"=== ENTITY_LINKING_GET_ENTITY START ===")
    logger.debug(f"KB: {kb_name}, Entity ID: {entity_id}")

    if 'username' not in session:
        logger.warning("Entity linking get_entity without active session")
        return jsonify({"error": "No active session"}), 401

    try:
        from potato.knowledge_base import get_kb_manager

        kb_manager = get_kb_manager()
        client = kb_manager.get_client(kb_name)

        if not client:
            return jsonify({"error": f"Knowledge base '{kb_name}' not configured"}), 404

        entity = client.get_entity(entity_id)

        if not entity:
            return jsonify({"error": f"Entity '{entity_id}' not found"}), 404

        logger.debug(f"Found entity: {entity.label}")

        return jsonify({
            "status": "success",
            "entity": entity.to_dict()
        })

    except Exception as e:
        logger.error(f"Error getting entity: {e}")
        return jsonify({"error": "Failed to get entity"}), 500

    finally:
        logger.debug(f"=== ENTITY_LINKING_GET_ENTITY END ===")


@app.route("/api/entity_linking/configured_kbs")
def entity_linking_configured_kbs():
    """
    Get list of configured knowledge bases.

    Returns:
        JSON with list of available knowledge base names and types.
    """
    logger.debug(f"=== ENTITY_LINKING_CONFIGURED_KBS START ===")

    if 'username' not in session:
        logger.warning("Entity linking configured_kbs without active session")
        return jsonify({"error": "No active session"}), 401

    try:
        from potato.knowledge_base import get_kb_manager

        kb_manager = get_kb_manager()
        kb_names = kb_manager.list_clients()

        # Get config info for each KB
        kbs = []
        for name in kb_names:
            config = kb_manager.get_config(name)
            if config:
                kbs.append({
                    "name": name,
                    "type": config.kb_type,
                    "language": config.language
                })

        logger.debug(f"Found {len(kbs)} configured knowledge bases")

        return jsonify({
            "status": "success",
            "knowledge_bases": kbs
        })

    except Exception as e:
        logger.error(f"Error getting configured KBs: {e}")
        return jsonify({"error": "Failed to get configured KBs"}), 500

    finally:
        logger.debug(f"=== ENTITY_LINKING_CONFIGURED_KBS END ===")


@app.route("/api/entity_linking/update_span", methods=["POST"])
def entity_linking_update_span():
    """
    Update a span annotation with entity linking information.

    Request body:
        instance_id: Instance ID
        span_id: Span annotation ID
        kb_id: Knowledge base entity ID
        kb_source: Knowledge base source name
        kb_label: Human-readable entity label

    Returns:
        JSON with success/failure status.
    """
    logger.debug(f"=== ENTITY_LINKING_UPDATE_SPAN START ===")

    if 'username' not in session:
        logger.warning("Entity linking update_span without active session")
        return jsonify({"error": "No active session"}), 401

    username = session['username']

    try:
        data = request.json
        instance_id = data.get('instance_id')
        span_id = data.get('span_id')
        kb_id = data.get('kb_id')
        kb_source = data.get('kb_source')
        kb_label = data.get('kb_label')

        logger.debug(f"Updating span {span_id} with KB: {kb_source}:{kb_id}")

        if not instance_id or not span_id:
            return jsonify({"error": "instance_id and span_id are required"}), 400

        # Validate string types and enforce length limits
        MAX_FIELD_LEN = 1024
        for field_name, field_val in [("span_id", span_id), ("kb_id", kb_id),
                                       ("kb_source", kb_source), ("kb_label", kb_label)]:
            if field_val is not None and (not isinstance(field_val, str) or len(field_val) > MAX_FIELD_LEN):
                return jsonify({"error": f"Invalid {field_name}"}), 400

        # On a live session page this is the team's answer (potato/collab).
        username, _collab, _refusal = _annotation_owner(str(instance_id), write=True)
        if _refusal is not None:
            return _refusal
        user_state = get_user_state(username)
        if not user_state:
            return jsonify({"error": "User state not found"}), 404

        # Get span annotations for this instance
        span_annotations = user_state.get_span_annotations(str(instance_id))

        # Debug: Log all existing span IDs
        existing_ids = []
        for span_key, span in span_annotations.items():
            if hasattr(span_key, 'get_id'):
                existing_ids.append(span_key.get_id())
            elif isinstance(span_key, dict):
                existing_ids.append(span_key.get('id', 'no-id'))
        logger.debug(f"Looking for span_id={span_id}, existing IDs: {existing_ids}")

        # Find the span with matching ID
        # Note: span_key is the SpanAnnotation object, span is the value
        updated = False
        for span_key, span_value in span_annotations.items():
            if hasattr(span_key, 'get_id') and span_key.get_id() == span_id:
                # Update the span's KB link
                span_key.set_entity_link(kb_id, kb_source, kb_label)
                updated = True
                logger.debug(f"Updated span {span_id} with entity link")
                break
            elif isinstance(span_key, dict) and span_key.get('id') == span_id:
                span_key['kb_id'] = kb_id
                span_key['kb_source'] = kb_source
                span_key['kb_label'] = kb_label
                updated = True
                logger.debug(f"Updated span dict {span_id} with entity link")
                break

        if not updated:
            return jsonify({"error": f"Span {span_id} not found"}), 404

        return jsonify({
            "status": "success",
            "message": f"Span {span_id} linked to {kb_source}:{kb_id}"
        })

    except Exception as e:
        logger.error(f"Error updating span with entity link: {e}")
        return jsonify({"error": "Failed to update span"}), 500

    finally:
        logger.debug(f"=== ENTITY_LINKING_UPDATE_SPAN END ===")


@app.route("/api/waveform/<cache_key>")
def get_waveform_data(cache_key):
    """
    Serve pre-computed waveform data for audio annotation.

    This endpoint serves .dat waveform files generated by the WaveformService.
    The cache_key is an MD5 hash of the audio file path.

    Args:
        cache_key: The MD5 hash identifying the cached waveform file

    Returns:
        The binary waveform data file, or an error response
    """
    logger.debug(f"=== GET_WAVEFORM_DATA START ===")
    logger.debug(f"Cache key: {cache_key}")

    try:
        # Import waveform service
        from potato.server_utils.waveform_service import get_waveform_service

        waveform_service = get_waveform_service()
        if not waveform_service:
            logger.warning("WaveformService not initialized")
            return jsonify({"error": "Waveform service not available"}), 503

        # A cache key is an md5 hex digest (WaveformService._get_cache_key).
        # Anything else is not a key, and send_from_directory keeps the name
        # inside the cache folder. The route needs no login, so the key is
        # checked here rather than trusted to the URL converter.
        if not re.fullmatch(r"[0-9a-f]{32}", cache_key or ""):
            return jsonify({"error": "Waveform data not found"}), 404

        from flask import send_from_directory
        from werkzeug.exceptions import NotFound
        try:
            return send_from_directory(
                waveform_service.cache_dir, f"{cache_key}.dat",
                mimetype='application/octet-stream', as_attachment=False)
        except NotFound:
            logger.warning("Waveform file not found for key %s", cache_key)
            return jsonify({"error": "Waveform data not found"}), 404

    except Exception as e:
        logger.error(f"Error serving waveform data: {e}")
        return jsonify({"error": "Failed to serve waveform data"}), 500

    finally:
        logger.debug(f"=== GET_WAVEFORM_DATA END ===")


@app.route("/api/waveform/generate", methods=["POST"])
@media_login_required
def generate_waveform():
    """
    Generate waveform data for an audio file.

    This endpoint triggers waveform generation for a given audio URL.
    It can be called by the frontend when the audio loads.

    Request body:
        audio_url: URL or path of the audio file

    Returns:
        JSON with the waveform URL or error message
    """
    logger.debug(f"=== GENERATE_WAVEFORM START ===")

    try:
        data = request.get_json()
        if not data or 'audio_url' not in data:
            return jsonify({"error": "audio_url is required"}), 400

        audio_url = data['audio_url']
        logger.debug(f"Generating waveform for: {audio_url}")

        # Import waveform service
        from potato.server_utils.waveform_service import get_waveform_service

        waveform_service = get_waveform_service()
        if not waveform_service:
            logger.warning("WaveformService not initialized")
            return jsonify({
                "error": "Waveform service not available",
                "use_client_fallback": True
            }), 503

        # Check if we should use client-side fallback
        if not waveform_service.is_available:
            return jsonify({
                "use_client_fallback": True,
                "message": "Server-side waveform generation not available"
            })

        # Get or generate waveform
        waveform_path = waveform_service.get_waveform_path(audio_url)
        if waveform_path:
            waveform_url = waveform_service.get_waveform_url(audio_url)
            logger.debug(f"Waveform available at: {waveform_url}")
            return jsonify({
                "waveform_url": waveform_url,
                "use_client_fallback": False
            })
        else:
            logger.warning(f"Failed to generate waveform for: {audio_url}")
            return jsonify({
                "use_client_fallback": True,
                "message": "Waveform generation failed, use client-side fallback"
            })

    except Exception as e:
        logger.exception("Error generating waveform")
        return jsonify({
            "error": "Failed to generate waveform; see the server log",
            "use_client_fallback": True
        }), 500

    finally:
        logger.debug(f"=== GENERATE_WAVEFORM END ===")


@app.route("/api/video/metadata", methods=["POST"])
@media_login_required
def get_video_metadata():
    """
    Get metadata for a video file.

    This endpoint returns video metadata including duration, FPS, and resolution.
    It can be called by the frontend when a video loads to get frame-accurate
    timing information for video annotation.

    Request body:
        video_url: URL or path of the video file

    Returns:
        JSON with video metadata:
        - duration: Video duration in seconds
        - fps: Frames per second (estimated if not available)
        - width: Video width in pixels
        - height: Video height in pixels
        - frame_count: Total number of frames (if calculable)
    """
    logger.debug("=== GET_VIDEO_METADATA START ===")

    try:
        data = request.get_json()
        if not data or 'video_url' not in data:
            return jsonify({"error": "Missing video_url parameter"}), 400

        video_url = data['video_url']
        logger.debug(f"Video URL: {video_url}")

        # For now, return a basic response that the frontend can use
        # The actual video metadata will be determined by the browser
        # since we don't have ffprobe installed by default
        return jsonify({
            "status": "ok",
            "message": "Video metadata should be retrieved client-side",
            "video_url": video_url,
            "use_client_detection": True
        })

    except Exception as e:
        logger.exception("Error getting video metadata")
        return jsonify({"error": "Error getting video metadata; see the server log"}), 500

    finally:
        logger.debug("=== GET_VIDEO_METADATA END ===")


@app.route("/api/video/waveform/generate", methods=["POST"])
@media_login_required
def generate_video_waveform():
    """
    Generate waveform data from a video file's audio track.

    This endpoint triggers waveform generation for a video's audio track.
    It reuses the existing audio waveform generation infrastructure.

    Request body:
        video_url: URL or path of the video file

    Returns:
        JSON with waveform status and cache key (if successful)
    """
    logger.debug("=== GENERATE_VIDEO_WAVEFORM START ===")

    try:
        data = request.get_json()
        if not data or 'video_url' not in data:
            return jsonify({"error": "Missing video_url parameter"}), 400

        video_url = data['video_url']
        logger.debug(f"Video URL for waveform: {video_url}")

        # Use the initialised service. Building a new one per request gave
        # every call its own `WaveformService initialized:` line and a
        # `waveform_cache` path relative to whatever the process CWD happened
        # to be, so two requests could disagree about where the cache lives.
        try:
            from potato.server_utils.waveform_service import (
                WaveformService, get_waveform_service,
            )

            waveform_service = get_waveform_service()
            if waveform_service is None:
                waveform_service = WaveformService(
                    cache_dir=config.get("waveform_cache_dir", "waveform_cache"),
                    task_dir=config.get("task_dir", "."),
                )

            # `generate_waveform` never existed on WaveformService, so this
            # route answered 500 for every request in every format -- including
            # a video with a real audio track, which is the case it exists for.
            # The method that does the work is `get_waveform_url`; audiowaveform
            # reads the audio track out of a video container directly.
            waveform_url = waveform_service.get_waveform_url(video_url)

            if waveform_url:
                return jsonify({"status": "ready", "waveform_url": waveform_url})

            # No waveform: either audiowaveform is absent or the file has no
            # readable audio track. Both are ordinary, and the client can draw
            # its own -- so this is a 200 with a reason, not a failure.
            return jsonify({
                "status": "unavailable",
                "message": ("No waveform could be generated for this video. "
                            "Either audiowaveform is not installed or the file "
                            "has no readable audio track."),
                "use_client_fallback": True,
            })

        except ImportError:
            logger.warning("WaveformService not available for video waveform generation")
            return jsonify({
                "status": "unavailable",
                "message": "Waveform service not available",
                "use_client_fallback": True
            })

    except Exception as e:
        # A 500 carrying `use_client_fallback: True` reads as a routine
        # degradation on the client, which is how a route that had never
        # worked went unnoticed. The status code is the failure; the body says
        # what broke.
        logger.exception("Error generating video waveform")
        return jsonify({"status": "error",
                        "error": "Generating the video waveform failed; see the server log"}), 500

    finally:
        logger.debug("=== GENERATE_VIDEO_WAVEFORM END ===")


@app.route("/api/audio/proxy")
@media_login_required
def audio_proxy():
    """
    Proxy an external audio file so the browser can read it for waveform
    generation without tripping CORS. Supports Range requests for seeking.

    The URL comes from the caller, so it goes through the SSRF guard: this
    endpoint used to accept any http(s) URL without authentication and return
    the body, which made the server a reader for anything it could reach,
    including cloud metadata and loopback-bound admin interfaces.

    Query parameters:
        url: The external audio URL to fetch
    """
    from potato.server_utils.url_guard import (
        URLNotAllowed, fetch, read_capped, DEFAULT_MAX_BYTES,
    )
    import requests as req

    audio_url = request.args.get('url')
    if not audio_url:
        return jsonify({"error": "Missing url parameter"}), 400

    headers = {}
    if 'Range' in request.headers:
        headers['Range'] = request.headers['Range']

    try:
        response = fetch(
            audio_url, headers=headers, timeout=30,
            allowlist=_media_url_allowlist(),
        )
    except URLNotAllowed as e:
        logger.warning("Blocked audio proxy request to %s: %s", audio_url, e)
        return jsonify({"error": "URL not allowed"}), 403
    except req.exceptions.Timeout:
        logger.error("Timeout fetching audio: %s", audio_url)
        return jsonify({"error": "Request timed out"}), 504
    except req.exceptions.RequestException as e:
        logger.error("Error fetching audio %s: %s", audio_url, e)
        return jsonify({"error": "Failed to fetch audio"}), 502

    try:
        body = read_capped(response, DEFAULT_MAX_BYTES)
    except URLNotAllowed as e:
        logger.warning("Audio proxy response too large for %s: %s", audio_url, e)
        return jsonify({"error": "Response too large"}), 502
    finally:
        response.close()

    flask_response = make_response(body)
    # The upstream's type is the remote host's to choose. Passed through, a
    # page served as text/html or image/svg+xml ran its script on this
    # origin with the visitor's session: one link to an admin was enough.
    # Only audio and video go out as themselves, and nothing is sniffed or
    # run (as /api/web_agent/proxy already does).
    flask_response.headers['Content-Type'] = _proxied_media_type(
        response.headers.get('Content-Type'))
    flask_response.headers['X-Content-Type-Options'] = 'nosniff'
    flask_response.headers['Content-Security-Policy'] = "sandbox; default-src 'none'"
    # No Access-Control-Allow-Origin: every caller is the annotation page on
    # this same origin, and the wildcard let any site read proxied content
    # through a logged-in user's browser.
    flask_response.headers['Cache-Control'] = 'private, max-age=3600'
    flask_response.headers['Accept-Ranges'] = 'bytes'
    flask_response.headers['Content-Length'] = str(len(body))

    if response.status_code == 206:
        flask_response.status_code = 206
        if 'Content-Range' in response.headers:
            flask_response.headers['Content-Range'] = response.headers['Content-Range']

    return flask_response


@app.route("/api/ai_assistant", methods=["GET"])
def ai_assistant():
    annotation_id_str = request.args.get("annotationId")
    logger.debug(f"[AI Assistant] Request for annotationId={annotation_id_str}")

    # Handle null/None/invalid annotation IDs
    if annotation_id_str is None or annotation_id_str == "null" or annotation_id_str == "":
        logger.debug("[AI Assistant] Invalid annotation ID - returning empty")
        return jsonify({"html": "", "error": None})

    try:
        annotation_id = int(annotation_id_str)
    except (ValueError, TypeError):
        logger.debug("[AI Assistant] Failed to parse annotation ID")
        return jsonify({"html": "", "error": None})

    username = session['username']
    # annotation_id is positional within the schemes this user sees, so resolve
    # against the user's cohort schemes (falls back to the global list).
    try:
        from potato.server_utils.cohort_schemes import get_cohort_scheme_resolver
        _user_schemes = get_cohort_scheme_resolver().get_schemes_for_user(username)
    except Exception:
        _user_schemes = config.get("annotation_schemes", [])

    # Check if annotation_id is valid
    if annotation_id < 0 or annotation_id >= len(_user_schemes):
        logger.debug(f"[AI Assistant] annotation_id {annotation_id} out of range")
        return jsonify({"html": "", "error": None})

    user_state = get_user_state(username)
    # The item is addressed by id; `special_include` is keyed by page number,
    # so the position goes along separately. They coincide only under
    # `fixed_order`.
    instance = user_state.get_current_instance_id()
    page_index = user_state.get_current_instance_index()
    annotation_type = _user_schemes[annotation_id]["annotation_type"]
    blind = _engine_blind_refusal(username, instance)
    if blind is not None:
        return blind
    # No hint buttons on an item the calibrated decision model is sure of
    # (assist_policy escalation; potato/ai/assist_router.py).
    from potato.ai.assist_router import withhold_generative
    if withhold_generative(config, user_state, username, instance,
                           _user_schemes[annotation_id].get("name"), "suggestion"):
        return jsonify({"html": "", "error": None})

    result = generate_ai_help_html(instance, annotation_id, annotation_type,
                                   page_index=page_index)
    logger.debug(f"[AI Assistant] Result for instance={instance}, annotation_id={annotation_id}, type={annotation_type}: '{result[:100] if result else 'empty'}...'")
    return result


def admin_reset_password():
    """Admin API to reset a user's password.

    Requires X-API-Key header. Takes JSON body with username and new_password.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="manage_users"):
        return jsonify({"error": "Unauthorized - valid API key required"}), 403

    data = request.get_json()
    if not data:
        return jsonify({"error": "JSON body required"}), 400

    username = data.get("username")
    new_password = data.get("new_password")

    if not username or not new_password:
        return jsonify({"error": "username and new_password are required"}), 400

    user_authenticator = UserAuthenticator.get_instance()
    if not user_authenticator.is_valid_username(username):
        return jsonify({"error": f"User '{username}' does not exist"}), 404
    if not user_authenticator.has_settable_password(username):
        return jsonify({"error": f"'{username}' signs in through SSO; its "
                                 f"password is managed by the identity provider"}), 409

    if user_authenticator.update_password(username, new_password):
        # A new password ends the sessions signed in with the old one, and
        # the API tokens issued under it.
        from potato.server_utils.session_revocation import revoke as _revoke
        _revoke(config, username)
        from potato.server_utils.user_tokens import revoke_all_for_user
        revoke_all_for_user(config, username, by="password reset")
        user_authenticator.save_user_config()
        return jsonify({"status": "success", "message": f"Password reset for '{username}'"})
    else:
        return jsonify({"error": "Failed to reset password"}), 500


def admin_create_reset_token():
    """Admin API to generate a password reset token for a user.

    Requires X-API-Key header. Takes JSON body with username and optional ttl_hours.
    Returns the reset link and token.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="manage_users"):
        return jsonify({"error": "Unauthorized - valid API key required"}), 403

    data = request.get_json()
    if not data:
        return jsonify({"error": "JSON body required"}), 400

    username = data.get("username")
    ttl_hours = data.get("ttl_hours", 24)

    if not username:
        return jsonify({"error": "username is required"}), 400

    user_authenticator = UserAuthenticator.get_instance()
    # A name the config gives a role cannot be registered by its owner (see
    # /register), so the administrator issues it here: the account is
    # created with an unusable password, and the link sets the real one.
    # The same holds for a name that already owns annotations with no
    # account, such as a coder loaded from human_annotations_file: /register
    # refuses it so a stranger cannot adopt that work, and this is the way in.
    from potato.server_utils.rbac import is_reserved_username
    if (not user_authenticator.is_valid_username(username)
            and (is_reserved_username(username)
                 or _username_owns_annotations(username))):
        import secrets as _secrets
        created = user_authenticator.add_user(username, _secrets.token_urlsafe(32))
        if created != "Success":
            return jsonify({"error": created}), 400
        user_authenticator.save_user_config()
    if (user_authenticator.is_valid_username(username)
            and not user_authenticator.has_settable_password(username)):
        return jsonify({"error": f"'{username}' signs in through SSO; its "
                                 f"password is managed by the identity provider"}), 409
    token = user_authenticator.create_reset_token(username, ttl_hours=ttl_hours)

    if token is None:
        return jsonify({"error": f"User '{username}' does not exist"}), 404

    reset_link = f"{request.host_url.rstrip('/')}/reset/{token}"
    return jsonify({
        "status": "success",
        "reset_link": reset_link,
        "token": token,
        "expires_in_hours": ttl_hours
    })


def forgot_password():
    """Self-service forgot password page.

    Potato does not send email, so there is no channel that proves the
    requester owns the account. The page therefore never creates or shows a
    reset token: it tells the annotator to ask an administrator, who can issue
    a link with ``POST /admin/create_reset_token`` or reset the password with
    ``potato reset-password``.

    GET: Show the forgot password form.
    POST: Show the same instructions for any username.
    """
    if request.method == "GET":
        return render_template("forgot_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"))

    username = request.form.get("username", "").strip()
    if not username:
        return render_template("forgot_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             error="Please enter your username.")

    # Same response whether or not the user exists, to prevent enumeration.
    # No token is created here: a link handed to whoever typed the username
    # would let anyone reset any account.
    logger.info("Password reset requested via /forgot-password; "
                "an administrator must issue the reset link")
    return render_template("forgot_password.html",
                         title=config.get("annotation_task_name", "Annotation Platform"),
                         success=True)


def reset_password_with_token(token):
    """Self-service password reset using a token.

    GET: Show the reset form if token is valid.
    POST: Process the new password.
    """
    user_authenticator = UserAuthenticator.get_instance()

    if request.method == "GET":
        username = user_authenticator.validate_reset_token(token)
        if not username:
            return render_template("reset_password.html",
                                 title=config.get("annotation_task_name", "Annotation Platform"),
                                 error="This reset link is invalid or has expired.",
                                 token_invalid=True)
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             token=token,
                             username=username)

    # POST
    new_password = request.form.get("password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not new_password:
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             token=token,
                             error="Password cannot be empty.")

    if new_password != confirm_password:
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             token=token,
                             error="Passwords do not match.")

    # A link that cannot work is refused before it is spent.
    pending = user_authenticator.validate_reset_token(token)
    if pending and not user_authenticator.has_settable_password(pending):
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             error="This account signs in through single sign-on, so its "
                                   "password cannot be reset here.",
                             token_invalid=True)

    # Consume token (single-use)
    username = user_authenticator.consume_reset_token(token)
    if not username:
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             error="This reset link is invalid or has expired.",
                             token_invalid=True)

    if user_authenticator.update_password(username, new_password):
        # A new password ends the sessions signed in with the old one, and
        # the API tokens issued under it.
        from potato.server_utils.session_revocation import revoke as _revoke
        _revoke(config, username)
        from potato.server_utils.user_tokens import revoke_all_for_user
        revoke_all_for_user(config, username, by="password reset")
        user_authenticator.save_user_config()
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             success=True)
    else:
        return render_template("reset_password.html",
                             title=config.get("annotation_task_name", "Annotation Platform"),
                             token=token,
                             error="Failed to reset password. Please try again.")



def _warn_if_span_exceeds_text(instance_id, span_data):
    """Log a span whose ``end`` runs past the field it indexes.

    Offsets arrive from the browser and are read back in Python, and the two
    count characters differently: a DOM Range counts UTF-16 code units, so one
    emoji costs two, while ``len()`` counts code points. When those spaces
    disagree the corruption is silent -- the exporter slices the shifted range
    and writes out neighbouring characters -- and the one observable symptom is
    an ``end`` past the end of the string. Say so rather than storing it
    quietly; the span itself is kept, because refusing it would discard an
    annotator's work over an offset the server cannot re-derive.
    """
    try:
        end = int(span_data.get("end"))
    except (TypeError, ValueError):
        return
    try:
        item = get_item_state_manager().find_item(str(instance_id))
    except Exception:  # noqa: BLE001 - a diagnostic must never break a save
        return
    # `get_data()`, not `.data`: Item exposes its payload through the accessor,
    # and `__getattr__` resolves unknown names against the data dict itself, so
    # `getattr(item, "data", None)` returns None for every item that has no
    # field literally called "data" -- which is all of them.
    data = item.get_data() if item is not None else None
    if not isinstance(data, dict):
        return
    field = span_data.get("target_field") or (
        (config.get("item_properties", {}) or {}).get("text_key", "text"))
    source = data.get(field)
    if not isinstance(source, str) or end <= len(source):
        return
    logger.warning(
        "Span on %s (%s:%s) ends at %d but field %r is only %d characters. "
        "The stored offsets index text that does not exist; anything slicing "
        "them -- exports, span IAA, adjudication -- will read the wrong "
        "characters.",
        instance_id, span_data.get("schema"), span_data.get("name"),
        end, field, len(source))


def _end_machine_id_sessions():
    """End a web session under a declared machine's id.

    /register and /auth refuse the id by name. This catches every other way
    in: single sign-on, crowd links, an account made before the declaration.
    The MCP handlers act as the machine through in-process requests marked in
    the WSGI environ, which no client header can set.
    """
    username = session.get("username")
    if username is None or request.environ.get("potato.mcp_internal"):
        return None
    if request.path.startswith("/static/"):
        return None
    from potato.annotator_origin import web_login_refused
    if not web_login_refused(config, username):
        return None
    logger.warning("Ended a web session as '%s': it is a declared machine "
                   "annotator", username)
    session.clear()
    if request.path in ("/", "/auth", "/register"):
        return render_template(
            "home.html", login_error="That username is reserved on this task.",
            title=config.get("annotation_task_name", "Annotation Platform"),
            require_password=config.get("require_password", True)), 403
    return redirect(url_for("home"))


def configure_routes(flask_app, app_config):
    """
    Initialize the Flask routes with the given Flask app instance
    and configuration.

    This function is called by flask_server.py when initializing the application.

    Args:
        flask_app: The Flask application instance
        app_config: The application configuration
    """
    global app, config
    app = flask_app
    config = app_config

    # Set up session configuration
    from potato.server_utils.session_config import configure_session
    configure_session(app, config)

    # Personal API tokens: a bearer token signs a request in as its owner,
    # ahead of every other gate, and never sets a session cookie. After
    # configure_session, so the cookie suppression wraps the interface in use.
    from potato.server_utils.user_tokens import install as _install_token_auth
    _install_token_auth(app)
    if "user_tokens" not in app.blueprints:
        from potato.server_utils.user_token_routes import user_tokens_bp
        app.register_blueprint(user_tokens_bp)

    # Opt-in security headers and HTTPS redirect (installed after the token
    # gate so a redirect, when on, runs first of all).
    from potato.server_utils.security_headers import install as _install_security_headers
    _install_security_headers(app, config)

    # Who exported, who changed assignment: every admin write and export.
    from potato.server_utils.admin_audit import admin_audit_bp, install as _install_admin_audit
    _install_admin_audit(app)
    if "admin_audit" not in app.blueprints:
        app.register_blueprint(admin_audit_bp)

    # No session under a declared machine's id, however it started. Here
    # rather than in flask_server's idle gate so the test harness, which
    # builds its app through this function only, runs it too.
    if not getattr(app, "_potato_machine_session_gate", False):
        app.before_request(_end_machine_id_sessions)
        app._potato_machine_session_gate = True

    # An admin write or export needs more than the dashboard's read access,
    # on every admin route at once (GHSA-ch53). See admin_permissions.
    if not getattr(app, "_potato_admin_permission_floor", False):
        from potato.server_utils.admin_permissions import admin_permission_floor
        app.before_request(admin_permission_floor)
        app._potato_admin_permission_floor = True

    # No request body without a limit. Nothing capped one, so any signed-in
    # client could post a body as large as memory allowed, to every route.
    # `max_request_mb` (default 64) is the ceiling; the runtime routes, which
    # take a whole experiment's data, keep their own larger one.
    _max_mb = config.get("max_request_mb", 64)
    try:
        app.config["MAX_CONTENT_LENGTH"] = int(float(_max_mb) * 1024 * 1024)
    except (TypeError, ValueError):
        app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
    if not getattr(app, "_potato_body_limit_override", False):
        app.before_request(_raise_body_limit_for_runtime_data)
        app._potato_body_limit_override = True

    # Admin pages are not framed by other sites (clickjacking). Annotation
    # pages stay frameable: crowd platforms show them in an iframe.
    if not getattr(app, "_potato_admin_frame_guard", False):
        app.after_request(_admin_frame_guard)
        app._potato_admin_frame_guard = True

    # Sessions ended on the server: logout and a password change end every
    # copy of the user's cookie, not only the browser's own.
    if not getattr(app, "_potato_session_revocation", False):
        from potato.server_utils.session_revocation import session_gate, stamp_sign_in
        app.before_request(session_gate(config))
        app.after_request(stamp_sign_in)
        app._potato_session_revocation = True

    # One cross-site check for every state-changing route, not 66 of them.
    if not getattr(app, "_potato_csrf_origin_gate", False):
        from potato.server_utils.csrf_gate import csrf_origin_gate
        app.before_request(csrf_origin_gate)
        app._potato_csrf_origin_gate = True

    # A per-user ceiling on the AI calls an annotator's page can make. After
    # the cross-site check, so a forged request is refused before it counts
    # against the victim's limit.
    from potato.server_utils.ai_rate_limit import ai_rate_limit, reset as _reset_ai_calls
    _reset_ai_calls()  # a new app (a restart, a test server) starts counting afresh
    from potato.server_utils import sign_in_throttle as _sign_in_throttle
    _sign_in_throttle.reset()
    if not getattr(app, "_potato_ai_rate_limit", False):
        app.before_request(ai_rate_limit)
        app._potato_ai_rate_limit = True

    # Study media needs a session (route audit, December 2026).
    if not getattr(app, "_potato_media_login_gate", False):
        from potato.server_utils.media_access import media_login_gate
        app.before_request(media_login_gate)
        # After the login gate: a file an item names goes to people who
        # have that item (server_utils/media_item_access.py).
        from potato.server_utils.media_item_access import media_item_gate
        app.before_request(media_item_gate)
        app._potato_media_login_gate = True

    # Content-hashed static URLs + immutable caching for them. Here rather than
    # in configure_app so the in-process test harness gets it too.
    from potato.server_utils.static_assets import register_static_asset_caching
    register_static_asset_caching(app)

    # Dataset publishing blueprint. Registered here (not only in configure_app) so
    # it exists on both the live server and the in-process test harness, which build
    # the app through configure_routes but not configure_app.
    try:
        from potato.publish.manager import (get_publish_manager,
                                             init_publish_manager)
        from potato.publish.routes import publish_bp
        if get_publish_manager() is None:
            init_publish_manager(config)
        if "publish" not in app.blueprints:
            app.register_blueprint(publish_bp)
    except Exception as e:
        logger.warning("Could not register dataset-publishing blueprint: %s", e)

    # Register all routes with the flask app instance
    app.add_url_rule("/media/<path:filepath>", "serve_media", serve_media)
    if not getattr(app, "_potato_media_nosniff", False):
        app._potato_media_nosniff = True
        app.after_request(_media_nosniff)
    # Transcoding proxy for formats no browser displays (TIFF, HEIC, RAW,
    # ProRes, MKV). Imported here rather than at module scope so a server with
    # neither Pillow nor ffmpeg starts exactly as fast as before.
    try:
        from potato.media.routes import register_media_routes
        register_media_routes(app, config)
    except Exception as e:
        logger.warning("Could not register media proxy routes: %s", e)
    # Embodied episode manifests. Imported here for the same reason: the
    # readers pull pyarrow / h5py lazily and a server annotating text must not
    # pay for either at boot.
    try:
        from potato.episodes.routes import register_episode_routes
        register_episode_routes(app, config)
    except Exception as e:
        logger.warning("Could not register episode routes: %s", e)
    # World-model rollout sets. No optional dependency of its own, but it is
    # registered alongside the other media-shaped routes so the whole family
    # is in one place.
    try:
        from potato.rollouts.routes import register_rollout_routes
        register_rollout_routes(app, config)
    except Exception as e:
        logger.warning("Could not register rollout routes: %s", e)
    # Runtime phase pages (`type: jspsych`, `type: osweb`, ...), and the
    # large browser libraries installed with `potato vendor fetch`.
    try:
        from potato.runtimes.routes import register_runtime_routes
        register_runtime_routes(app, config)
    except Exception as e:
        logger.warning("Could not register runtime phase routes: %s", e)
    try:
        from potato.vendoring.routes import register_vendor_routes
        register_vendor_routes(app)
    except Exception as e:
        logger.warning("Could not register fetched-vendor routes: %s", e)
    # Listening tests (MUSHRA, ACR, ABX, ...): trial plans and blinded audio.
    try:
        from potato.listening.routes import register_listening_routes
        register_listening_routes(app, config)
    except Exception as e:
        logger.warning("Could not register listening-test routes: %s", e)
    # time_series display: decimated signal windows and interval_label pre-annotations.
    try:
        from potato.science.signal_routes import register_signal_routes
        register_signal_routes(app, config)
    except Exception as e:
        logger.warning("Could not register signal routes: %s", e)
    # Spectrum display: zoomed-in points and region integrals.
    try:
        from potato.science.spectrum_routes import register_spectrum_routes
        register_spectrum_routes(app, config)
    except Exception as e:
        logger.warning("Could not register spectrum routes: %s", e)
    # Multichannel microscopy: composited tiles, label rasters, cell tables.
    try:
        from potato.science.microscopy_routes import register_microscopy_routes
        register_microscopy_routes(app, config)
    except Exception as e:
        logger.warning("Could not register microscopy routes: %s", e)
    # FITS cutouts (fits_cutout display): cached PNGs.
    try:
        from potato.science.astro import register_astro_routes
        register_astro_routes(app, config)
    except Exception as e:
        logger.warning("Could not register FITS cutout routes: %s", e)
    # Grounding evaluation: the current item's referring expressions.
    try:
        from potato.grounding.routes import register_grounding_routes
        register_grounding_routes(app, config)
    except Exception as e:
        logger.warning("Could not register grounding routes: %s", e)
    # Ontology-backed labels: term search (file or proxied OLS4).
    try:
        from potato.ontology.routes import register_ontology_routes
        register_ontology_routes(app, config)
    except Exception as e:
        logger.warning("Could not register ontology routes: %s", e)
    # Scheduled sessions (waves, experience sampling, Delphi) and their
    # notification thread, started here so both serving paths get it.
    try:
        from potato.scheduling.routes import register_scheduling_routes
        register_scheduling_routes(app, config)
    except Exception as e:
        logger.warning("Could not register scheduling routes: %s", e)
    try:
        # KaTeX settings for every page built on the base template (both
        # render paths); see potato/math_rendering.py.
        from potato.math_rendering import register_math_context
        register_math_context(app)
    except Exception as e:
        logger.warning("Could not register math rendering: %s", e)
    app.add_url_rule(
        "/screenshots/<path:filepath>",
        "serve_trace_screenshot",
        serve_trace_screenshot,
    )
    app.add_url_rule("/", "home", home, methods=["GET", "POST"])
    app.add_url_rule("/auth", "auth", auth, methods=["GET", "POST"])
    app.add_url_rule("/passwordless-login", "passwordless_login", passwordless_login, methods=["GET", "POST"])
    app.add_url_rule("/clerk-login", "clerk_login", clerk_login, methods=["GET", "POST"])
    app.add_url_rule("/login", "login", login, methods=["GET", "POST"])
    app.add_url_rule("/logout", "logout", logout, methods=["GET", "POST"])
    app.add_url_rule("/submit_annotation", "submit_annotation", submit_annotation, methods=["POST"])
    app.add_url_rule("/register", "register", register, methods=["POST"])
    app.add_url_rule("/consent", "consent", consent, methods=["GET", "POST"])
    app.add_url_rule("/instructions", "instructions", instructions, methods=["GET", "POST"])
    app.add_url_rule("/prestudy", "prestudy", prestudy, methods=["GET", "POST"])
    app.add_url_rule("/training", "training", training, methods=["GET", "POST"])
    app.add_url_rule("/annotate", "annotate", annotate, methods=["GET", "POST"])
    app.add_url_rule("/annotate/grid", "annotate_grid", annotate_grid, methods=["GET"])
    app.add_url_rule("/go_to", "go_to", go_to, methods=["GET", "POST"])
    app.add_url_rule("/updateinstance", "update_instance", update_instance, methods=["POST"])
    app.add_url_rule("/get_annotations", "get_annotations", get_annotations, methods=["GET"])
    # A bare @app.route decorator is not enough: the live server serves the app
    # built by create_app(), so anything not registered here 404s under
    # `potato start`.
    app.add_url_rule("/api/image_annotations/previous",
                     "get_previous_image_annotations",
                     get_previous_image_annotations, methods=["GET"])
    app.add_url_rule("/api/calibration", "get_item_calibration",
                     get_item_calibration, methods=["GET"])
    app.add_url_rule("/api/critique_annotations", "critique_annotations",
                     critique_annotations, methods=["POST"])
    app.add_url_rule("/api/track/propagate", "propagate_video_track",
                     propagate_video_track, methods=["POST"])
    app.add_url_rule("/poststudy", "poststudy", poststudy, methods=["GET", "POST"])
    app.add_url_rule("/done", "done", done, methods=["GET", "POST"])
    app.add_url_rule("/admin", "admin", admin, methods=["GET"])
    app.add_url_rule("/progress", "annotator_progress", annotator_progress, methods=["GET"])
    app.add_url_rule("/progress/api/summary", "annotator_progress_summary", annotator_progress_summary, methods=["GET"])

    app.add_url_rule("/api/get_ai_suggestion", "get_ai_suggestion", get_ai_suggestion, methods=["GET"])
    app.add_url_rule("/api/prm/prelabel", "prm_prelabel", prm_prelabel, methods=["GET"])

    # Option highlighting API routes
    app.add_url_rule("/api/option_highlights/config", "get_option_highlighting_config", get_option_highlighting_config, methods=["GET"])
    app.add_url_rule("/api/option_highlights/prefetch", "trigger_option_highlight_prefetch", trigger_option_highlight_prefetch, methods=["POST"])
    app.add_url_rule("/api/option_highlights/<int:annotation_id>", "get_option_highlights", get_option_highlights, methods=["GET"])

    app.add_url_rule("/api/spans/<instance_id>", "get_span_data", get_span_data, methods=["GET"])
    app.add_url_rule("/api/colors", "get_span_colors", get_span_colors, methods=["GET"])
    app.add_url_rule("/api/schemas", "get_annotation_schemas", get_annotation_schemas, methods=["GET"])
    app.add_url_rule("/api/keyword_highlights/<instance_id>", "get_keyword_highlights", get_keyword_highlights, methods=["GET"])
    app.add_url_rule("/test-span-colors", "test_span_colors", test_span_colors, methods=["GET"])
    app.add_url_rule("/api/spans/<instance_id>/clear", "clear_span_annotations", clear_span_annotations, methods=["POST"])
    app.add_url_rule("/api/answer_locks", "answer_locks", answer_locks, methods=["GET", "POST"])
    app.add_url_rule("/api/links/<instance_id>", "get_link_annotations", get_link_annotations, methods=["GET"])
    app.add_url_rule("/api/links/<instance_id>/<link_id>", "delete_link_annotation", delete_link_annotation, methods=["DELETE"])

    # Event annotation API routes
    app.add_url_rule("/api/events/<instance_id>", "get_event_annotations", get_event_annotations, methods=["GET"])
    app.add_url_rule("/api/events/<instance_id>/<event_id>", "delete_event_annotation", delete_event_annotation, methods=["DELETE"])

    # Entity linking API routes
    app.add_url_rule("/api/entity_linking/search", "entity_linking_search", entity_linking_search, methods=["GET"])
    app.add_url_rule("/api/entity_linking/entity/<kb_name>/<entity_id>", "entity_linking_get_entity", entity_linking_get_entity, methods=["GET"])
    app.add_url_rule("/api/entity_linking/configured_kbs", "entity_linking_configured_kbs", entity_linking_configured_kbs, methods=["GET"])
    app.add_url_rule("/api/entity_linking/update_span", "entity_linking_update_span", entity_linking_update_span, methods=["POST"])

    app.add_url_rule("/api/current_instance", "get_current_instance", get_current_instance, methods=["GET"])
    # F-024: get_instance_data is registered only via a module-level @app.route,
    # which binds to a throwaway app in the CLI start path; without this explicit
    # re-registration on the serving app the route 404s on every `potato start`
    # server (dynamic schemas — extractive_qa/error_span/text_edit/card_sort/
    # conjoint — then rely solely on annotation.js's embedded-JSON fallback).
    app.add_url_rule("/api/instance_data", "get_instance_data", get_instance_data, methods=["GET"])
    # The web_replay player page, under its own Content-Security-Policy.
    from potato.server_utils.schemas.web_replay import replay_frame
    app.add_url_rule("/web_replay/frame", "web_replay_frame", replay_frame, methods=["GET"])
    # The vega_chart drawing page, sandboxed and under its own policy.
    from potato.server_utils.displays.vega_chart_display import chart_frame
    app.add_url_rule("/vega_chart/frame", "vega_chart_frame", chart_frame, methods=["GET"])
    app.add_url_rule("/api/ai_assistant", "ai_assistant", ai_assistant, methods=["GET"])
    app.add_url_rule("/api/audio/proxy", "audio_proxy", audio_proxy, methods=["GET"])
    app.add_url_rule("/admin/user_state/<user_id>", "admin_user_state", admin_user_state, methods=["GET"])
    app.add_url_rule("/plugin-static/<plugin>/<path:filepath>", "serve_plugin_static",
                     serve_plugin_static, methods=["GET"])
    app.add_url_rule("/health", "health", health, methods=["GET"])
    app.add_url_rule("/admin/health", "admin_health", admin_health, methods=["GET"])
    app.add_url_rule("/admin/system_state", "admin_system_state", admin_system_state, methods=["GET"])
    app.add_url_rule("/admin/all_instances", "admin_all_instances", admin_all_instances, methods=["GET"])
    app.add_url_rule("/admin/item_state", "admin_item_state", admin_item_state, methods=["GET"])
    app.add_url_rule("/admin/item_state/<item_id>", "admin_item_state_detail", admin_item_state_detail, methods=["GET"])

    # Password management routes
    app.add_url_rule("/admin/reset_password", "admin_reset_password", admin_reset_password, methods=["POST"])
    app.add_url_rule("/admin/create_reset_token", "admin_create_reset_token", admin_create_reset_token, methods=["POST"])
    app.add_url_rule("/forgot-password", "forgot_password", forgot_password, methods=["GET", "POST"])
    app.add_url_rule("/reset/<token>", "reset_password_with_token", reset_password_with_token, methods=["GET", "POST"])

    # New admin dashboard API routes
    app.add_url_rule("/admin/api/overview", "admin_api_overview", admin_api_overview, methods=["GET"])
    app.add_url_rule("/admin/api/annotators", "admin_api_annotators", admin_api_annotators, methods=["GET"])
    app.add_url_rule("/admin/api/instances", "admin_api_instances", admin_api_instances, methods=["GET"])
    app.add_url_rule("/admin/api/config", "admin_api_config", admin_api_config, methods=["GET", "POST"])
    app.add_url_rule("/admin/api/user/<username>/set_instances", "admin_api_set_user_instances", admin_api_set_user_instances, methods=["POST"])
    app.add_url_rule("/admin/api/user/<username>/unblock", "admin_api_unblock_user", admin_api_unblock_user, methods=["POST"])
    app.add_url_rule("/admin/api/stale_assignments", "admin_api_stale_assignments", admin_api_stale_assignments, methods=["GET"])
    app.add_url_rule("/admin/api/reclaim_instance", "admin_api_reclaim_instance", admin_api_reclaim_instance, methods=["POST"])
    # F-041 (F-024 class): debug-gated test-state reset. It existed only as a
    # module-level @app.route, so it 404'd on the serving app built by
    # configure_routes — leaving Selenium suites that rely on it (e.g. video
    # annotation persistence) without per-test isolation.
    app.add_url_rule("/admin/api/test/reset_state", "admin_api_test_reset_state", admin_api_test_reset_state, methods=["POST"])
    # F-042 (F-024 class): these were registered ONLY via module-level @app.route
    # and so 404'd on every live `potato start` server (the serving app is built
    # by configure_routes). Audit: diff of @app.route paths vs add_url_rule paths.
    app.add_url_rule("/get_ai_suggestion", "get_ai_suggestion", get_ai_suggestion, methods=["GET"])
    app.add_url_rule("/api/second_look", "second_look_check", second_look_check, methods=["POST"])
    app.add_url_rule("/api/option_sets", "option_sets_for_item", option_sets_for_item,
                     methods=["GET"])
    app.add_url_rule("/api/second_look/decision", "second_look_decision", second_look_decision,
                     methods=["POST"])
    app.add_url_rule("/api/rationale_check", "rationale_check_route", rationale_check_route,
                     methods=["POST"])
    app.add_url_rule("/api/where_to_look", "where_to_look_route", where_to_look_route,
                     methods=["GET"])
    app.add_url_rule("/api/where_to_look/coverage", "where_to_look_coverage",
                     where_to_look_coverage, methods=["POST"])
    app.add_url_rule("/api/code_fit_check", "code_fit_check_route", code_fit_check_route,
                     methods=["POST"])
    app.add_url_rule("/api/code_fit_check/decision", "code_fit_check_decision",
                     code_fit_check_decision, methods=["POST"])
    app.add_url_rule("/admin/api/code_fit", "admin_api_code_fit", admin_api_code_fit,
                     methods=["GET", "POST"])
    app.add_url_rule("/api/rank_candidates", "rank_candidates_route", rank_candidates_route,
                     methods=["POST"])
    app.add_url_rule("/api/trace_locator", "trace_locator_route", trace_locator_route,
                     methods=["POST"])
    app.add_url_rule("/admin/api/trace_locator", "admin_api_trace_locator",
                     admin_api_trace_locator, methods=["GET", "POST"])
    app.add_url_rule("/admin/api/decision_assist/promotion", "admin_api_decision_promotion",
                     admin_api_decision_promotion, methods=["GET", "POST"])
    app.add_url_rule("/api/region_label", "region_label_route", region_label_route,
                     methods=["POST"])
    app.add_url_rule("/api/span_snap", "span_snap_route", span_snap_route, methods=["POST"])
    app.add_url_rule("/api/span_snap/undo", "span_snap_undo", span_snap_undo, methods=["POST"])
    app.add_url_rule("/api/segment_proposals", "segment_proposals_route",
                     segment_proposals_route, methods=["GET"])
    app.add_url_rule("/admin/api/region_labels", "admin_api_region_labels",
                     admin_api_region_labels, methods=["GET", "POST"])
    app.add_url_rule("/admin/api/segment_label_sets", "admin_api_segment_label_sets",
                     admin_api_segment_label_sets, methods=["GET", "POST"])
    app.add_url_rule("/admin/api/active_pairs", "admin_api_active_pairs",
                     admin_api_active_pairs, methods=["GET"])
    app.add_url_rule("/admin/api/assist_adaptive", "admin_api_assist_adaptive",
                     admin_api_assist_adaptive, methods=["GET"])
    app.add_url_rule("/adjudicate/api/explain/<instance_id>", "adjudicate_api_explain",
                     adjudicate_api_explain, methods=["GET"])
    app.add_url_rule("/admin/iaa", "admin_iaa", admin_iaa, methods=["GET"])
    app.add_url_rule("/admin/api/iaa_summary", "admin_api_iaa_summary", admin_api_iaa_summary, methods=["GET"])
    app.add_url_rule("/admin/api/alt-test", "admin_api_alt_test", admin_api_alt_test, methods=["GET"])
    app.add_url_rule("/admin/rater-accuracy", "admin_rater_accuracy", admin_rater_accuracy, methods=["GET"])
    app.add_url_rule("/admin/model-validation", "admin_model_validation", admin_model_validation, methods=["GET"])
    app.add_url_rule("/admin/api/model-validation/runs", "admin_model_validation_runs",
                     admin_model_validation_runs, methods=["GET"])
    app.add_url_rule("/api/spatial_checks", "spatial_checks_api", spatial_checks_api,
                     methods=["POST"])
    app.add_url_rule("/api/gene_model/models", "gene_model_models", gene_model_models,
                     methods=["GET"])
    app.add_url_rule("/api/gene_model/check", "gene_model_check", gene_model_check,
                     methods=["POST"])
    app.add_url_rule("/admin/api/spatial_checks", "admin_spatial_checks",
                     admin_spatial_checks, methods=["GET"])
    app.add_url_rule("/admin/logout", "admin_logout", admin_logout, methods=["POST"])
    app.add_url_rule("/admin/iaa/drift", "admin_iaa_drift", admin_iaa_drift,
                     methods=["GET"])
    app.add_url_rule("/admin/calibration", "admin_calibration",
                     admin_calibration, methods=["GET"])
    app.add_url_rule("/admin/calibration/start", "admin_calibration_start",
                     admin_calibration_start, methods=["POST"])
    app.add_url_rule("/admin/api/agent_rollup", "admin_api_agent_rollup", admin_api_agent_rollup, methods=["GET"])
    app.add_url_rule("/admin/annotation-integrity", "admin_annotation_integrity", admin_annotation_integrity, methods=["GET"])
    app.add_url_rule("/admin/api/perspectivist", "admin_perspectivist_export", admin_perspectivist_export, methods=["GET"])
    app.add_url_rule("/admin/api/induce-metrics", "admin_induce_metrics", admin_induce_metrics, methods=["GET"])
    app.add_url_rule("/admin/judge-alignment", "admin_judge_alignment", admin_judge_alignment, methods=["GET"])
    app.add_url_rule("/admin/labeling-engine", "admin_labeling_engine", admin_labeling_engine, methods=["GET"])
    app.add_url_rule("/admin/api/judge-alignment/run", "admin_judge_alignment_run", admin_judge_alignment_run, methods=["POST"])
    app.add_url_rule("/admin/api/judge-alignment/autocalibrate", "admin_judge_alignment_autocalibrate", admin_judge_alignment_autocalibrate, methods=["POST"])
    app.add_url_rule("/admin/api/judge-position-bias", "admin_judge_position_bias",
                     admin_judge_position_bias, methods=["POST"])
    app.add_url_rule("/admin/api/ai-cost", "admin_ai_cost", admin_ai_cost,
                     methods=["GET"])
    app.add_url_rule("/admin/model-review", "admin_model_review",
                     admin_model_review, methods=["GET"])
    app.add_url_rule("/api/model-review/verdict", "model_review_verdict",
                     model_review_verdict, methods=["POST"])
    app.add_url_rule("/admin/active-learning/stats",
                     "admin_active_learning_stats",
                     admin_active_learning_stats, methods=["GET"])
    app.add_url_rule("/admin/api/rollout/judge-batch", "admin_rollout_judge_batch", admin_rollout_judge_batch, methods=["POST"])
    app.add_url_rule("/admin/api/rollout/alignment", "admin_rollout_alignment", admin_rollout_alignment, methods=["GET"])
    app.add_url_rule("/admin/triage-queue", "admin_triage_queue", admin_triage_queue, methods=["GET"])
    app.add_url_rule("/admin/api/step_agreement", "admin_api_step_agreement", admin_api_step_agreement, methods=["GET"])
    app.add_url_rule("/admin/api/step_quality", "admin_api_step_quality", admin_api_step_quality, methods=["GET"])
    app.add_url_rule("/api/waveform/<cache_key>", "get_waveform_data", get_waveform_data, methods=["GET"])
    app.add_url_rule("/api/waveform/generate", "generate_waveform", generate_waveform, methods=["POST"])
    app.add_url_rule("/api/video/metadata", "get_video_metadata", get_video_metadata, methods=["POST"])
    app.add_url_rule("/api/video/waveform/generate", "generate_video_waveform", generate_video_waveform, methods=["POST"])
    app.add_url_rule("/admin/api/data_sources", "admin_api_data_sources", admin_api_data_sources, methods=["GET"])
    app.add_url_rule("/admin/api/data_sources/<source_id>/load_more", "admin_api_data_sources_load_more", admin_api_data_sources_load_more, methods=["POST"])
    app.add_url_rule("/admin/api/data_sources/<source_id>/refresh", "admin_api_data_sources_refresh", admin_api_data_sources_refresh, methods=["POST"])
    app.add_url_rule("/admin/api/cache/clear", "admin_api_cache_clear", admin_api_cache_clear, methods=["POST"])
    app.add_url_rule("/admin/api/data_sources/live", "admin_api_live_ingestion_status", admin_api_live_ingestion_status, methods=["GET"])
    app.add_url_rule("/admin/api/data_sources/<source_id>/live", "admin_api_live_ingestion_source_status", admin_api_live_ingestion_source_status, methods=["GET"])
    app.add_url_rule("/admin/api/data_sources/<source_id>/live/poll", "admin_api_live_ingestion_poll", admin_api_live_ingestion_poll, methods=["POST"])
    app.add_url_rule("/admin/api/webhooks", "admin_api_webhooks", admin_api_webhooks, methods=["GET"])
    app.add_url_rule("/admin/api/webhooks/test", "admin_api_webhooks_test", admin_api_webhooks_test, methods=["POST"])
    app.add_url_rule("/admin/api/questions", "admin_api_questions", admin_api_questions, methods=["GET"])
    app.add_url_rule("/admin/api/annotation_history", "admin_api_annotation_history", admin_api_annotation_history, methods=["GET"])
    app.add_url_rule("/admin/api/suspicious_activity", "admin_api_suspicious_activity", admin_api_suspicious_activity, methods=["GET"])
    app.add_url_rule("/admin/api/crowdsourcing", "admin_api_crowdsourcing", admin_api_crowdsourcing, methods=["GET"])

    # ICL labeling admin API routes
    app.add_url_rule("/admin/api/icl/status", "admin_api_icl_status", admin_api_icl_status, methods=["GET"])
    app.add_url_rule("/admin/api/icl/examples", "admin_api_icl_examples", admin_api_icl_examples, methods=["GET"])
    app.add_url_rule("/admin/api/icl/predictions", "admin_api_icl_predictions", admin_api_icl_predictions, methods=["GET"])
    app.add_url_rule("/admin/api/icl/accuracy", "admin_api_icl_accuracy", admin_api_icl_accuracy, methods=["GET"])
    app.add_url_rule("/admin/api/icl/trigger", "admin_api_icl_trigger", admin_api_icl_trigger, methods=["POST"])
    app.add_url_rule("/api/icl/record_verification", "api_icl_record_verification", api_icl_record_verification, methods=["POST"])

    # Behavioral tracking and analytics routes
    app.add_url_rule("/admin/api/agreement", "admin_api_agreement", admin_api_agreement, methods=["GET"])
    app.add_url_rule("/admin/api/code_cooccurrence", "admin_api_code_cooccurrence", admin_api_code_cooccurrence, methods=["GET"])
    app.add_url_rule("/admin/api/code_crosstab", "admin_api_code_crosstab", admin_api_code_crosstab, methods=["GET"])
    app.add_url_rule("/admin/api/code_agreement", "admin_api_code_agreement", admin_api_code_agreement, methods=["GET"])
    app.add_url_rule("/admin/api/code_comparison", "admin_api_code_comparison", admin_api_code_comparison, methods=["GET"])
    app.add_url_rule("/admin/api/quality_control", "admin_api_quality_control", admin_api_quality_control, methods=["GET"])
    app.add_url_rule("/admin/api/expertise", "admin_api_expertise", admin_api_expertise, methods=["GET"])
    app.add_url_rule("/admin/api/behavioral_analytics", "admin_api_behavioral_analytics", admin_api_behavioral_analytics, methods=["GET"])
    app.add_url_rule("/admin/api/ai_influence", "admin_api_ai_influence", admin_api_ai_influence, methods=["GET"])
    app.add_url_rule("/admin/api/decision_assist", "admin_api_decision_assist",
                     admin_api_decision_assist, methods=["GET"])
    app.add_url_rule("/admin/api/assist_arms", "admin_api_assist_arms",
                     admin_api_assist_arms, methods=["GET"])
    app.add_url_rule("/admin/api/reference_monitor", "admin_api_reference_monitor",
                     admin_api_reference_monitor, methods=["GET"])
    app.add_url_rule("/admin/api/snapshots", "admin_api_snapshots", admin_api_snapshots, methods=["GET"])
    app.add_url_rule("/admin/api/snapshots", "admin_api_create_snapshot", admin_api_create_snapshot, methods=["POST"])
    app.add_url_rule("/admin/api/trace_writeback", "admin_api_trace_writeback", admin_api_trace_writeback, methods=["GET"])
    app.add_url_rule("/admin/api/memo_issues", "admin_api_memo_issues", admin_api_memo_issues, methods=["GET"])
    app.add_url_rule("/admin/api/throughput", "admin_api_throughput", admin_api_throughput, methods=["GET"])
    app.add_url_rule("/admin/api/writing_process", "admin_api_writing_process", admin_api_writing_process, methods=["GET"])
    app.add_url_rule("/admin/api/annotation_process", "admin_api_annotation_process", admin_api_annotation_process, methods=["GET"])
    app.add_url_rule("/api/track_interactions", "track_interactions", track_interactions, methods=["POST"])
    app.add_url_rule("/api/track_ai_usage", "track_ai_usage", track_ai_usage, methods=["POST"])
    app.add_url_rule("/api/track_annotation_change", "track_annotation_change", track_annotation_change, methods=["POST"])
    app.add_url_rule("/api/behavioral_data/<instance_id>", "get_behavioral_data", get_behavioral_data, methods=["GET"])
    app.add_url_rule("/api/track_typing", "track_typing", track_typing, methods=["POST"])
    app.add_url_rule("/api/typing_summary/<instance_id>", "get_typing_summary", get_typing_summary, methods=["GET"])
    app.add_url_rule("/api/track_annotation_telemetry", "track_annotation_telemetry", track_annotation_telemetry, methods=["POST"])
    app.add_url_rule("/api/annotation_telemetry/<instance_id>", "get_annotation_telemetry", get_annotation_telemetry, methods=["GET"])
    app.add_url_rule("/api/track_authenticity", "track_authenticity", track_authenticity, methods=["POST"])
    app.add_url_rule("/admin/api/authenticity", "admin_api_authenticity", admin_api_authenticity, methods=["GET"])

    # Adjudication routes
    app.add_url_rule("/adjudicate", "adjudicate", adjudicate, methods=["GET"])
    app.add_url_rule("/adjudicate/api/queue", "adjudicate_api_queue", adjudicate_api_queue, methods=["GET"])
    app.add_url_rule("/adjudicate/api/item/<instance_id>", "adjudicate_api_item", adjudicate_api_item, methods=["GET"])
    app.add_url_rule("/adjudicate/api/submit", "adjudicate_api_submit", adjudicate_api_submit, methods=["POST"])
    app.add_url_rule("/adjudicate/api/stats", "adjudicate_api_stats", adjudicate_api_stats, methods=["GET"])
    app.add_url_rule("/adjudicate/api/skip/<instance_id>", "adjudicate_api_skip", adjudicate_api_skip, methods=["POST"])
    app.add_url_rule("/adjudicate/api/next", "adjudicate_api_next", adjudicate_api_next, methods=["GET"])
    app.add_url_rule("/adjudicate/api/similar/<instance_id>", "adjudicate_api_similar", adjudicate_api_similar, methods=["GET"])
    app.add_url_rule("/adjudicate/api/volume_consensus", "adjudicate_api_volume_consensus",
                     adjudicate_api_volume_consensus, methods=["POST"])
    app.add_url_rule("/adjudicate/api/volume_viewer", "adjudicate_api_volume_viewer",
                     adjudicate_api_volume_viewer, methods=["GET"])
    app.add_url_rule("/admin/api/adjudication", "admin_api_adjudication", admin_api_adjudication, methods=["GET"])

    # BWS scoring admin API routes
    app.add_url_rule("/admin/api/bws_scoring", "admin_api_bws_scoring", admin_api_bws_scoring, methods=["GET"])
    app.add_url_rule("/admin/api/bws_scoring/generate", "admin_api_bws_scoring_generate", admin_api_bws_scoring_generate, methods=["POST"])

    # IBWS admin API routes
    app.add_url_rule("/admin/api/ibws_status", "admin_api_ibws_status", admin_api_ibws_status, methods=["GET"])
    app.add_url_rule("/admin/api/ibws_ranking", "admin_api_ibws_ranking", admin_api_ibws_ranking, methods=["GET"])

    # MACE admin API routes
    app.add_url_rule("/admin/api/mace/overview", "admin_api_mace_overview", admin_api_mace_overview, methods=["GET"])
    app.add_url_rule("/admin/api/mace/predictions", "admin_api_mace_predictions", admin_api_mace_predictions, methods=["GET"])
    app.add_url_rule("/admin/api/mace/trigger", "admin_api_mace_trigger", admin_api_mace_trigger, methods=["POST"])

    # Embedding visualization admin API routes
    app.add_url_rule("/admin/api/embedding_viz/data", "admin_api_embedding_viz_data", admin_api_embedding_viz_data, methods=["GET"])
    app.add_url_rule("/admin/api/embedding_viz/reorder", "admin_api_embedding_viz_reorder", admin_api_embedding_viz_reorder, methods=["POST"])
    app.add_url_rule("/admin/api/embedding_viz/refresh", "admin_api_embedding_viz_refresh", admin_api_embedding_viz_refresh, methods=["POST"])
    app.add_url_rule("/admin/api/embedding_viz/stats", "admin_api_embedding_viz_stats", admin_api_embedding_viz_stats, methods=["GET"])

    # Export admin API routes
    app.add_url_rule("/admin/api/export/formats", "admin_api_export_formats", admin_api_export_formats, methods=["GET"])
    app.add_url_rule("/admin/api/export", "admin_api_export", admin_api_export, methods=["POST"])
    app.add_url_rule("/admin/api/data/manifest", "admin_api_data_manifest", admin_api_data_manifest, methods=["GET"])
    app.add_url_rule("/admin/api/data/archive", "admin_api_data_archive", admin_api_data_archive, methods=["GET"])

    # Agent chat routes (interactive agent testing)
    app.add_url_rule("/agent_chat/send", "agent_chat_send", agent_chat_send, methods=["POST"])
    app.add_url_rule("/agent_chat/finish", "agent_chat_finish", agent_chat_finish, methods=["POST"])
    app.add_url_rule("/agent_chat/status", "agent_chat_status", agent_chat_status, methods=["GET"])

    # OAuth SSO routes
    app.add_url_rule("/auth/login/<provider>", "oauth_login", oauth_login, methods=["GET"])
    app.add_url_rule("/auth/callback/<provider>", "oauth_callback", oauth_callback, methods=["GET"])
    app.add_url_rule("/saml/login", "saml_login", saml_login, methods=["GET"])
    app.add_url_rule("/saml/acs", "saml_acs", saml_acs, methods=["POST"])
    app.add_url_rule("/saml/metadata", "saml_metadata", saml_metadata, methods=["GET"])
    app.add_url_rule("/saml/sls", "saml_sls", saml_sls, methods=["GET"])

    # Chat support API routes
    app.add_url_rule("/api/chat/send", "chat_send", chat_send, methods=["POST"])
    app.add_url_rule("/api/chat/history", "chat_history", chat_history, methods=["GET"])
    app.add_url_rule("/api/chat/config", "chat_config", chat_config, methods=["GET"])

    app.add_url_rule("/shutdown", "shutdown", shutdown, methods=["POST"])

    # Register crowd-platform admin API blueprint if not already registered
    if 'crowd_admin' not in app.blueprints:
        try:
            from potato.crowdsourcing.admin_api import crowd_admin_bp
            app.register_blueprint(crowd_admin_bp)
        except ImportError:
            pass

    # Register Prolific webhook receiver (HMAC-authenticated, no session)
    if 'crowd_webhooks' not in app.blueprints:
        try:
            from potato.crowdsourcing.webhooks import crowd_webhooks_bp
            app.register_blueprint(crowd_webhooks_bp)
        except ImportError:
            pass

    # Register Solo Mode blueprint if not already registered
    if 'solo_mode' not in app.blueprints:
        try:
            from potato.solo_mode.routes import solo_mode_bp
            app.register_blueprint(solo_mode_bp)
        except ImportError:
            pass

    # Register QDA Mode blueprint if not already registered
    if 'qda_mode' not in app.blueprints:
        try:
            from potato.qda_mode import qda_mode_bp
            app.register_blueprint(qda_mode_bp)
        except ImportError:
            pass

    # Register universal Memos blueprint if not already registered
    if 'memos' not in app.blueprints:
        try:
            from potato.memos.api import memos_bp
            app.register_blueprint(memos_bp)
        except ImportError:
            pass

    # Register universal Search blueprint if not already registered
    if 'search' not in app.blueprints:
        try:
            from potato.search.api import search_bp
            app.register_blueprint(search_bp)
        except ImportError:
            pass

    # Register universal Codebook blueprint if not already registered
    if 'codebook' not in app.blueprints:
        try:
            from potato.codebook.api import codebook_bp
            app.register_blueprint(codebook_bp)
        except ImportError:
            pass

    # Register the Codebook full-page document view (separate blueprint so
    # it serves /codebook at the site root, not under /api).
    if 'codebook_page' not in app.blueprints:
        try:
            from potato.codebook.page import codebook_page_bp
            app.register_blueprint(codebook_page_bp)
        except ImportError:
            pass

    # Register universal Cases blueprint if not already registered
    if 'cases' not in app.blueprints:
        try:
            from potato.cases.api import cases_bp
            app.register_blueprint(cases_bp)
        except ImportError:
            pass

    # Register Sessions blueprint (session-level scoring) if not already registered
    if 'sessions' not in app.blueprints:
        try:
            from potato.sessions.api import sessions_bp
            app.register_blueprint(sessions_bp)
        except ImportError:
            pass

    # Register Review Workflow blueprint (reviewer routing + kanban) if not
    # already registered
    if 'review_workflow' not in app.blueprints:
        try:
            from potato.review_workflow import review_bp
            app.register_blueprint(review_bp)
        except ImportError:
            pass

    # The MCP control surface (/api/mcp/* and /mcp). Config-gated, and
    # refused under debug unless mcp.allow_debug is set. Also registered from
    # flask_server.configure_app(); register_mcp_routes() is idempotent, and
    # registering here too is what lets the in-process test server and every
    # create_app() path serve it.
    try:
        from potato.mcp_server.routes import register_mcp_routes
        register_mcp_routes(app, app_config)
    except Exception as e:
        logger.warning("Could not register the MCP control surface: %s", e)

    # Register the labeling engine's REST API if not already registered
    if 'labeling_engine' not in app.blueprints:
        try:
            from potato.labeling_engine.api.routes import engine_bp
            app.register_blueprint(engine_bp)
        except ImportError:
            pass

    # Register Judge Calibration blueprint if not already registered
    if 'judge_calibration' not in app.blueprints:
        try:
            from potato.judge_calibration.routes import judge_calibration_bp
            app.register_blueprint(judge_calibration_bp)
        except ImportError:
            pass

    # Register Boundary Lab blueprint (counterfactual boundary probing) if not
    # already registered
    if 'boundary' not in app.blueprints:
        try:
            from potato.boundary.routes import boundary_bp
            app.register_blueprint(boundary_bp)
        except ImportError:
            pass

    # Register Truth Serum blueprint (surprisingly-popular scoring) if not
    # already registered
    if 'truth_serum' not in app.blueprints:
        try:
            from potato.truth_serum.routes import truth_serum_bp
            app.register_blueprint(truth_serum_bp)
        except ImportError:
            pass

    # Register Think-Aloud blueprint (voice rationales, rule-based labels) if
    # not already registered
    if 'thinkaloud' not in app.blueprints:
        try:
            from potato.thinkaloud.routes import thinkaloud_bp
            app.register_blueprint(thinkaloud_bp)
        except ImportError:
            pass

    # Recordings made in record_audio schemes: upload and playback.
    if 'recordings' not in app.blueprints:
        from potato.recordings import recordings_bp
        app.register_blueprint(recordings_bp)

    # Register Pocket Mode blueprint (mobile-first annotation PWA) if not
    # already registered
    if 'pocket' not in app.blueprints:
        try:
            from potato.pocket.routes import pocket_bp
            app.register_blueprint(pocket_bp)
        except ImportError:
            pass

    # Register Psychometrics blueprint (live IRT: labels with error bars,
    # adaptive routing, study designer) if not already registered
    if 'psychometrics' not in app.blueprints:
        try:
            from potato.psychometrics.routes import psychometrics_bp
            app.register_blueprint(psychometrics_bp)
        except ImportError:
            pass

    # Live collaborative sessions (/collab). Its after-request hooks log the
    # writes made through the item data routes on a session page.
    if 'collab' not in app.blueprints:
        try:
            from potato.collab.routes import collab_bp
            app.register_blueprint(collab_bp)
        except ImportError:
            pass

    # Register Multiplayer Rooms blueprint (norming sessions, adjudication
    # huddles, shadowing) if not already registered
    if 'rooms' not in app.blueprints:
        try:
            from potato.rooms.routes import rooms_bp
            app.register_blueprint(rooms_bp)
        except ImportError:
            pass

    # Last: every replacement of app.session_interface has happened by now.
    from potato.server_utils.user_tokens import suppress_token_cookies
    suppress_token_cookies(app)

# ============================================================================
# Adjudication Routes
# ============================================================================

def _resolve_adjudicated_geometry(adj_mgr, instance_id, label_decisions):
    """
    Replace ``{adopted_annotations: [{annotator, idx}]}`` with real geometry.

    The adjudication UI can only send references — it does not hold the
    annotators' full annotation blobs. Resolving them here, once, means the
    stored decision is in the same client-contract shape every exporter reads,
    so an adjudicated image exports like any other.

    Anything that is not a geometry adoption passes through untouched.
    """
    from potato.server_utils import annotation_values

    if not isinstance(label_decisions, dict) or not label_decisions:
        return label_decisions

    needs_resolving = {
        schema: value for schema, value in label_decisions.items()
        if isinstance(value, dict) and value.get("adopted_annotations")
    }
    if not needs_resolving:
        return label_decisions

    schemes = {s.get("name"): s
               for s in (config.get("annotation_schemes") or [])
               if isinstance(s, dict)}

    # Per-user stored values for this instance, keyed by schema.
    per_schema_by_user = {}
    try:
        user_manager = get_user_state_manager()
        for user_id in user_manager.get_all_users():
            state = user_manager.get_user_state(user_id)
            if not state:
                continue
            labels = state.get_label_annotations(instance_id) or {}
            for label_obj, value in labels.items():
                schema_name = getattr(label_obj, "get_schema", lambda: None)()
                if schema_name in needs_resolving:
                    per_schema_by_user.setdefault(schema_name, {})[user_id] = value
    except Exception as exc:
        logger.error("Could not load annotations to resolve adjudication: %s", exc)
        return label_decisions

    # Under blind adjudication the UI was handed aliases, so that is what the
    # picks come back as. Without turning them back the adopted boxes resolve
    # against nothing and the adjudicator's choices are dropped from the
    # stored decision -- with only a warning in the log.
    aliases = {}
    if adj_mgr and not adj_mgr.adj_config.show_annotator_names:
        item = adj_mgr.get_item(instance_id)
        if item:
            aliases = annotator_aliases(instance_id, item.annotations)

    resolved = dict(label_decisions)
    for schema, value in needs_resolving.items():
        scheme = schemes.get(schema)
        picks = value.get("adopted_annotations") or []
        if aliases:
            picks = [
                {**pick, "annotator": unblind_user_id(pick.get("annotator"),
                                                      aliases)}
                if isinstance(pick, dict) else pick
                for pick in picks
            ]
        objects = annotation_values.resolve_adopted(
            scheme, picks, per_schema_by_user.get(schema, {}))
        if objects:
            # Stored exactly as the client writes it: a JSON array under _data.
            resolved[schema] = {"_data": json.dumps(objects)}
        else:
            logger.warning(
                "Adjudication for %s/%s adopted annotations that could not be "
                "resolved; keeping the raw decision", instance_id, schema)

    return resolved


def _adjudication_policy_error(adj_mgr, data):
    """The reason this submission is refused, or None.

    An override is a decision that does not match what the annotators agreed
    on -- it is exactly the case a reader will later want the reasoning for,
    so `require_notes_on_override` refuses one without notes rather than
    publishing it unexplained.
    """
    if not adj_mgr or not getattr(adj_mgr, "adj_config", None):
        return None
    cfg = adj_mgr.adj_config

    source = data.get("source")
    is_override = False
    if isinstance(source, str):
        is_override = source == "override"
    elif isinstance(source, dict):
        is_override = "override" in {str(v) for v in source.values()}

    if getattr(cfg, "require_notes_on_override", False) and is_override:
        if not str(data.get("notes") or "").strip():
            return ("This decision overrides the annotators, and the task is "
                    "configured to require a note explaining why "
                    "(require_notes_on_override).")

    if getattr(cfg, "require_confidence", False):
        if not str(data.get("confidence") or "").strip():
            return ("A confidence value is required for this task "
                    "(require_confidence).")

    return None


def _training_page_schemes():
    """The questions a training page asks: the main schemes, or the subset
    named in ``training.annotation_schemes``."""
    schemes = [s for s in (config.get("annotation_schemes") or []) if isinstance(s, dict)]
    wanted = (config.get("training") or {}).get("annotation_schemes")
    if wanted:
        wanted = [wanted] if isinstance(wanted, str) else list(wanted)
        schemes = [s for s in schemes if s.get("name") in wanted]
    return schemes


def _adjudicated_nothing(value):
    """The schemes an adjudicator ruled "Nothing to mark here" on.

    Only schemes that offer the option (schemas/nothing_option.py); anything
    else in the list is dropped, as /updateinstance drops it.
    """
    if not isinstance(value, list):
        return []
    from potato.server_utils.cohort_schemes import get_cohort_scheme_resolver
    from potato.server_utils.schemas.nothing_option import offers_nothing_option
    offered = {s.get("name") for s in get_cohort_scheme_resolver().union_of_all_schemes()
               if isinstance(s, dict) and offers_nothing_option(s)}
    return sorted({n for n in value if isinstance(n, str) and n in offered})


def _check_adjudicator_auth():
    """Check if current user is an authorized adjudicator.

    Returns:
        tuple: (is_authorized: bool, username: str, error_response)
    """
    username = session.get('username')
    if not username:
        return False, None, (jsonify({"error": "Not authenticated"}), 401)

    adj_mgr = get_adjudication_manager()
    if not adj_mgr or not adj_mgr.adj_config.enabled:
        return False, username, (jsonify({"error": "Adjudication not enabled"}), 404)

    if not _is_authorized_adjudicator(username, adj_mgr):
        return False, username, (jsonify({"error": "Not authorized as adjudicator"}), 403)

    return True, username, None


def _is_authorized_adjudicator(username, adj_mgr):
    """True if the user may adjudicate: legacy allow-list OR RBAC permission.

    Keeps ``adjudicator_users`` working while letting role-based adjudicators
    (and the shared-key superuser) through.
    """
    if adj_mgr and adj_mgr.is_adjudicator(username):
        return True
    from potato.server_utils.rbac import get_rbac_manager, Permission
    return get_rbac_manager().check(Permission.ADJUDICATE, request, session)


def _adjudication_display_html(item_data):
    """The item as the annotators saw it, when the project configures a display.

    Without this the panel dumped every string field of the raw item as
    ``key: value`` -- so an adjudicator saw the abstract twice (once as
    ``abstract`` and again as the internal ``displayed_text``), saw fields the
    project never meant to show, and did not see the image at all. Deciding the
    same question on a different presentation of the item is the problem;
    ``instance_display`` is the project's own answer to what the item looks
    like, so use it.

    Returns None when the project has no ``instance_display``, leaving the
    existing fallback in place.
    """
    if not isinstance(item_data, dict) or not item_data:
        return None
    if not config.get("instance_display"):
        return None
    try:
        from potato.server_utils.instance_display import (
            get_instance_display_renderer)
        renderer = get_instance_display_renderer(config)
        if not getattr(renderer, "has_instance_display", False):
            return None
        return renderer.render(item_data)
    except Exception as e:
        logger.warning("Could not render instance_display for adjudication: %s", e)
        return None


#: Item fields the server writes for its own use. Showing them in the
#: adjudication panel duplicates content the display already carries and leaks
#: internals into a reviewer-facing view.
_ADJUDICATION_INTERNAL_FIELDS = frozenset({
    "displayed_text", "_data", "context_id",
})


@app.route('/adjudicate', methods=['GET'])
def adjudicate():
    """Main adjudication page."""
    username = session.get('username')
    if not username:
        return redirect(url_for('home'))

    adj_mgr = get_adjudication_manager()
    if not adj_mgr or not adj_mgr.adj_config.enabled:
        return redirect(url_for('home'))

    if not _is_authorized_adjudicator(username, adj_mgr):
        return redirect(url_for('home'))

    # Get annotation schemes for form rendering. Adjudicators review every
    # cohort, so they see the union of all cohort scheme sets (falls back to the
    # global annotation_schemes when per-cohort schemas are not configured).
    from potato.server_utils.cohort_schemes import get_cohort_scheme_resolver
    from potato.server_utils.schemas.nothing_option import offers_nothing_option
    annotation_schemes = get_cohort_scheme_resolver().union_of_all_schemes()

    return render_template(
        'adjudication.html',
        annotation_task_name=config.get('annotation_task_name', 'Annotation Task'),
        username=username,
        annotation_schemes=annotation_schemes,
        adj_config={
            'show_annotator_names': adj_mgr.adj_config.show_annotator_names,
            'show_timing_data': adj_mgr.adj_config.show_timing_data,
            'show_agreement_scores': adj_mgr.adj_config.show_agreement_scores,
            'fast_decision_warning_ms': adj_mgr.adj_config.fast_decision_warning_ms,
            'require_confidence': adj_mgr.adj_config.require_confidence,
            'require_notes_on_override': adj_mgr.adj_config.require_notes_on_override,
            'error_taxonomy': adj_mgr.adj_config.error_taxonomy,
            'similarity_enabled': adj_mgr.adj_config.similarity_enabled,
            # Schemes whose decision can be "Nothing to mark here".
            'nothing_options': sorted(
                s.get('name') for s in annotation_schemes
                if isinstance(s, dict) and offers_nothing_option(s)),
        },
    )


@app.route('/adjudicate/api/queue', methods=['GET'])
def adjudicate_api_queue():
    """Get the adjudication queue."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()
    filter_status = request.args.get('status', None)

    # The queue is rescanned when it is older than RESCAN_SECONDS;
    # ?refresh=1 (the queue's Refresh button) rescans it now.
    items = adj_mgr.get_queue(
        adjudicator_id=username,
        filter_status=filter_status,
        refresh=request.args.get('refresh') in ('1', 'true'),
    )

    # Under text_as_image an adjudicator is shown the picture like any
    # annotator, so the queue carries no preview of the words.
    from potato.server_utils import text_to_image
    hides_text = text_to_image.hides_text(config)

    payload = []
    for item in items:
        item_dict = item.to_dict()
        # The queue list shows no reasoning, and a model's can run to
        # paragraphs per item: the item endpoint carries it.
        item_dict.pop("rationales", None)
        if not adj_mgr.adj_config.show_annotator_names:
            item_dict = blind_item_dict(
                item_dict,
                annotator_aliases(item.instance_id, item.annotations))
        # One line of the item, so an adjudicator can triage the queue
        # without opening every entry -- it listed bare ids.
        item_dict["text_preview"] = "" if hides_text else _adjudication_text_preview(
            adj_mgr.get_item_text(item.instance_id))
        payload.append(item_dict)

    return jsonify({"items": payload, "total": len(payload)})


def _without_text_previews(similar_items):
    """Similar-item entries with their ``text_preview`` emptied."""
    return [{**entry, "text_preview": ""} if isinstance(entry, dict) else entry
            for entry in similar_items or []]


def _adjudication_text_preview(text, limit=120):
    """Plain one-line preview of an item's text for the queue sidebar.

    Instance text may be HTML (dialogue, custom displays) or a media URL;
    tags are stripped and whitespace collapsed, and the result is escaped
    client-side, so nothing here is trusted as markup.
    """
    import html as _html

    if not isinstance(text, str):
        return ""
    plain = re.sub(r"<[^>]+>", " ", text)
    plain = _html.unescape(re.sub(r"\s+", " ", plain)).strip()
    if len(plain) > limit:
        plain = plain[:limit - 1].rstrip() + "\u2026"
    return plain


@app.route('/adjudicate/api/item/<instance_id>', methods=['GET'])
def adjudicate_api_item(instance_id):
    """Get full item detail for adjudication."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()
    # Opened, so the queue's rescans keep it while it is being decided.
    item = adj_mgr.open_item(instance_id, username)

    if not item:
        return jsonify({"error": "Item not found in adjudication queue"}), 404

    # Get item text and data
    item_text = adj_mgr.get_item_text(instance_id)
    item_data = adj_mgr.get_item_data(instance_id)

    # Get existing decision if any
    decision = adj_mgr.get_decision(instance_id)

    # Phase 3: annotator signals and similar items
    annotator_signals = {}
    for user_id in item.annotations:
        annotator_signals[user_id] = adj_mgr.get_annotator_signals(
            user_id, instance_id
        )

    item_dict = item.to_dict()
    if not adj_mgr.adj_config.show_annotator_names:
        aliases = annotator_aliases(instance_id, item.annotations)
        item_dict = blind_item_dict(item_dict, aliases)
        annotator_signals = blind_annotator_signals(annotator_signals, aliases)

    similar_items = []
    if adj_mgr.adj_config.similarity_enabled:
        similar_items = adj_mgr.get_similar_items(instance_id)

    item_display_html = _adjudication_display_html(item_data)
    # text_as_image: the adjudicator gets the same picture the annotators
    # read, in the slot the page fills with the project's own display, and
    # none of the words -- not as item_text, not in the record, not in the
    # previews of similar items.
    from potato.server_utils import text_to_image
    if text_to_image.hides_text(config):
        options = text_to_image.settings(config)
        item_display_html = text_to_image.image_html(item_text or "", options) or None
        item_text = ""
        item_data = text_to_image.record_for_annotator(config, item_data)
        similar_items = _without_text_previews(similar_items)

    return jsonify({
        "item": item_dict,
        "item_text": item_text,
        "item_data": item_data,
        "item_display_html": item_display_html,
        "item_internal_fields": sorted(_ADJUDICATION_INTERNAL_FIELDS),
        "decision": decision.to_dict() if decision else None,
        "annotator_signals": annotator_signals,
        "similar_items": similar_items,
    })


@app.route('/adjudicate/api/volume_viewer', methods=['GET'])
def adjudicate_api_volume_viewer():
    """
    ``GET /adjudicate/api/volume_viewer?schema=&instance_id=`` -- the volume
    viewer's markup and configuration for adjudicating one item: the
    scheme's own viewer, editable, on the item's volume, with no prefill (the
    adjudicator starts from a reader or a consensus instead).
    """
    authorized, _username, error = _check_adjudicator_auth()
    if not authorized:
        return error
    schema = request.args.get("schema", "")
    instance_id = request.args.get("instance_id", "")
    scheme = next((s for s in config.get("annotation_schemes") or []
                   if isinstance(s, dict) and s.get("name") == schema
                   and s.get("annotation_type") == "volume_annotation"), None)
    if scheme is None:
        return jsonify({"error": "unknown volume_annotation schema"}), 404
    adj_mgr = get_adjudication_manager()
    if not adj_mgr.get_item(instance_id):
        return jsonify({"error": "Item not found in adjudication queue"}), 404
    from potato.server_utils.schemas.volume_annotation import (
        generate_volume_annotation_layout, viewer_config)
    # No prefill (the adjudicator starts from a reader or a consensus) and no
    # 3D panel (this page does not load its engine).
    viewer = {k: v for k, v in scheme.items()
              if k not in ("prefill_rtstruct_field", "prefill_labelmap_field", "engine")}
    html, _keys = generate_volume_annotation_layout(viewer)
    settings = viewer_config(viewer)
    item_data = adj_mgr.get_item_data(instance_id) or {}
    settings["volumePath"] = item_data.get(scheme.get("source_field") or "volume")
    return jsonify({"html": html, "config": settings})


@app.route('/adjudicate/api/volume_consensus', methods=['POST'])
def adjudicate_api_volume_consensus():
    """
    ``POST /adjudicate/api/volume_consensus`` -- a starting mask for
    adjudicating a volume_annotation scheme: the readers' majority vote or
    their STAPLE consensus (potato/media/volume_consensus.py).

    Body ``{instance_id, schema, method: majority|staple}``. Answers
    ``{masks: {label: {k: rle}}, readers: n, method}``; ``method`` is
    ``majority`` when STAPLE was asked for with fewer than three readers.
    """
    authorized, _username, error = _check_adjudicator_auth()
    if not authorized:
        return error
    body = request.get_json(silent=True) or {}
    instance_id = str(body.get("instance_id") or "")
    schema = str(body.get("schema") or "")
    method = str(body.get("method") or "majority")
    scheme = next((s for s in config.get("annotation_schemes") or []
                   if isinstance(s, dict) and s.get("name") == schema
                   and s.get("annotation_type") == "volume_annotation"), None)
    if scheme is None:
        return jsonify({"error": "unknown volume_annotation schema"}), 404
    item = get_adjudication_manager().get_item(instance_id)
    if not item:
        return jsonify({"error": "Item not found in adjudication queue"}), 404
    from potato.media.volume_consensus import METHODS, consensus_masks
    from potato.media.volume_masks import masks_from_volume
    from potato.server_utils.iaa.volume_agreement import _annotation
    if method not in METHODS:
        return jsonify({"error": f"method must be one of {', '.join(METHODS)}"}), 400
    answers = [a for a in (_annotation((ann or {}).get(schema))
                           for ann in item.annotations.values()) if a]
    shapes = {tuple(a.get("shape") or ()) for a in answers}
    if not answers:
        return jsonify({"masks": {}, "readers": 0, "method": method})
    if len(shapes) != 1 or len(next(iter(shapes))) != 3:
        return jsonify({"error": "the readers painted on different versions of the volume"}), 409
    # The stored shape comes from the browser: check it against the file
    # before allocating a mask of that size, and so that masks drawn on an
    # older version of the file are not laid over the new one.
    from potato.media.volumes import VolumeError, open_item_volume
    path = (get_adjudication_manager().get_item_data(instance_id) or {}).get(
        scheme.get("source_field") or "volume")
    try:
        volume = open_item_volume(config, str(path or ""))
    except VolumeError as exc:
        return jsonify({"error": public_error(exc)}), 415
    if volume is None or list(next(iter(shapes))) != list(volume.shape):
        return jsonify({"error": "the readers painted on a volume of another shape than the "
                                 "file has now"}), 409
    labels = [l if isinstance(l, str) else (l or {}).get("name")
              for l in scheme.get("labels") or []]
    used = "staple" if method == "staple" and len(answers) >= 3 else "majority"
    masks = consensus_masks(answers, next(iter(shapes)), [l for l in labels if l], used)
    return jsonify({"masks": {label: masks_from_volume(mask) for label, mask in masks.items()},
                    "readers": len(answers), "method": used})


@app.route('/adjudicate/api/similar/<instance_id>', methods=['GET'])
def adjudicate_api_similar(instance_id):
    """Get similar items for a specific instance (lazy-loading endpoint)."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()
    enabled = adj_mgr.adj_config.similarity_enabled
    similar_items = adj_mgr.get_similar_items(instance_id) if enabled else []
    from potato.server_utils import text_to_image
    if text_to_image.hides_text(config):
        similar_items = _without_text_previews(similar_items)

    return jsonify({
        "enabled": enabled,
        "instance_id": instance_id,
        "similar_items": similar_items,
        "count": len(similar_items),
    })


@app.route('/adjudicate/api/explain/<instance_id>', methods=['GET'])
def adjudicate_api_explain(instance_id):
    """What the decision model makes of a disputed item: its distribution,
    the sentences that move it most and a tag
    (decision_assist.disagreement_explainer; potato/ai/disagreement_explainer.py)."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.disagreement_explainer import explain, settings as dx_settings
    if not dx_settings(config)["enabled"]:
        return jsonify({"enabled": False})
    adj_mgr = get_adjudication_manager()
    item = adj_mgr.get_item(instance_id)
    if not item:
        return jsonify({"error": "Item not found in adjudication queue"}), 404
    scheme = request.args.get("scheme", "")
    human = []
    for _user, answers in (item.annotations or {}).items():
        value = (answers or {}).get(scheme) if isinstance(answers, dict) else None
        if isinstance(value, dict):
            chosen = [k for k, v in value.items() if v not in (None, False, "", "false")]
            if len(chosen) == 1:
                human.append(str(chosen[0]))
        elif isinstance(value, str):
            human.append(value)
    from potato.server_utils import text_to_image
    try:
        result = explain(config, get_decision_assist(config), str(instance_id), scheme, human,
                         hide_text=text_to_image.hides_text(config))
    except Exception as exc:  # noqa: BLE001 - the page works without it
        logger.info("disagreement explainer failed for %s: %s", instance_id, exc)
        return jsonify({"enabled": True, "error": "The decision model did not answer."})
    return jsonify(result)


@app.route('/admin/api/adjudication', methods=['GET'])
def admin_api_adjudication():
    """Admin dashboard overview of adjudication status."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    adj_mgr = get_adjudication_manager()
    if not adj_mgr or not adj_mgr.adj_config.enabled:
        return jsonify({"enabled": False, "message": "Adjudication not configured"})

    overview = admin_dashboard.get_adjudication_overview()
    return jsonify(overview)


# ============================================================================
# BWS Scoring Admin API Routes
# ============================================================================

@app.route('/admin/api/bws_scoring', methods=['GET'])
def admin_api_bws_scoring():
    """Get current BWS scoring status and cached scores."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.server_utils.bws_options import options_scheme
    from potato.server_utils.bws_options import pool_items as _options_pool
    if not config.get("bws_config") and options_scheme(config) is None:
        return jsonify({"error": "BWS not configured"}), 400

    return jsonify({
        "total_items": len(config.get("_bws_pool_items")
                           or _options_pool(get_item_state_manager().items(), config)),
        "total_annotations": 0,
        "method": config.get("bws_config", {}).get("scoring", {}).get("method", "counting"),
        "scores": [],
    })


@app.route('/admin/api/bws_scoring/generate', methods=['POST'])
def admin_api_bws_scoring_generate():
    """Generate BWS scores from current annotations."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.server_utils.bws_options import bws_items_of, options_scheme
    from potato.server_utils.bws_options import pool_items as _options_pool
    if not config.get("bws_config") and options_scheme(config) is None:
        return jsonify({"error": "BWS not configured"}), 400

    method = request.args.get("method", "counting")

    from potato.bws_scoring import BwsScorer, write_scores

    # Collect annotations from all users
    pool_items = config.get("_bws_pool_items") or _options_pool(
        get_item_state_manager().items(), config)
    id_key = config["item_properties"]["id_key"]
    text_key = config["item_properties"]["text_key"]

    # Find BWS schema name
    bws_schema_name = None
    for scheme in config.get("annotation_schemes", []):
        if scheme.get("annotation_type") == "bws":
            bws_schema_name = scheme["name"]
            break

    if not bws_schema_name:
        return jsonify({"error": "No BWS annotation scheme found"}), 400

    # Collect annotations from all user states
    ism = get_item_state_manager()
    usm = get_user_state_manager()
    annotations = []

    # Build a lookup of instance_id -> bws_items from items
    instance_bws_items = {}
    for item in ism.items():
        item_data = item.get_data()
        bws_items = bws_items_of(item_data, config, item.get_id())
        if bws_items:
            instance_bws_items[item.get_id()] = bws_items

    # Iterate all user states to collect annotations
    for user_state in usm.get_all_users():
        username = user_state.get_user_id()
        label_store = getattr(user_state, 'instance_id_to_label_to_value', {})

        for instance_id, labels in label_store.items():
            bws_items = instance_bws_items.get(instance_id, [])
            if not bws_items:
                continue

            # Labels is {Label -> value} dict. Find best/worst for this schema.
            best_val = None
            worst_val = None
            for label_obj, value in labels.items():
                if label_obj.get_schema() == bws_schema_name:
                    if label_obj.get_name() == "best":
                        best_val = value
                    elif label_obj.get_name() == "worst":
                        worst_val = value

            if best_val and worst_val:
                annotations.append({
                    "instance_id": instance_id,
                    "bws_items": bws_items,
                    "best": best_val,
                    "worst": worst_val,
                    "annotator": username,
                })

    if not annotations:
        return jsonify({
            "status": "success",
            "total_items": len(pool_items),
            "total_annotations": 0,
            "method": method,
            "scores": [],
            "message": "No BWS annotations found yet",
        })

    try:
        scorer = BwsScorer(annotations, pool_items, id_key, text_key)
        scores_dict = scorer.score(method)
    except ImportError as e:
        logger.error("BWS scoring import error: %s", traceback.format_exc())
        return jsonify({"error": "A required dependency is missing"}), 400
    except Exception as e:
        logger.error("BWS scoring failed: %s", traceback.format_exc())
        return jsonify({"error": "An internal error occurred"}), 500

    # Write scores file
    output_dir = config.get("output_annotation_dir", "annotation_output")
    output_path = os.path.join(output_dir, "bws_scores.tsv")
    try:
        write_scores(scores_dict, output_path)
    except Exception as e:
        logger.warning(f"Failed to write BWS scores file: {e}")

    # Sort and format for response
    sorted_scores = sorted(
        scores_dict.items(), key=lambda x: x[1]["score"], reverse=True
    )
    scores_list = []
    for rank, (item_id, data) in enumerate(sorted_scores, 1):
        scores_list.append({
            "rank": rank,
            "item_id": item_id,
            "text": data.get("text", "")[:200],
            "score": round(data["score"], 6),
            "best_count": data.get("best_count"),
            "worst_count": data.get("worst_count"),
            "appearances": data.get("appearances"),
        })

    return jsonify({
        "status": "success",
        "total_items": len(pool_items),
        "total_annotations": len(annotations),
        "method": method,
        "scores": scores_list,
    })


# ============================================================================
# IBWS Admin API Routes
# ============================================================================

@app.route('/admin/api/ibws_status', methods=['GET'])
def admin_api_ibws_status():
    """Get current IBWS round status and progress."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    if not config.get("ibws_config"):
        return jsonify({"error": "IBWS not configured"}), 400

    from potato.ibws_manager import get_ibws_manager
    ibws_mgr = get_ibws_manager()
    if not ibws_mgr:
        return jsonify({"error": "IBWS manager not initialized"}), 500

    return jsonify(ibws_mgr.get_round_info())


@app.route('/admin/api/ibws_ranking', methods=['GET'])
def admin_api_ibws_ranking():
    """Get current IBWS ordinal ranking."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    if not config.get("ibws_config"):
        return jsonify({"error": "IBWS not configured"}), 400

    from potato.ibws_manager import get_ibws_manager
    ibws_mgr = get_ibws_manager()
    if not ibws_mgr:
        return jsonify({"error": "IBWS manager not initialized"}), 500

    ranking = ibws_mgr.get_final_ranking()
    return jsonify({
        "completed": ibws_mgr.is_completed(),
        "current_round": ibws_mgr.current_round,
        "ranking": ranking,
    })


# ============================================================================
# MACE Admin API Routes
# ============================================================================

@app.route('/admin/api/mace/overview', methods=['GET'])
def admin_api_mace_overview():
    """Admin dashboard overview of MACE competence estimation results."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    return jsonify(admin_dashboard.get_mace_overview())


@app.route('/admin/api/mace/predictions', methods=['GET'])
def admin_api_mace_predictions():
    """Get MACE predicted labels, optionally filtered by schema and instance."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    schema = request.args.get('schema')
    instance_id = request.args.get('instance_id')

    if not schema:
        return jsonify({"error": "schema parameter required"}), 400

    return jsonify(admin_dashboard.get_mace_predictions(schema, instance_id))


@app.route('/admin/api/mace/trigger', methods=['POST'])
def admin_api_mace_trigger():
    """Manually trigger a MACE recomputation."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.mace_manager import get_mace_manager
    mace_mgr = get_mace_manager()
    if not mace_mgr or not mace_mgr.mace_config.enabled:
        return jsonify({"error": "MACE not enabled"}), 400

    results = mace_mgr.run_all_schemas()
    return jsonify({
        "status": "success",
        "schemas_processed": len(results),
        "schemas": list(results.keys()),
    })


# =============================================================================
# Embedding Visualization API Endpoints
# =============================================================================

@app.route('/admin/api/embedding_viz/data', methods=['GET'])
def admin_api_embedding_viz_data():
    """
    Get visualization data for the embedding scatter plot.
    Admin-only endpoint requiring API key.

    Query Parameters:
        force_refresh: If "true", force recomputation of UMAP projection

    Returns:
        JSON with points, labels, label_colors, and stats
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.embedding_visualization import get_embedding_viz_manager

    viz_manager = get_embedding_viz_manager()
    if not viz_manager:
        return jsonify({
            "error": "Embedding visualization not initialized. "
                     "Ensure diversity_ordering is enabled in config."
        }), 400

    if not viz_manager.enabled:
        return jsonify({
            "error": "Embedding visualization disabled. "
                     "Install umap-learn: pip install umap-learn"
        }), 400

    try:
        force_refresh = request.args.get('force_refresh', 'false').lower() == 'true'
        data = viz_manager.get_visualization_data(force_refresh=force_refresh)

        # Convert to JSON-serializable format
        points_json = []
        for p in data.points:
            points_json.append({
                "instance_id": p.instance_id,
                "x": p.x,
                "y": p.y,
                "label": p.label,
                "label_source": p.label_source,
                "preview": p.preview,
                "preview_type": p.preview_type,
                "annotated": p.annotated,
                "annotation_count": p.annotation_count
            })

        return jsonify({
            "points": points_json,
            "labels": data.labels,
            # label_colors is keyed by label, with None standing for "unannotated".
            # Flask sorts dict keys before serialising, and comparing None to a str
            # raises TypeError, so the whole response 500'd as soon as any instance
            # was unlabelled — i.e. always, on a fresh task. JSON has no null key in
            # any case, and the client already looks this up as the string "null"
            # (embedding-viz.js: label_colors[point.label] with point.label === null).
            "label_colors": {("null" if k is None else k): v
                             for k, v in data.label_colors.items()},
            "stats": data.stats
        })

    except Exception as e:
        logger.error("Error getting embedding visualization data: %s", traceback.format_exc())
        return jsonify({"error": "An internal error occurred"}), 500


@app.route('/admin/api/embedding_viz/reorder', methods=['POST'])
def admin_api_embedding_viz_reorder():
    """
    Reorder the annotation queue based on selected instances.
    Admin-only endpoint requiring API key.

    JSON Body:
        selections: List of selection groups, each with:
            - instance_ids: List of selected instance IDs
            - priority: Priority number (lower = higher priority)
        interleave: Whether to interleave selections (default: true)

    Returns:
        JSON with success status, reordered_count, and new_order_preview
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.embedding_visualization import get_embedding_viz_manager

    viz_manager = get_embedding_viz_manager()
    if not viz_manager or not viz_manager.enabled:
        return jsonify({"error": "Embedding visualization not available"}), 400

    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        selections = data.get("selections", [])
        interleave = data.get("interleave", True)

        if not selections:
            return jsonify({"error": "No selections provided"}), 400

        result = viz_manager.reorder_instances(selections, interleave=interleave)
        return jsonify(result)

    except Exception as e:
        logger.error("Error reordering instances: %s", traceback.format_exc())
        return jsonify({"success": False, "error": "An internal error occurred"}), 500


@app.route('/admin/api/embedding_viz/refresh', methods=['POST'])
def admin_api_embedding_viz_refresh():
    """
    Force re-computation of embeddings and UMAP projection.
    Admin-only endpoint requiring API key.

    JSON Body (optional):
        force_recompute: If true, invalidate cache and recompute (default: true)

    Returns:
        JSON with status and statistics
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.embedding_visualization import get_embedding_viz_manager

    viz_manager = get_embedding_viz_manager()
    if not viz_manager or not viz_manager.enabled:
        return jsonify({"error": "Embedding visualization not available"}), 400

    try:
        data = request.get_json() or {}
        force_recompute = data.get("force_recompute", True)

        if force_recompute:
            viz_manager.invalidate_cache()

        # Trigger recomputation by fetching data
        viz_data = viz_manager.get_visualization_data(force_refresh=True)

        return jsonify({
            "status": "success",
            "stats": viz_data.stats
        })

    except Exception as e:
        logger.error("Error refreshing embedding visualization: %s", traceback.format_exc())
        return jsonify({"status": "error", "error": "An internal error occurred"}), 500


@app.route('/admin/api/embedding_viz/stats', methods=['GET'])
def admin_api_embedding_viz_stats():
    """
    Get embedding visualization statistics.
    Admin-only endpoint requiring API key.

    Returns:
        JSON with visualization manager statistics
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.embedding_visualization import get_embedding_viz_manager

    viz_manager = get_embedding_viz_manager()
    if not viz_manager:
        return jsonify({
            "enabled": False,
            "error": "Embedding visualization not initialized"
        })

    return jsonify(viz_manager.get_stats())


# =============================================================================
# Data Sources API Endpoints
# =============================================================================

@app.route('/admin/api/data_sources', methods=['GET'])
def admin_api_data_sources():
    """
    List all data sources with their status.

    Returns:
        JSON with list of sources and their status
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({
            "enabled": False,
            "message": "Data sources not configured"
        })

    return jsonify({
        "enabled": True,
        "sources": manager.list_sources(),
        "stats": manager.get_stats()
    })


@app.route('/admin/api/data_sources/<source_id>/load_more', methods=['POST'])
def admin_api_data_sources_load_more(source_id):
    """
    Load more items from a specific data source.

    Args:
        source_id: The source identifier

    Query params:
        count: Number of items to load (optional, uses batch_size default)

    Returns:
        JSON with number of items loaded
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({"error": "Data sources not configured"}), 400

    try:
        # Get optional count parameter
        count = request.args.get('count', type=int)

        loaded = manager.load_more(source_id, count=count)
        return jsonify({
            "status": "success",
            "source_id": source_id,
            "items_loaded": loaded
        })
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        logger.exception(f"Error loading more from {source_id}")
        return jsonify({"error": "Error loading more; see the server log"}), 500


@app.route('/admin/api/data_sources/<source_id>/refresh', methods=['POST'])
def admin_api_data_sources_refresh(source_id):
    """
    Refresh a data source (re-fetch from remote).

    Args:
        source_id: The source identifier

    Returns:
        JSON with refresh status
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({"error": "Data sources not configured"}), 400

    try:
        success = manager.refresh_source(source_id)
        return jsonify({
            "status": "success" if success else "failed",
            "source_id": source_id
        })
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        logger.exception(f"Error refreshing source {source_id}")
        return jsonify({"error": f"Error refreshing source {source_id}; see the server log"}), 500


@app.route('/admin/api/data_sources/live', methods=['GET'])
def admin_api_live_ingestion_status():
    """
    Report polling status and ingestion statistics for every live source.

    Returns:
        JSON with a status object per live-ingestion worker
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({"error": "Data sources not configured"}), 400

    if not manager.has_live_sources():
        return jsonify({
            "enabled": False,
            "message": "No live-ingestion sources configured"
        })

    return jsonify({
        "enabled": True,
        "sources": manager.get_live_ingestion_status(),
    })


@app.route('/admin/api/data_sources/<source_id>/live', methods=['GET'])
def admin_api_live_ingestion_source_status(source_id):
    """
    Report polling status and statistics for one live source.

    Args:
        source_id: The source identifier

    Returns:
        JSON status for that worker
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({"error": "Data sources not configured"}), 400

    status = manager.get_live_ingestion_status(source_id)
    if status is None:
        if manager.get_source(source_id) is None:
            return jsonify({"error": f"Unknown source: {source_id}"}), 404
        return jsonify({
            "error": f"Source '{source_id}' does not have live_ingestion enabled"
        }), 400

    return jsonify(status)


@app.route('/admin/api/data_sources/<source_id>/live/poll', methods=['POST'])
def admin_api_live_ingestion_poll(source_id):
    """
    Run one poll immediately, without waiting for the next interval.

    Useful after a source has been repaired, or to confirm connectivity
    without reading the log.

    Args:
        source_id: The source identifier

    Returns:
        JSON with the counts from this single poll
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({"error": "Data sources not configured"}), 400

    try:
        result = manager.poll_source_now(source_id)
        return jsonify({
            "status": "success",
            "source_id": source_id,
            **result,
        })
    except ValueError as e:
        if manager.get_source(source_id) is None:
            return jsonify({"error": f"Unknown source: {source_id}"}), 404
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.exception(f"Forced live poll failed for {source_id}")
        return jsonify({"error": "Forced live poll failed; see the server log"}), 500


@app.route('/admin/api/cache/clear', methods=['POST'])
def admin_api_cache_clear():
    """
    Clear the data source cache.

    Returns:
        JSON with number of entries cleared
    """
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403

    from potato.data_sources import get_data_source_manager

    manager = get_data_source_manager()
    if not manager:
        return jsonify({"error": "Data sources not configured"}), 400

    try:
        entries_cleared = manager.clear_cache()
        return jsonify({
            "status": "success",
            "entries_cleared": entries_cleared
        })
    except Exception as e:
        logger.exception("Error clearing cache")
        return jsonify({"error": "Error clearing cache; see the server log"}), 500


@app.route('/admin/api/webhooks', methods=['GET'])
def admin_api_webhooks():
    """Get webhook configuration and delivery stats."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin access required"}), 403

    from potato.webhooks import get_webhook_emitter
    emitter = get_webhook_emitter()
    if not emitter:
        return jsonify({"enabled": False, "endpoints": [], "stats": {}})

    return jsonify({
        "enabled": True,
        "endpoints": emitter.get_endpoint_info(),
        "stats": emitter.get_stats(),
    })


@app.route('/admin/api/webhooks/test', methods=['POST'])
def admin_api_webhooks_test():
    """Send a test webhook event to verify endpoint connectivity."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin access required"}), 403

    from potato.webhooks import get_webhook_emitter
    emitter = get_webhook_emitter()
    if not emitter:
        return jsonify({"error": "Webhooks not enabled"}), 400

    import datetime
    test_payload = {
        "event": "webhook.test",
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "data": {"message": "Test webhook from Potato admin"},
    }
    count = emitter.emit("webhook.test", test_payload)
    return jsonify({"status": "sent", "endpoints_matched": count})


@app.route('/admin/api/export/formats', methods=['GET'])
def admin_api_export_formats():
    """List available export formats with metadata."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({"error": "Admin access required"}), 403

    from potato.export import export_registry
    formats = export_registry.list_exporters()
    return jsonify({"formats": formats})


def _archive_paths():
    """Absolute (output_dir, task_dir) for the running task."""
    task_dir = os.path.abspath(config.get("task_dir") or ".")
    output_dir = config.get("output_annotation_dir") or "annotation_output"
    if not os.path.isabs(output_dir):
        output_dir = os.path.join(task_dir, output_dir)
    return os.path.abspath(output_dir), task_dir


@app.route('/admin/api/data/manifest', methods=['GET'])
def admin_api_data_manifest():
    """What a data archive would contain, and how large it would be.

    Lets `potato deploy pull` report a size before downloading, and gives it
    something to check the result against.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="export_data"):
        return jsonify({"error": "Admin access required"}), 403

    from potato.server_utils.data_archive import archive_manifest

    output_dir, task_dir = _archive_paths()
    payload = archive_manifest(output_dir, task_dir)
    payload["task_name"] = config.get("annotation_task_name") or "potato"
    return jsonify(payload)


@app.route('/admin/api/data/archive', methods=['GET'])
def admin_api_data_archive():
    """Download everything collected, as a gzipped tar.

    The transport of last resort, and the only one on a host without SSH — a
    Space, a Render service, anything serverless. Those are also the hosts whose
    filesystem does not survive a restart, so this is not a convenience.

    Streamed rather than assembled in memory: a study with media produces an
    archive larger than a small container's RAM, and building it there would
    kill the server being backed up.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="export_data"):
        return jsonify({"error": "Admin access required"}), 403

    from potato.server_utils.data_archive import archive_filename, stream_archive

    output_dir, task_dir = _archive_paths()
    task_name = config.get("annotation_task_name") or "potato"
    filename = archive_filename(task_name)

    logger.info("Serving a data archive of %s to an admin API caller", output_dir)
    response = Response(stream_archive(output_dir, task_dir, config=config),
                        mimetype="application/gzip")
    from potato.server_utils.unicode_names import attachment_header
    response.headers["Content-Disposition"] = attachment_header(filename)
    # The content is generated per request and must never be cached by a proxy:
    # it is a complete copy of the study's data.
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route('/admin/api/export', methods=['POST'])
def admin_api_export():
    """Run an export in the requested format and return the result."""
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key, permission="export_data"):
        return jsonify({"error": "Admin access required"}), 403

    data = request.get_json(silent=True) or {}
    fmt = data.get("format")
    if not fmt:
        return jsonify({"error": "Missing required field: format"}), 400

    output = data.get("output", "")
    options = data.get("options") or {}
    # Options that name a server path (a directory to write into, a file to
    # read, a filename with a folder) are for `potato export` on the server,
    # not for a remote caller (potato/export/option_safety.py).
    from potato.export.option_safety import export_options_problem
    _problem = export_options_problem(options)
    if _problem:
        return jsonify({"error": _problem}), 400

    config_file = config.get("__config_file__")
    if not config_file:
        return jsonify({"error": "Config file path not available"}), 500

    try:
        from potato.export.cli import build_export_context
        from potato.export import export_registry

        # Check the format before it is used as a directory name below: an
        # unregistered value such as "../../x" created a directory anywhere
        # the server could write and then failed (CodeQL #262).
        if not isinstance(fmt, str) or not export_registry.is_registered(fmt):
            return jsonify({
                "error": f"Unknown export format: {str(fmt)[:80]!r}",
                "available": export_registry.get_supported_formats(),
            }), 400

        context = build_export_context(config_file)
        # Files go under <output_annotation_dir>/exports/. With no `output`
        # the folder is exports/<format>/ (the auto-export convention, and what
        # the dashboard's Export button uses). A caller may name a folder, but
        # only one inside exports/: a free path let any holder of the admin
        # key write files anywhere the server could, which MCP's export_data
        # already refused. The Hugging Face exporter is the exception: its
        # `output` is a Hub repo id ("org/name"), not a path.
        if fmt != "huggingface":
            base_out = getattr(context, "output_dir", "") or os.getcwd()
            exports_root = os.path.realpath(os.path.join(base_out, "exports"))
            target = os.path.realpath(os.path.join(exports_root, str(output or fmt)))
            # Two separate tests, as in media/paths.py: CodeQL cannot read the
            # fall-through of `!= root and not startswith`.
            if target == exports_root:
                output = exports_root
            elif not target.startswith(exports_root + os.sep):
                return jsonify({
                    "error": "output must be a folder inside the study's "
                             "exports directory",
                }), 400
            else:
                output = target
            os.makedirs(output, exist_ok=True)
        result = export_registry.export(fmt, context, output, options)

        return jsonify({
            "success": result.success,
            "format": result.format_name,
            "files_written": result.files_written,
            "stats": result.stats,
            "warnings": result.warnings,
            "errors": result.errors,
        })
    except Exception as e:
        logger.exception("Export failed: %s", e)
        return jsonify({"error": "The export failed; see the server log"}), 500


@app.route('/adjudicate/api/submit', methods=['POST'])
def adjudicate_api_submit():
    """Submit an adjudication decision."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()

    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        instance_id = data.get('instance_id')
        if not instance_id:
            return jsonify({"error": "instance_id is required"}), 400

        # `require_notes_on_override` and `require_confidence` were enforced
        # only in the browser. An override with empty notes returned
        # {"status": "ok"} and reached both export files, and a submission
        # with no confidence key at all was published as "medium" -- a value
        # researchers filter on, recorded as though it had been chosen.
        policy_error = _adjudication_policy_error(adj_mgr, data)
        if policy_error:
            return jsonify({"error": policy_error}), 400

        # Resolve any {annotator, idx} picks into real annotation objects
        # BEFORE storing. The adjudication UI records geometry decisions as
        # references; stored that way the adjudicated result is unusable — no
        # CV exporter can read it, and the reference dangles if the annotator's
        # own work later changes.
        label_decisions = _resolve_adjudicated_geometry(
            adj_mgr, str(instance_id), data.get('label_decisions', {}))

        decision = AdjudicationDecision(
            instance_id=str(instance_id),
            adjudicator_id=username,
            timestamp=datetime.datetime.now().isoformat(),
            label_decisions=label_decisions,
            span_decisions=data.get('span_decisions', []),
            source=data.get('source', {}),
            # Absent stays absent. A default here is indistinguishable in
            # the export from a considered choice.
            confidence=data.get('confidence') or '',
            notes=data.get('notes', ''),
            error_taxonomy=data.get('error_taxonomy', []),
            guideline_update_flag=data.get('guideline_update_flag', False),
            guideline_update_notes=data.get('guideline_update_notes', ''),
            time_spent_ms=data.get('time_spent_ms', 0),
            nothing_here=_adjudicated_nothing(data.get('nothing_here')),
        )

        success = adj_mgr.submit_decision(decision)
        if success:
            return jsonify({"status": "ok", "instance_id": instance_id})
        else:
            return jsonify({"error": "Failed to save decision"}), 500

    except Exception as e:
        logger.exception("Error submitting adjudication decision")
        return jsonify({"error": "Error submitting adjudication decision; see the server log"}), 500


@app.route('/adjudicate/api/stats', methods=['GET'])
def adjudicate_api_stats():
    """Get adjudication progress statistics."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()
    stats = adj_mgr.get_stats()
    return jsonify(stats)


@app.route('/adjudicate/api/skip/<instance_id>', methods=['POST'])
def adjudicate_api_skip(instance_id):
    """Skip an adjudication item."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()
    success = adj_mgr.skip_item(instance_id, username)

    if success:
        return jsonify({"status": "ok", "instance_id": instance_id})
    else:
        return jsonify({"error": "Item not found"}), 404


@app.route('/adjudicate/api/next', methods=['GET'])
def adjudicate_api_next():
    """Get the next item to adjudicate."""
    authorized, username, error = _check_adjudicator_auth()
    if not authorized:
        return error

    adj_mgr = get_adjudication_manager()
    item = adj_mgr.get_next_item(username)

    if not item:
        return jsonify({"item": None, "message": "No more items to adjudicate"})

    item_text = adj_mgr.get_item_text(item.instance_id)
    item_data = adj_mgr.get_item_data(item.instance_id)

    return jsonify({
        "item": item.to_dict(),
        "item_text": item_text,
        "item_data": item_data,
        "item_display_html": _adjudication_display_html(item_data),
        "item_internal_fields": sorted(_ADJUDICATION_INTERNAL_FIELDS),
    })


# ============================================================================
# Chat Support API Endpoints
# ============================================================================

@app.route("/api/chat/send", methods=["POST"])
def chat_send():
    """Send a message to the LLM chat assistant and get a response."""
    import time as time_module
    from potato.chat_manager import get_chat_manager
    from potato.interaction_tracking import (
        get_or_create_behavioral_data, ChatMessage,
    )

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    data = request.get_json()
    if not data or not data.get("message"):
        return jsonify({"error": "No message provided"}), 400

    chat_manager = get_chat_manager()
    if not chat_manager or not chat_manager.enabled:
        return jsonify({"error": "Chat support is not enabled"}), 404

    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    # Get instance info
    instance_id = data.get("instance_id")
    if not instance_id:
        current_instance = user_state.get_current_instance()
        if current_instance:
            instance_id = current_instance.get_id()

    # The item's text goes into the prompt, so the reply can repeat it: only
    # the caller's own items (GHSA-m7j5).
    if instance_id:
        _refusal = _item_refusal_either_id(user_state, str(instance_id))
        if _refusal is not None:
            return _refusal

    blind = _engine_blind_refusal(username, instance_id)
    if blind is not None:
        return blind

    # Get instance text for context
    instance_text = ""
    if instance_id:
        item_state_mgr = get_item_state_manager()
        item = item_state_mgr.get_item(instance_id)
        if item:
            text_key = config.get("item_properties", {}).get("text_key", "text")
            item_data = item.get_data()
            instance_text = item_data.get(text_key, item.get_text())

    # Get behavioral data and existing chat history
    bd = get_or_create_behavioral_data(
        user_state.instance_id_to_behavioral_data,
        instance_id or "",
    )

    # Build history from chat_history (only role + content for the LLM)
    history = [
        {"role": msg.role, "content": msg.content}
        for msg in bd.chat_history
        if isinstance(msg, ChatMessage)
    ]

    # Enforce max history
    max_hist = chat_manager.max_history_per_instance
    if len(history) > max_hist:
        history = history[-max_hist:]

    user_message = data["message"]
    now = time_module.time()

    # Send to LLM
    result = chat_manager.send_message(
        user_message, instance_text, instance_id or "", history
    )

    # Record messages in behavioral data
    bd.chat_history.append(ChatMessage(
        role="user",
        content=user_message,
        timestamp=now,
        instance_id=instance_id or "",
    ))
    bd.chat_history.append(ChatMessage(
        role="assistant",
        content=result["content"],
        timestamp=time_module.time(),
        instance_id=instance_id or "",
        response_time_ms=result["response_time_ms"],
    ))

    # Log interaction event
    bd.add_interaction(
        event_type="chat_message_sent",
        target="chat_sidebar",
        metadata={
            "message_length": len(user_message),
            "response_length": len(result["content"]),
            "response_time_ms": result["response_time_ms"],
        },
    )

    # Persist user state
    usm = get_user_state_manager()
    if usm:
        usm.save_user_state(user_state)

    return jsonify(result)


@app.route("/api/chat/history", methods=["GET"])
def chat_history():
    """Get chat history for a specific instance."""
    from potato.interaction_tracking import get_or_create_behavioral_data, ChatMessage

    if 'username' not in session:
        return jsonify({"error": "Not authenticated"}), 401

    username = session['username']
    instance_id = request.args.get("instance_id", "")

    user_state = get_user_state(username)
    if not user_state:
        return jsonify({"error": "User state not found"}), 404

    if not instance_id:
        current_instance = user_state.get_current_instance()
        if current_instance:
            instance_id = current_instance.get_id()

    # Get existing behavioral data (don't create if it doesn't exist)
    bd_dict = user_state.instance_id_to_behavioral_data
    if instance_id and instance_id in bd_dict:
        bd = get_or_create_behavioral_data(bd_dict, instance_id)
        messages = [
            msg.to_dict() if hasattr(msg, 'to_dict') else msg
            for msg in bd.chat_history
        ]
    else:
        messages = []

    return jsonify({"messages": messages, "instance_id": instance_id})


@app.route("/api/chat/config", methods=["GET"])
def chat_config():
    """Get chat UI configuration."""
    from potato.chat_manager import get_chat_manager

    chat_manager = get_chat_manager()
    if not chat_manager:
        return jsonify({"enabled": False})

    return jsonify(chat_manager.get_ui_config())


@app.route('/shutdown', methods=['POST'])
def shutdown():
    """Stop the development server.

    This shipped with no authentication of any kind. Under gunicorn it is inert
    (werkzeug.server.shutdown is absent, so it 500s), but under `potato start`
    -- which is how nearly every task is run -- an unauthenticated POST from
    anyone who could reach the port stopped the server.
    """
    api_key = request.headers.get('X-API-Key')
    if not validate_admin_api_key(api_key):
        return jsonify({'error': 'Admin authentication required'}), 403

    func = request.environ.get('werkzeug.server.shutdown')
    if func is None:
        return jsonify({'error': 'Not running with the Werkzeug Server'}), 500
    logger.info('Shutting down server via /shutdown (authorized)')
    func()
    return jsonify({'status': 'Server shutting down...'})

