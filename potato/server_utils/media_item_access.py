"""A media file an item names is served to people who have that item.

The login gate (media_access.py) let any signed-in account fetch any file in
the media directory, and on a study with open registration anyone can sign
in. File names such as ``img_0042.png`` are easy to walk, so every image,
recording and slide of the study, held-out items included, was one guess away.

:func:`media_item_gate` runs after the login gate on the media endpoints. It
resolves every path that item data mentions (a whole string, an HTML
attribute value, the part after ``/media/``, and each token of the text split
at spaces, quotes, brackets and commas, which covers Markdown images, CSS
``url()`` and ``srcset`` lists; each also URL-decoded) to a real
path under the media directory or ``task_dir/screenshots``, and resolves the
request the same way. Comparing real paths, not names, is what keeps
``/media/x.png/.``, ``dirA/same.png`` versus ``dirB/same.png`` and names with
spaces or brackets from slipping past. A requested file that no item
mentions -- an instructions image, an index file a viewer fetches beside its
data -- keeps the login rule. A file items do mention is served when the
caller may read one of them:

* a file inside a directory an item names (a DICOM series) counts as named;
* it is in their queue, or is their current training item, or is held by a
  live session they are in, or by a room they are in;
* or they are an admin, hold any permission beyond annotating, or are on
  loopback debug.

Files that training items or the config itself mention (instructions,
consent, examples) are open to every signed-in participant.

``media_access: signed_in`` turns the per-item rule off and keeps only the
login rule.
"""

from __future__ import annotations

import os
import re
import html
import threading
import time
import unicodedata
from typing import Dict, Iterator, List, Optional, Set, Tuple
from urllib.parse import unquote

#: Endpoints whose ``filepath`` names a file under the media directory
#: (``serve_trace_screenshot``: under ``task_dir/screenshots``).
PER_ITEM_ENDPOINTS = frozenset({
    "serve_media",
    "media_proxy",
    "media_info",
    "media_point_cloud",
    "media_volume",
    "media_depth",
    "media_tile_descriptor",
    "media_tile_image",
    "media_iiif_info",
    "media_iiif_image",
    "episode_manifest",
    "episode_list",
    "serve_trace_screenshot",
})

#: Endpoints that take media paths as query arguments rather than in the URL
#: path: each named argument is checked like a URL path. The prefill route
#: returns an item's masks, which outline its anatomy.
QUERY_PATH_ENDPOINTS = {
    "media_volume_prefill": ("volume", "rtstruct", "labelmap", "seg"),
    # Region tools answer with masks outlining the volume's anatomy, and the
    # overlay and transform routes read files an item names beside it.
    "media_volume_threshold": ("volume",),
    "media_volume_grow_cut": ("volume",),
    "media_volume_overlay": ("volume", "path"),
    "media_volume_transform": ("path",),
}

#: Sub-routes of /media/ whose remainder is a media path.
_SUBROUTES = ("proxy/", "info/", "pointcloud/", "volume/", "depth/", "tiles/", "iiif/")
_ATTR_VALUE = re.compile(r"""=\s*["']([^"'<>]{1,1024})["']""")
_AFTER_MEDIA = re.compile(r"""/media/([^"'<>]{1,1024})""")
#: Token boundaries for references inside prose, Markdown ``![](...)``, CSS
#: ``url(...)`` and ``srcset`` lists. A token that is not a real file under
#: the root costs one stat and is dropped.
_TOKEN_SPLIT = re.compile(r"""[\s"'()\[\]<>,=;|]+""")
#: File names anywhere in item text, for the fallback in :func:`_holders`:
#: split at separators, then keep tokens ending in an extension. (A single
#: regex for "name.ext" backtracked quadratically on a long run with no dot.)
_NAME_SPLIT = re.compile(r"""[\s"'()\[\]<>,=;|/\\]+""")
_ENDS_IN_EXT = re.compile(r"\.[A-Za-z0-9]{1,10}$")
_LOOKS_LIKE_FILE = re.compile(r"/|\.[A-Za-z0-9]{1,10}$")
#: Seconds before the index is rebuilt in full, which picks up items whose
#: data was edited in place (new items are picked up on the next request).
_FULL_REBUILD_AFTER = 300

_lock = threading.Lock()
_build_lock = threading.Lock()
_EMPTY = {"key": None, "items": {}, "names": {}, "open": set(), "open_names": set(),
          "seen": set(), "built": 0.0}
_index: Dict[str, object] = dict(_EMPTY)
_rebuilding = False


def _roots(config) -> Tuple[str, str]:
    from potato.media.paths import media_root
    task_dir = os.path.realpath((config or {}).get("task_dir") or ".")
    return media_root(config), os.path.join(task_dir, "screenshots")


def _under(root: str, rel: str) -> Optional[str]:
    """The real path of ``rel`` inside ``root``, or None if it leaves it."""
    if not rel or os.path.isabs(rel):
        return None
    path = os.path.realpath(os.path.join(root, rel))
    if path != root and not path.startswith(root + os.sep):
        return None
    return path


def _name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _key(path: str) -> str:
    # NFC, then case-folded: macOS opens cafe\u0301.png (NFD) for café.png
    # (NFC) and S2.PNG for s2.png, and the key has to match either spelling.
    return unicodedata.normalize("NFC", path).casefold()


def _candidates(text: str) -> Iterator[str]:
    """Strings inside ``text`` that might name a media file."""
    pieces: List[str] = [text.strip()] if len(text) <= 1024 else []
    pieces += _ATTR_VALUE.findall(text)
    pieces += ["/media/" + tail for tail in _AFTER_MEDIA.findall(text)]
    pieces += [t for t in _TOKEN_SPLIT.split(text) if _LOOKS_LIKE_FILE.search(t)]
    seen: Set[str] = set()
    for piece in pieces:
        for variant in (piece, unquote(piece), html.unescape(piece)):
            variant = variant.split("?", 1)[0].split("#", 1)[0].strip()
            if (variant and variant not in seen and "\n" not in variant
                    and len(variant) <= 1024):
                seen.add(variant)
                yield variant


def _relative_forms(ref: str) -> Iterator[Tuple[str, str]]:
    """``(root name, relative path)`` readings of one reference."""
    if ref.startswith(("http://", "https://")):
        at = ref.find("/media/")
        if at < 0:
            return
        ref = ref[at:]
    if ref.startswith(("data:", "blob:")):
        return
    rel = None
    if ref.startswith("/media/"):
        rel = ref[len("/media/"):]
    elif ref.startswith("media/"):
        rel = ref[len("media/"):]
    elif ref.startswith(("/screenshots/", "screenshots/")):
        yield "screenshots", ref.split("screenshots/", 1)[1]
        return
    elif not ref.startswith("/"):
        rel = ref
    if rel is None:
        return
    yield "media", rel
    for sub in _SUBROUTES:
        if rel.startswith(sub):
            rest = rel[len(sub):]
            for suffix in (".dzi", "/info.json"):
                if rest.endswith(suffix):
                    rest = rest[:-len(suffix)]
            yield "media", rest


def _paths_named(value, roots, out: Set[str], files_only: bool = False,
                 names: Optional[Set[str]] = None) -> None:
    """Real paths of existing media files (and folders, unless ``files_only``)
    that ``value`` mentions. With ``names``, also every file name in its text
    (raw, URL-decoded and HTML-unescaped), for the fallback match."""
    if isinstance(value, str):
        if "." not in value and "/" not in value:
            return
        if names is not None:
            for text in {value, unquote(value), html.unescape(value)}:
                names.update(_name_key(n) for n in _NAME_SPLIT.split(text)
                             if _ENDS_IN_EXT.search(n))
        media, shots = roots
        for ref in _candidates(value):
            for which, rel in _relative_forms(ref):
                path = _under(media if which == "media" else shots, rel)
                if (path and path not in (media, shots)
                        and (os.path.isfile(path) if files_only else os.path.exists(path))):
                    out.add(_key(path))
    elif isinstance(value, dict):
        for v in value.values():
            _paths_named(v, roots, out, files_only, names)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _paths_named(v, roots, out, files_only, names)


def _open_refs(config, roots) -> Tuple[Set[str], Set[str]]:
    """``(paths, names)`` of files (never folders: a config value naming the
    media folder would open all of it) that the config and the training
    items mention. Shown to everyone signed in."""
    paths: Set[str] = set()
    names: Set[str] = set()
    _paths_named({k: v for k, v in (config or {}).items() if not str(k).startswith("_")},
                 roots, paths, files_only=True, names=names)
    try:
        from potato.flask_server import get_training_instances
        for item in get_training_instances() or []:
            _paths_named(item.get_data() if hasattr(item, "get_data") else item,
                         roots, paths, files_only=True, names=names)
    except Exception:  # noqa: BLE001 - no training phase
        pass
    return paths, names


def _scan(ism, roots, iids, into: Dict[str, object]) -> None:
    """Add what each of ``iids`` names to the index dict ``into``."""
    for iid in iids:
        try:
            item = ism.get_item(iid)
            data = item.get_data() if hasattr(item, "get_data") else None
        except Exception:  # noqa: BLE001 - an evicted or broken item names nothing
            data = None
        found: Set[str] = set()
        names: Set[str] = set()
        _paths_named(data, roots, found, names=names)
        for path in found:
            into["items"].setdefault(path, set()).add(iid)
        for name in names:
            into["names"].setdefault(name, set()).add(iid)
        into["seen"].add(iid)


def _full_index(config, ism, roots, key, ids) -> Dict[str, object]:
    open_paths, open_names = _open_refs(config, roots)
    fresh = {"key": key, "items": {}, "names": {}, "open": open_paths,
             "open_names": open_names, "seen": set(), "built": time.monotonic()}
    _scan(ism, roots, ids, fresh)
    return fresh


def _rebuild_in_background(config, ism, roots, key) -> None:
    """Rebuild in full on a thread while requests keep reading the old index;
    items whose data was edited in place are picked up this way."""
    global _rebuilding
    with _lock:
        if _rebuilding:
            return
        _rebuilding = True

    def run():
        global _rebuilding
        try:
            ids = {str(i) for i in ism.get_instance_ids()}
            fresh = _full_index(config, ism, roots, key, ids)
            with _lock:
                if _index["key"] == key:
                    _index.update(fresh)    # items added meanwhile: next request
        except Exception:  # noqa: BLE001 - keep serving the old index
            pass
        finally:
            with _lock:
                _rebuilding = False

    threading.Thread(target=run, name="media-index-rebuild", daemon=True).start()


def _current_index(config) -> Dict[str, object]:
    """The index: ``items`` and ``names`` (real path / file name -> item
    ids), ``open`` and ``open_names`` (shown to everyone).

    Built once, then extended inline with only the items added since (live
    ingestion, directory watching): a full pass costs about 0.13 ms an item.
    Every :data:`_FULL_REBUILD_AFTER` seconds a full rebuild runs on a
    background thread, which picks up items edited in place, while requests
    keep using the current index.
    """
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()
    roots = _roots(config)
    key = (id(ism), id(config), roots)
    ids = {str(i) for i in ism.get_instance_ids()}
    with _lock:
        current = dict(_index)
    if current["key"] == key and time.monotonic() - current["built"] >= _FULL_REBUILD_AFTER:
        _rebuild_in_background(config, ism, roots, key)
    if current["key"] == key and ids == current["seen"]:
        return current
    with _build_lock:
        with _lock:
            current = dict(_index)
        if current["key"] != key:
            fresh = _full_index(config, ism, roots, key, ids)
        else:
            fresh = dict(current)
            fresh["items"] = {k: set(v) for k, v in current["items"].items()}
            fresh["names"] = {k: set(v) for k, v in current["names"].items()}
            fresh["seen"] = set(current["seen"])
            _scan(ism, roots, [i for i in ids if i not in fresh["seen"]], fresh)
        # A removed item's paths stay indexed (that only ever refuses); its
        # id leaves `seen` so the check above matches again.
        fresh["seen"] &= ids
        with _lock:
            _index.update(fresh)
        return fresh


def reset() -> None:
    with _lock:
        _index.update(_EMPTY)


def _requested_path(config, endpoint: str, filepath: str) -> Optional[str]:
    """The real path the request will be served from, or None."""
    media, shots = _roots(config)
    if endpoint == "serve_trace_screenshot":
        return _under(shots, filepath)
    if endpoint == "media_proxy" and filepath.startswith(("http:", "https:")):
        return None
    return _under(media, filepath)


def _holders(index: Dict[str, object], path: str, roots) -> Optional[Set[str]]:
    """Items that name ``path`` or a folder holding it; None when no item
    does, or when the config or a training item names it.

    When no item names the path itself, items whose text mentions its file
    name hold it. That catches references the path reading cannot take
    apart (``src=media/x.png`` without quotes, ``&#46;`` entities, odd
    separators); at worst a file goes to holders of an item that mentions
    its name.
    """
    items, open_paths = index["items"], index["open"]
    holders: Set[str] = set()
    current = path
    stop = {_key(r) for r in roots}
    while True:
        key = _key(current)
        if key in stop:
            break
        if key in open_paths:
            return None
        holders |= items.get(key, set())
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    if holders:
        return holders
    name = _name_key(os.path.basename(path))
    if name in index["open_names"]:
        return None
    return set(index["names"].get(name, ())) or None


def _in_a_room_holding(username: str, item_ids: Set[str]) -> bool:
    try:
        from potato.rooms.manager import get_rooms_manager
        manager = get_rooms_manager()
    except Exception:  # noqa: BLE001 - rooms not configured
        return False
    if manager is None:
        return False
    with manager.lock:
        rooms = list(manager.rooms.values())
    return any(username in room.members and item_ids & set(map(str, room.item_ids))
               for room in rooms)


def may_read_one_of(username: str, item_ids: Set[str]) -> bool:
    """Whether ``username`` may see any of ``item_ids`` (no phase rule: a
    page showing an item's media was served by a route that checked it)."""
    from potato.server_utils.item_access import _current_training_id
    from potato.user_state_management import get_user_state_manager
    try:
        state = get_user_state_manager().get_user_state(username)
    except Exception:  # noqa: BLE001 - no such user
        state = None
    if state is not None:
        try:
            if item_ids & {str(i) for i in state.get_assigned_instance_ids()}:
                return True
        except Exception:  # noqa: BLE001
            pass
        if _current_training_id(state) in item_ids:
            return True
    try:
        from potato.collab.context import member_of_session_holding
        if any(member_of_session_holding(username, iid) for iid in item_ids):
            return True
    except Exception:  # noqa: BLE001 - collab not configured
        pass
    return _in_a_room_holding(username, item_ids)


def _elevated(request, session) -> bool:
    """Admins, anyone with a permission beyond annotating, loopback debug."""
    try:
        from potato.server_utils.rbac import get_rbac_manager
        rbac = get_rbac_manager()
        if rbac._debug_enabled(request):
            return True
        from potato.server_utils.rbac import Permission
        for perm in (Permission.VIEW_ADMIN_DASHBOARD, Permission.ADJUDICATE,
                     Permission.EXPORT_DATA):
            if rbac.check(perm, request, session):
                return True
    except Exception:  # noqa: BLE001 - no RBAC state
        pass
    return False


def _dicomweb_refs(endpoint: str, request) -> List[str]:
    """The DICOMweb series a volume request names (canonical form), if any."""
    from potato.media import dicomweb
    # Every argument QUERY_PATH_ENDPOINTS lists, not a hand-kept list: the
    # volume tools added later (threshold, grow-cut, overlay) take ?volume=
    # too, and a route missing here let any signed-in annotator have the
    # server fetch a series no item names.
    candidates = [str(request.args.get(arg) or "") for arg in QUERY_PATH_ENDPOINTS.get(endpoint, ())]
    if endpoint in PER_ITEM_ENDPOINTS:
        candidates.append(str((request.view_args or {}).get("filepath", "")))
    refs = []
    for value in candidates:
        if dicomweb.is_ref(value):
            try:
                refs.append(dicomweb.canonical_ref(value))
            except dicomweb.DicomWebError:
                refs.append(value)      # malformed: no item names it, so refused
    return refs


_dicomweb_index: Dict[str, object] = {"key": None, "refs": {}}
_dicomweb_lock = threading.Lock()


def _strings(value) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _dicomweb_holders(ref: str) -> Set[str]:
    """Items that name the series ``ref`` (canonical form), exactly.

    From an index of every DICOMweb reference in item data, built once and
    rebuilt when the items change. Exact, not a substring search: series
    ``1.2.3`` is a prefix of ``1.2.34``, and sequential UIDs are the norm.
    """
    from potato.item_state_management import get_item_state_manager
    from potato.media import dicomweb
    try:
        manager = get_item_state_manager()
        ids = manager.get_instance_ids()
    except Exception:  # noqa: BLE001 - no items loaded: nobody holds it
        return set()
    key = (id(manager), len(ids), ids[-1] if ids else None)
    with _dicomweb_lock:
        if _dicomweb_index["key"] != key:
            refs: Dict[str, Set[str]] = {}
            for iid in ids:
                try:
                    data = manager.get_item(iid).get_data()
                except Exception:  # noqa: BLE001 - an item that went away
                    continue
                for text in _strings(data):
                    if dicomweb.is_ref(text):
                        try:
                            refs.setdefault(dicomweb.canonical_ref(text), set()).add(str(iid))
                        except dicomweb.DicomWebError:
                            continue
            _dicomweb_index["key"], _dicomweb_index["refs"] = key, refs
        return set(_dicomweb_index["refs"].get(ref, ()))


def media_item_gate():
    """``before_request`` hook: 403 for a media file named only by items the
    signed-in caller does not have."""
    from flask import jsonify, request, session

    endpoint = request.endpoint
    if endpoint not in PER_ITEM_ENDPOINTS and endpoint not in QUERY_PATH_ENDPOINTS:
        return None
    from potato.server_utils.config_module import config
    per_item = (config.get("media_access") or "per_item") != "signed_in"
    refs = _dicomweb_refs(endpoint, request)
    if refs and session.get("username"):
        # A DICOMweb series is fetched from a hospital's archive on request,
        # so unlike a local file, one that no item names is refused even with
        # media_access: signed_in: else a signed-in account could read any
        # series the server can reach.
        username = session.get("username")
        for ref in refs:
            holders = _dicomweb_holders(ref)
            allowed = bool(holders) and (not per_item or may_read_one_of(username, holders))
            if not allowed and not _elevated(request, session):
                response = jsonify({"error": "This series belongs to no item of yours"})
                response.status_code = 403
                response.headers["Cache-Control"] = "no-store"
                return response
        if endpoint == "media_volume":
            return None
    if not per_item:
        return None
    if endpoint in QUERY_PATH_ENDPOINTS:
        if not session.get("username"):
            return None         # these routes answer 401 themselves
        media, _shots = _roots(config)
        paths = [_under(media, str(request.args.get(arg) or ""))
                 for arg in QUERY_PATH_ENDPOINTS[endpoint] if request.args.get(arg)]
    else:
        paths = [_requested_path(config, endpoint,
                                 str((request.view_args or {}).get("filepath", "")))]
    paths = [p for p in paths if p is not None]
    if not paths:
        return None             # not a local file; the route decides
    try:
        index = _current_index(config)
    except Exception:  # noqa: BLE001 - no items loaded: nothing to protect
        return None
    username = session.get("username")
    refused = False
    for path in paths:
        holders = _holders(index, path, _roots(config))
        if holders and not (username and may_read_one_of(username, holders)):
            refused = True
            break
    if not refused or _elevated(request, session):
        return None
    response = jsonify({"error": "This file belongs to an item that is not yours"})
    response.status_code = 403
    response.headers["Cache-Control"] = "no-store"
    return response
