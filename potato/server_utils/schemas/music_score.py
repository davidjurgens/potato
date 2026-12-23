"""
Music score annotation (``annotation_type: music_score``).

The item holds a score as text: MEI, MusicXML (partwise or timewise), ABC or
Plaine & Easie. The page engraves it with Verovio (RISM Digital, LGPL-3.0),
which is not shipped with Potato: an administrator installs it once with
``potato vendor fetch verovio`` and config validation names that command
while it is missing. The annotator selects notes (click, Shift-click for a
range in time order, Ctrl- or Cmd-click to add or remove one, or a whole
measure) and gives the selection a label from ``labels``, such as a cadence
type, a phrase or a harmonic function, with an optional comment, such as a
Roman numeral. With ``audio_field`` set, a recording plays under the score,
the notes sounding at the current time are marked, and a note can start
playback from its onset.

The answer is one JSON value in a hidden ``.annotation-data-input``::

    {"annotations": [{"id": "mus-1", "label": "PAC", "comment": "V-I",
                      "elements": ["n1x9k2", "n2c0a1"], "measures": ["7", "8"],
                      "start_ms": 12000, "end_ms": 14000}],
     "next_id": 2}

``elements`` are the ``xml:id`` of the selected notes. Verovio derives ids
it has to generate (MusicXML, ABC, Plaine & Easie) from a checksum of the
input (``xmlIdChecksum``), so they are the same on every load of the same
text. ``measures`` are the measure numbers (``@n``) the notes sit in, or,
for a score that does not number its measures (ABC), their position counted
from 1 (a pickup measure is 1), and
``start_ms``/``end_ms`` the score time of the first onset and the last
onset, at the score's own tempo. A score Verovio cannot read is stored with
``"unreadable"`` set, which counts as answered.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any, Dict, List, Optional

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

#: The fetched bundle and the file the page loads from it.
BUNDLE = "verovio"
TOOLKIT = "dist/verovio-toolkit-wasm.js"

TEXT_KEYS = (
    "loading", "unreadable", "load_failed", "not_installed", "labels", "selection_none",
    "selection", "measure", "notes", "select_measure", "clear", "annotations", "none_yet",
    "delete", "comment", "unlabeled", "show", "score", "help", "added", "play_from",
    "audio", "applied",
)
PALETTE = ("#e15759", "#4e79a7", "#59a14f", "#f28e2b", "#b07aa1", "#76b7b2", "#edc948",
           "#ff9da7", "#9c755f", "#bab0ac")
SCALE_RANGE = (15, 100)

#: The formats Verovio's default build reads, by a sniff of the text's start.
#: Humdrum needs Verovio's separate Humdrum build, which is not fetched.
_FORMATS = (
    ("mei", re.compile(r"^\s*(<\?xml[^>]*\?>\s*)?(<!--.*?-->\s*)*(<!DOCTYPE[^>]*>\s*)?<(mei|music)\b", re.S)),
    ("musicxml", re.compile(r"<score-(partwise|timewise)\b")),
    ("abc", re.compile(r"^\s*X:\s*\d+", re.M)),
    ("pae", re.compile(r"^\s*@(clef|keysig|timesig|data)\s*:", re.M)),
    ("humdrum", re.compile(r"^\*\*(kern|mens)", re.M)),
)


def _attr_json(obj: Any) -> str:
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("ms_" + k) for k in TEXT_KEYS}


def label_list(raw: Any) -> List[Dict[str, str]]:
    out = []
    for i, entry in enumerate(raw or []):
        if isinstance(entry, dict):
            name = str(entry.get("name", "")).strip()
            color = str(entry.get("color") or "").strip()
        else:
            name, color = str(entry).strip(), ""
        if name:
            out.append({"name": name, "color": color or PALETTE[i % len(PALETTE)]})
    return out


def toolkit_url() -> Optional[str]:
    """Where the page loads Verovio from, or None while it is not installed."""
    from potato import vendoring
    if not vendoring.is_installed(BUNDLE):
        return None
    return vendoring.static_url(BUNDLE, TOOLKIT)


def generate_music_score_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    try:
        scale = int(annotation_scheme.get("scale", 40))
    except (TypeError, ValueError):
        scale = 40
    cfg = {
        "schema": name,
        "scoreField": str(annotation_scheme.get("score_field", "score")),
        "audioField": str(annotation_scheme.get("audio_field") or ""),
        "labels": label_list(annotation_scheme.get("labels")),
        "allowComment": annotation_scheme.get("allow_comment", True) is not False,
        "commentLabel": str(annotation_scheme.get("comment_label") or texts["comment"]),
        "scale": max(SCALE_RANGE[0], min(SCALE_RANGE[1], scale)),
        "toolkit": toolkit_url(),
        "texts": texts,
    }
    t = {k: escape_html_content(v) for k, v in texts.items()}
    instructions = annotation_scheme.get("instructions", "")
    html_out = f"""
<div class="music-score-container annotation-form" data-annotation-type="music_score"
     data-schema-name="{esc}" data-ms-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="ms-fieldset">
        <legend class="ms-title">{escape_html_content(annotation_scheme["description"])}</legend>
        {f'<p class="ms-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <p class="ms-help" id="ms-help-{esc}">{t['help']}</p>
        <div class="ms-audio" hidden></div>
        <div class="ms-stage" tabindex="0" role="application" aria-label="{t['score']}"
             aria-describedby="ms-help-{esc}">
            <p class="ms-loading" role="status">{t['loading']}</p>
        </div>
        <div class="ms-toolbar">
            <p class="ms-selection" aria-live="polite">{t['selection_none']}</p>
            <button type="button" class="ms-btn" data-ms-action="measure">{t['select_measure']}</button>
            <button type="button" class="ms-btn" data-ms-action="clear">{t['clear']}</button>
        </div>
        <div class="ms-palette" role="group" aria-label="{t['labels']}"></div>
        <p class="ms-status" role="status" aria-live="polite"></p>
        <h4 class="ms-list-title">{t['annotations']}</h4>
        <div class="ms-list"><p class="ms-empty">{t['none_yet']}</p></div>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []


# ------------------------------------------------------------------ config

def validate_scheme(scheme: Dict[str, Any], path: str) -> List[str]:
    errors: List[str] = []
    labels = scheme.get("labels")
    if not isinstance(labels, list) or not labels:
        errors.append(f"{path}.labels must be a non-empty list of label names")
    else:
        names = []
        for i, entry in enumerate(labels):
            if isinstance(entry, dict):
                n = entry.get("name")
                if entry.get("color") is not None and not isinstance(entry.get("color"), str):
                    errors.append(f"{path}.labels[{i}].color must be a string")
            else:
                n = entry
            if not isinstance(n, (str, int, float)) or isinstance(n, bool) or not str(n).strip():
                errors.append(f"{path}.labels[{i}] needs a name")
                continue
            names.append(str(n).strip())
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            errors.append(f"{path}.labels repeats {', '.join(dupes)}")
    for key in ("score_field", "audio_field", "comment_label"):
        value = scheme.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            errors.append(f"{path}.{key} must be a non-empty string")
    if "allow_comment" in scheme and not isinstance(scheme["allow_comment"], bool):
        errors.append(f"{path}.allow_comment must be true or false")
    if "scale" in scheme:
        s = scheme["scale"]
        if isinstance(s, bool) or not isinstance(s, int) or not SCALE_RANGE[0] <= s <= SCALE_RANGE[1]:
            errors.append(f"{path}.scale must be a whole number from {SCALE_RANGE[0]} to {SCALE_RANGE[1]}")
    return errors


def music_schemes(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in (config or {}).get("annotation_schemes") or []
            if isinstance(s, dict) and s.get("annotation_type") == "music_score"]


def required_bundles(config: Dict[str, Any]) -> List[str]:
    """Verovio, for a config with a music_score scheme."""
    return [BUNDLE] if music_schemes(config) else []


def missing_bundle_error(path: str) -> Optional[str]:
    from potato import vendoring
    if vendoring.is_installed(BUNDLE):
        return None
    return (f"{path}: music_score engraves scores with Verovio, which is not installed. "
            f"Install it with `{vendoring.fetch_hint([BUNDLE])}` (about 8 MB, LGPL-3.0).")


# ------------------------------------------------------------------- items

def score_format(raw: Any) -> Optional[str]:
    """``mei``, ``musicxml``, ``abc``, ``pae`` or ``humdrum`` by a sniff of
    the text, or None. Verovio decides for itself; this is for warnings."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    head = raw.lstrip("\ufeff")[:4000]
    for name, pattern in _FORMATS:
        if pattern.search(head):
            return name
    return None


def score_problems(raw: Any) -> List[str]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return ["no score"]
    if not isinstance(raw, str):
        return [f"the score is a {type(raw).__name__}, not text"]
    fmt = score_format(raw)
    if fmt is None:
        return ["not recognised as MEI, MusicXML, ABC or Plaine & Easie"]
    if fmt == "humdrum":
        return ["Humdrum, which needs Verovio's Humdrum build; convert it to MEI or MusicXML"]
    return []


def answered(blob: Dict[str, Any]) -> bool:
    """A labelled selection, or a score the page could not read."""
    if blob.get("unreadable"):
        return True
    return any(isinstance(a, dict) and str(a.get("label") or "").strip() and a.get("elements")
               for a in blob.get("annotations") or [])


def check_items(config: dict, ism, limit: int = 5) -> List[str]:
    notes = []
    for s in music_schemes(config):
        field = str(s.get("score_field", "score"))
        seen, bad = False, []
        for iid in ism.get_instance_ids():
            try:
                data = ism.get_item(iid).get_data()
            except Exception:
                continue
            if not isinstance(data, dict) or data.get(field) is None:
                continue
            seen = True
            problems = score_problems(data[field])
            if problems:
                bad.append((iid, problems))
        if not seen:
            notes.append(f"music_score '{s.get('name')}': no item has a score in '{field}'")
        for iid, problems in bad[:limit]:
            notes.append(f"music_score '{s.get('name')}', item {iid}: " + "; ".join(problems))
        if len(bad) > limit:
            notes.append(f"music_score '{s.get('name')}': {len(bad) - limit} more item(s) with problems")
    for note in notes:
        logger.warning(note)
    return notes
