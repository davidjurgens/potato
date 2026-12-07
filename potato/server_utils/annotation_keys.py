"""Reading a wire key, and reading an answer out of one.

``/updateinstance`` accepts two separators and two payload shapes for the same
selection. The annotation page posts ``{"stance:Sincere": "Sincere"}`` -- the
label in both halves -- while a client posting what the form element actually
holds sends ``{"stance:Sincere": "on"}``, where the answer is in the KEY and
the value is the DOM default. The route's own 400 message asks callers for
``schema:::label``; the browser sends a single colon. Every consumer that
grades, scores or compares an answer therefore has to understand four
combinations, and each one had its own copy of the read:

* ``quality_control`` split on the first colon, so an answer posted as
  ``stance:::Sincere`` was read as the label ``"::Sincere"``. Two annotators
  answering identically and correctly scored 3/3 and 0/3, with byte-identical
  stored annotations and nothing in the log. The separator that fails is the
  one the route's refusal message asks for.
* ``expertise_manager`` compared the stored VALUE, which for a radio is the
  marker ``"on"``. Consensus was ``"on"``, every annotator matched it, and the
  router logged 36 agreements and no disagreement in a run where one annotator
  dissented on every item of a category. Every expertise score climbed to 1.0
  and probabilistic routing stayed uniform -- random assignment reporting
  success.
* ``_check_and_promote`` grouped by wire key rather than by schema, so two
  annotators giving OPPOSITE answers both carried ``"stance": "on"`` and the
  item was promoted to gold as unanimous, with a consensus label asserting
  both answers. Everyone graded against it afterwards was marked wrong.
* ``answer_collapse.is_selected`` -- the module whose docstring says the
  collapse "has to give the same result everywhere" -- recognised ``True``,
  ``1``, ``"true"`` and ``value == label_name``, and not ``"on"``. A radio
  answered by anything other than the annotation page collapsed to the string
  ``"on"`` in conditional display logic and in the export.

Dependency-light on purpose: the storage layer, the export and the QC manager
all import it, and none of them may drag in a loaded server config.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Values a client sends for "this option is selected" where the option itself
#: is carried by the key or the label name. The browser's own default for a
#: checked radio or checkbox is ``"on"``; rooms wrote ``"true"`` until it was
#: aligned; ``"1"`` and ``"checked"`` turn up in hand-written API callers.
SELECTION_MARKERS = frozenset({"on", "true", "yes", "1", "checked", "selected"})

#: Types whose stored value is the answer itself, so a marker-looking value is
#: something the annotator typed rather than a DOM default. A free-text field
#: holding the literal word "on" must not be read as the label name.
SCALAR_ANSWER_TYPES = frozenset({
    "text", "textbox", "number", "slider", "range_slider", "vas",
    "soft_label", "constant_sum", "span", "span_link",
})


def split_annotation_key(key: str) -> Optional[Tuple[str, str]]:
    """Split a wire key into ``(schema, label)``, accepting both separators.

    ``:::`` is tried first because it is the documented form and because a
    ``:::`` key also contains a ``:``: splitting on the first colon turns
    ``stance:::Sincere`` into the label ``"::Sincere"``, which matches nothing
    and says nothing.

    Returns None for a key that names no label -- a phase-page answer such as
    ``{"age_consent": "Yes"}``, where the schema carries the answer in its
    value because the question has no label to name.
    """
    if not isinstance(key, str):
        return None
    # A configured schema name is the authority on where the schema ends. The
    # browser joins schema and label with one colon, so a schema named
    # "q1:topic" or a label containing ":::" cannot be split by the separator
    # alone: "q1:topic:pos" read as schema "q1", and "rad:a:::b" as schema
    # "rad:a". The longest configured name that the key starts with wins.
    known = _configured_schema_names()
    best = None
    for name in known:
        for sep in (":::", ":"):
            if key.startswith(name + sep) and (best is None or len(name) > len(best[0])):
                best = (name, key[len(name) + len(sep):])
                break
    if best is not None:
        return best
    if ":::" in key:
        schema, _, label = key.partition(":::")
        return schema, label
    if ":" in key:
        schema, _, label = key.partition(":")
        return schema, label
    return None


def _configured_schema_names() -> List[str]:
    """Every schema name the loaded config declares, in any scheme list.

    Imported lazily: with no config loaded (bare unit tests, tools) this is
    empty and the separator rules apply.
    """
    try:
        from potato.server_utils.config_module import config
    except Exception:  # pragma: no cover
        return []
    names = set()
    lists = [config.get("annotation_schemes") or [], config.get("_surveyflow_schemes") or []]
    try:  # per-cohort scheme lists may declare inline schemes of their own
        # Read the resolver only if the server has built it. Building it here
        # froze it with whatever config was loaded at the time -- in a test
        # process, none -- and every later lookup of a user's schemes came
        # back empty, which made /api/ai_assistant answer "nothing" before
        # its hold-out check ran.
        from potato.server_utils import cohort_schemes
        resolver = cohort_schemes._COHORT_RESOLVER
        if resolver is not None:
            lists += list(getattr(resolver, "_cohort_schemes", {}).values())
            lists += list(getattr(resolver, "_scheme_sets", {}).values())
    except Exception:
        pass
    for schemes in lists:
        for scheme in schemes if isinstance(schemes, list) else []:
            if isinstance(scheme, dict) and isinstance(scheme.get("name"), str):
                names.add(scheme["name"])
    return sorted(names)


#: Longest schema name an item save may introduce.
MAX_SCHEMA_NAME = 128


def unsafe_schema_name(name: Any) -> bool:
    """Whether a posted schema name cannot be stored as one.

    ``/updateinstance`` stored any schema name a participant posted, and the
    name becomes a column header in the CSV and TSV exports and a row on the
    admin pages. A name starting with ``= + - @`` runs as a formula when the
    export is opened in a spreadsheet, and a control character or a
    kilobyte-long name breaks both. Schema names come from many places (the
    config's schemes, per-turn rating schemes inside a display, a display's
    own defaults such as ``pdf_anchors``), so this checks the shape of the
    name rather than a list of declared names, which would drop real answers
    for any display that names its schema itself.
    """
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_SCHEMA_NAME:
        return True
    # Leading or trailing space hides a formula character behind it
    # (" =1+1"), and NFKC folds look-alikes such as the fullwidth "＝".
    import unicodedata
    if name != name.strip() or unicodedata.normalize("NFKC", name)[0] in "=+-@":
        return True
    # Control, format and private-use characters (C*) and every separator
    # but the plain space (NBSP, U+2028 line separator, ...).
    return any(unicodedata.category(c)[0] == "C"
               or (unicodedata.category(c)[0] == "Z" and c != " ")
               for c in name)


def is_selection_marker(value: Any) -> bool:
    """Whether a value means "the key names the answer" rather than being it."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in SELECTION_MARKERS
    return False


def answer_from_entries(entries: Sequence[Tuple[str, Any]],
                        annotation_type: Optional[str] = None) -> Any:
    """One comparable answer from a schema's ``[(label_name, value)]`` entries.

    The label name wins whenever the value is a selection marker, because the
    marker is a DOM default and the label is the answer. Otherwise the value
    wins, which is what a free-text, numeric or scaled schema stores.

    Returns None when the schema was not answered.
    """
    markers_ok = annotation_type not in SCALAR_ANSWER_TYPES
    labeled: List[str] = []
    valued: List[Any] = []

    for label_name, value in entries:
        if value is None or value is False:
            continue
        if isinstance(value, str) and value.strip() == "":
            continue
        if markers_ok and label_name and is_selection_marker(value):
            labeled.append(label_name)
        else:
            valued.append(value)

    if labeled:
        return labeled[0] if len(labeled) == 1 else sorted(labeled)
    if not valued:
        return None
    return valued[0] if len(valued) == 1 else valued


def canonical_wire_answer(payload: Dict[str, Any],
                          schema_types: Optional[Dict[str, str]] = None
                          ) -> Dict[str, Any]:
    """``{schema: answer}`` from an ``/updateinstance`` annotations payload.

    Both key shapes collapse to the same result, which is the point:
    ``{"stance:Sincere": "on"}``, ``{"stance:::Sincere": "on"}`` and
    ``{"stance:Sincere": "Sincere"}`` all read as ``{"stance": "Sincere"}``.

    A key naming no label is carried through unchanged -- that is the phase-page
    shape, where the value IS the answer.
    """
    schema_types = schema_types or {}
    by_schema: Dict[str, List[Tuple[str, Any]]] = {}
    bare: Dict[str, Any] = {}

    for key, value in (payload or {}).items():
        parsed = split_annotation_key(key)
        if parsed is None:
            bare[key] = value
            continue
        schema, label = parsed
        by_schema.setdefault(schema, []).append((label, value))

    canonical = dict(bare)
    for schema, entries in by_schema.items():
        answer = answer_from_entries(entries, schema_types.get(schema))
        if answer is not None:
            canonical[schema] = answer
        elif schema not in canonical:
            canonical[schema] = None
    return {k: v for k, v in canonical.items() if v is not None}


def chosen_labels(annotations: dict, types: Optional[dict] = None) -> dict:
    """``{scheme: set of answers saved}`` from a `/updateinstance` payload.

    Every selected label, where final_by_schema keeps one per scheme, so a
    multiselect answer can be compared with a suggestion as a set. ``types``
    maps scheme name to annotation_type: for a scalar type (text, number,
    slider, ...) the value is the answer even when it looks like a selection
    marker, so a slider at 1 is "1", not the label name.
    """
    types = types or {}
    chosen = {}
    for key, value in (annotations or {}).items():
        parsed = split_annotation_key(key)
        # `in` would match a numeric 0 against False and drop it.
        if parsed is None or value is None or value is False or value in ("", "false"):
            continue
        schema_name, label_name = parsed
        scalar = types.get(schema_name) in SCALAR_ANSWER_TYPES
        chosen.setdefault(schema_name, set()).add(
            label_name if (not scalar and is_selection_marker(value)) else str(value))
    return chosen
