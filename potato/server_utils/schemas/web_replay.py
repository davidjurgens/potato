"""
Web session replay (``annotation_type: web_replay``).

The item holds an rrweb recording (a list of rrweb events) of someone using a
web page: a usability session, a web agent's run, a support case. The page
replays it with rrweb-player (``static/vendor/rrweb-player-2.4.1``, MIT) and
the annotator marks time ranges and moments on it with labels from
``segment_labels``, for instance where a user hesitated, made an error or
gave up.

The recorded page is someone else's markup, so it is replayed out of the
annotation page's reach:

* rrweb rebuilds it in an ``<iframe sandbox="allow-same-origin">`` (no
  scripts, forms, popups or top navigation), and never runs its scripts;
* the player runs in a frame of its own, ``/web_replay/frame``, served with a
  Content-Security-Policy that allows nothing from other hosts. rrweb's iframe
  inherits that policy, so the recording's images, styles and fonts are not
  fetched from the recorded site unless the scheme sets
  ``external_resources: true``;
* the annotation page sends the frame the events and the frame reports the
  playback time, by ``postMessage`` checked against this origin.

The answer is one JSON value in a hidden ``.annotation-data-input``::

    {"segments": [{"id": "seg-1", "start_ms": 1200, "end_ms": 4800,
                   "label": "hesitation"}],
     "next_id": 2}

Times are milliseconds from the first event. A moment has ``start_ms`` equal
to ``end_ms``.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any, Dict, List, Optional

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

PLAYER_DIR = "vendor/rrweb-player-2.4.1"
TEXT_KEYS = (
    "loading", "no_recording", "label", "start", "end", "moment", "cancel", "segments",
    "none_yet", "delete", "play_from", "now", "pending", "select_label", "player",
    "unlabeled", "position", "play", "pause",
)
PALETTE = ("#e15759", "#f28e2b", "#4e79a7", "#59a14f", "#b07aa1", "#76b7b2", "#edc948",
           "#ff9da7", "#9c755f", "#bab0ac")
#: rrweb event types: 2 is a full snapshot, 4 the meta event with the page size.
FULL_SNAPSHOT, META = 2, 4


def _attr_json(obj: Any) -> str:
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("wr_" + k) for k in TEXT_KEYS}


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


def generate_web_replay_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    cfg = {
        "schema": name,
        "eventsField": str(annotation_scheme.get("events_field", "events")),
        "labels": label_list(annotation_scheme.get("segment_labels")),
        "texts": texts,
    }
    t = {k: escape_html_content(v) for k, v in texts.items()}
    height = int(annotation_scheme.get("height", 0) or 0) or 520
    instructions = annotation_scheme.get("instructions", "")
    from urllib.parse import quote
    frame_src = "/web_replay/frame?schema=" + quote(name, safe="")
    html_out = f"""
<div class="web-replay-container annotation-form" data-annotation-type="web_replay"
     data-schema-name="{esc}" data-wr-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="wr-fieldset">
        <legend class="wr-title">{escape_html_content(annotation_scheme["description"])}</legend>
        {f'<p class="wr-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <iframe class="wr-frame" title="{t['player']}" style="height: {height}px"
                data-src="{escape_html_content(frame_src)}" referrerpolicy="no-referrer"></iframe>
        <div class="wr-track" dir="ltr" role="slider" tabindex="0" aria-label="{t['position']}"
             aria-valuemin="0" aria-valuemax="0" aria-valuenow="0" aria-valuetext="0:00.0"><div class="wr-track-now"></div></div>
        <div class="wr-controls">
            <button type="button" class="wr-btn" data-wr-action="toggle" aria-pressed="false">{t['play']}</button>
            <span class="wr-now" aria-live="off">{t['now']} <span class="wr-time">0:00.0</span></span>
            <div class="wr-palette" role="group" aria-label="{t['label']}"></div>
            <div class="wr-actions">
                <button type="button" class="wr-btn" data-wr-action="start">{t['start']}</button>
                <button type="button" class="wr-btn" data-wr-action="end" disabled>{t['end']}</button>
                <button type="button" class="wr-btn" data-wr-action="moment">{t['moment']}</button>
                <button type="button" class="wr-btn" data-wr-action="cancel" hidden>{t['cancel']}</button>
            </div>
        </div>
        <p class="wr-status" role="status" aria-live="polite">{t['loading']}</p>
        <h4 class="wr-list-title">{t['segments']}</h4>
        <div class="wr-list"><p class="wr-empty">{t['none_yet']}</p></div>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []


# ------------------------------------------------------------------ the frame

def frame_csp(external_resources: bool) -> str:
    """The policy for the replay frame, which rrweb's own iframe inherits.

    Scripts only from this server (the player itself); nothing from other
    hosts unless the scheme allows the recording's images, styles and fonts.
    rrweb writes styles inline, so inline style is allowed; inline script is
    not."""
    ext = " https:" if external_resources else ""
    return "; ".join([
        "default-src 'none'",
        "script-src 'self'",
        f"style-src 'self' 'unsafe-inline'{ext}",
        f"img-src 'self' data: blob:{ext}",
        f"font-src 'self' data:{ext}",
        "media-src 'self' data: blob:",
        "frame-src 'self' blob: data:",
        "child-src 'self' blob: data:",
        "connect-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'self'",
    ])


def frame_html(static_url) -> str:
    """The frame page: the player's stylesheet and script, and the bridge."""
    css = static_url(f"{PLAYER_DIR}/style.min.css")
    lib = static_url(f"{PLAYER_DIR}/rrweb-player.umd.min.js")
    bridge = static_url("web-replay-frame.js")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<link rel="stylesheet" href="{html.escape(css)}">
<link rel="stylesheet" href="{html.escape(static_url('web-replay-frame.css'))}?v=1">
<title>Replay</title></head>
<body><div id="wr-player"></div>
<script src="{html.escape(lib)}"></script>
<script src="{html.escape(bridge)}?v=1"></script>
</body></html>
"""


def scheme_by_name(config: Optional[dict], name: str) -> Optional[dict]:
    for s in (config or {}).get("annotation_schemes") or []:
        if isinstance(s, dict) and s.get("annotation_type") == "web_replay" and s.get("name") == name:
            return s
    return None


def replay_frame():
    """GET /web_replay/frame?schema=<name>: the player page, for a signed-in
    user and a web_replay scheme in this project."""
    from flask import make_response, session, url_for
    from flask import request
    from potato.server_utils.config_module import config
    if not session.get("username"):
        return make_response("Not signed in", 401)
    scheme = scheme_by_name(config, request.args.get("schema", ""))
    if scheme is None:
        return make_response("No such replay scheme", 404)
    response = make_response(frame_html(lambda f: url_for("static", filename=f)))
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    response.headers["Content-Security-Policy"] = frame_csp(bool(scheme.get("external_resources")))
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


# ----------------------------------------------------------- answers, checks

def answered(blob: Dict[str, Any]) -> bool:
    """At least one labelled segment or moment, or a recording the page
    could not replay (it records why in ``unreadable``)."""
    if blob.get("unreadable"):
        return True
    return any(isinstance(s, dict) and str(s.get("label") or "").strip()
               for s in blob.get("segments") or [])


def recording_problems(raw: Any) -> List[str]:
    """Why rrweb would not replay ``raw``; empty when it looks replayable."""
    events = raw
    if isinstance(raw, str):
        try:
            events = json.loads(raw)
        except ValueError:
            return ["not JSON"]
    if isinstance(events, dict) and isinstance(events.get("events"), list):
        events = events["events"]
    if not isinstance(events, list) or len(events) < 2:
        return ["not a list of rrweb events (two or more)"]
    types = [e.get("type") for e in events if isinstance(e, dict)]
    if len(types) != len(events) or any(not isinstance(e.get("timestamp"), (int, float))
                                        for e in events):
        return ["events without a type and a numeric timestamp"]
    out = []
    stamps = [e["timestamp"] for e in events]
    if any(b < a for a, b in zip(stamps, stamps[1:])):
        out.append("timestamps that go backwards, so the replay's length and times are wrong")
    if FULL_SNAPSHOT not in types:
        # The page refuses these too: it would show an empty player.
        out.append("no full snapshot (event type 2), so there is no page to replay")
    if META not in types:
        out.append("no meta event (type 4), so the page size is unknown")
    return out


def check_items(config: dict, ism, limit: int = 5) -> List[str]:
    """Boot warnings for recordings the player cannot replay."""
    notes = []
    for s in (config or {}).get("annotation_schemes") or []:
        if not (isinstance(s, dict) and s.get("annotation_type") == "web_replay"):
            continue
        field = str(s.get("events_field", "events"))
        bad, seen = [], False
        for iid in ism.get_instance_ids():
            try:
                data = ism.get_item(iid).get_data()
            except Exception:
                continue
            if not isinstance(data, dict) or data.get(field) is None:
                continue
            seen = True
            problems = recording_problems(data[field])
            if problems:
                bad.append((iid, problems))
        if not seen:
            notes.append(f"web_replay '{s.get('name')}': no item has a recording in '{field}'")
        for iid, problems in bad[:limit]:
            notes.append(f"web_replay '{s.get('name')}', item {iid}: " + "; ".join(problems))
        if len(bad) > limit:
            notes.append(f"web_replay '{s.get('name')}': {len(bad) - limit} more item(s) that will not replay")
    for note in notes:
        logger.warning(note)
    return notes
