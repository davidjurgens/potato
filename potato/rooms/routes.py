"""Flask blueprint for Multiplayer Annotation Rooms.

Pages (session auth, redirect to login):
- ``GET /rooms``            — lobby: open rooms + create form
- ``GET /rooms/<room_id>``  — live room page

APIs (session auth, JSON 401; POSTs carry the same-origin CSRF check):
- ``GET  /rooms/api/list``
- ``POST /rooms/api/create``            {room_type, n_items | item_ids}
- ``POST /rooms/api/<id>/join``         {role?}
- ``POST /rooms/api/<id>/leave``
- ``GET  /rooms/api/<id>/state``
- ``GET  /rooms/api/<id>/events?since=N&presence=N``
- ``POST /rooms/api/<id>/vote``         {label}
- ``POST /rooms/api/<id>/reveal``       (host)
- ``POST /rooms/api/<id>/advance``      (host)
- ``POST /rooms/api/<id>/close``        (host)
- ``POST /rooms/api/<id>/message``      {text}
- ``POST /rooms/api/<id>/presence``     {data}   (ephemeral, shadow mode)
- ``GET  /rooms/api/<id>/export``       (host or admin)
"""

import logging
import random
from functools import wraps

from flask import (
    Blueprint,
    jsonify,
    redirect,
    render_template,
    request,
    session,
)

from potato.item_state_management import get_item_state_manager
from potato.rooms.manager import get_rooms_manager
from potato.rooms.models import (
    HOST,
    HUDDLE,
    MEMBER,
    OBSERVER,
    ROOM_TYPES,
    SHADOW,
    RoomError,
)
from potato.server_utils.rbac import Permission, get_rbac_manager, require_permission

logger = logging.getLogger(__name__)

rooms_bp = Blueprint("rooms", __name__, url_prefix="/rooms")

admin_required = require_permission(Permission.VIEW_ADMIN_DASHBOARD)

MAX_ROOM_ITEMS = 200


def api_login_required(f):
    """JSON 401 (rather than a login redirect) for JS-called endpoints."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "username" not in session:
            return jsonify({"error": "Authentication required"}), 401
        return f(*args, **kwargs)

    return decorated_function


from potato.server_utils.origin_check import same_origin_required


def rooms_required(f):
    """404 when rooms aren't enabled for this task."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if get_rooms_manager() is None:
            return jsonify({"error": "Rooms not enabled"}), 404
        return f(*args, **kwargs)

    return decorated_function


def _get_room_or_404(room_id):
    room = get_rooms_manager().get_room(room_id)
    if room is None:
        return None, (jsonify({"error": f"Unknown room '{room_id}'"}), 404)
    return room, None


def _require_membership(room):
    """Non-members may not read a room's state or events."""
    if session["username"] not in room.members:
        return jsonify({"error": "Join the room first"}), 403
    return None


def _scheme_labels(app_config, schema_name):
    for scheme in app_config.get("annotation_schemes", []) or []:
        if scheme.get("name") != schema_name:
            continue
        labels = []
        for label in scheme.get("labels", []) or []:
            if isinstance(label, dict):
                name = label.get("name")
                if name:
                    labels.append(str(name))
            else:
                labels.append(str(label))
        return labels
    return None


def _scheme_by_name(app_config, schema_name):
    for scheme in app_config.get("annotation_schemes", []) or []:
        if scheme.get("name") == schema_name:
            return scheme
    return None


def votable_schema_error(app_config, schema_name):
    """Why this schema cannot be voted on in a room, or None if it can.

    A room stores a member's final vote by *deleting* every annotation for the
    schema and writing ``Label(schema, "cat") = "on"``. On a schema whose
    answer is a JSON blob — geometry, spans, timelines, rollouts — that is not
    a vote, it is the annotator's work being replaced by a class name. Image,
    video, audio and spatial schemas all carry a ``labels`` list (their class
    palettes), so "has labels" was never enough of a check.
    """
    scheme = _scheme_by_name(app_config, schema_name)
    if scheme is None:
        return f"No annotation scheme named '{schema_name}'"

    from potato.server_utils.iaa.dispatcher import SchemaKind, classify_schema

    kind = classify_schema(scheme)
    votable = {SchemaKind.NOMINAL, SchemaKind.ORDINAL, SchemaKind.MULTILABEL}
    if kind not in votable:
        return (
            f"Schema '{schema_name}' ({scheme.get('annotation_type')}) stores a "
            f"structured answer, not a label, so a room vote cannot represent "
            f"it — and recording one would replace each member's existing work "
            f"for that schema. Point rooms.schema at a radio, likert or "
            f"multiselect scheme.")
    return None


#: Item fields a room can show, by the media element they need.
_MEDIA_FIELDS = {
    "image": ("image_url", "image", "image_path", "img", "photo"),
    "video": ("video_url", "video", "video_path", "clip"),
    "audio": ("audio_url", "audio", "audio_path", "sound"),
}
_MEDIA_EXTENSIONS = {
    "image": (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"),
    "video": (".mp4", ".webm", ".mov", ".mkv", ".m4v"),
    "audio": (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".opus"),
}


def _item_media(data):
    """{"kind": "image", "src": ...} for an item, or None.

    Without this a norming room on a vision project rendered the literal string
    "(no text)" and asked the group to vote on it.
    """
    if not isinstance(data, dict):
        return None
    for kind, names in _MEDIA_FIELDS.items():
        for key, value in data.items():
            if not isinstance(value, str) or not value.strip():
                continue
            lowered = key.lower()
            base = value.split("?", 1)[0].lower()
            if lowered in names or base.endswith(_MEDIA_EXTENSIONS[kind]):
                return {"kind": kind, "src": value}
    return None


def _item_text(app_config, instance_id, max_chars=2000):
    """Display text for an instance (text_key with get_text() fallback)."""
    try:
        ism = get_item_state_manager()
        if not ism.has_item(instance_id):
            return ""
        data = ism.get_item(instance_id).get_data()
        text_key = (app_config.get("item_properties") or {}).get("text_key", "text")
        value = data.get(text_key)
        if isinstance(value, str):
            text = value
        elif _item_media(data):
            # The item is media; get_text() would return its id, and a room
            # that shows an id looks like a room that shows the item.
            text = ""
        else:
            text = ism.get_item(instance_id).get_text() or ""
    except Exception:
        return ""
    if len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


def _item_media_for(instance_id):
    try:
        ism = get_item_state_manager()
        if not ism.has_item(instance_id):
            return None
        return _item_media(ism.get_item(instance_id).get_data())
    except Exception:
        return None


# ----------------------------------------------------------------------
# Pages

@rooms_bp.route("", methods=["GET"])
@rooms_bp.route("/", methods=["GET"])
def lobby():
    if get_rooms_manager() is None:
        return "Rooms are not enabled for this task", 404
    if "username" not in session:
        return redirect(request.script_root + "/")
    manager = get_rooms_manager()
    return render_template(
        "rooms_lobby.html",
        username=session["username"],
        task_name=manager.app_config.get("annotation_task_name", "Annotation Task"),
        can_create=_can_create(session["username"]),
        poll_interval_ms=manager.rooms_config.poll_interval_ms,
    )


@rooms_bp.route("/<room_id>", methods=["GET"])
def room_page(room_id):
    if get_rooms_manager() is None:
        return "Rooms are not enabled for this task", 404
    if "username" not in session:
        return redirect(request.script_root + "/")
    manager = get_rooms_manager()
    room = manager.get_room(room_id)
    if room is None:
        return redirect(request.script_root + "/rooms")
    return render_template(
        "room.html",
        room_id=room.room_id,
        username=session["username"],
        task_name=manager.app_config.get("annotation_task_name", "Annotation Task"),
        poll_interval_ms=manager.rooms_config.poll_interval_ms,
    )


# ----------------------------------------------------------------------
# Lobby APIs

def _visible_disagreements(manager, username):
    """The disputed items this caller may see, with everyone's answers.

    An admin sees them all. A participant sees only items in their own queue
    that they have already answered: the rows name every annotator and their
    label, and before this any signed-in account could read the whole
    study's answers here.
    """
    rows = manager.find_disagreements()
    if get_rbac_manager().check(Permission.VIEW_ADMIN_DASHBOARD, request, session):
        return rows
    from potato.server_utils.item_access import participant_refusal, queue_of
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state(username)
    if participant_refusal(state) is not None:
        return []
    mine = set(queue_of(username))
    return [r for r in rows
            if str(r["instance_id"]) in mine and state.has_annotated(r["instance_id"])]


def _admin_override():
    from potato.server_utils.admin_permissions import admin_override_allowed
    return admin_override_allowed(request, session)


def _can_create(username):
    manager = get_rooms_manager()
    if manager.rooms_config.who_can_create == "any":
        return True
    return _admin_override()


@rooms_bp.route("/api/list", methods=["GET"])
@rooms_required
@api_login_required
def list_rooms():
    return jsonify({"rooms": get_rooms_manager().list_rooms()})


@rooms_bp.route("/api/disagreements", methods=["GET"])
@rooms_required
@api_login_required
def disagreements():
    """Items the team currently disagrees on — seeds for a huddle."""
    manager = get_rooms_manager()
    rows = _visible_disagreements(manager, session["username"])[:MAX_ROOM_ITEMS]
    for row in rows:
        row["text"] = _item_text(manager.app_config, row["instance_id"],
                                 max_chars=200)
    return jsonify({"disagreements": rows})


@rooms_bp.route("/api/create", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def create_room():
    username = session["username"]
    if not _can_create(username):
        return jsonify({"error": "Room creation is restricted to admins"}), 403

    manager = get_rooms_manager()
    data = request.get_json(silent=True) or {}
    room_type = str(data.get("room_type") or "norming")
    if room_type not in ROOM_TYPES:
        return jsonify({"error": f"Unknown room type '{room_type}'"}), 400

    schema = manager.rooms_config.schema
    # Before anything else: a room that closes an item writes a label over that
    # schema's stored answer, so pointing it at a geometry or timeline schema
    # destroys work. Refuse, with the reason and the fix.
    blocked = votable_schema_error(manager.app_config, schema)
    if blocked:
        logger.warning("rooms: refusing to create a room on '%s': %s",
                       schema, blocked)
        return jsonify({"error": blocked}), 400

    labels = _scheme_labels(manager.app_config, schema)
    if not labels:
        return jsonify({"error": f"No labels found for schema '{schema}'"}), 400

    # A room shows its items (and a huddle, everyone's answers on them) to
    # every member, and closing an item writes a label, so a participant who
    # is not an admin starts one only over their own queue: named ids must be
    # in it, and sampled or seeded items come from it (GHSA-m7j5).
    own_queue = None
    hosted_by_admin = _admin_override()
    if not hosted_by_admin:
        from potato.server_utils.item_access import items_outside_queue, queue_of
        if data.get("item_ids"):
            if not isinstance(data["item_ids"], list):
                return jsonify({"error": "item_ids must be a list"}), 400
            outside = items_outside_queue(username, data["item_ids"])
            if outside:
                return jsonify({"error": "You can start a room only on items "
                                         "assigned to you: " + ", ".join(outside[:5])}), 403
        own_queue = set(queue_of(username))

    ism = get_item_state_manager()
    # Recorded so closing an item knows whether the room's items were the
    # admin's to hand out (see RoomsManager._persist_final_votes).
    settings = {"hosted_by_admin": bool(hosted_by_admin)}
    if room_type == HUDDLE:
        # Seed from live disagreements: the room walks the disputed items
        # with everyone's original annotations shown as context.
        seeds = (manager.find_disagreements() if hosted_by_admin
                 else _visible_disagreements(manager, username))
        if data.get("item_ids"):
            wanted = {str(i) for i in data["item_ids"]}
            seeds = [s for s in seeds if s["instance_id"] in wanted]
        seeds = seeds[:MAX_ROOM_ITEMS]
        if not seeds:
            return jsonify({"error": "No disagreements to huddle over"}), 400
        item_ids = [s["instance_id"] for s in seeds]
        settings["seed_annotations"] = {
            s["instance_id"]: s["annotations"] for s in seeds}
    elif data.get("item_ids"):
        item_ids = [str(i) for i in data["item_ids"]][:MAX_ROOM_ITEMS]
        unknown = [i for i in item_ids if not ism.has_item(i)]
        if unknown:
            return jsonify({"error": f"Unknown items: {unknown[:5]}"}), 400
    else:
        try:
            n_items = max(1, min(int(data.get("n_items", 10)), MAX_ROOM_ITEMS))
        except (TypeError, ValueError):
            return jsonify({"error": "n_items must be a number"}), 400
        all_ids = [item.get_id() for item in ism.items()]
        if own_queue is not None:
            all_ids = [i for i in all_ids if str(i) in own_queue]
        if not all_ids:
            return jsonify({"error": "No items loaded"}), 400
        item_ids = random.sample(all_ids, min(n_items, len(all_ids)))

    room = manager.create_room(username, room_type, item_ids, labels,
                               schema=schema, settings=settings)
    logger.info("rooms: %s created %s room %s (%d items)",
                username, room_type, room.room_id, len(item_ids))
    return jsonify({"success": True, "room_id": room.room_id})


# ----------------------------------------------------------------------
# Room APIs

@rooms_bp.route("/api/<room_id>/join", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def join_room(room_id):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    username = session["username"]
    data = request.get_json(silent=True) or {}
    role = str(data.get("role") or MEMBER)
    if role not in (MEMBER, OBSERVER):
        return jsonify({"error": f"Unknown role '{role}'"}), 400
    # In shadow rooms everyone but the host observes.
    if room.room_type == SHADOW and username != room.host:
        role = OBSERVER
    # A room shows its items to every member: a participant still on the
    # consent page, or one a screener sent away, has not reached any.
    from potato.server_utils.item_access import participant_refusal
    if not _admin_override():
        from potato.user_state_management import get_user_state_manager
        refused = participant_refusal(
            get_user_state_manager().get_user_state(username))
        if refused is not None:
            return refused
    try:
        get_rooms_manager().join(room, username, role)
    except RoomError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True,
                    "role": room.members[username].role})


@rooms_bp.route("/api/<room_id>/leave", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def leave_room(room_id):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    try:
        get_rooms_manager().leave(room, session["username"])
    except RoomError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True})


@rooms_bp.route("/api/<room_id>/state", methods=["GET"])
@rooms_required
@api_login_required
def room_state(room_id):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    forbidden = _require_membership(room)
    if forbidden:
        return forbidden
    manager = get_rooms_manager()
    state = room.to_state(viewer=session["username"])
    if state["current_instance_id"]:
        state["item_text"] = _item_text(manager.app_config,
                                        state["current_instance_id"])
        state["item_media"] = _item_media_for(state["current_instance_id"])
    state["metrics"] = manager.metrics(room)
    state["poll_interval_ms"] = manager.rooms_config.poll_interval_ms
    return jsonify(state)


@rooms_bp.route("/api/<room_id>/events", methods=["GET"])
@rooms_required
@api_login_required
def room_events(room_id):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    forbidden = _require_membership(room)
    if forbidden:
        return forbidden
    manager = get_rooms_manager()
    try:
        since = max(0, int(request.args.get("since", 0)))
    except (TypeError, ValueError):
        since = 0
    events = manager.events_since(room, since)
    payload = {
        "events": events,
        "cursor": len(room.events),
    }
    if room.room_type == SHADOW:
        try:
            presence_since = max(0, int(request.args.get("presence", 0)))
        except (TypeError, ValueError):
            presence_since = 0
        payload["presence"] = manager.presence_since(room, presence_since)
    return jsonify(payload)


def _room_action(room_id, action, *args):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    try:
        event = getattr(get_rooms_manager(), action)(room, session["username"], *args)
    except RoomError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, "seq": event["seq"]})


@rooms_bp.route("/api/<room_id>/vote", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def vote(room_id):
    data = request.get_json(silent=True) or {}
    label = data.get("label")
    if not label:
        return jsonify({"error": "label is required"}), 400
    return _room_action(room_id, "vote", str(label))


@rooms_bp.route("/api/<room_id>/reveal", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def reveal(room_id):
    return _room_action(room_id, "reveal")


@rooms_bp.route("/api/<room_id>/advance", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def advance(room_id):
    return _room_action(room_id, "advance")


@rooms_bp.route("/api/<room_id>/close", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def close(room_id):
    return _room_action(room_id, "close")


@rooms_bp.route("/api/<room_id>/message", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def message(room_id):
    data = request.get_json(silent=True) or {}
    return _room_action(room_id, "message", str(data.get("text") or ""))


@rooms_bp.route("/api/<room_id>/presence", methods=["POST"])
@rooms_required
@api_login_required
@same_origin_required
def presence(room_id):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    forbidden = _require_membership(room)
    if forbidden:
        return forbidden
    data = request.get_json(silent=True) or {}
    payload = data.get("data")
    if not isinstance(payload, dict):
        return jsonify({"error": "data must be an object"}), 400
    get_rooms_manager().record_presence(room, session["username"], payload)
    return jsonify({"success": True})


@rooms_bp.route("/api/<room_id>/export", methods=["GET"])
@rooms_required
@api_login_required
def export(room_id):
    room, err = _get_room_or_404(room_id)
    if err:
        return err
    username = session["username"]
    member = room.members.get(username)
    is_host = member is not None and member.role == HOST
    if not is_host and not get_rbac_manager().check(
            Permission.EXPORT_DATA, request, session):
        return jsonify({"error": "Host or admin only"}), 403
    return jsonify(get_rooms_manager().export_room(room))
