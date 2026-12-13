"""
Codebook REST API (universal).

Blueprint mounted at /api/codebook. Read access is open to any
authenticated annotator when the codebook is enabled; write access is
governed by the effective ``codebook_mode``:

- ``fixed``      → no API mutations (config/CLI only)
- ``extensible`` → authenticated users may *add* codes
- ``open``       → authenticated users may add / rename / recolor /
  move / delete

Adjudicators are privileged and may always mutate (any mode but
``fixed``-locked still applies — fixed means locked for everyone here;
use ``potato codebook`` / config to change a fixed codebook).

The single mutation path is the codebook service, so human and LLM
edits (solo mode) share one audit trail (``created_by``).
"""

from __future__ import annotations

import logging
from functools import wraps
from typing import Optional

from flask import Blueprint, jsonify, request, session

from potato.codebook import (
    CodebookError,
    CodeNotFound,
    DuplicateCodeError,
    Codebook,
    codes_added_since,
    create_code,
    current_revision,
    delete_code,
    instance_revision,
    move_under,
    recolor_code,
    rename_code,
    stale_instances,
)
from potato.codebook.store import ROOT

logger = logging.getLogger(__name__)

codebook_bp = Blueprint("codebook", __name__, url_prefix="/api/codebook")


def _config() -> dict:
    from potato.server_utils.config_module import config
    return config


def codebook_enabled(config: dict) -> bool:
    """On when a codebook scheme/config is present, or under qda/solo."""
    if config.get("codebook_mode") is not None:
        return True
    cb = config.get("codebook")
    if isinstance(cb, dict) and cb.get("enabled") is not None:
        return bool(cb.get("enabled"))
    for s in config.get("annotation_schemes") or []:
        if isinstance(s, dict) and s.get("codebook"):
            return True
    return bool(
        (config.get("qda_mode") or {}).get("enabled")
        or (config.get("solo_mode") or {}).get("enabled")
    )


def _is_privileged(username: str) -> bool:
    try:
        from potato.adjudication import get_adjudication_manager
        adj = get_adjudication_manager()
        return bool(adj and adj.is_adjudicator(username))
    except Exception:
        return False


def _ctx():
    config = _config()
    if not codebook_enabled(config):
        return None, ("disabled",)
    username = session.get("username")
    if not username:
        return None, ("unauth",)
    from potato.server_utils.config_module import get_codebook_mode
    return {
        "task_dir": config.get("task_dir", "."),
        "project": config.get("annotation_task_name") or "default",
        "username": username,
        "privileged": _is_privileged(username),
        "mode": get_codebook_mode(config),
    }, None


def codebook_view(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        ctx, err = _ctx()
        if err == ("disabled",):
            return jsonify({
                "error": "Codebook is not enabled in this deployment.",
                "hint": "Add `codebook: true` to a scheme, or set "
                        "codebook_mode (on by default in qda/solo).",
            }), 503
        if err == ("unauth",):
            return jsonify({"error": "Not authenticated"}), 401
        return view(ctx, *args, **kwargs)
    return wrapper


def _can_mutate(ctx, *, need_open: bool) -> bool:
    if ctx["mode"] == "fixed":
        return False
    if ctx["privileged"]:
        return True
    if ctx["mode"] == "open":
        return True
    # extensible: add allowed, structural edits are not
    return not need_open


def _handle(fn):
    try:
        return fn()
    except CodeNotFound as e:
        return jsonify({"error": str(e)}), 404
    except DuplicateCodeError as e:
        return jsonify({"error": str(e)}), 409
    except CodebookError as e:
        return jsonify({"error": str(e)}), 400


def _handle_content(fn):
    """Like `_handle`, plus the living-document content errors: a
    StaleContentError becomes a 409 carrying the current blocks + markdown
    so the client can show a diff and rebase (never a silent overwrite)."""
    from potato.codebook import content_service, markdown as _md
    try:
        return fn()
    except content_service.StaleContentError as e:
        return jsonify({
            "error": "stale_content",
            "current_version": e.current_version,
            "current_blocks": e.current_blocks,
            "current_md": _md.blocks_to_markdown(e.current_blocks),
        }), 409
    except content_service.ContentError as e:
        return jsonify({"error": str(e)}), 400
    except CodeNotFound as e:
        return jsonify({"error": str(e)}), 404
    except DuplicateCodeError as e:
        return jsonify({"error": str(e)}), 409
    except CodebookError as e:
        return jsonify({"error": str(e)}), 400


def _scope_from(src):
    """Resolve (scope_kind, scope_id) from request args/json. Accepts an
    explicit scope_kind/scope_id, or infers from code_id / section."""
    code_id = (src.get("code_id") or "").strip()
    section = (src.get("section") or "").strip()
    scope_kind = (src.get("scope_kind") or "").strip()
    if not scope_kind:
        scope_kind = "code" if code_id else ("section" if section else "")
    scope_id = (src.get("scope_id") or "").strip() or (
        code_id if scope_kind == "code" else section)
    if not scope_kind or not scope_id:
        return None, None, (jsonify({
            "error": "scope_kind + scope_id (or code_id / section) "
                     "are required"}), 400)
    return scope_kind, scope_id, None


def _codebook_scheme_names() -> list:
    """Names of schemes opted into the codebook — the forms the tray
    refreshes in place after an add."""
    cfg = _config()
    return [s.get("name") for s in (cfg.get("annotation_schemes") or [])
            if isinstance(s, dict) and s.get("codebook") and s.get("name")]


def _instance_index_map(username: str) -> dict:
    """instance_id -> position in this user's queue, for the review
    worklist's jump via navigateToInstance(). It used to be the item's
    position in the project, but go_to indexes the user's own ordering,
    so "Go" opened the wrong item whenever the two differed."""
    from potato.server_utils.queue_positions import user_queue_positions
    return user_queue_positions(username, _config())


def _with_glosses(tree: list, glosses: dict) -> list:
    """Attach each code's short definition to its tray node. The panel
    on the annotation page renders it under the name, so an annotator
    reads what a code means where they apply it instead of leaving the
    page for the full codebook."""
    for node in tree:
        gloss = glosses.get(node.get("id"))
        if gloss:
            node["definition"] = gloss
        _with_glosses(node.get("children") or [], glosses)
    return tree


@codebook_bp.route("", methods=["GET"])
@codebook_view
def get_codebook(ctx):
    cb = Codebook.load(ctx["task_dir"], ctx["project"])
    from potato.codebook import blocks as _blocks
    glosses = _blocks.gloss_by_code(ctx["task_dir"], ctx["project"])
    return jsonify({
        "mode": ctx["mode"],
        "labels": cb.labels(),
        "tree": _with_glosses(cb.as_tree(), glosses),
        "revision": current_revision(ctx["task_dir"], ctx["project"]),
        "content_revision": _blocks.current_content_revision(
            ctx["task_dir"], ctx["project"]),
        "schemes": _codebook_scheme_names(),
        "invivo_key": str(
            _config().get("codebook_invivo_key") or "i")[:1].lower(),
        "can_add": _can_mutate(ctx, need_open=False),
        "can_edit": _can_mutate(ctx, need_open=True),
        "can_suggest": _suggest_available(),
    })


def _suggest_available() -> bool:
    try:
        from potato.codebook.suggest import available
        return available(_config())
    except Exception:  # noqa: BLE001
        return False


@codebook_bp.route("/suggest", methods=["POST"])
@codebook_view
def suggest_codes(ctx):
    """AI code suggestions for one item from the codebook (suggest.py)."""
    from potato.codebook.suggest import SuggestError, suggest
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data.get("instance_id"):
        return jsonify({"error": "instance_id is required"}), 400
    try:
        return jsonify(suggest(_config(), instance_id=str(data["instance_id"]),
                               username=ctx["username"]))
    except SuggestError as exc:
        return jsonify({"error": str(exc)}), exc.status


@codebook_bp.route("/suggest/accept", methods=["POST"])
@codebook_view
def accept_suggestion(ctx):
    """Save one suggestion as the coder's span."""
    from potato.codebook.autocode import AutocodeError
    from potato.codebook.suggest import SuggestError, accept
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data.get("instance_id"):
        return jsonify({"error": "instance_id is required"}), 400
    try:
        return jsonify(accept(_config(), instance_id=str(data["instance_id"]),
                              username=ctx["username"], code=str(data.get("code") or ""),
                              start=data.get("start"), end=data.get("end")))
    except (SuggestError, AutocodeError) as exc:
        return jsonify({"error": str(exc)}), exc.status


@codebook_bp.route("/version", methods=["GET"])
@codebook_view
def version(ctx):
    """Lightweight revision poll. The client checks this on each
    navigation and only re-fetches the full codebook (GET /api/codebook)
    when the revision has moved — instead of downloading the whole tree
    on every page load.

    `content_revision` moves too, because the tray now carries each
    code's definition: editing a definition bumps only the content
    revision, so a poll that watched the structural revision alone would
    serve a cached tray with the old wording until someone happened to
    add or rename a code."""
    from potato.codebook import blocks as _blocks
    return jsonify({
        "revision": current_revision(ctx["task_dir"], ctx["project"]),
        "content_revision": _blocks.current_content_revision(
            ctx["task_dir"], ctx["project"]),
    })


@codebook_bp.route("/provenance", methods=["GET"])
@codebook_view
def provenance(ctx):
    """Is one instance stale for the current annotator (labeled before
    later code additions)? Powers the dismissible revisit banner."""
    instance_id = request.args.get("instance_id")
    if not instance_id:
        return jsonify({"error": "instance_id is required"}), 400
    cur = current_revision(ctx["task_dir"], ctx["project"])
    ann = instance_revision(
        ctx["task_dir"], ctx["project"], instance_id, ctx["username"])
    added = ([] if ann is None or ann >= cur
             else codes_added_since(ctx["task_dir"], ctx["project"], ann))
    if added:
        # A code this coder already has here (one a merge or split moved
        # them onto) is no news to review.
        from potato.codebook import store
        from potato.codebook.codebook import Codebook
        names = {v: k for k, v in Codebook.load(
            ctx["task_dir"], ctx["project"]).label_to_id().items()}
        mine = {names.get(cid) for cid in store.live_code_ids(
            ctx["task_dir"], store.annotation_key(instance_id, ctx["username"]))}
        added = [name for name in added if name not in mine]
    return jsonify({
        "instance_id": instance_id,
        "annotated_revision": ann,
        "current_revision": cur,
        # Any change since the stamp, not only an addition: a rename or
        # recolor adds no code, and keying on `added` meant the banner's
        # "renamed / recolored" message could never show.
        "stale": ann is not None and ann < cur,
        "codes_added_since": added,
    })


@codebook_bp.route("/stale", methods=["GET"])
@codebook_view
def stale(ctx):
    """The current annotator's review worklist: their instances labeled
    under an older revision, each with the codes added since."""
    from potato.codebook.revision import content_stale_instances
    items = _with_content_stale(
        stale_instances(ctx["task_dir"], ctx["project"], ctx["username"]),
        content_stale_instances(
            ctx["task_dir"], ctx["project"], ctx["username"]),
        key=lambda it: it["instance_id"])
    idx = _instance_index_map(ctx["username"])
    for it in items:
        it["index"] = idx.get(str(it["instance_id"]))
    return jsonify({"stale": items, "count": len(items)})


def _with_content_stale(structural, content, key):
    """Fold the semantic worklist into the structural one. A definition
    edit bumps only the semantic revision, and nothing listed those
    instances, so a code whose meaning changed sent nobody back to
    review. An instance on both lists appears once, marked
    `content_stale`."""
    out = list(structural)
    by_key = {key(it): it for it in out}
    for it in content:
        existing = by_key.get(key(it))
        if existing is not None:
            existing["content_stale"] = True
            existing["annotated_sem_revision"] = it["annotated_sem_revision"]
            existing["current_sem_revision"] = it["current_sem_revision"]
            continue
        row = dict(it, content_stale=True, codes_added_since=[])
        out.append(row)
        by_key[key(it)] = row
    return out


def _admin_or_adjudicator() -> bool:
    try:
        from potato.admin import admin_dashboard
        if admin_dashboard.check_admin_access():
            return True
    except Exception:
        pass
    username = session.get("username")
    if username:
        try:
            from potato.adjudication import get_adjudication_manager
            adj = get_adjudication_manager()
            if adj and adj.is_adjudicator(username):
                return True
        except Exception:
            pass
    return False


def _all_usernames() -> list:
    try:
        from potato.flask_server import get_users
        return list(get_users())
    except Exception:  # noqa: BLE001
        return []


def _int_arg(name: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(request.args.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, value))


@codebook_bp.route("/segments", methods=["GET"])
def segments():
    """Coded segments for one code (or all codes) across items.

    Query: ``code`` (``schema::name`` or a bare name), ``schema``,
    ``coder`` (repeatable), ``case``, ``attribute`` + ``value``,
    ``limit`` (max 500), ``offset``, ``facets=1`` for the case list and the
    attribute keys the filters offer.

    An annotator sees only their own segments. An admin or adjudicator
    sees everyone's and can narrow by coder.
    """
    from potato.codebook.segments import coded_segments
    from potato.server_utils.queue_positions import user_queue_positions
    cfg = _config()
    if not codebook_enabled(cfg):
        return jsonify({"error": "Codebook is not enabled in this deployment."}), 503
    username = session.get("username")
    privileged = _admin_or_adjudicator()
    if not privileged and not username:
        return jsonify({"error": "Not authenticated"}), 401
    if not privileged:
        refused = _participant_refused(username)
        if refused is not None:
            return refused
    usernames = _all_usernames() if privileged else [username]

    result = coded_segments(
        cfg,
        usernames=usernames,
        code=request.args.get("code") or None,
        schema=request.args.get("schema") or None,
        coders=request.args.getlist("coder") or None,
        case_id=request.args.get("case") or None,
        attribute=request.args.get("attribute") or None,
        attribute_value=request.args.get("value"),
        limit=_int_arg("limit", 100, 1, 500),
        offset=_int_arg("offset", 0, 0, 10**9),
        positions=user_queue_positions(username, cfg) if username else None,
        # An item's own fields can hold what an annotator is not shown (a
        # gold label, a condition), so only an admin filters on them; an
        # annotator filters on case attributes, which /api/cases shows them.
        item_fields=privileged,
    )
    result["scope"] = "all" if privileged else "own"
    if request.args.get("facets"):
        result["facets"] = _segment_facets(
            cfg, None if privileged else _queue_ids(username))
    return jsonify(result)


def _queue_ids(username: str) -> set:
    from potato.server_utils.item_access import queue_of
    return set(queue_of(username))


def _segment_facets(cfg: dict, visible: Optional[set] = None) -> dict:
    """Cases and case-attribute keys, for the filter pickers. ``visible``
    (an annotator's queue) limits the cases to those holding one of its
    items, as /api/cases does: case names often name participants."""
    task_dir = cfg.get("task_dir", ".")
    project = cfg.get("annotation_task_name") or "default"
    try:
        from potato.cases import service as cases
        rows = cases.list_cases(task_dir, project)
        if visible is not None:
            from potato.cases.store import instances_for_case
            rows = [r for r in rows if visible.intersection(
                map(str, instances_for_case(task_dir, r["id"])))]
    except Exception:  # noqa: BLE001 - no cases: empty pickers
        rows = []
    keys = set()
    for row in rows:
        try:
            keys.update(cases.attributes(task_dir, row["id"]).keys())
        except Exception:  # noqa: BLE001
            pass
    from potato.codebook.segments import segment_schemes
    span, item = segment_schemes(cfg)
    colors = {}
    code_ids = {}
    try:
        book = Codebook.load(task_dir, project)
        for code in book._codes:
            if code.get("color"):
                colors[code["name"]] = code["color"]
        code_ids = book.label_to_id()
    except Exception:  # noqa: BLE001
        pass
    try:
        from potato.memos.api import memos_enabled
        memos_on = memos_enabled(cfg)
    except Exception:  # noqa: BLE001
        memos_on = False
    from potato.codebook import autocode
    from potato.search.service import search_settings
    return {
        "cases": [{"id": r["id"], "name": r["name"]} for r in rows],
        "attributes": sorted(keys),
        "schemes": sorted(span | item),
        "colors": colors,
        # Code name -> codebook id, for memos about a code.
        "code_ids": code_ids,
        "memos": memos_on,
        # Whether this caller may auto-code, and whether matches outside
        # their queue can be claimed into it.
        "autocode": autocode.enabled(cfg) and bool(session.get("username")),
        # Every code auto-coding can apply: codebook-backed span and
        # multiselect schemes.
        "codes": [{"code": f"{sc.get('name')}::{l.get('name') if isinstance(l, dict) else l}",
                   "unit": "span" if sc.get("annotation_type") == "span" else "item"}
                  for sc in (cfg.get("annotation_schemes") or [])
                  if isinstance(sc, dict) and sc.get("codebook")
                  and sc.get("annotation_type") in ("span", "multiselect")
                  for l in (sc.get("labels") or [])],
        "claim": bool(search_settings(cfg).get("annotator_claim")),
    }


def _reader():
    """(config, username, privileged, None) for a corpus read, or an error
    response as the last element."""
    cfg = _config()
    if not codebook_enabled(cfg):
        return cfg, None, False, (jsonify(
            {"error": "Codebook is not enabled in this deployment."}), 503)
    username = session.get("username")
    privileged = _admin_or_adjudicator()
    if not privileged and not username:
        return cfg, None, False, (jsonify({"error": "Not authenticated"}), 401)
    if not privileged:
        refused = _participant_refused(username)
        if refused is not None:
            return cfg, None, False, refused
    return cfg, username, privileged, None


def _participant_refused(username: str):
    """A response when the study has sent this participant away or they
    have not reached the items yet, else None. Corpus reads return item
    text, so they follow the item routes' rule."""
    from potato.server_utils.item_access import participant_refusal
    from potato.user_state_management import get_user_state_manager
    return participant_refusal(get_user_state_manager().get_user_state(username))


@codebook_bp.route("/kwic", methods=["GET"])
def kwic():
    """Keyword in context: every occurrence of ``q`` in the items the
    caller may read, with the words around it."""
    from potato.codebook.corpus import keyword_in_context, readable_items
    cfg, username, privileged, err = _reader()
    if err:
        return err
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"error": "Query parameter 'q' is required"}), 400
    items = readable_items(cfg, username, privileged)
    result = keyword_in_context(cfg, q, items, limit=_int_arg("limit", 200, 1, 1000))
    from potato.server_utils.queue_positions import user_queue_positions
    positions = user_queue_positions(username, cfg) if username else {}
    for line in result["lines"]:
        if line["instance_id"] in positions:
            line["position"] = positions[line["instance_id"]]
    return jsonify(result)


#: Items one word count reads. Each request reads every item's text.
MAX_WORD_ITEMS = 20000


@codebook_bp.route("/words", methods=["GET"])
def words():
    """Word frequency over the items the caller may read, or, with
    ``code``, over the passages coded with it (the caller's own, or
    everyone's for an admin)."""
    from potato.codebook.corpus import readable_items, word_frequency
    cfg, username, privileged, err = _reader()
    if err:
        return err
    items = readable_items(cfg, username, privileged)
    capped = len(items) > MAX_WORD_ITEMS
    items = items[:MAX_WORD_ITEMS]
    code = request.args.get("code") or None
    spans = None
    if code:
        from potato.codebook.segments import _all_rows, _split_code
        schema, name = _split_code(code)
        who = _all_usernames() if privileged else [username]
        spans = {}
        allowed = set(items)
        for row in _all_rows(cfg, who):
            if row["kind"] != "span" or row["name"] != name or row["field"]:
                continue
            if schema and row["schema"] != schema:
                continue
            if row["instance_id"] in allowed:
                spans.setdefault(row["instance_id"], []).append((row["start"], row["end"]))
        items = list(spans)
    result = word_frequency(
        cfg, items, stopwords=request.args.get("stopwords", "1") not in ("0", "false"),
        min_length=_int_arg("min_length", 2, 1, 20), limit=_int_arg("limit", 100, 1, 500),
        spans=spans)
    result["code"] = code
    result["items"] = len(items)
    # Counted over the first MAX_WORD_ITEMS items only.
    result["capped"] = capped
    return jsonify(result)


@codebook_bp.route("/speakers", methods=["GET"])
def list_speakers():
    """Speaker names found in transcript-shaped text (``Name: words``
    lines), with turn counts, for the auto-code by speaker picker."""
    from potato.codebook.corpus import readable_items, speakers
    from potato.codebook.segments import _ItemText
    cfg, username, privileged, err = _reader()
    if err:
        return err
    texts = _ItemText(cfg)
    items = readable_items(cfg, username, privileged)[:5000]
    return jsonify({"speakers": [{"name": n, "turns": c} for n, c in
                                 speakers(texts.anchor(i, None) or "" for i in items)]})


def _autocode_ctx():
    """(config, username, None) for auto-coding, or an error response."""
    from potato.codebook import autocode
    cfg = _config()
    if not codebook_enabled(cfg) or not autocode.enabled(cfg):
        return cfg, None, (jsonify({
            "error": "Auto-coding is part of QDA Mode.",
            "hint": "Set qda_mode.enabled: true."}), 403)
    username = session.get("username")
    if not username:
        return cfg, None, (jsonify({"error": "Not authenticated"}), 401)
    return cfg, username, None


def _autocode_call(fn):
    from potato.codebook.autocode import AutocodeError
    try:
        return jsonify(fn())
    except AutocodeError as exc:
        return jsonify({"error": str(exc)}), exc.status


@codebook_bp.route("/autocode/preview", methods=["GET"])
def autocode_preview():
    from potato.codebook import autocode
    cfg, username, err = _autocode_ctx()
    if err:
        return err
    return _autocode_call(lambda: autocode.preview(
        cfg, username=username, kind=request.args.get("kind") or "search",
        query=request.args.get("q") or "", code=request.args.get("code") or "",
        limit=_int_arg("limit", 500, 1, 2000), privileged=_admin_or_adjudicator()))


@codebook_bp.route("/autocode", methods=["POST"])
def autocode_apply():
    from potato.codebook import autocode
    cfg, username, err = _autocode_ctx()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    ids = data.get("instance_ids")
    if ids is not None and not isinstance(ids, list):
        return jsonify({"error": "instance_ids must be a list"}), 400
    return _autocode_call(lambda: autocode.apply(
        cfg, username=username, kind=data.get("kind") or "search",
        query=str(data.get("q") or ""), code=str(data.get("code") or ""),
        instance_ids=ids))


@codebook_bp.route("/autocode/runs", methods=["GET"])
def autocode_runs():
    from potato.codebook import autocode
    cfg, username, err = _autocode_ctx()
    if err:
        return err
    return jsonify({"runs": autocode.list_runs(cfg, username)})


@codebook_bp.route("/autocode/<run_id>/undo", methods=["POST"])
def autocode_undo(run_id):
    from potato.codebook import autocode
    cfg, username, err = _autocode_ctx()
    if err:
        return err
    return _autocode_call(lambda: autocode.undo(cfg, username=username, run_id=run_id))


@codebook_bp.route("/admin/stale", methods=["GET"])
def admin_stale():
    """Project-wide stale instances (all users) for oversight. Admin
    API key or adjudicator only."""
    from potato.server_utils.config_module import config as _cfg
    if not codebook_enabled(_cfg):
        return jsonify({"error": "Codebook not enabled"}), 503
    if not _admin_or_adjudicator():
        return jsonify({
            "error": "Admin or adjudicator access required"}), 403
    from potato.codebook.revision import (
        all_content_stale_instances, all_stale_instances)
    task_dir = _cfg.get("task_dir", ".")
    project = _cfg.get("annotation_task_name") or "default"
    items = _with_content_stale(
        all_stale_instances(task_dir, project),
        all_content_stale_instances(task_dir, project),
        key=lambda it: (it["instance_id"], it["username"]))
    return jsonify({"stale": items, "count": len(items)})


def _admin_ctx():
    """(task_dir, project, username, None) or (None,None,None, resp).
    Mirrors admin_stale's gate for the Phase 2 (C) retroactive ops."""
    from potato.server_utils.config_module import config as _cfg
    if not codebook_enabled(_cfg):
        return None, None, None, (
            jsonify({"error": "Codebook not enabled"}), 503)
    if not _admin_or_adjudicator():
        return None, None, None, (
            jsonify({"error": "Admin or adjudicator access required"}),
            403)
    return (_cfg.get("task_dir", "."),
            _cfg.get("annotation_task_name") or "default",
            session.get("username") or "admin", None)


@codebook_bp.route("/admin/merge", methods=["POST"])
def admin_merge():
    """Fold src into dst retroactively (append-only). Admin only."""
    td, project, user, err = _admin_ctx()
    if err:
        return err
    from potato.codebook import merge_codes
    data = request.get_json(silent=True) or {}
    src_id = (data.get("src_id") or "").strip()
    dst_id = (data.get("dst_id") or "").strip()
    if not src_id or not dst_id:
        return jsonify({"error": "src_id and dst_id are required"}), 400
    return _handle(lambda: jsonify(merge_codes(
        td, project=project, src_id=src_id, dst_id=dst_id,
        actor=user, actor_kind="human")))


@codebook_bp.route("/admin/split", methods=["POST"])
def admin_split():
    """Split a code by annotator retroactively. Admin only."""
    td, project, user, err = _admin_ctx()
    if err:
        return err
    from potato.codebook import split_code
    data = request.get_json(silent=True) or {}
    src_id = (data.get("src_id") or "").strip()
    annotator = (data.get("annotator") or "").strip()
    if not src_id or not annotator:
        return jsonify({
            "error": "src_id and annotator are required"}), 400
    return _handle(lambda: jsonify(split_code(
        td, project=project, src_id=src_id, annotator=annotator,
        new_name=(data.get("new_name") or "").strip() or None,
        target_id=(data.get("target_id") or "").strip() or None,
        actor=user, actor_kind="human")))


@codebook_bp.route("/admin/changes", methods=["GET"])
def admin_changes():
    """Full change-log for the before->after delta view. Admin only."""
    td, project, _user, err = _admin_ctx()
    if err:
        return err
    from potato.codebook import changelog
    rows = changelog.all_changes(td, project)
    return jsonify({"changes": rows, "count": len(rows)})


def _is_machine_caller(username) -> bool:
    if request.environ.get("potato.mcp_internal"):
        return True
    try:
        from potato.annotator_origin import parse_machine_annotators
        from potato.server_utils.config_module import config
        wanted = str(username or "").strip().casefold()
        return any(str(i).strip().casefold() == wanted
                   for i in parse_machine_annotators(config))
    except Exception:  # noqa: BLE001 - no machine annotators declared
        return False


@codebook_bp.route("/proposals", methods=["POST"])
@codebook_view
def submit_proposal(ctx):
    """Producer contract: a model/agent stages a codebook edit for human
    confirmation. `actor_kind=="model"` is the machine path (no admin
    gate — it only QUEUES; nothing changes until an admin confirms).
    A human-submitted proposal still requires edit rights."""
    data = request.get_json(silent=True) or {}
    op = (data.get("op") or "").strip()
    payload = data.get("payload") or {}
    # Who is proposing is the server's to say. The client's `actor_kind`
    # defaulted to "model" and skipped the edit-rights check, so any
    # annotator could file proposals (and have them shown) as a model's.
    # A declared machine annotator, or an MCP call, proposes as a model.
    actor_kind = "model" if _is_machine_caller(ctx["username"]) else "human"
    if op not in ("merge", "split", "rename", "recolor", "move",
                  "delete", "content_edit"):
        return jsonify({"error": f"unsupported op {op!r}"}), 400
    if actor_kind != "model" and not _can_mutate(ctx, need_open=True):
        return jsonify({
            "error": "Proposing edits requires edit rights"}), 403
    if op == "recolor":
        # Refused now rather than when an admin confirms it.
        from potato.codebook.service import InvalidColor, clean_color
        try:
            clean_color((payload or {}).get("color") if isinstance(payload, dict) else None)
        except InvalidColor as exc:
            return jsonify({"error": str(exc)}), 400
    from potato.codebook import changelog
    prop = changelog.record_proposal(
        task_dir=ctx["task_dir"], project=ctx["project"], op=op,
        payload=payload, actor=ctx["username"], actor_kind=actor_kind)
    return jsonify({"proposal": prop}), 201


@codebook_bp.route("/admin/proposals", methods=["GET"])
def admin_list_proposals():
    td, project, _user, err = _admin_ctx()
    if err:
        return err
    from potato.codebook import changelog
    items = changelog.list_proposals(td, project, status="pending")
    return jsonify({"proposals": items, "count": len(items)})


def _apply_proposed(td, project, op, payload, actor):
    """Dispatch a confirmed proposal through the audited service path."""
    from potato.codebook import (
        merge_codes, split_code, rename_code, recolor_code,
        move_under, delete_code)
    if op == "merge":
        return merge_codes(
            td, project=project, src_id=payload["src_id"],
            dst_id=payload["dst_id"], actor=actor, actor_kind="model")
    if op == "split":
        return split_code(
            td, project=project, src_id=payload["src_id"],
            annotator=payload["annotator"],
            new_name=payload.get("new_name"),
            target_id=payload.get("target_id"),
            actor=actor, actor_kind="model")
    if op == "rename":
        return rename_code(
            td, payload["code_id"], new_name=payload["new_name"],
            project=project, actor=actor, actor_kind="model")
    if op == "recolor":
        return recolor_code(
            td, payload["code_id"], color=payload["color"],
            project=project, actor=actor, actor_kind="model")
    if op == "move":
        return move_under(
            td, payload["code_id"],
            new_parent_id=payload.get("parent_id") or "",
            project=project, actor=actor, actor_kind="model")
    if op == "delete":
        return delete_code(
            td, payload["code_id"], project=project,
            actor=actor, actor_kind="model")
    if op == "content_edit":
        from potato.codebook import content_service
        return content_service.apply_content_proposal(
            td, project=project, payload=payload, actor=actor)
    raise CodebookError(f"unsupported op {op!r}")


@codebook_bp.route("/admin/proposals/<pid>/confirm", methods=["POST"])
def admin_confirm_proposal(pid):
    td, project, user, err = _admin_ctx()
    if err:
        return err
    from potato.codebook import changelog
    prop = changelog.get_proposal(td, pid)
    if not prop or prop["project"] != project:
        return jsonify({"error": "proposal not found"}), 404
    if prop["status"] != "pending":
        return jsonify({
            "error": f"proposal already {prop['status']}"}), 409

    def _do():
        result = _apply_proposed(
            td, project, prop["op"], prop["payload"], user)
        cid = changelog.log_change(
            td, project=project, op="llm_confirmed",
            old_value=prop["op"], new_value=str(result),
            actor=user, actor_kind="model",
            revision=current_revision(td, project))
        changelog.set_proposal_status(
            td, pid, status="confirmed", decided_by=user,
            change_id=result.get("change_id") or cid)
        return jsonify({"confirmed": True, "result": result})

    return _handle_content(_do)


@codebook_bp.route("/admin/proposals/<pid>/reject", methods=["POST"])
def admin_reject_proposal(pid):
    td, project, user, err = _admin_ctx()
    if err:
        return err
    from potato.codebook import changelog
    prop = changelog.get_proposal(td, pid)
    if not prop or prop["project"] != project:
        return jsonify({"error": "proposal not found"}), 404
    if prop["status"] != "pending":
        return jsonify({
            "error": f"proposal already {prop['status']}"}), 409
    cid = changelog.log_change(
        td, project=project, op="llm_rejected",
        old_value=prop["op"], new_value=None, actor=user,
        actor_kind="model", revision=0)
    changelog.set_proposal_status(
        td, pid, status="rejected", decided_by=user, change_id=cid)
    return jsonify({"rejected": True})


@codebook_bp.route("/similar", methods=["GET"])
@codebook_view
def similar(ctx):
    """Soft suggest-on-create: existing codes that closely match a
    proposed name (Phase 2 #1). Read-only — drives a non-blocking
    "Use «X»?" prompt before the in-vivo / on-the-fly add commits."""
    from potato.codebook.similar import similar_code_names
    name = (request.args.get("name") or "").strip()
    if not name:
        return jsonify({"name": name, "matches": []})
    cb = Codebook.load(ctx["task_dir"], ctx["project"])
    return jsonify({
        "name": name,
        "matches": similar_code_names(cb.labels(), name),
    })


# ---- living-document content (typed blocks) -----------------------------

def _attach_html(block_list):
    """Add a server-rendered, sanitized `body_html` to each block. Server
    render is the XSS trust boundary — clients display this HTML directly
    rather than rendering raw `body_md` themselves."""
    from potato.codebook import markdown as _md
    for b in block_list or []:
        b["body_html"] = _md.render_markdown(b.get("body_md") or "")
    return block_list


@codebook_bp.route("/document", methods=["GET"])
@codebook_view
def get_content_document(ctx):
    """The whole living document: doc-level sections + per-code blocks in
    tree order + the block-type vocabulary + content/sem revisions. Each
    block carries a sanitized `body_html` for safe first paint."""
    from potato.codebook import content_service
    doc = content_service.get_document(ctx["task_dir"], ctx["project"])
    for sec in doc.get("doc_sections", []):
        _attach_html(sec.get("blocks"))
    for code in doc.get("codes", []):
        _attach_html(code.get("blocks"))
    doc["can_edit_content"] = _can_mutate(ctx, need_open=True)
    return jsonify(doc)


@codebook_bp.route("/blocks", methods=["GET"])
@codebook_view
def get_content_blocks(ctx):
    from potato.codebook import content_service
    scope_kind, scope_id, err = _scope_from(request.args)
    if err:
        return err

    def _do():
        scope = content_service.get_scope(
            ctx["task_dir"], ctx["project"], scope_kind, scope_id)
        _attach_html(scope.get("blocks"))
        return jsonify(scope)
    return _handle_content(_do)


def _too_much_markdown(*texts):
    """A 413 response when the texts together exceed the markdown cap."""
    from potato.codebook.markdown import MAX_MARKDOWN_CHARS
    total = sum(len(t) for t in texts if isinstance(t, str))
    if total > MAX_MARKDOWN_CHARS:
        return jsonify({"error": (
            f"That is {total:,} characters of markdown; the limit is "
            f"{MAX_MARKDOWN_CHARS:,}. Split it across sections.")}), 413
    return None


@codebook_bp.route("/render", methods=["POST"])
@codebook_view
def render_md(ctx):
    """Render a markdown body to sanitized HTML (live edit preview)."""
    from potato.codebook import markdown as _md
    data = request.get_json(silent=True) or {}
    md = data.get("markdown") or ""
    too_much = _too_much_markdown(md)
    if too_much:
        return too_much
    return jsonify({"html": _md.render_markdown(md)})


@codebook_bp.route("/blocks", methods=["PUT"])
@codebook_view
def put_content_blocks(ctx):
    """Save a scope's blocks (optimistic). Direct write requires edit
    rights; otherwise the edit is QUEUED as a content_edit proposal for
    admin confirmation (locked-mode governance) — never a 403."""
    from potato.codebook import content_service
    data = request.get_json(silent=True) or {}
    scope_kind, scope_id, err = _scope_from(data)
    if err:
        return err
    blocks_in = data.get("blocks")
    if not isinstance(blocks_in, list):
        return jsonify({"error": "blocks (a list) is required"}), 400
    too_much = _too_much_markdown(*(
        b.get("body_md") for b in blocks_in if isinstance(b, dict)))
    if too_much:
        return too_much
    if data.get("base_version") is None:
        return jsonify({"error": "base_version is required"}), 400
    try:
        base_version = int(data["base_version"])
    except (TypeError, ValueError):
        return jsonify({"error": "base_version must be an integer"}), 400
    minor = bool(data.get("minor"))
    direct = _can_mutate(ctx, need_open=True)

    def _do():
        if direct:
            return jsonify(content_service.save_scope(
                ctx["task_dir"], project=ctx["project"],
                scope_kind=scope_kind, scope_id=scope_id,
                blocks_in=blocks_in, base_version=base_version,
                actor=ctx["username"], actor_kind="human", minor=minor))
        prop = content_service.propose_content_edit(
            ctx["task_dir"], project=ctx["project"], scope_kind=scope_kind,
            scope_id=scope_id, blocks_in=blocks_in,
            base_version=base_version, actor=ctx["username"],
            actor_kind="human", minor=minor)
        return jsonify({"proposal": prop, "queued": True}), 201

    return _handle_content(_do)


@codebook_bp.route("/parse", methods=["POST"])
@codebook_view
def parse_content_markdown(ctx):
    """Stateless: markdown -> typed blocks (with a `classified` flag per
    block). Powers paste/import; unclassifiable blocks prompt the user for
    a type in the editor."""
    from potato.codebook import markdown as _md
    data = request.get_json(silent=True) or {}
    md = data.get("markdown") or ""
    too_much = _too_much_markdown(md)
    if too_much:
        return too_much
    return jsonify({"blocks": _md.markdown_to_blocks(md)})


@codebook_bp.route("/history", methods=["GET"])
@codebook_view
def content_history(ctx):
    from potato.codebook import snapshots
    scope_kind, scope_id, err = _scope_from(request.args)
    if err:
        return err
    rows = snapshots.list_snapshots(
        ctx["task_dir"], ctx["project"], scope_kind, scope_id)
    return jsonify({"history": rows, "count": len(rows)})


@codebook_bp.route("/history/<snapshot_id>", methods=["GET"])
@codebook_view
def content_history_one(ctx, snapshot_id):
    from potato.codebook import snapshots
    snap = snapshots.get_snapshot(ctx["task_dir"], snapshot_id)
    if not snap or snap["project"] != ctx["project"]:
        return jsonify({"error": "snapshot not found"}), 404
    return jsonify(snap)


@codebook_bp.route("/distilled", methods=["GET"])
@codebook_view
def content_distilled(ctx):
    """The distilled prompt string the AI/judge sees for the current
    codebook — useful for previewing / debugging what the model is told."""
    from potato.codebook.distiller import (
        CodebookDistiller, DistillerConfig)
    cfg = DistillerConfig.from_config(_config())
    proc = (request.args.get("procedure") or "").strip()
    if proc:
        cfg.procedure = proc
    text = CodebookDistiller(cfg).distill(ctx["task_dir"], ctx["project"])
    return jsonify({"procedure": cfg.procedure, "distilled": text})


@codebook_bp.route("/restore", methods=["POST"])
@codebook_view
def content_restore(ctx):
    from potato.codebook import content_service
    if not _can_mutate(ctx, need_open=True):
        return jsonify({
            "error": "Restoring a version requires edit rights."}), 403
    data = request.get_json(silent=True) or {}
    sid = (data.get("snapshot_id") or "").strip()
    if not sid:
        return jsonify({"error": "snapshot_id is required"}), 400
    return _handle_content(lambda: jsonify(content_service.restore_snapshot(
        ctx["task_dir"], project=ctx["project"], snapshot_id=sid,
        actor=ctx["username"])))


@codebook_bp.route("", methods=["POST"])
@codebook_view
def add_code(ctx):
    if not _can_mutate(ctx, need_open=False):
        return jsonify({
            "error": f"Adding codes is not allowed (codebook_mode="
                     f"{ctx['mode']})."}), 403
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    return _handle(lambda: jsonify({"code": create_code(
        ctx["task_dir"], project=ctx["project"], name=name,
        created_by=ctx["username"], color=data.get("color"),
        parent_id=data.get("parent_id") or ROOT,
    )}))


@codebook_bp.route("/<code_id>", methods=["PATCH"])
@codebook_view
def edit_code(ctx, code_id):
    if not _can_mutate(ctx, need_open=True):
        return jsonify({
            "error": f"Editing codes requires codebook_mode=open "
                     f"(current: {ctx['mode']})."}), 403
    data = request.get_json(silent=True) or {}

    def _do():
        result = None
        if "name" in data:
            result = rename_code(
                ctx["task_dir"], code_id,
                new_name=data["name"], project=ctx["project"],
                actor=ctx["username"], actor_kind="human")
        if "color" in data:
            result = recolor_code(
                ctx["task_dir"], code_id,
                color=data["color"], project=ctx["project"],
                actor=ctx["username"], actor_kind="human")
        if "parent_id" in data:
            result = move_under(
                ctx["task_dir"], code_id,
                new_parent_id=data["parent_id"] or ROOT,
                project=ctx["project"],
                actor=ctx["username"], actor_kind="human")
        if result is None:
            return jsonify({"error": "nothing to update"}), 400
        return jsonify({"code": result})

    return _handle(_do)


@codebook_bp.route("/<code_id>", methods=["DELETE"])
@codebook_view
def remove_code(ctx, code_id):
    if not _can_mutate(ctx, need_open=True):
        return jsonify({
            "error": f"Deleting codes requires codebook_mode=open "
                     f"(current: {ctx['mode']})."}), 403
    return _handle(lambda: jsonify({"deleted": delete_code(
        ctx["task_dir"], code_id, project=ctx["project"],
        actor=ctx["username"], actor_kind="human")}))
