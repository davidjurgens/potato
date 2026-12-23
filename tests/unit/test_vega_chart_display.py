"""vega_chart display: a Vega-Lite or Vega specification drawn in a frame that
is sandboxed to scripts only and allowed no network connections."""

import hashlib
import html
import json
import re
from pathlib import Path

import pytest

from potato.server_utils.displays.registry import display_registry
from potato.server_utils.displays.vega_chart_display import (VegaChartDisplay, frame_csp, frame_html,
                                                             parse_spec, spec_kind, url_data_sources)

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "potato" / "static" / "vendor"
#: SHA-256 of the vendored builds, equal to the files in the npm tarballs
#: (vega 6.4.3 build/vega.min.js, vega-lite 6.5.0 build/vega-lite.min.js;
#: registry integrity checked when they were added, 2026-12-23).
PINNED = {
    "vega-6.4.3/vega.min.js": "6169dcfaa45a2083ab6021de79a8846d91ce76757e79745407f822ac8c61ddfe",
    "vega-lite-6.5.0/vega-lite.min.js": "83e215e84e308ee8688fa6503ba0f1cf8a3c05c0d61df2841a0b92bf86809e00",
}
VL = {"$schema": "https://vega.github.io/schema/vega-lite/v6.json", "data": {"values": [{"a": 1}]},
      "mark": "bar", "encoding": {"y": {"field": "a", "type": "quantitative"}}}


def render(data, **options):
    return VegaChartDisplay().render({"key": "chart", "type": "vega_chart", "display_options": options}, data)


def attr(markup, name):
    return json.loads(html.unescape(re.search(name + r'="([^"]*)"', markup).group(1)))


@pytest.mark.parametrize("path,sha", sorted(PINNED.items()))
def test_vendored_builds_are_the_pinned_files_with_their_licence(path, sha):
    f = VENDOR / path
    assert hashlib.sha256(f.read_bytes()).hexdigest() == sha
    assert "University of Washington Interactive Data Lab" in (f.parent / "LICENSE").read_text()


def test_is_registered_as_a_display():
    assert "vega_chart" in display_registry.get_supported_types()


def test_the_spec_reaches_the_page_as_data_and_the_frame_is_sandboxed():
    markup = render(VL)
    assert 'sandbox="allow-scripts"' in markup
    assert "allow-same-origin" not in markup
    assert attr(markup, "data-vc-spec") == VL
    cfg = attr(markup, "data-vc-config")
    assert cfg["kind"] == "vega-lite" and cfg["renderer"] == "svg" and cfg["maxHeight"] == 900
    assert '<details class="vc-spec">' in markup


def test_markup_in_a_spec_stays_text():
    spec = dict(VL, title='"><img src=x onerror=alert(1)><script>alert(2)</script>')
    markup = render(spec)
    assert "<img" not in markup and "<script>" not in markup
    assert attr(markup, "data-vc-spec")["title"] == spec["title"]


def test_json_text_is_accepted_and_bad_input_says_why():
    assert attr(render(json.dumps(VL)), "data-vc-spec") == VL
    assert "no chart specification" in render(None)
    assert "<iframe" not in render("{not json")
    assert "<iframe" not in render([1, 2])


def test_options_reach_the_frame():
    markup = render(VL, height=200, show_spec=False, renderer="canvas")
    assert 'style="height: 200px"' in markup
    assert "vc-spec" not in markup.replace("data-vc-spec", "")
    assert attr(markup, "data-vc-config")["renderer"] == "canvas"


@pytest.mark.parametrize("opts,message", [
    ({"height": 10}, "height must be a whole number of pixels from 80 to 4000"),
    ({"max_height": "big"}, "max_height must be a whole number"),
    ({"renderer": "webgl"}, "renderer must be svg or canvas"),
    ({"show_spec": "yes"}, "show_spec must be true or false"),
])
def test_bad_options_are_named(opts, message):
    errors = VegaChartDisplay().validate_config({"key": "c", "type": "vega_chart", "display_options": opts})
    assert any(message in e for e in errors), errors


def test_kind_follows_the_schema_then_the_shape():
    assert spec_kind(VL) == "vega-lite"
    assert spec_kind({"$schema": "https://vega.github.io/schema/vega/v6.json", "marks": []}) == "vega"
    assert spec_kind({"marks": [], "data": []}) == "vega"
    assert spec_kind({"layer": [], "marks": []}) == "vega-lite"


def test_url_data_is_found_anywhere_and_named_on_the_page():
    spec = {"layer": [{"data": {"url": "a.csv"}, "mark": "bar"}], "data": [{"name": "t", "url": "https://x/b.json"}]}
    assert sorted(url_data_sources(spec)) == ["a.csv", "https://x/b.json"]
    markup = render(dict(VL, data={"url": "data/regional_sales.csv"}))
    assert 'class="vc-note"' in markup and "data/regional_sales.csv" in markup


def test_an_oversized_spec_is_refused():
    big = dict(VL, data={"values": [{"a": "x" * 1000}] * 2100})
    spec, problem = parse_spec(big)
    assert spec is None and problem == "too_large"
    assert "<iframe" not in render(big)


def test_the_frame_policy_allows_no_connections_and_no_other_hosts():
    policy = dict(p.split(" ", 1) for p in frame_csp().split("; "))
    # Opaque however the route is loaded, not only in the sandboxed iframe.
    assert policy["sandbox"] == "allow-scripts"
    assert policy["connect-src"] == "'none'"
    assert policy["default-src"] == "'none'"
    assert policy["script-src"] == "'self' 'unsafe-eval'"
    assert "https:" not in frame_csp() and "*" not in frame_csp()
    page = frame_html(lambda f: "/static/" + f)
    assert "/static/vendor/vega-6.4.3/vega.min.js" in page
    assert "/static/vendor/vega-lite-6.5.0/vega-lite.min.js" in page


def test_the_frame_route_sends_its_policy():
    from flask import Flask
    from potato.server_utils.displays.vega_chart_display import chart_frame
    app = Flask(__name__, static_folder=str(REPO / "potato" / "static"))
    app.secret_key = "test"
    app.add_url_rule("/vega_chart/frame", "vega_chart_frame", chart_frame)
    client = app.test_client()
    assert client.get("/vega_chart/frame").status_code == 401
    with client.session_transaction() as sess:
        sess["username"] = "someone"
    resp = client.get("/vega_chart/frame")
    assert resp.status_code == 200
    assert resp.headers["Content-Security-Policy"] == frame_csp()
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert b"vega-chart-frame.js" in resp.data
