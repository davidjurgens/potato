"""
Triad test schema (``annotation_type: triad_test``).

Shows the items of a domain three at a time and asks which one is most
different (Weller & Romney 1988, ch. 5). All the triads of one scheme are
answered on one item or phase page, one triad at a time, with a progress line
("Triad 3 of 13"). The keys 1, 2 and 3 choose a position.

The domain is either ``labels`` in the config or a list in the item under
``items_field``. Which triads are asked is described in
:mod:`potato.cultural_domain.triads`; the page builds the plan with
``static/triad-design.js`` and shuffles the triad order and the item
positions per participant, item and scheme.

Stored as one hidden input holding JSON::

    {"design": "steiner",
     "triads": [["apple", "pear", "lime", "lime"], ...]}

Each triad lists its three items in the positions they were shown, then the
item chosen as most different (``null`` until answered). The
``cultural_domain`` export turns the answers into an item-by-item similarity
matrix.

Image domains: a domain item given as a dict may carry ``image``
(``{"name": "dog", "image": "dog.png"}``). The name stays the item's identity:
it seeds the design, it is what the answer stores, and it is the image's alt
text. The images travel beside the names as ``{name: url}``: ``images`` in
``data-triad-config`` for config labels, and for an ``items_field`` list
:func:`resolve_item_images` rewrites each ``image`` in ``/api/instance_data``.
``show_names: false`` hides the caption under each image.
"""

import json
import logging
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from potato.cultural_domain.triads import DESIGNS, MAX_DOMAIN, domain_items, steiner_exists

from .identifier_utils import (
    escape_html_content, generate_element_identifier, generate_layout_attributes,
    generate_validation_attribute, safe_generate_layout)

logger = logging.getLogger(__name__)

DEFAULT_QUESTION = "Which is most different?"

#: URL schemes an item image may use. Any other scheme (``javascript:``,
#: ``file:``, ``data:text/html``) is refused.
_IMAGE_SCHEMES = ("http", "https")


def _entry_name(entry: Any) -> Optional[str]:
    """An item's name as :func:`domain_items` reads it, or None."""
    if isinstance(entry, dict):
        entry = entry.get("name", entry.get("text"))
    if entry is None:
        return None
    text = str(entry).strip()
    return text or None


def image_url(config: Any, reference: Any) -> Optional[str]:
    """The URL the page may put in an ``<img src>`` for an item image, or None.

    Allowed: http(s) URLs, ``data:image/...`` URIs, paths rooted at ``/``
    (``/media/dog.png``), and relative references. With a project config, a
    relative reference goes through ``media_href``, so a file under
    ``media_directory`` is served at ``/media/<name>``. Refused: any other
    scheme, protocol-relative ``//host`` URLs, control characters and
    backslashes, and any ``..`` segment.
    """
    if not isinstance(reference, str):
        return None
    ref = reference.strip()
    if not ref or "\\" in ref or any(ord(ch) < 32 for ch in ref):
        return None
    if ref.lower().startswith("data:"):
        return ref if ref.lower().startswith("data:image/") else None
    if ref.startswith("//"):
        return None
    try:
        parsed = urlparse(ref)
    except ValueError:
        return None
    if parsed.scheme:
        if parsed.scheme.lower() in _IMAGE_SCHEMES and parsed.netloc:
            return ref
        return None
    if ".." in ref.split("/"):
        return None
    if ref.startswith("/") or config is None:
        return ref
    from potato.media.paths import media_href
    return media_href(config, ref, context="triad_test image")


def domain_images(raw: Any, config: Any = None, context: str = "triad_test") -> Dict[str, str]:
    """``{name: url}`` for the domain items that carry an ``image``.

    The first entry with a name wins, as in :func:`domain_items`. An image
    whose URL is refused is left out and logged, so that item shows its name.
    """
    out: Dict[str, str] = {}
    for entry in raw or []:
        if not isinstance(entry, dict) or "image" not in entry:
            continue
        name = _entry_name(entry)
        if name is None or name in out:
            continue
        url = image_url(config, entry.get("image"))
        if url is None:
            logger.warning("%s: the image for %r is not a URL Potato will show "
                           "(http(s), a /path, or a file under media_directory): %r",
                           context, name, entry.get("image"))
            continue
        out[name] = url
    return out


def resolve_item_images(config: Dict[str, Any], record: Any) -> Any:
    """An item record with each ``items_field`` image made a URL the page may use.

    For the triad_test schemes that read their domain from the item. Entries
    keep their names; an ``image`` is replaced by its resolved URL, or dropped
    when it is refused (the item then shows its name). Returns a copy when
    anything changes and the record itself otherwise.
    """
    if not isinstance(record, dict):
        return record
    out = record
    for scheme in (config or {}).get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") != "triad_test":
            continue
        if scheme.get("labels"):
            continue
        field = scheme.get("items_field", "items")
        entries = out.get(field)
        if not isinstance(entries, list) or not any(
                isinstance(e, dict) and "image" in e for e in entries):
            continue
        images = domain_images(entries, config, context=f"triad_test '{scheme.get('name')}'")
        fixed = []
        for entry in entries:
            if isinstance(entry, dict) and "image" in entry:
                entry = dict(entry)
                url = images.get(_entry_name(entry) or "")
                if url is None:
                    entry.pop("image", None)
                else:
                    entry["image"] = url
            fixed.append(entry)
        if out is record:
            out = dict(record)
        out[field] = fixed
    return out


def validate_scheme(scheme: Dict[str, Any]) -> None:
    """Raise ValueError for a triad_test scheme that cannot work as configured."""
    labels, field = scheme.get("labels"), scheme.get("items_field")
    if labels and field:
        raise ValueError("give the domain as labels or as items_field, not both")
    if labels is not None:
        if not isinstance(labels, list):
            raise ValueError("labels must be a list of the domain's items")
        items = domain_items(labels)
        if len(items) < 3:
            raise ValueError("labels must name at least three different items")
        if len(items) > MAX_DOMAIN:
            raise ValueError(f"a triad test domain may have at most {MAX_DOMAIN} items")
        if scheme.get("design") == "steiner" and not steiner_exists(len(items)):
            raise ValueError(
                f"design: steiner needs a number of items that is 1 or 3 mod 6 "
                f"(7, 9, 13, 15, ...); there are {len(items)}. Use auto or sample")
    elif field is not None and not (isinstance(field, str) and field):
        raise ValueError("items_field must name the item field holding the list")
    design = scheme.get("design", "auto")
    if design not in DESIGNS:
        raise ValueError(f"design must be one of {', '.join(DESIGNS)}")
    mt = scheme.get("max_triads")
    if mt is not None and (isinstance(mt, bool) or not isinstance(mt, int) or mt < 1):
        raise ValueError("max_triads must be a whole number above 0")
    if "show_names" in scheme and not isinstance(scheme["show_names"], bool):
        raise ValueError("show_names must be true or false")
    for n, entry in enumerate(labels if isinstance(labels, list) else []):
        if isinstance(entry, dict) and "image" in entry and image_url(None, entry["image"]) is None:
            raise ValueError(
                f"labels[{n}].image must be an http(s) URL, a path starting with /, "
                f"or a file name under media_directory, not {entry['image']!r}")


def generate_triad_test_layout(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _generate_internal(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    schema_name = annotation_scheme["name"]
    design = annotation_scheme.get("design", "auto")
    if design not in DESIGNS:
        raise ValueError(f"triad_test '{schema_name}': design must be one of {', '.join(DESIGNS)}")
    labels = annotation_scheme.get("labels")
    domain = domain_items(labels) if labels else None
    if domain is not None and len(domain) < 3:
        raise ValueError(f"triad_test '{schema_name}': labels must name at least three items")
    esc = escape_html_content(schema_name)
    identifiers = generate_element_identifier(schema_name, schema_name, "hidden")
    validation = generate_validation_attribute(annotation_scheme)
    layout_attrs = generate_layout_attributes(annotation_scheme)
    instructions = annotation_scheme.get("instructions", "")
    images = {}
    if labels:
        try:
            from potato.server_utils.config_module import config as project_config
        except Exception:  # pragma: no cover - the generator run on its own
            project_config = None
        images = domain_images(labels, project_config or None,
                               context=f"triad_test '{schema_name}'")
    config = json.dumps({
        "schema": schema_name,
        "labels": domain,
        "images": images,
        "show_names": annotation_scheme.get("show_names", True) is not False,
        "items_field": annotation_scheme.get("items_field", "items"),
        "design": design,
        "max_triads": annotation_scheme.get("max_triads"),
        "question": annotation_scheme.get("question") or DEFAULT_QUESTION,
    })

    html = f"""
    <form id="{esc}" class="annotation-form triad-test" action="javascript:void(0)"
          data-annotation-type="triad_test" data-schema-name="{esc}"
          data-triad-config='{escape_html_content(config)}' {layout_attrs}>
        <fieldset schema="{esc}">
            <legend class="tt-title">{escape_html_content(annotation_scheme["description"])}</legend>
            {f'<p class="tt-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
            <div class="tt-root" tabindex="-1">
                <p class="tt-loading" role="status">Loading the triads…</p>
            </div>
            <input type="hidden" class="annotation-input triad-test-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{validation}" value="">
        </fieldset>
    </form>
    """
    return html, []
