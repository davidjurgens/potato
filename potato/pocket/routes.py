"""Flask blueprint for Pocket Mode (mobile-first annotation PWA).

- ``GET /pocket``                     — the mobile annotation page (session auth)
- ``GET /pocket/api/task``            — task name, schema specs, capability verdict
- ``GET /pocket/api/batch?n=``        — next items for the card stack / offline queue
- ``GET /pocket/manifest.webmanifest`` — PWA manifest
- ``GET /pocket/sw.js``               — service worker (served under /pocket so its
                                        scope covers the app shell)

Annotation saves go through the EXISTING ``/updateinstance`` endpoint with the
same payload the desktop page sends — Pocket Mode adds no new write path.
"""

import logging
from functools import wraps
from typing import Any, Dict, Optional
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from potato.pocket.config import (
    PocketConfig,
    parse_pocket_config,
    pocket_capability,
    touch_usability,
)

logger = logging.getLogger(__name__)

pocket_bp = Blueprint("pocket", __name__, url_prefix="/pocket")

# Initialized by init_pocket() on every server boot path (run_server,
# create_app, FlaskTestServer) — the module must not rely on importing a
# specific flask_server module instance (the __main__ vs potato.flask_server
# split makes that unreliable).
_app_config: Optional[Dict[str, Any]] = None
_pocket_config: Optional[PocketConfig] = None


def init_pocket(app_config: Dict[str, Any]) -> Optional[PocketConfig]:
    """Store config for the blueprint. Returns None when disabled."""
    global _app_config, _pocket_config
    if not (app_config.get("pocket") or {}).get("enabled", False):
        _app_config = None
        _pocket_config = None
        return None
    _app_config = app_config
    _pocket_config = parse_pocket_config(app_config)
    capable, incompatible = pocket_capability(app_config)
    if not capable:
        logger.warning(
            "Pocket Mode enabled but schemes %s are not touch-capable; "
            "/pocket will explain rather than degrade", incompatible)
    logger.info("Pocket Mode enabled (batch_size=%d)", _pocket_config.batch_size)
    return _pocket_config


def clear_pocket() -> None:
    global _app_config, _pocket_config
    _app_config = None
    _pocket_config = None


#: Readable cookie naming the signed-in account, for pocket.js to check while
#: offline. See _mirror_signed_in_account.
POCKET_USER_COOKIE = "pocket_user"


@pocket_bp.after_app_request
def _mirror_signed_in_account(response):
    """Keep ``pocket_user`` equal to the session's account.

    Pocket opens offline from the task and batch it stored on the phone, and
    nothing on the phone could tell whether that account was still signed in:
    the session cookie is HttpOnly. A phone signed out (or signed in as
    someone else through the desktop page) still opened the last account's
    batch with no connection and queued answers under that account.

    This cookie is set on any response while someone is signed in and removed
    on the first response after they are not, whichever route did it --
    /logout, a SAML logout, /auth for another account. pocket.js opens offline
    only when it names the account the stored task belongs to. It names the
    account and grants nothing: the server reads only the session.
    """
    if _pocket_config is None or request.path.startswith("/static/"):
        return response
    try:
        user = session.get("username")
    except Exception:
        return response
    current = request.cookies.get(POCKET_USER_COOKIE)
    wanted = quote(str(user), safe="") if user else None
    from flask import current_app
    interface = current_app.session_interface
    # Same lifetime as the session cookie, refreshed whenever Flask refreshes
    # that one. As a browser-session cookie it died with the browser while
    # the permanent session lived on, so a phone that prefetched on wifi and
    # was restarted in the field opened offline as "signed out".
    if wanted and (wanted != current or interface.should_set_cookie(current_app, session)):
        response.set_cookie(
            POCKET_USER_COOKIE, wanted, path="/", httponly=False,
            expires=interface.get_expiration_time(current_app, session),
            samesite=current_app.config.get("SESSION_COOKIE_SAMESITE") or "Lax",
            secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")))
    elif not wanted and current:
        response.delete_cookie(POCKET_USER_COOKIE, path="/")
    return response


def pocket_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if _pocket_config is None:
            return jsonify({"error": "Pocket Mode not enabled"}), 404
        return f(*args, **kwargs)

    return decorated_function


def api_login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "username" not in session:
            return jsonify({"error": "Authentication required"}), 401
        return f(*args, **kwargs)

    return decorated_function


def pocket_routing_state() -> Dict[str, Any]:
    """What device routing should do for this task.

    Safe to call whether or not Pocket Mode is enabled — used by the
    annotate route (server-side redirect) and by /pocket/api/routing
    (the client-side coarse-pointer fallback and the mobile warning).
    ``capable`` reflects the task's schemas regardless of the pocket
    config, so "this task is not mobile friendly" warnings stay accurate
    even when Pocket Mode is off.
    """
    enabled = _pocket_config is not None
    app_config = _app_config
    if app_config is None:
        try:
            from potato.server_utils.config_module import config as app_config
        except Exception:
            app_config = {}
    capable, incompatible = pocket_capability(app_config or {})
    touch_usable, touch_limited = touch_usability(app_config or {})
    auto_redirect = bool(_pocket_config.auto_redirect) if enabled else False
    return {
        "enabled": enabled,
        "capable": capable,
        "auto_redirect": auto_redirect,
        "available": enabled and capable and auto_redirect,
        "incompatible_schemes": incompatible,
        # Whether the regular annotate page works by touch. Drives the
        # "desktop browser recommended" warning in device-routing.js.
        "touch_usable": touch_usable,
        "touch_limited_schemes": touch_limited,
    }


def _scheme_spec(scheme: Dict[str, Any]) -> Dict[str, Any]:
    labels = []
    for label in scheme.get("labels", []) or []:
        if isinstance(label, dict):
            if label.get("name"):
                labels.append(str(label["name"]))
        else:
            labels.append(str(label))
    return {
        "name": scheme.get("name"),
        "annotation_type": scheme.get("annotation_type"),
        "description": scheme.get("description", ""),
        "labels": labels,
        # slider/likert extras the client renderers need
        "min": scheme.get("min", scheme.get("min_value")),
        "max": scheme.get("max", scheme.get("max_value")),
        "size": scheme.get("size"),
        # The two ends of a size-based likert. Potato *requires* both strings
        # at validate, so the author has written them and the desktop page
        # renders them; leaving them out here meant the phone showed five bare
        # numbered buttons. An unlabeled 1-5 means a different thing to each
        # annotator, and the same scheme meant two different things on the two
        # surfaces of one study.
        "min_label": scheme.get("min_label", ""),
        "max_label": scheme.get("max_label", ""),
    }


def _serialize_annotations(raw: Dict[Any, Any]) -> Dict[str, Dict[str, Any]]:
    """{schema: {label: value}} from the in-memory label->value mapping."""
    out: Dict[str, Dict[str, Any]] = {}
    for key, value in (raw or {}).items():
        schema = getattr(key, "schema", None)
        name = getattr(key, "name", None)
        if schema is None and isinstance(key, (tuple, list)) and len(key) == 2:
            schema, name = key
        if schema is None:
            continue
        out.setdefault(str(schema), {})[str(name)] = value
    return out


@pocket_bp.route("", methods=["GET"], strict_slashes=False)
@pocket_required
def page():
    if "username" not in session:
        return redirect(url_for("login"))
    # Opening /pocket explicitly clears a previous "Desktop site" choice.
    session.pop("force_desktop", None)
    try:
        from potato.pocket.devices import get_device_tracker
        get_device_tracker().record(
            session["username"], request.headers.get("User-Agent"), "pocket")
    except Exception:  # tracking must never break the page
        logger.debug("pocket: device tracking failed", exc_info=True)
    return render_template(
        "pocket.html",
        task_name=_app_config.get("annotation_task_name", "Annotation Task"),
    )


def _prior_answer_blocks(username: str) -> list:
    """The ``prior_answers`` boxes the annotation page shows, for Pocket too.

    A phone is routed here instead of /annotate, so without this a study that
    shows each annotator their own prestudy definition showed it on desktops
    only. They travel in /api/task, not in the /pocket page: the service worker
    caches that page for every account on the device, and the next person to
    sign in would see the previous one's answers. Failures leave the box out
    rather than the task.
    """
    if not _app_config.get("prior_answers"):
        return []
    try:
        from potato.server_utils.prior_answers import render_prior_answer_blocks
        from potato.user_state_management import get_user_state_manager
        user_state = get_user_state_manager().get_user_state(username)
        return render_prior_answer_blocks(_app_config, user_state)
    except Exception:
        logger.warning("pocket: prior_answers unavailable for %s", username,
                       exc_info=True)
        return []


@pocket_bp.route("/api/routing", methods=["GET"])
@api_login_required
def routing():
    """Device-routing facts for the current task (works even when Pocket
    Mode is disabled — the annotation page uses this to decide whether to
    client-side redirect touch devices or warn them)."""
    return jsonify(pocket_routing_state())


@pocket_bp.route("/api/device_hint", methods=["POST"])
@api_login_required
def device_hint():
    """Client-side touch detection (primary pointer is coarse) for devices
    whose User-Agent looks like desktop — e.g. iPadOS Safari."""
    from potato.pocket.devices import get_device_tracker
    data = request.get_json(silent=True) or {}
    device = str(data.get("device") or "")
    get_device_tracker().record_client_hint(session["username"], device)
    return jsonify({"success": True})


@pocket_bp.route("/api/devices", methods=["GET"])
def devices():
    """Per-annotator device usage for the admin dashboard."""
    from potato.server_utils.rbac import Permission, get_rbac_manager
    if not get_rbac_manager().check(
            Permission.VIEW_ADMIN_DASHBOARD, request, session):
        return jsonify({"error": "Admin authentication required"}), 403
    from potato.pocket.devices import get_device_tracker
    payload = get_device_tracker().stats()
    payload["routing"] = pocket_routing_state()
    return jsonify(payload)


@pocket_bp.route("/api/task", methods=["GET"])
@pocket_required
@api_login_required
def task():
    capable, incompatible = pocket_capability(_app_config)
    return jsonify({
        # The account this session belongs to. Pocket labels each queued save
        # with it and sends only the signed-in account's saves, so a shared
        # phone does not post one person's answers under another's session.
        "username": session["username"],
        "task_name": _app_config.get("annotation_task_name", "Annotation Task"),
        "capable": capable,
        "incompatible_schemes": incompatible,
        "schemas": [_scheme_spec(s)
                    for s in _app_config.get("annotation_schemes", []) or []],
        "batch_size": _pocket_config.batch_size,
        "prior_answers": [
            {k: b[k] for k in ("schema", "title", "lines", "collapsible", "open")}
            for b in _prior_answer_blocks(session["username"])],
    })


def _inject_quality_control(username, user_state):
    """Put an attention check or gold item into this annotator's ordering.

    `_inject_quality_control_item_if_needed` had exactly one caller, inside
    `/annotate`. This route served the ordering as it found it, so an annotator
    working through the phone received no attention checks and no gold items,
    ever -- while `pocket.auto_redirect` defaults to true, which means phones
    opening /annotate are SENT to the unchecked surface. It was the default
    path, not a mistake anyone made.

    The accounting already crossed the surface: `items_since_attention` counts
    every save wherever it came from, so quality control knew a phone annotator
    was overdue and simply never delivered. Only the delivery was
    desktop-shaped.

    Never allowed to break the batch: an annotator who cannot be served a check
    should still be served their work.
    """
    try:
        from potato.server_utils.quality_control_injection import (
            inject_quality_control_item_if_needed,
        )

        # NOT `potato.routes`: importing it here re-runs its `@app.route`
        # decorators on a live server and Flask raises "View function mapping
        # is overwriting an existing endpoint function", which the except below
        # turns into a feature that is silently inert. Every unit test still
        # passed, because in a test process nothing has registered the app yet.
        inject_quality_control_item_if_needed(username, user_state, _app_config)
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("pocket: could not inject a quality-control item: %s", e)


def _bound_batch_to_qc_frequency(username, requested):
    """How many items this batch may carry before a check is due.

    The injector adds ONE item and resets the counter, and the phone then works
    through its whole prefetch before asking the server again. With the default
    `batch_size: 25` and `frequency: 3` that is one check per 25 items instead
    of about eight -- checks delivered, but not at the rate the config asks for,
    and nothing saying so.

    So a batch is capped at the number of items that can be answered before the
    next check is due. This costs offline depth: a study with quality control
    prefetches fewer items, because a phone cannot both hold 25 items for the
    train and take a server-decided check every 3. `batch_size` is still the
    author's knob; the cap only binds when a frequency is actually configured.
    """
    from potato.quality_control import get_quality_control_manager

    qc = get_quality_control_manager()
    if qc is None:
        return requested

    due = []
    cfg = qc.qc_config
    if cfg.attention_checks_enabled and cfg.attention_frequency:
        seen = qc.user_items_since_attention.get(username, 0)
        due.append(max(1, int(cfg.attention_frequency) - int(seen)))
    if (cfg.gold_standards_enabled and cfg.gold_frequency
            and cfg.gold_mode != "training"):
        seen = qc.user_items_since_gold.get(username, 0)
        due.append(max(1, int(cfg.gold_frequency) - int(seen)))
    if not due:
        return requested
    return max(1, min(requested, min(due)))


def _engine_assigns(ism) -> bool:
    from potato.item_state_management import AssignmentStrategy
    return getattr(ism, "assignment_strategy", None) == AssignmentStrategy.ENGINE


@pocket_bp.route("/api/batch", methods=["GET"])
@pocket_required
@api_login_required
def batch():
    """Next items for this annotator: unannotated first, in assignment order."""
    from potato.item_state_management import get_item_state_manager
    from potato.user_state_management import get_user_state_manager

    try:
        n = min(int(request.args.get("n", _pocket_config.batch_size)), 200)
    except ValueError:
        return jsonify({"error": "n must be an integer"}), 400

    username = session["username"]
    user_state = get_user_state_manager().get_user_state(username)
    # The batch assigns items and returns their text: a participant still on
    # consent or instructions, or one a screener sent away, gets none.
    from potato.server_utils.item_access import participant_refusal
    refused = participant_refusal(user_state, write=True)
    if refused is not None:
        return refused
    ism = get_item_state_manager()
    # Users auto-routed here on their first visit have never run through
    # /annotate's assignment step — assign now or the card stack is empty.
    engine_on = _engine_assigns(ism)
    held = set()
    if engine_on:
        # Under the engine the stack is the person's engine requests. Top it
        # up to a full batch by claiming requests directly: the generic
        # assignment step hands out one item per call when there is no
        # per-user cap, so the phone said "All caught up" after 3 cards with
        # 168 requests still open.
        from potato.labeling_engine.integration.hooks import (
            claim_for_user, held_item_ids_for_user)
        held = set(held_item_ids_for_user(user_state))
        pending = [i for i in user_state.instance_id_ordering
                   if i in held or not user_state.get_label_annotations(i)]
        if len(pending) < n:
            for iid in claim_for_user(user_state, n - len(pending),
                                      exclude=user_state.get_assigned_instance_ids()):
                if ism.has_item(iid):
                    user_state.assign_instance(ism.get_item(iid))
            held = set(held_item_ids_for_user(user_state))
    elif not user_state.has_assignments():
        ism.assign_instances_to_user(user_state)

    # Quality control, which used to happen only on /annotate.
    _inject_quality_control(username, user_state)
    n = _bound_batch_to_qc_frequency(username, n)

    text_key = (_app_config.get("item_properties") or {}).get("text_key", "text")

    items = []
    total = 0
    done = 0
    for instance_id in user_state.instance_id_ordering:
        total += 1
        existing = user_state.get_label_annotations(instance_id)
        # An engine request the person still holds is open work even if they
        # saved some other question on the item.
        annotated = bool(existing) and instance_id not in held
        if annotated:
            done += 1
        if annotated or len(items) >= n:
            continue
        if not ism.has_item(instance_id):
            continue
        item = ism.get_item(instance_id)
        data = item.get_data()
        text = data.get(text_key)
        if not isinstance(text, str) or not text.strip():
            text = item.get_text()
        if engine_on:
            # Pocket never shows a machine answer: record that.
            from potato.labeling_engine.integration.hooks import served_without_prediction
            served_without_prediction(username, instance_id)
        entry = {
            "instance_id": str(instance_id),
            "text": text,
            "annotations": _serialize_annotations(existing),
        }
        if engine_on:
            # The desktop note, where it changes what the answer means. Pocket
            # never shows a machine answer, so blind needs no note.
            from potato.labeling_engine.integration.hooks import request_context
            er = request_context(username, instance_id) or {}
            many = len(_app_config.get("annotation_schemes") or []) > 1
            about = f"For “{er.get('schema_label')}”, t" if many and er.get("schema_label") else "T"
            if er.get("purpose") == "adjudicate":
                entry["note"] = (f"{about}he people disagreed on this item. "
                                 "Your answer settles it.") if many else (
                    "People disagreed on this item. Your answer settles it.")
            elif er.get("purpose") == "resolve":
                entry["note"] = (f"{about}he models could not settle this item, so your "
                                 "answer is the label.")
        items.append(entry)

    return jsonify({"items": items, "total": total, "done": done})


_MANIFEST = {
    "name": "Potato Pocket",
    "short_name": "Potato",
    "start_url": "/pocket",
    "scope": "/pocket",
    "display": "standalone",
    "background_color": "#f4f2f9",
    "theme_color": "#5b21b6",
    "icons": [{
        "src": "/static/pocket-icon.svg",
        "sizes": "any",
        "type": "image/svg+xml",
        "purpose": "any",
    }],
}


@pocket_bp.route("/manifest.webmanifest", methods=["GET"])
@pocket_required
def manifest():
    return jsonify(_MANIFEST)


@pocket_bp.route("/sw.js", methods=["GET"])
@pocket_required
def service_worker():
    """Serve the service worker for the /pocket page.

    A worker's default scope is its script's directory, ``/pocket/`` with the
    slash, which does not cover the page at ``/pocket``: the worker installed
    and filled its cache but never controlled the page, so Pocket could not
    load offline. pocket.js registers with ``scope: '/pocket'``, which is
    outside that directory and needs the ``Service-Worker-Allowed`` header.
    """
    from flask import current_app
    import os

    path = os.path.join(current_app.static_folder, "pocket-sw.js")
    try:
        with open(path, "r", encoding="utf-8") as f:
            body = f.read()
    except OSError:
        return Response("// service worker unavailable", mimetype="application/javascript")
    return Response(body, mimetype="application/javascript",
                    headers={"Cache-Control": "no-cache",
                             "Service-Worker-Allowed": "/pocket"})
