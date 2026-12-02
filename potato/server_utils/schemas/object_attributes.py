"""
Per-object attributes: typed fields an annotator fills in for each shape.

A box labelled `car` is often only half the answer. Autonomous-driving and
detection datasets record occlusion, truncation, whether the object is parked,
how many people are in a vehicle -- properties of that one object, not of the
image. Every other CV tool has them; Potato's shapes carried an `attributes`
dict only when an importer filled it.

This module validates the `attributes:` block of a scheme and normalizes it
into the shape the browser panel reads. The same definitions drive agreement
over attributes in :mod:`potato.server_utils.iaa.attribute_agreement`.

    attributes:
      - name: occluded
        type: select            # select | multi | text | number | bool | shape
        options: [none, partial, heavy]
        labels: [car, pedestrian]   # omit = every label
        required: true
        default: none
        show_if: {attribute: truncated, equals: true}
        per_keyframe: true      # video tracks and point-cloud sequences only

An attribute is one value per object by default; on a track, one value for
the whole track. ``per_keyframe: true`` lets the value change along the track
(occluded from frame 40 to 90): it is stored on keyframes and holds from one
keyframe to the next, starting from the track's own value before the first
keyframe that sets it. :mod:`potato.server_utils.track_attributes` reads it.

On an image scheme, ``type: shape`` makes the attribute a reference to another
shape on the same image, its parent: the value is that shape's ``id``. It
takes ``parent_labels`` (the labels a parent may have; omit for any),
``contained: true`` (the shape must lie inside its parent) and
``ordered: true`` (children of one parent are numbered 1, 2, 3 ... in
``<name>_order``). The page checks both before the item can be submitted.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

TYPES = ("select", "multi", "text", "number", "bool", "shape")

#: Keys an attribute definition may carry. Anything else is a typo, and a
#: typo here (`option:` for `options:`) would otherwise render an empty select.
KEYS = {"name", "type", "options", "labels", "required", "default", "show_if",
        "description", "min", "max", "per_keyframe",
        "parent_labels", "contained", "ordered"}

#: Keys only a ``shape`` attribute takes.
SHAPE_KEYS = ("parent_labels", "contained", "ordered")


class AttributeConfigError(ValueError):
    """An `attributes:` block that cannot be rendered as written."""


def normalize_attributes(raw: Any, label_names: List[str],
                         where: str, keyframes: bool = False,
                         shape_refs: bool = False) -> List[Dict[str, Any]]:
    """Validate an `attributes:` block and return the normalized definitions.

    ``keyframes``: whether the scheme's objects have keyframes (video tracks,
    point-cloud sequences), which ``per_keyframe`` needs. ``shape_refs``:
    whether the objects are image shapes, which ``type: shape`` needs.

    Raises AttributeConfigError with a message naming the scheme and the
    attribute, so a config error points at the line to fix.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AttributeConfigError(f"{where}.attributes must be a list of attribute definitions")

    defs: List[Dict[str, Any]] = []
    seen = set()
    for index, entry in enumerate(raw):
        at = f"{where}.attributes[{index}]"
        if not isinstance(entry, dict):
            raise AttributeConfigError(f"{at} must be a mapping with at least name and type")
        unknown = sorted(set(entry) - KEYS)
        if unknown:
            import difflib
            hints = [f"'{k}' -> '{m[0]}'" for k in unknown
                     for m in [difflib.get_close_matches(str(k), KEYS, n=1, cutoff=0.6)] if m]
            hint = f" Did you mean: {', '.join(hints)}?" if hints else ""
            raise AttributeConfigError(
                f"{at} has unknown key(s) {', '.join(unknown)}.{hint} "
                f"Accepted: {', '.join(sorted(KEYS))}")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise AttributeConfigError(f"{at} needs a name")
        if name in seen:
            raise AttributeConfigError(f"{at}: attribute '{name}' is defined twice")
        seen.add(name)
        at = f"{where}.attributes[{name}]"

        kind = entry.get("type", "select")
        if kind not in TYPES:
            raise AttributeConfigError(f"{at}.type must be one of {', '.join(TYPES)}, not '{kind}'")

        out: Dict[str, Any] = {"name": name, "type": kind,
                               "required": bool(entry.get("required", False))}
        if entry.get("description"):
            out["description"] = str(entry["description"])
        if entry.get("per_keyframe") is not None:
            if not isinstance(entry["per_keyframe"], bool):
                raise AttributeConfigError(f"{at}.per_keyframe must be true or false")
            if entry["per_keyframe"]:
                if not keyframes:
                    raise AttributeConfigError(
                        f"{at}.per_keyframe: only video tracks and point-cloud sequences "
                        f"have keyframes; on this scheme an attribute is one value per object")
                out["per_keyframe"] = True

        if kind in ("select", "multi"):
            options = entry.get("options")
            if not isinstance(options, list) or not options:
                raise AttributeConfigError(f"{at} is a {kind} and needs a non-empty options list")
            # YAML reads `[yes, no]` as booleans; store what the annotator sees.
            out["options"] = [_option_text(o) for o in options]
        elif entry.get("options") is not None:
            raise AttributeConfigError(f"{at}: options only apply to select and multi attributes")

        if kind == "shape":
            if not shape_refs:
                raise AttributeConfigError(
                    f"{at}.type: a shape attribute refers to another shape on the same "
                    f"image, and is supported on image_annotation schemes only")
            if entry.get("default") is not None:
                raise AttributeConfigError(f"{at}: a shape attribute has no default")
            if entry.get("show_if") is not None:
                raise AttributeConfigError(f"{at}: a shape attribute cannot take show_if")
            parents = entry.get("parent_labels")
            if parents is not None:
                if not isinstance(parents, list) or not parents:
                    raise AttributeConfigError(f"{at}.parent_labels must be a non-empty list of label names")
                parents = [str(p) for p in parents]
                unknown_parents = [p for p in parents if p not in label_names]
                if unknown_parents:
                    raise AttributeConfigError(
                        f"{at}.parent_labels names {', '.join(unknown_parents)}, not among the "
                        f"scheme's labels ({', '.join(label_names)})")
                out["parent_labels"] = parents
            for flag in ("contained", "ordered"):
                if entry.get(flag) is not None:
                    if not isinstance(entry[flag], bool):
                        raise AttributeConfigError(f"{at}.{flag} must be true or false")
                    if entry[flag]:
                        out[flag] = True
        else:
            extra = [k for k in SHAPE_KEYS if entry.get(k) is not None]
            if extra:
                raise AttributeConfigError(
                    f"{at}: {', '.join(extra)} only apply to a shape attribute")

        if kind == "number":
            for bound in ("min", "max"):
                if entry.get(bound) is not None:
                    if not isinstance(entry[bound], (int, float)) or isinstance(entry[bound], bool):
                        raise AttributeConfigError(f"{at}.{bound} must be a number")
                    out[bound] = entry[bound]

        labels = entry.get("labels")
        if labels is not None:
            if not isinstance(labels, list) or not labels:
                raise AttributeConfigError(f"{at}.labels must be a non-empty list of label names")
            labels = [str(label) for label in labels]
            missing = [label for label in labels if label not in label_names]
            if missing:
                raise AttributeConfigError(
                    f"{at}.labels names {', '.join(missing)}, which "
                    f"{'is' if len(missing) == 1 else 'are'} not among the scheme's labels "
                    f"({', '.join(label_names)})")
            out["labels"] = labels

        if "default" in entry and entry["default"] is not None:
            out["default"] = _check_value(entry["default"], out, f"{at}.default")

        out["_show_if"] = entry.get("show_if")
        defs.append(out)

    # An ordered shape attribute stores its order under <name>_order.
    by_name = {d["name"]: d for d in defs}
    for d in defs:
        if d.get("ordered") and f"{d['name']}_order" in by_name:
            raise AttributeConfigError(
                f"{where}.attributes[{d['name']}_order]: the ordered shape attribute "
                f"'{d['name']}' stores its order under that name; rename this attribute")

    # show_if refers to another attribute, so it is checked once all are known.
    for d in defs:
        condition = d.pop("_show_if")
        if condition is None:
            continue
        at = f"{where}.attributes[{d['name']}].show_if"
        if not isinstance(condition, dict) or "attribute" not in condition or "equals" not in condition:
            raise AttributeConfigError(f"{at} must be {{attribute: <name>, equals: <value>}}")
        target = by_name.get(condition["attribute"])
        if target is None or target is d:
            raise AttributeConfigError(
                f"{at}.attribute must name another attribute of this scheme, "
                f"not '{condition['attribute']}'")
        d["show_if"] = {"attribute": target["name"],
                        "equals": _check_value(condition["equals"], target, f"{at}.equals")}
    return defs


def _option_text(option: Any) -> str:
    if option is True:
        return "yes"
    if option is False:
        return "no"
    return str(option)


def _check_value(value: Any, definition: Dict[str, Any], at: str) -> Any:
    kind = definition["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            raise AttributeConfigError(f"{at} must be true or false for a bool attribute")
        return value
    if kind == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise AttributeConfigError(f"{at} must be a number")
        return value
    if kind == "select":
        text = _option_text(value)
        if text not in definition["options"]:
            raise AttributeConfigError(f"{at} '{text}' is not one of the options "
                                       f"({', '.join(definition['options'])})")
        return text
    if kind == "multi":
        values = value if isinstance(value, list) else [value]
        texts = [_option_text(v) for v in values]
        bad = [t for t in texts if t not in definition["options"]]
        if bad:
            raise AttributeConfigError(f"{at} names {', '.join(bad)}, not among the options")
        return texts
    if isinstance(value, (dict, list)):
        raise AttributeConfigError(f"{at} must be text, not a "
                                   f"{'list' if isinstance(value, list) else 'object'}")
    text = str(value)
    if len(text) > MAX_TEXT_LENGTH:
        raise AttributeConfigError(f"{at} is {len(text)} characters; a text "
                                   f"attribute holds at most {MAX_TEXT_LENGTH}")
    return text


#: Longest value a text attribute stores. A value is copied into the
#: annotation history on every save, so an unbounded one grows the user's
#: state file each time.
MAX_TEXT_LENGTH = 10000


def visible(definition: Dict[str, Any], values: Dict[str, Any]) -> bool:
    """Whether the panel shows this attribute for these values (`show_if`).

    The Python twin of object-attributes.js `visible`.
    """
    condition = definition.get("show_if")
    if not condition:
        return True
    actual = (values or {}).get(condition["attribute"])
    if isinstance(actual, list):
        return condition["equals"] in actual
    return actual == condition["equals"]


def drop_hidden(definitions: List[Dict[str, Any]],
                values: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """``values`` without those whose attribute `show_if` hides, and their names.

    The panel never shows a hidden attribute, so a value for one can only
    come from another writer, or be left over from before the attribute it
    depends on changed.
    """
    by_name = {d["name"]: d for d in definitions or []}
    kept, hidden = {}, []
    for name, value in (values or {}).items():
        definition = by_name.get(name)
        if definition is not None and not visible(definition, values):
            hidden.append(name)
        else:
            kept[name] = value
    return kept, hidden


def missing_required(definitions: List[Dict[str, Any]], label: Optional[str],
                     values: Dict[str, Any]) -> List[str]:
    """Required attributes the panel shows for ``label`` that have no value.

    The Python twin of object-attributes.js `incomplete`, which keeps the
    annotation page from moving on.
    """
    out = []
    for definition in definitions or []:
        if not definition.get("required") or not applies_to(definition, label):
            continue
        if not visible(definition, values or {}):
            continue
        value = (values or {}).get(definition["name"])
        if value is None or value == "" or value == []:
            out.append(definition["name"])
    return out


def clean_values(definitions: List[Dict[str, Any]], label: Optional[str],
                 values: Any, where: str = "attributes") -> Tuple[Dict[str, Any], List[str]]:
    """Check one object's attribute values against the scheme's definitions.

    Returns ``(cleaned, problems)``. ``cleaned`` holds the values that fit:
    each named by a declared attribute that applies to ``label``, of the
    attribute's type, and (for a select or multi) among its options. A blank
    value (None, "", []) means "not set" and is left out. ``problems`` names
    each value that did not fit; the caller decides whether to drop them with
    a warning (a browser save) or refuse (an agent's write).
    """
    if values is None:
        return {}, []
    if not isinstance(values, dict):
        return {}, [f"{where} must be an object of attribute name to value"]
    by_name = {d["name"]: d for d in definitions or []}
    cleaned: Dict[str, Any] = {}
    problems: List[str] = []
    for name, value in values.items():
        definition = by_name.get(name)
        if definition is None:
            declared = ", ".join(by_name) or "none"
            problems.append(f"{where}.{name} is not a declared attribute "
                            f"(declared: {declared})")
            continue
        if not applies_to(definition, label):
            problems.append(f"{where}.{name} does not apply to label {label!r} "
                            f"(only {', '.join(definition['labels'])})")
            continue
        if value is None or value == "" or value == []:
            continue
        try:
            checked = _check_value(value, definition, f"{where}.{name}")
        except AttributeConfigError as e:
            problems.append(str(e))
            continue
        if definition["type"] == "number":
            low, high = definition.get("min"), definition.get("max")
            if (low is not None and checked < low) or (high is not None and checked > high):
                problems.append(f"{where}.{name} {checked} is outside the range "
                                f"{low if low is not None else '-inf'} to "
                                f"{high if high is not None else 'inf'}")
                continue
        cleaned[name] = checked
    cleaned, hidden = drop_hidden(definitions, cleaned)
    problems.extend(f"{where}.{name} is hidden by its show_if condition"
                    for name in hidden)
    return cleaned, problems


def scheme_definitions(scheme: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The normalized `attributes:` of a span scheme, or [] when it has none.

    Never raises: config validation refuses a bad block at startup, so a
    failure here means a scheme that was never validated (an injected one),
    and a save must not fail because of it.
    """
    if not scheme or not scheme.get("attributes"):
        return []
    labels = [l if isinstance(l, str) else (l or {}).get("name")
              for l in scheme.get("labels") or []]
    try:
        return normalize_attributes(scheme["attributes"], [str(n) for n in labels],
                                    str(scheme.get("name", "")))
    except AttributeConfigError:
        return []


def applies_to(definition: Dict[str, Any], label: Optional[str]) -> bool:
    labels = definition.get("labels")
    return labels is None or label in labels


def panel_html(escaped_name: str, attributes: List[Dict[str, Any]], noun: str = "shape",
               title: str = "Object attributes") -> str:
    """The panel that edits the selected object's attributes, filled in by JS.

    Empty when the scheme declares none. When any attribute is required, a
    hidden `validation="required"` input joins the form so that
    validateRequiredFields() checks it; the panel then sets the form's
    data-incomplete-reason while an object is missing a required value.
    """
    if not attributes:
        return ""
    requirement = ""
    if any(a.get("required") or a.get("contained") or a.get("ordered") for a in attributes):
        requirement = (f'<input type="hidden" class="attribute-requirement" '
                       f'id="attribute-requirement-{escaped_name}" '
                       f'validation="required" value="ok">')
    return f"""
                <section class="object-attribute-panel" id="attributes-{escaped_name}"
                         aria-labelledby="attributes-title-{escaped_name}">
                    <h4 class="attribute-panel-title" id="attributes-title-{escaped_name}">{title}</h4>
                    <p class="attribute-panel-hint">Select a {noun} to set its attributes.</p>
                    <div class="attribute-fields"></div>
                    <p class="attribute-panel-status" aria-live="polite"></p>
                    {requirement}
                </section>"""
