"""
``max_selections``: the save check behind the page's.

``multiselect`` and ``hierarchical_multiselect`` take ``max_selections``. The
page refuses a tick past it, but the page is not the only writer: the MCP
tools, the simulator, an older open tab and a hand-made request all post to
``/updateinstance``. This module counts what a save would leave stored for
each capped scheme, so the route can refuse an over-cap save with a 400
before it writes anything.

How the stored set is counted depends on the payload:

* The page's format (``annotations``, and ``/submit_annotation``) sends the
  complete set for every scheme it names; the route clears the scheme's
  stored labels and writes the incoming ones. The count is the incoming
  labels with a value.
* The legacy one-label-per-request format (``schema``/``state``/``type``)
  adds to what is stored. The count is the stored labels, plus the incoming
  ones with a value, minus the incoming ones without.

``free_response`` (the "Other" text box on a multiselect) is not a
selection. A ``hierarchical_multiselect`` stores every ticked node as one
comma-joined value under ``selected_labels``; it is split on the taxonomy's
own labels, so a label with a comma in it counts once.

``ranking`` is checked here as well (``ranking_problem``): a stored order may
name only the scheme's labels, each once, tie them only with
``allow_ties``, and rank at most ``top_k``. Fewer than ``top_k`` is allowed,
because the page saves the order as the annotator builds it.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Tuple

from potato.server_utils.answer_collapse import EXEMPT_LABEL_NAMES

logger = logging.getLogger(__name__)

CAPPED_TYPES = ("multiselect", "hierarchical_multiselect")


def cap_of(scheme: Optional[Dict[str, Any]]) -> Optional[int]:
    """The scheme's cap, or None when it has none (or is not a capped type)."""
    if not isinstance(scheme, dict) or scheme.get("annotation_type") not in CAPPED_TYPES:
        return None
    cap = scheme.get("max_selections")
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        return None
    return cap


def _is_selected(value: Any) -> bool:
    if value is None or value is False:
        return False
    return str(value).strip().lower() not in ("", "false")


def _taxonomy_labels(scheme: Dict[str, Any]) -> List[str]:
    taxonomy = scheme.get("taxonomy")
    if not taxonomy and scheme.get("taxonomy_preset"):
        try:
            from potato.server_utils.failure_taxonomy import to_hierarchical
            taxonomy = to_hierarchical(scheme["taxonomy_preset"])
        except Exception:
            taxonomy = None
    out: List[str] = []

    def walk(node):
        if isinstance(node, dict):
            for key, children in node.items():
                out.append(str(key))
                walk(children)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    walk(item)
                else:
                    out.append(str(item))

    walk(taxonomy)
    return out


def split_known(stored: str, known: Iterable[str]) -> List[str]:
    """Split a comma-joined answer on its known values first.

    The Python twin of annotation.js ``splitKnownValues``: a plain split
    breaks an option whose own text has a comma in it ("Paris, France").
    """
    known = sorted({k for k in known if k}, key=len, reverse=True)
    out: List[str] = []
    pos, n = 0, len(stored)
    while pos < n:
        while pos < n and stored[pos] == " ":
            pos += 1
        if pos >= n:
            break
        match = None
        for value in known:
            end = pos + len(value)
            if stored.startswith(value, pos) and (end == n or stored[end] == ","):
                match = value
                break
        if match is None:
            stop = stored.find(",", pos)
            stop = n if stop < 0 else stop
            piece = stored[pos:stop].strip()
            if piece:
                out.append(piece)
            pos = stop + 1
        else:
            out.append(match)
            pos += len(match) + 1
    return out


def _count(scheme: Dict[str, Any], labels: Dict[str, Any]) -> int:
    """How many selections ``{label: value}`` (one scheme's stored labels) holds."""
    if scheme.get("annotation_type") == "hierarchical_multiselect":
        value = labels.get("selected_labels")
        if not _is_selected(value):
            return 0
        return len(set(split_known(str(value), _taxonomy_labels(scheme))))
    return sum(1 for label, value in labels.items()
               if label not in EXEMPT_LABEL_NAMES and _is_selected(value))


def _ranking_tiers(stored: str, known: Iterable[str]) -> Optional[List[List[str]]]:
    """``"B,D=A,C"`` -> ``[["B"], ["D", "A"], ["C"]]``, reading known labels
    first so a label with a comma in it stays whole, as the page reads it.
    None when the string has an empty slot ("C,,A" or a trailing comma)."""
    known = sorted({k for k in known if k}, key=len, reverse=True)
    tiers: List[List[str]] = [[]]
    pos, n = 0, len(stored)
    while True:
        match = None
        for value in known:
            end = pos + len(value)
            if stored.startswith(value, pos) and (end == n or stored[end] in ",="):
                match = value
                break
        if match is None:
            stops = [i for i in (stored.find(",", pos), stored.find("=", pos)) if i >= 0]
            end = min(stops) if stops else n
            match = stored[pos:end].strip()
        else:
            end = pos + len(match)
        if not match:
            return None
        tiers[-1].append(match)
        if end >= n:
            return tiers
        if stored[end] == ",":
            tiers.append([])
        pos = end + 1


def ranking_problem(scheme: Optional[Dict[str, Any]], value: Any) -> Optional[str]:
    """Why ``value`` cannot be stored as this ranking's order, or None.

    The page only builds valid orders, but the MCP tools, the simulator and a
    hand-made request post to ``/updateinstance`` too, and a required ranking
    with unknown labels or two copies of one label was stored as given.
    """
    if not isinstance(scheme, dict) or scheme.get("annotation_type") != "ranking":
        return None
    if value is None or value is False or str(value).strip() == "":
        return None
    from potato.server_utils.schemas.ranking import _label_names
    name = scheme.get("name")
    try:
        known = [str(k) for k in _label_names(scheme.get("labels"))]
    except ValueError:
        return None   # a malformed labels list; config validation reports it
    tiers = _ranking_tiers(str(value).strip(), known)
    if tiers is None:
        return f"Nothing was stored: the order for '{name}' has an empty place in it."
    items = [m for tier in tiers for m in tier]
    unknown = [m for m in items if m not in known]
    if unknown:
        return (f"Nothing was stored: '{name}' has no option "
                f"{', '.join(repr(u) for u in unknown)}.")
    repeated = sorted({m for m in items if items.count(m) > 1})
    if repeated:
        return (f"Nothing was stored: the order for '{name}' ranks "
                f"{', '.join(repr(r) for r in repeated)} more than once.")
    if any(len(t) > 1 for t in tiers) and scheme.get("allow_ties") is not True:
        return f"Nothing was stored: '{name}' does not allow ties."
    top_k = scheme.get("top_k")
    if isinstance(top_k, int) and not isinstance(top_k, bool) and len(items) > top_k:
        return (f"Nothing was stored: '{name}' ranks your top {top_k}, and this "
                f"order ranks {len(items)}.")
    return None


def _message(scheme: Dict[str, Any], cap: int, count: int) -> str:
    return (f"Nothing was stored: '{scheme.get('name')}' allows at most {cap} "
            f"selection{'s' if cap != 1 else ''}, and this save has {count}.")


#: Types whose answer is a JSON value the page builds, checked on every save
#: path by :func:`json_answer_problem`.
JSON_ANSWER_TYPES = ("record_audio", "click_reveal", "tap_along", "cursor_reveal",
                     "video_annotation", "tiered_annotation", "affect_grid",
                     "retrieval_relevance")

#: The largest JSON answer of those types stored; a value is copied into the
#: annotation history on every save.
MAX_JSON_ANSWER_CHARS = 2_000_000


def json_answer_problem(scheme: Dict[str, Any], labels: Dict[str, Any],
                        username: Optional[str] = None,
                        item_data: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why one of a JSON-answer scheme's stored values cannot be kept, or
    None. ``labels`` is ``{label_name: value}`` as the save would store it."""
    kind = scheme.get("annotation_type")
    for label, value in labels.items():
        if value in (None, ""):
            continue
        if isinstance(value, str) and len(value) > MAX_JSON_ANSWER_CHARS:
            return f"the answer is {len(value)} characters; at most {MAX_JSON_ANSWER_CHARS} are kept"
        if kind == "record_audio":
            from potato.recordings import answer_problem
            problem = answer_problem(value, username or "")
        elif kind == "tap_along":
            from potato.server_utils.schemas.tap_along import answer_problem
            problem = answer_problem(scheme, value)
        elif kind == "cursor_reveal":
            from potato.server_utils.schemas.cursor_reveal import answer_problem
            problem = answer_problem(scheme, value, item_data)
        elif kind == "click_reveal":
            from potato.server_utils.schemas.click_reveal import answer_problem
            problem = answer_problem(scheme, value)
        elif kind == "video_annotation":
            if not scheme.get("relations"):
                continue
            from potato.server_utils.schemas.track_relations import answer_problem
            problem = answer_problem(scheme, value)
        elif kind == "affect_grid":
            from potato.server_utils.schemas.affect_grid import answer_problem
            problem = answer_problem(scheme, label, value)
        elif kind == "tiered_annotation":
            from potato.server_utils.schemas.tiered_annotation import answer_problem
            problem = answer_problem(scheme, value)
        elif kind == "retrieval_relevance":
            from potato.server_utils.schemas.retrieval_relevance import answer_problem
            problem = answer_problem(scheme, value, item_data)
        else:
            problem = None
        if problem:
            return problem
    return None


def refusal_for_complete_sets(per_schema: Dict[str, Dict[str, Any]],
                              username: Optional[str] = None,
                              item_data: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The refusal message for a save that sends each scheme's complete set,
    or None when every capped scheme in it is within its cap and every
    JSON answer fits its scheme.

    ``per_schema`` is ``{schema_name: {label_name: value}}``; ``item_data``
    the item's fields, for checks against its text.
    """
    from potato.server_utils.schema_exclusivity import _find_scheme
    for schema_name, labels in per_schema.items():
        scheme = _find_scheme(schema_name, username)
        if isinstance(labels, dict) and isinstance(scheme, dict) \
                and scheme.get("annotation_type") in JSON_ANSWER_TYPES:
            problem = json_answer_problem(scheme, labels, username, item_data)
            if problem:
                logger.warning("Refused a save for '%s': %s", schema_name, problem)
                return f"'{schema_name}': {problem}"
            continue
        if isinstance(labels, dict) and isinstance(scheme, dict) \
                and scheme.get("annotation_type") == "ranking":
            for value in labels.values():
                problem = ranking_problem(scheme, value)
                if problem:
                    logger.warning("Refused a ranking save for '%s': %s",
                                   schema_name, problem)
                    return problem
            continue
        cap = cap_of(scheme)
        if cap is None or not isinstance(labels, dict):
            continue
        count = _count(scheme, labels)
        if count > cap:
            logger.warning("Refused a save of %s selections for '%s' (max_selections %s)",
                           count, schema_name, cap)
            return _message(scheme, cap, count)
    return None


def group_by_schema(annotations: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """``{"schema:::label": value}`` -> ``{schema: {label: value}}``; keys that
    name no label (phase-page answers) are left out."""
    from potato.server_utils.annotation_keys import split_annotation_key
    out: Dict[str, Dict[str, Any]] = {}
    for key, value in (annotations or {}).items():
        parsed = split_annotation_key(key)
        if parsed is None:
            continue
        schema_name, label_name = parsed
        out.setdefault(schema_name, {})[label_name] = value
    return out


def refusal_for_increment(schema_name: str, incoming: List[Tuple[str, Any]],
                          stored: Dict[str, Any],
                          username: Optional[str] = None) -> Optional[str]:
    """The refusal message for a legacy save that adds ``incoming``
    (``[(label, value), ...]``) to ``stored`` (this scheme's
    ``{label: value}``), or None."""
    from potato.server_utils.schema_exclusivity import _find_scheme
    scheme = _find_scheme(schema_name, username)
    if isinstance(scheme, dict) and scheme.get("annotation_type") == "ranking":
        for _, value in incoming:
            problem = ranking_problem(scheme, value)
            if problem:
                return problem
        return None
    cap = cap_of(scheme)
    if cap is None:
        return None
    after = dict(stored or {})
    for label, value in incoming:
        after[label] = value
    count = _count(scheme, after)
    if count > cap:
        logger.warning("Refused a save of %s selections for '%s' (max_selections %s)",
                       count, schema_name, cap)
        return _message(scheme, cap, count)
    return None
