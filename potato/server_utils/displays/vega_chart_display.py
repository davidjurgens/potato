"""
Vega-Lite and Vega charts (display ``type: vega_chart``).

The item holds a chart specification, as a JSON object or JSON text: Vega-Lite
(https://vega.github.io/vega-lite/), or full Vega. The display draws it so
that annotators can judge it with the ordinary schemes: whether a generated
chart answers its question, what is wrong with it, how readable it is. Text-to-
visualisation benchmarks (nvBench, VisEval) produce exactly these
specifications.

A specification is code: Vega evaluates its expressions, and Vega's expression
language has had cross-site scripting advisories. So the chart is drawn in a
frame of its own, ``/vega_chart/frame``, that

* is sandboxed to ``allow-scripts`` only, so it runs with an opaque origin
  and cannot read the page, its cookies or its storage;
* is served with a Content-Security-Policy that allows scripts from this
  server only and no network connections at all, so a specification cannot
  fetch or send anything;
* takes its specification from the page by ``postMessage``, and the page
  accepts messages back only from that frame's window.

Data must be inside the specification (``data.values``). A specification that
loads data from a URL is drawn without it and the display says so.

Vega 6.4.3 and Vega-Lite 6.5.0 (BSD-3-Clause) are vendored under
``static/vendor/`` and load inside the frame only.
"""

from __future__ import annotations

import html
import json
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseDisplay

VEGA_DIR = "vendor/vega-6.4.3"
VEGA_LITE_DIR = "vendor/vega-lite-6.5.0"
#: Specifications above this size are not drawn (a chart with this much
#: inline data is a table, and the page sends it to the frame whole).
MAX_SPEC_BYTES = 2_000_000
TEXT_KEYS = ("chart", "loading", "no_spec", "not_json", "too_large", "failed", "url_data", "spec",
             "warnings")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("vc_" + k) for k in TEXT_KEYS}


def parse_spec(raw: Any) -> Tuple[Optional[dict], Optional[str]]:
    """``(spec, None)`` or ``(None, reason)``; the reason is a text key."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, "no_spec"
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_SPEC_BYTES:
            return None, "too_large"
        try:
            raw = json.loads(raw)
        except ValueError:
            return None, "not_json"
    if not isinstance(raw, dict):
        return None, "not_json"
    if len(json.dumps(raw).encode("utf-8")) > MAX_SPEC_BYTES:
        return None, "too_large"
    return raw, None


def spec_kind(spec: dict) -> str:
    """``vega-lite`` or ``vega``: from ``$schema`` when it says, else from the
    shape (only full Vega has top-level ``marks`` without ``mark``)."""
    schema = str(spec.get("$schema") or "")
    if "/vega-lite/" in schema:
        return "vega-lite"
    if "/vega/" in schema:
        return "vega"
    if "marks" in spec and "mark" not in spec and "layer" not in spec:
        return "vega"
    return "vega-lite"


def url_data_sources(spec: Any, limit: int = 5) -> List[str]:
    """Every ``url`` a ``data`` entry names, anywhere in the specification."""
    found: List[str] = []

    def walk(node):
        if len(found) >= limit:
            return
        if isinstance(node, dict):
            data = node.get("data")
            for d in data if isinstance(data, list) else [data]:
                if isinstance(d, dict) and isinstance(d.get("url"), str):
                    found.append(d["url"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(spec)
    return found[:limit]


class VegaChartDisplay(BaseDisplay):
    """A Vega-Lite or Vega chart, drawn in a sandboxed frame."""

    name = "vega_chart"
    required_fields = ["key"]
    optional_fields = {
        "height": 360,
        "max_height": 900,
        "show_spec": True,
        "renderer": "svg",
    }
    description = "Vega-Lite or Vega chart specification, drawn in a sandboxed frame"
    supports_span_target = False

    def validate_config(self, field_config: Dict[str, Any]) -> List[str]:
        errors = super().validate_config(field_config)
        options = self.get_display_options(field_config)
        key = field_config.get("key", "?")
        for opt, lo, hi in (("height", 80, 4000), ("max_height", 80, 8000)):
            v = options.get(opt)
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                errors.append(f"vega_chart '{key}': {opt} must be a whole number of pixels "
                              f"from {lo} to {hi}")
        if options.get("renderer") not in ("svg", "canvas"):
            errors.append(f"vega_chart '{key}': renderer must be svg or canvas")
        if not isinstance(options.get("show_spec"), bool):
            errors.append(f"vega_chart '{key}': show_spec must be true or false")
        return errors

    def render(self, field_config: Dict[str, Any], data: Any) -> str:
        texts = _texts()
        t = {k: html.escape(v) for k, v in texts.items()}
        spec, problem = parse_spec(data)
        if spec is None:
            message = texts.get(problem) or texts["not_json"]
            return f'<div class="vega-chart-display vc-empty" role="note">{html.escape(message)}</div>'
        options = self.get_display_options(field_config)
        height = int(options.get("height") or 360)
        cfg = {
            "kind": spec_kind(spec),
            "renderer": options.get("renderer") if options.get("renderer") in ("svg", "canvas") else "svg",
            "maxHeight": int(options.get("max_height") or 900),
            "texts": texts,
        }
        urls = url_data_sources(spec)
        pretty = json.dumps(spec, indent=2, ensure_ascii=False)
        spec_block = ""
        if options.get("show_spec", True) is not False:
            spec_block = (f'<details class="vc-spec"><summary>{t["spec"]}</summary>'
                          f'<pre><code>{html.escape(pretty)}</code></pre></details>')
        note = ""
        if urls:
            note = (f'<p class="vc-note" role="note">{t["url_data"]} '
                    f'<code>{html.escape(", ".join(urls))}</code></p>')
        # The specification travels as an escaped attribute: data, never markup.
        payload = html.escape(json.dumps(spec, ensure_ascii=False), quote=True)
        return f"""
        <div class="vega-chart-display" data-vc-config="{html.escape(json.dumps(cfg), quote=True)}"
             data-vc-spec="{payload}">
            <iframe class="vc-frame" title="{t['chart']}" sandbox="allow-scripts"
                    referrerpolicy="no-referrer" style="height: {height}px"
                    data-src="/vega_chart/frame"></iframe>
            <p class="vc-status" role="status" aria-live="polite">{t['loading']}</p>
            {note}
            {spec_block}
        </div>
        """

    def get_css_classes(self, field_config: Dict[str, Any]) -> List[str]:
        classes = super().get_css_classes(field_config)
        classes.append("vega-chart-container")
        return classes


# ------------------------------------------------------------------ the frame

def frame_csp() -> str:
    """Scripts from this server only (the two libraries and the bridge) plus
    ``unsafe-eval``, which Vega needs to compile expressions; no connections,
    so a specification cannot load or send data; images only as data and
    blob URLs (the canvas renderer and SVG patterns). The policy also
    sandboxes the page, so it runs with an opaque origin however it is loaded,
    not only inside the display's sandboxed iframe."""
    return "; ".join([
        "sandbox allow-scripts",
        "default-src 'none'",
        "script-src 'self' 'unsafe-eval'",
        "style-src 'self' 'unsafe-inline'",
        "img-src data: blob:",
        "font-src 'none'",
        "connect-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'self'",
    ])


def frame_html(static_url) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<link rel="stylesheet" href="{html.escape(static_url('vega-chart-frame.css'))}?v=1">
<title>Chart</title></head>
<body><div id="vc-chart"></div><p id="vc-message" role="status"></p>
<script src="{html.escape(static_url(VEGA_DIR + '/vega.min.js'))}"></script>
<script src="{html.escape(static_url(VEGA_LITE_DIR + '/vega-lite.min.js'))}"></script>
<script src="{html.escape(static_url('vega-chart-frame.js'))}?v=1"></script>
</body></html>
"""


def chart_frame():
    """GET /vega_chart/frame: the drawing page, for a signed-in user. It
    holds no item data (the page posts the specification to it)."""
    from flask import make_response, session, url_for
    if not session.get("username"):
        return make_response("Not signed in", 401)
    response = make_response(frame_html(lambda f: url_for("static", filename=f)))
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    response.headers["Content-Security-Policy"] = frame_csp()
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-cache"
    return response
