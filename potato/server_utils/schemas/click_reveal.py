"""
Click-to-reveal attention on a blurred image.

The item's image is shown blurred. Each click shows a sharp circle of the
image around the click and is recorded with its time, up to ``max_clicks``.
It measures where people look for information, as in CapMIT1003's
click-contingent captioning, where each click shows a 2-degree foveal window.
Pair it with a ``text`` scheme for the caption.

Config keys:
    - name, description
    - source_field: item field with the image URL (default ``image``)
    - blur: blur of the hidden image, in pixels at its displayed size (default 24)
    - radius: radius of each revealed circle, as a fraction of the image width
      (default 0.05)
    - max_clicks: clicks allowed (default 10)
    - min_clicks: clicks needed before the item counts as answered (default 0)

Stored as ``{"clicks": [{"x", "y", "t"}], "width", "height"}``: ``x`` and
``y`` as fractions of the image, ``t`` in milliseconds since the image was
shown, and the image's natural size.
"""

import json
import logging

from .identifier_utils import (
    escape_html_content,
    generate_element_identifier,
    generate_layout_attributes,
    generate_validation_attribute,
    safe_generate_layout,
)

logger = logging.getLogger(__name__)

DEFAULTS = {"blur": 24, "radius": 0.05, "max_clicks": 10, "min_clicks": 0}


def settings_problem(scheme):
    """Why the scheme's settings are unusable, or None."""
    def number(key, low, high, integer=False):
        value = scheme.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or (integer and not isinstance(value, int)) or not low <= value <= high:
            kind = "a whole number" if integer else "a number"
            return f"{key} must be {kind} from {low} to {high}"
        return None
    for check in (number("blur", 0, 200), number("radius", 0.005, 0.5),
                  number("max_clicks", 1, 200, True), number("min_clicks", 0, 200, True)):
        if check:
            return check
    if scheme.get("min_clicks", 0) > scheme.get("max_clicks", DEFAULTS["max_clicks"]):
        return "min_clicks cannot be more than max_clicks"
    field = scheme.get("source_field", "image")
    if not isinstance(field, str) or not field:
        return "source_field must name an item field"
    return None


def answer_problem(scheme, value):
    """Why a saved click_reveal answer cannot be stored, or None."""
    import math
    try:
        answer = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return "a click_reveal answer must be JSON"
    if not isinstance(answer, dict) or not isinstance(answer.get("clicks"), list):
        return "a click_reveal answer must be an object with a list of clicks"
    clicks = answer["clicks"]
    most = scheme.get("max_clicks", DEFAULTS["max_clicks"])
    if len(clicks) > most:
        return f"a click_reveal answer has {len(clicks)} clicks; max_clicks is {most}"
    if len(clicks) < scheme.get("min_clicks", 0):
        return f"a click_reveal answer needs at least {scheme.get('min_clicks')} clicks"

    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    for click in clicks:
        if not (isinstance(click, dict) and number(click.get("x")) and number(click.get("y"))
                and number(click.get("t")) and 0 <= click["x"] <= 1 and 0 <= click["y"] <= 1
                and click["t"] >= 0):
            return "each click needs x and y from 0 to 1 and a time t of 0 or more"
    return None


def generate_click_reveal_layout(annotation_scheme):
    """Generate HTML for a click-to-reveal scheme. Returns (html, keybindings)."""
    return safe_generate_layout(annotation_scheme, _generate_click_reveal_layout_internal)


def _generate_click_reveal_layout_internal(annotation_scheme):
    problem = settings_problem(annotation_scheme)
    if problem:
        raise ValueError(f"click_reveal scheme '{annotation_scheme.get('name')}': {problem}")
    name = annotation_scheme["name"]
    escaped = escape_html_content(name)
    settings = {key: annotation_scheme.get(key, default) for key, default in DEFAULTS.items()}
    identifiers = generate_element_identifier(name, "clicks", "hidden")
    html = f"""
    <form id="{escaped}" class="annotation-form click-reveal" action="javascript:void(0)"
          data-annotation-type="click_reveal" data-schema-name="{escaped}"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-source-field="{escape_html_content(annotation_scheme.get('source_field', 'image'))}"
          data-reveal-settings="{escape_html_content(json.dumps(settings))}"
          {generate_layout_attributes(annotation_scheme)}>
        <fieldset schema="{escaped}">
            <legend class="click-reveal-description">{escape_html_content(annotation_scheme.get('description', ''))}</legend>
            <div class="click-reveal-stage" role="application"
                 aria-label="Blurred image. Click a place to see it clearly.">
                <img class="click-reveal-blurred" alt="" draggable="false">
                <canvas class="click-reveal-canvas"></canvas>
            </div>
            <p class="click-reveal-status" role="status" aria-live="polite"></p>
            <input type="hidden" class="annotation-input click-reveal-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{generate_validation_attribute(annotation_scheme)}" value="">
        </fieldset>
    </form>
    """
    return html, []


def mark_click_reveal(soup, config, item_data):
    """Put this item's image URL on each click_reveal form."""
    from potato.server_utils.bws_options import _safe_image
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") != "click_reveal":
            continue
        form = soup.find("form", attrs={"data-schema-name": scheme.get("name")})
        if form is None:
            continue
        url = _safe_image((item_data or {}).get(scheme.get("source_field", "image")), config)
        if url is None:
            logger.warning("click_reveal scheme %r: the item has no image URL in %r",
                           scheme.get("name"), scheme.get("source_field", "image"))
            if form.has_attr("data-image-url"):
                del form["data-image-url"]
            continue
        form["data-image-url"] = url
