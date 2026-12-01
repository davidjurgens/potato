"""
Admin routes for semantic curation (the "Catalog").

    GET  /admin/catalog                 HTML page (search + slices)
    POST /admin/catalog/api/build       build the embedding index over current items
    POST /admin/catalog/api/search      {query|anchor_id, top_k, threshold}
    GET  /admin/catalog/api/slices      list saved slices
    POST /admin/catalog/api/slices      create/update a slice
    GET  /admin/catalog/api/slices/<n>/resolve   resolve a slice -> instance ids
    DELETE /admin/catalog/api/slices/<n>
    POST /admin/catalog/api/slices/<n>/to_dataset  {dataset}  curate -> dataset
    POST /admin/catalog/api/topics/refresh   re-discover clusters -> persisted topics
    GET  /admin/catalog/api/topics           list topics (name/description/size)
    GET  /admin/catalog/api/topics/<n>/members  member instance ids
    POST /admin/catalog/api/topics/<n>/to_dataset  {dataset}  topic -> dataset
    DELETE /admin/catalog/api/topics/<n>
"""

from __future__ import annotations

import logging
from functools import wraps

from flask import Blueprint, jsonify, render_template, request, session

from potato.curation.manager import get_curation_manager

from potato.server_utils.public_errors import log_failure, public_error
logger = logging.getLogger(__name__)
from potato.curation.slices import Slice

curation_bp = Blueprint("curation", __name__, url_prefix="/admin/catalog")


def _enabled_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if get_curation_manager() is None:
            return jsonify({"error": "Curation not enabled"}), 400
        return f(*args, **kwargs)
    return wrapper


# Admin gate routed through the shared RBAC layer. Keeps the shared admin API
# key working (superuser bypass) while also letting role-based admins through.
from potato.server_utils.rbac import require_permission, Permission

admin_required = require_permission(Permission.VIEW_ADMIN_DASHBOARD)


@admin_required
@_enabled_required
def _noop():  # placeholder so decorators import cleanly
    pass


@curation_bp.route("", methods=["GET"])
@admin_required
@_enabled_required
def catalog_page():
    mgr = get_curation_manager()
    return render_template(
        "admin/catalog.html",
        indexed=len(mgr.index),
        # Built-ins too: the docs send people here for `model-found-nothing`,
        # and the page listed saved slices only.
        slices=[dict(s.to_dict(), builtin=mgr.slices.is_builtin(s.name))
                for s in mgr.slices.list_all()],
        topics=[t.summary() for t in mgr.topics.list()],
        embeddings_available=_embeddings_available(),
        training_enabled=_training_enabled(),
    )


def _training_enabled() -> bool:
    try:
        from potato.training.manager import get_training_manager
        return get_training_manager() is not None
    except Exception:
        return False


def _embeddings_available() -> bool:
    from potato.curation.embeddings import is_available
    mgr = get_curation_manager()
    # If a custom embed_fn is wired, embeddings are always usable.
    return is_available() or (mgr is not None and mgr.embedder._embed_fn is not None)


@curation_bp.route("/api/build", methods=["POST"])
@admin_required
@_enabled_required
def api_build():
    body = request.get_json(silent=True) or {}
    count = get_curation_manager().build_index(max_items=body.get("max_items"))
    return jsonify({"indexed": count})


#: What POST /api/search reads. `k` is an accepted spelling of `top_k`: it is
#: the name most callers reach for, and sending it used to return the default
#: ten -- which reads as an index that cannot discriminate rather than as an
#: argument that was thrown away.
_SEARCH_KEYS = {"query", "anchor_id", "top_k", "k", "threshold"}


@curation_bp.route("/api/search", methods=["POST"])
@admin_required
@_enabled_required
def api_search():
    body = request.get_json(silent=True) or {}

    # An argument this endpoint does not read is reported, not ignored. The
    # result of ignoring one is a plausible answer to a question nobody asked,
    # and there is nothing in the response to say so.
    unknown = sorted(set(body) - _SEARCH_KEYS)
    if unknown:
        return jsonify({
            "error": "Unknown parameter(s): " + ", ".join(unknown),
            "accepted": sorted(_SEARCH_KEYS),
        }), 400

    mgr = get_curation_manager()
    try:
        top_k = body.get("top_k", body.get("k", 10))
        hits = mgr.search(query=body.get("query", ""), anchor_id=body.get("anchor_id", ""),
                          top_k=int(top_k),
                          threshold=float(body.get("threshold", 0.0)))
    except (TypeError, ValueError, KeyError) as e:
        return jsonify({"error": public_error(e)}), 400
    except Exception:
        return jsonify({"error": log_failure("Searching the embedding index", logger)}), 500
    return jsonify({"results": [{"instance_id": i, "score": round(s, 4)} for i, s in hits]})


@curation_bp.route("/api/slices", methods=["GET"])
@admin_required
@_enabled_required
def api_list_slices():
    """Every slice a picker should offer: saved ones plus the built-ins.

    Each carries ``builtin`` so the UI can tell them apart -- a built-in has
    no delete, and a user who saved a slice of the same name should be able to
    see that theirs is the one in effect.
    """
    store = get_curation_manager().slices
    return jsonify([dict(s.to_dict(), builtin=store.is_builtin(s.name))
                    for s in store.list_all()])


@curation_bp.route("/api/slices", methods=["POST"])
@admin_required
@_enabled_required
def api_save_slice():
    body = request.get_json(silent=True) or {}
    if not body.get("name"):
        return jsonify({"error": "name is required"}), 400
    mgr = get_curation_manager()
    mgr.slices.save(Slice.from_dict(body))
    return jsonify({"saved": True}), 201


@curation_bp.route("/api/slices/<name>/resolve", methods=["GET"])
@admin_required
@_enabled_required
def api_resolve_slice(name):
    mgr = get_curation_manager()
    slc = mgr.slices.get(name)
    if slc is None:
        return jsonify({"error": "not found"}), 404
    ids = mgr.resolve(slc)
    return jsonify({"name": name, "count": len(ids), "instance_ids": ids})


@curation_bp.route("/api/duplicates", methods=["GET"])
@admin_required
@_enabled_required
def api_duplicates():
    """
    Near-duplicate groups in this project.

    Query: ``?method=phash|embedding&max_distance=5&min_similarity=0.97``.

    phash is the default and the right choice for near-identical frames.
    Embeddings put two frames of the same scene close together BY DESIGN,
    which is what you want for "find me more like this" and exactly wrong for
    "is this the same picture".
    """
    from potato.curation import duplicates as dup
    from potato.item_state_management import get_item_state_manager

    method = (request.args.get("method") or "phash").lower()
    mgr = get_curation_manager()
    try:
        report = dup.find_duplicates(
            get_item_state_manager(), mgr.config, method=method,
            max_distance=int(request.args.get("max_distance",
                                              dup.DEFAULT_MAX_DISTANCE)),
            min_similarity=float(request.args.get("min_similarity",
                                                  dup.DEFAULT_MIN_SIMILARITY)),
            index=mgr.index if method == "embedding" else None,
        )
    except Exception as exc:
        logger.exception("Duplicate scan failed")
        return jsonify({"error": "Duplicate scan failed; see the server log"}), 500
    return jsonify(report)


@curation_bp.route("/api/duplicates/exclude", methods=["POST"])
@admin_required
@_enabled_required
def api_exclude_duplicates():
    """
    Stop assigning the duplicates in the given groups.

    Body: ``{"instance_ids": [...]}``.

    Excludes rather than deletes. A duplicate is still evidence of what the
    dataset contained, and any annotation already made on one has to stay
    readable -- deleting the item would orphan it.
    """
    from potato.item_state_management import get_item_state_manager

    body = request.get_json(silent=True) or {}
    wanted = [str(i) for i in (body.get("instance_ids") or [])]
    if not wanted:
        return jsonify({"error": "instance_ids is required"}), 400

    ism = get_item_state_manager()
    excluded = []
    for instance_id in wanted:
        if instance_id in ism.remaining_instance_ids:
            ism.remaining_instance_ids.remove(instance_id)
            excluded.append(instance_id)
    return jsonify({"excluded": excluded, "n_excluded": len(excluded),
                    "n_requested": len(wanted)})


@curation_bp.route("/api/slices/<name>", methods=["DELETE"])
@admin_required
@_enabled_required
def api_delete_slice(name):
    return jsonify({"deleted": get_curation_manager().slices.delete(name)})


@curation_bp.route("/api/slices/<name>/to_dataset", methods=["POST"])
@admin_required
@_enabled_required
def api_slice_to_dataset(name):
    body = request.get_json(silent=True) or {}
    dataset = body.get("dataset")
    if not dataset:
        return jsonify({"error": "dataset is required"}), 400
    mgr = get_curation_manager()
    slc = mgr.slices.get(name)
    if slc is None:
        return jsonify({"error": "slice not found"}), 404
    ids = mgr.resolve(slc)
    if not ids:
        return jsonify({"error": "slice resolved to no instances"}), 400

    from potato.eval_datasets.manager import get_datasets_manager
    dm = get_datasets_manager()
    if dm is None:
        return jsonify({"error": "datasets not enabled"}), 400
    version = dm.import_from_instances(
        dataset, instance_ids=ids,
        include_annotations=bool(body.get("include_annotations", False)))
    return jsonify({"dataset": dataset, "imported": len(ids),
                    "version": version.to_dict()}), 201


@curation_bp.route("/api/topics/refresh", methods=["POST"])
@admin_required
@_enabled_required
def api_topics_refresh():
    """Re-discover clusters and persist them as Topics (auto-grouping).

    Body: {k?: int, instance_ids?: [...], use_llm?: bool}. Discovered topics
    replace previous *discovered* topics (manual ones are kept); traces
    ingested afterwards are auto-assigned to the nearest topic centroid.
    """
    body = request.get_json(silent=True) or {}
    mgr = get_curation_manager()
    if len(mgr.index) == 0:
        return jsonify({"error": "embedding index is empty; build it first"}), 400
    from datetime import datetime, timezone
    try:
        topics = mgr.refresh_topics(
            k=int(body.get("k", 6)),
            instance_ids=body.get("instance_ids"),
            use_llm=bool(body.get("use_llm", True)),
            refreshed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    except (TypeError, ValueError, KeyError) as e:
        return jsonify({"error": public_error(e)}), 400
    except Exception:
        return jsonify({"error": log_failure("Refreshing topics", logger)}), 500
    return jsonify({"topics": [t.summary() for t in topics], "count": len(topics)})


@curation_bp.route("/api/topics", methods=["GET"])
@admin_required
@_enabled_required
def api_list_topics():
    mgr = get_curation_manager()
    return jsonify({"topics": [t.summary() for t in mgr.topics.list()]})


@curation_bp.route("/api/topics/<name>/members", methods=["GET"])
@admin_required
@_enabled_required
def api_topic_members(name):
    mgr = get_curation_manager()
    topic = mgr.topics.get(name)
    if topic is None:
        return jsonify({"error": "topic not found"}), 404
    return jsonify({"name": topic.name, "description": topic.description,
                    "member_ids": topic.member_ids})


@curation_bp.route("/api/topics/<name>", methods=["DELETE"])
@admin_required
@_enabled_required
def api_delete_topic(name):
    mgr = get_curation_manager()
    if not mgr.topics.delete(name):
        return jsonify({"error": "topic not found"}), 404
    return jsonify({"deleted": name})


@curation_bp.route("/api/topics/<name>/to_dataset", methods=["POST"])
@admin_required
@_enabled_required
def api_topic_to_dataset(name):
    """Curate a topic's members into a named eval dataset."""
    body = request.get_json(silent=True) or {}
    dataset = body.get("dataset")
    if not dataset:
        return jsonify({"error": "dataset is required"}), 400
    mgr = get_curation_manager()
    topic = mgr.topics.get(name)
    if topic is None:
        return jsonify({"error": "topic not found"}), 404
    if not topic.member_ids:
        return jsonify({"error": "topic has no members"}), 400

    from potato.eval_datasets.manager import get_datasets_manager
    dm = get_datasets_manager()
    if dm is None:
        return jsonify({"error": "datasets not enabled"}), 400
    version = dm.import_from_instances(
        dataset, instance_ids=topic.member_ids,
        include_annotations=bool(body.get("include_annotations", False)))
    return jsonify({"dataset": dataset, "imported": len(topic.member_ids),
                    "version": version.to_dict()}), 201


@curation_bp.route("/api/discover", methods=["POST"])
@admin_required
@_enabled_required
def api_discover():
    """Discover candidate failure modes by clustering the embedding index (E1).

    Body: {k?: int, instance_ids?: [...], use_llm?: bool, max_examples?: int}.
    Returns clusters (largest first) with representative examples and an
    LLM-suggested axial code a human then confirms/edits.
    """
    body = request.get_json(silent=True) or {}
    mgr = get_curation_manager()
    if len(mgr.index) == 0:
        return jsonify({"error": "embedding index is empty; build it first"}), 400
    try:
        clusters = mgr.discover_failure_modes(
            k=int(body.get("k", 6)),
            instance_ids=body.get("instance_ids"),
            use_llm=bool(body.get("use_llm", True)),
            max_examples=int(body.get("max_examples", 4)))
    except (TypeError, ValueError, KeyError) as e:
        return jsonify({"error": public_error(e)}), 400
    except Exception:
        return jsonify({"error": log_failure("Discovering failure modes", logger)}), 500
    return jsonify({"clusters": [c.to_dict() for c in clusters], "count": len(clusters)})
