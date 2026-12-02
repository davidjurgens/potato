"""Best-worst scaling over each item's own options.

``bws_config`` draws tuples at random from the whole pool and replaces the
loaded items with them, so a tuple carries only the pooled items' text. A
``bws`` scheme with ``options_field`` instead asks for the best and worst of
the options stored on each item, and the item itself stays on the page with
all of its fields::

    - annotation_type: bws
      name: quality
      description: Which translation reads best, and which worst?
      options_field: translations
      option_type: text          # or image
      tuple_size: 6              # the most options any item has

The field holds 2 to ``tuple_size`` options. An option is a string (its
text, or its image URL with ``option_type: image``) or an object with any of
``id``, ``text`` and ``image``. Options that share an ``id`` across items are
scored as one thing (a translation system, a model); without ``id`` each
option is scored on its own.

Every BWS reader (the page, the admin scoring, the training export) takes a
tuple from :func:`bws_items_of`, which returns a generated tuple's
``_bws_items`` or builds the same shape from the item's options.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

__all__ = ["OPTION_TYPES", "options_scheme", "scheme_problem", "bws_items_of",
           "pool_items"]

OPTION_TYPES = ("text", "image")
_POSITIONS = [chr(ord("A") + i) for i in range(26)]


def options_scheme(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The first ``bws`` scheme that reads its options from the item."""
    for scheme in (config or {}).get("annotation_schemes") or []:
        if (isinstance(scheme, dict) and scheme.get("annotation_type") == "bws"
                and scheme.get("options_field")):
            return scheme
    return None


def scheme_problem(scheme: Dict[str, Any]) -> Optional[str]:
    """Why a bws scheme's options settings are unusable, or None."""
    field = scheme.get("options_field")
    if field is None:
        if "option_type" in scheme:
            return "option_type needs options_field"
        return None
    if not isinstance(field, str) or not field:
        return "options_field must name an item field"
    if scheme.get("option_type", "text") not in OPTION_TYPES:
        return f"option_type must be one of {', '.join(OPTION_TYPES)}"
    return None


def _safe_image(url: Any, config: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The URL the page may load for an option image: http(s), a data:
    image, a path rooted at ``/``, or a name under ``media_directory``,
    served at ``/media/<name>`` (the same rules as triad_test images)."""
    from potato.server_utils.schemas.triad_test import image_url
    if not isinstance(url, str) or not url.strip():
        return None
    return image_url(config, url.strip())


def _options_tuple(scheme: Dict[str, Any], item_data: Dict[str, Any],
                   item_id: str, config: Optional[Dict[str, Any]] = None
                   ) -> Optional[List[Dict[str, Any]]]:
    raw = item_data.get(scheme["options_field"])
    if not isinstance(raw, list):
        if raw is not None:
            logger.warning("BWS scheme %r: item %s field %r is not a list of options",
                           scheme.get("name"), item_id, scheme["options_field"])
        return None
    image_mode = scheme.get("option_type", "text") == "image"
    limit = scheme.get("tuple_size", 4)
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 4
    if not 2 <= len(raw) <= min(limit, len(_POSITIONS)):
        logger.warning("BWS scheme %r: item %s has %d options; it needs 2 to %d "
                       "(tuple_size)", scheme.get("name"), item_id, len(raw), limit)
        return None
    out = []
    for position, option in zip(_POSITIONS, raw):
        if isinstance(option, dict):
            text = option.get("text")
            image = (_safe_image(option.get("image"), config)
                     if option.get("image") is not None else None)
            if option.get("image") is not None and image is None:
                logger.warning("BWS scheme %r: item %s option %s has an image URL the "
                               "page cannot load", scheme.get("name"), item_id, position)
                return None
            source = option.get("id")
        elif isinstance(option, (str, int, float)) and not isinstance(option, bool):
            text, image, source = str(option), None, None
            if image_mode:
                image, text = _safe_image(option, config), None
                if image is None:
                    logger.warning("BWS scheme %r: item %s option %s is not an image URL "
                                   "the page can load", scheme.get("name"), item_id, position)
                    return None
        else:
            logger.warning("BWS scheme %r: item %s option %s is a %s; options are text, "
                           "an image URL or an object", scheme.get("name"), item_id, position,
                           type(option).__name__)
            return None
        entry = {
            "source_id": str(source) if source not in (None, "") else f"{item_id}#{position}",
            "text": "" if text is None else str(text),
            "position": position,
        }
        if image:
            entry["image"] = image
        out.append(entry)
    ids = [e["source_id"] for e in out]
    if len(set(ids)) != len(ids):
        logger.warning("BWS scheme %r: item %s repeats an option id", scheme.get("name"), item_id)
        return None
    return out


def bws_items_of(item_data: Dict[str, Any], config: Dict[str, Any],
                 item_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The item's BWS tuple as ``[{source_id, text, position, image?}]``:
    a generated tuple's ``_bws_items``, or the item's options when a bws
    scheme names ``options_field``. Empty when it has neither."""
    if not isinstance(item_data, dict):
        return []
    if item_data.get("_bws_items"):
        return list(item_data["_bws_items"])
    scheme = options_scheme(config)
    if scheme is None:
        return []
    if item_id is None:
        id_key = ((config or {}).get("item_properties") or {}).get("id_key", "id")
        item_id = str(item_data.get(id_key, ""))
    return _options_tuple(scheme, item_data, str(item_id), config) or []


def pool_items(items, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every option across *items* once, as pool items keyed like the data
    (``id_key`` and ``text_key``), for scoring."""
    props = (config or {}).get("item_properties") or {}
    id_key, text_key = props.get("id_key", "id"), props.get("text_key", "text")
    seen: Dict[str, Dict[str, Any]] = {}
    for item in items:
        data = item.get_data() if hasattr(item, "get_data") else item
        item_id = item.get_id() if hasattr(item, "get_id") else None
        for entry in bws_items_of(data, config, item_id):
            seen.setdefault(entry["source_id"], {
                id_key: entry["source_id"], text_key: entry.get("text") or entry.get("image", "")})
    return list(seen.values())


def check_items(config: Dict[str, Any], items) -> int:
    """Log, once at load, the items an options_field scheme has nothing to
    show for; returns how many. Each would be served with no options."""
    scheme = options_scheme(config)
    if scheme is None:
        return 0
    field = scheme["options_field"]
    missing, unusable = [], []
    for item in items:
        data = item.get_data() if hasattr(item, "get_data") else item
        item_id = item.get_id() if hasattr(item, "get_id") else None
        if not isinstance(data, dict) or data.get("_bws_items"):
            continue
        if field not in data:
            missing.append(str(item_id))
        elif not bws_items_of(data, config, item_id):
            unusable.append(str(item_id))
    if missing:
        logger.warning("BWS scheme %r: %d item(s) have no %r field and will show no options "
                       "(first: %s)", scheme.get("name"), len(missing), field,
                       ", ".join(missing[:5]))
    if unusable:
        logger.warning("BWS scheme %r: %d item(s) have options that cannot be shown (see the "
                       "messages above; first: %s)", scheme.get("name"), len(unusable),
                       ", ".join(unusable[:5]))
    return len(missing) + len(unusable)


def save_refusal(config: Dict[str, Any], instance_id: str,
                 per_schema: Dict[str, Dict[str, Any]],
                 stored: Optional[Dict[str, Dict[str, Any]]] = None) -> Optional[str]:
    """The refusal message for a save whose bws best or worst names no option
    of the item's tuple, or names the same option twice; None when it fits.

    ``per_schema`` is ``{schema: {label: value}}``; ``stored`` the labels
    already stored, for a save that sends one of the two. Only items with a
    tuple (generated, or the item's own options) are checked.
    """
    schemes = {s.get("name"): s for s in (config or {}).get("annotation_schemes") or []
               if isinstance(s, dict) and s.get("annotation_type") == "bws"}
    touched = [name for name in per_schema if name in schemes]
    if not touched:
        return None
    try:
        from potato.item_state_management import get_item_state_manager
        item = get_item_state_manager().get_item(str(instance_id))
    except Exception:
        return None
    data = item.get_data() if item is not None and hasattr(item, "get_data") else None
    positions = {e.get("position") for e in bws_items_of(data, config, str(instance_id))}
    if not positions:
        return None
    for name in touched:
        labels = dict((stored or {}).get(name) or {})
        labels.update(per_schema.get(name) or {})
        chosen = {role: labels.get(role) for role in ("best", "worst")
                  if labels.get(role) not in (None, "")}
        for role, value in chosen.items():
            if str(value) not in positions:
                return (f"'{name}': {role} must be one of the item's options "
                        f"({', '.join(sorted(positions))}), not {str(value)!r}")
        if len(chosen) == 2 and str(chosen["best"]) == str(chosen["worst"]):
            return f"'{name}': the best and the worst option cannot be the same"
    return None

