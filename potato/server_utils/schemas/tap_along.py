"""
Tap-along: taps recorded in time with audio as it plays.

The annotator presses Play, then taps a key (or a button on a touch screen)
in time with the music, for example on every beat. Each tap is stored with its
time in the audio, so the answer is a sequence of timestamps, as in beat and
downbeat tapping studies (GlobalTap). Several kinds of tap can have their own
keys, such as ``beat`` on the space bar and ``downbeat`` on ``d``.

Config keys:
    - name, description
    - source_field: item field with the audio URL (default ``audio``)
    - tap_types: list of ``{name, key}`` (default one type, ``tap``, on space)
    - min_taps: taps needed before the item counts as answered (default 0)
    - allow_restart: whether Start over clears the taps (default true)

Stored as ``{"taps": [{"t", "type"}], "duration", "plays"}``: ``t`` in seconds
of audio time, ``type`` one of the tap types, ``duration`` the audio length and
``plays`` how many times the clip was started.
"""

import json
import logging
import math

from .identifier_utils import (
    escape_html_content,
    generate_element_identifier,
    generate_layout_attributes,
    generate_validation_attribute,
    safe_generate_layout,
)

logger = logging.getLogger(__name__)

DEFAULT_TYPES = [{"name": "tap", "key": " "}]
#: Most taps kept per item, and the longest clip time a tap may name when
#: the answer gives no duration.
MAX_TAPS = 20000
MAX_SECONDS = 86400
#: Keys a tap may use: a single printable character, or one of these names.
NAMED_KEYS = {"space": " ", "enter": "Enter"}


def tap_types(scheme):
    """The scheme's tap types as ``[{name, key}]``, keys normalized."""
    raw = scheme.get("tap_types")
    if raw is None:
        return [dict(t) for t in DEFAULT_TYPES]
    out = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key", ""))
        out.append({"name": str(entry.get("name", "")),
                    "key": NAMED_KEYS.get(key.lower(), key)})
    return out


def settings_problem(scheme):
    """Why the scheme's settings are unusable, or None."""
    raw = scheme.get("tap_types")
    if raw is not None:
        if not isinstance(raw, list) or not raw:
            return "tap_types must be a non-empty list of {name, key}"
        for entry in raw:
            if not isinstance(entry, dict) or not str(entry.get("name", "")).strip():
                return "each tap type needs a name"
            key = str(entry.get("key", ""))
            if key.lower() not in NAMED_KEYS and len(key) != 1:
                return (f"tap type '{entry.get('name')}' key must be one character, "
                        f"'space' or 'enter', not {key!r}")
        types = tap_types(scheme)
        if len({t["name"] for t in types}) != len(types):
            return "tap type names must be unique"
        if len({t["key"].lower() for t in types}) != len(types):
            return "each tap type needs its own key"
    min_taps = scheme.get("min_taps", 0)
    if isinstance(min_taps, bool) or not isinstance(min_taps, int) or not 0 <= min_taps <= MAX_TAPS:
        return f"min_taps must be a whole number from 0 to {MAX_TAPS}"
    if not isinstance(scheme.get("allow_restart", True), bool):
        return "allow_restart must be true or false"
    field = scheme.get("source_field", "audio")
    if not isinstance(field, str) or not field:
        return "source_field must name an item field"
    return None


def answer_problem(scheme, value):
    """Why a saved tap_along answer cannot be stored, or None."""
    try:
        answer = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return "a tap_along answer must be JSON"
    if not isinstance(answer, dict) or not isinstance(answer.get("taps"), list):
        return "a tap_along answer must be an object with a list of taps"
    extra = sorted(set(answer) - {"taps", "duration", "plays"})
    if extra:
        return f"a tap_along answer has unknown keys {extra}"
    if len(answer["taps"]) > MAX_TAPS:
        return f"a tap_along answer holds at most {MAX_TAPS} taps"
    names = {t["name"] for t in tap_types(scheme)}

    def finite(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    duration = answer.get("duration")
    if duration is not None and (not finite(duration) or not 0 <= duration <= MAX_SECONDS):
        return f"a tap_along answer's duration must be a number from 0 to {MAX_SECONDS}"
    plays = answer.get("plays")
    if plays is not None and (isinstance(plays, bool) or not isinstance(plays, int)
                              or not 0 <= plays <= 100000):
        return "plays must be a whole number of 0 or more"
    last_end = duration + 0.5 if finite(duration) else MAX_SECONDS
    previous = 0.0
    for tap in answer["taps"]:
        if not (isinstance(tap, dict) and set(tap) <= {"t", "type"} and finite(tap.get("t"))
                and tap["t"] >= 0 and tap.get("type") in names):
            return "each tap needs a time t of 0 or more and one of the scheme's tap types"
        if tap["t"] > last_end:
            return "a tap is later than the end of the audio"
        if tap["t"] < previous:
            return "taps must be in time order"
        previous = tap["t"]
    if len(answer["taps"]) < scheme.get("min_taps", 0):
        return f"a tap_along answer needs at least {scheme.get('min_taps')} taps"
    return None


def generate_tap_along_layout(annotation_scheme):
    """Generate HTML for a tap-along scheme. Returns (html, keybindings)."""
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _key_caption(key):
    return "Space" if key == " " else key


def _generate_internal(annotation_scheme):
    problem = settings_problem(annotation_scheme)
    if problem:
        raise ValueError(f"tap_along scheme '{annotation_scheme.get('name')}': {problem}")
    name = annotation_scheme["name"]
    escaped = escape_html_content(name)
    types = tap_types(annotation_scheme)
    settings = {"tap_types": types, "min_taps": annotation_scheme.get("min_taps", 0),
                "allow_restart": annotation_scheme.get("allow_restart", True)}
    identifiers = generate_element_identifier(name, "taps", "hidden")
    buttons = "".join(
        f'<button type="button" class="tap-along-tap" data-type="{escape_html_content(t["name"])}" disabled>'
        f'{escape_html_content(t["name"])} <kbd>{escape_html_content(_key_caption(t["key"]))}</kbd></button>'
        for t in types)
    html = f"""
    <form id="{escaped}" class="annotation-form tap-along" action="javascript:void(0)"
          data-annotation-type="tap_along" data-schema-name="{escaped}"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-source-field="{escape_html_content(annotation_scheme.get('source_field', 'audio'))}"
          data-tap-settings="{escape_html_content(json.dumps(settings))}"
          {generate_layout_attributes(annotation_scheme)}>
        <fieldset schema="{escaped}">
            <legend class="tap-along-description">{escape_html_content(annotation_scheme.get('description', ''))}</legend>
            <audio class="tap-along-audio" preload="auto"></audio>
            <div class="tap-along-controls">
                <button type="button" class="tap-along-play">Play and tap</button>
                <button type="button" class="tap-along-restart" hidden>Start over</button>
                <span class="tap-along-time" aria-hidden="true">0:00</span>
            </div>
            <div class="tap-along-pads">{buttons}</div>
            <div class="tap-along-track" aria-hidden="true"></div>
            <p class="tap-along-status" role="status" aria-live="polite"></p>
            <input type="hidden" class="annotation-input tap-along-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{generate_validation_attribute(annotation_scheme)}" value="">
        </fieldset>
    </form>
    """
    return html, []


def mark_tap_along(soup, config, item_data):
    """Put this item's audio URL on each tap_along form."""
    from potato.media.paths import media_href
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") != "tap_along":
            continue
        form = soup.find("form", attrs={"data-schema-name": scheme.get("name")})
        if form is None:
            continue
        field = scheme.get("source_field", "audio")
        url = (item_data or {}).get(field)
        if not isinstance(url, str) or not url.strip() or url.strip().lower().startswith(
                ("javascript:", "data:text", "vbscript:")):
            logger.warning("tap_along scheme %r: the item has no audio URL in %r",
                           scheme.get("name"), field)
            if form.has_attr("data-audio-url"):
                del form["data-audio-url"]
            continue
        form["data-audio-url"] = media_href(config, url.strip(), context="tap_along audio")
