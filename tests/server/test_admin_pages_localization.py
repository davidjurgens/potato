"""
Six admin pages render their visible text from ``ui_lang``.

admin.html, admin/publish.html, admin/labeling_engine.html, admin/iaa.html,
collab_admin.html and admin/review_board.html showed English under every
``ui_language``. The server here gives every catalog key a marker value
(through the inline ``ui_language`` dict form) and fetches each page. Once the
markers are removed, the visible markup may hold only names that are never
translated (services, licenses, formats, metrics) and this test's own data.

Script-built text is covered by the ``const T = {...}`` tables, which must
hold markers too; admin.html's script reads ``window.UI_LANG``.
"""

import json
import re
from html.parser import HTMLParser

import pytest
import requests

from potato.server_utils.i18n import UI_LANG_DEFAULTS
from potato.server_utils.schemas.registry import schema_registry
from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

ADMIN_KEY = "l10n-pages-admin-key"
MARK = re.compile(r"⟦[a-z0-9_]+⟧(?:`\$\{0\}`)?")

# Words that stay as they are in every language, plus this test's data.
NEVER_TRANSLATED = {
    # services, platforms, products
    "Potato", "GitHub", "HuggingFace", "Hugging", "Face", "Zenodo", "Prolific",
    "MTurk", "Amazon", "Langfuse",
    # licenses and formats
    "CC", "BY", "SA", "MIT", "Apache", "ODC", "JSONL", "CSV", "Parquet", "JSON",
    # methods, metrics and their symbols
    "MACE", "BWS", "Bradley", "Terry", "Plackett", "Luce", "Krippendorff",
    "Cohen", "Fleiss", "Jaccard", "ECE", "Brier", "IoU", "ICC", "MAE", "RMSE",
    "DOI", "API", "LLM",
    # this test's config and data
    "zqtask", "zqschema", "zqpos", "zqneg", "zqtext", "zqadmin",
}
# annotation_type names are config identifiers ("radio", "multiselect").
NEVER_TRANSLATED |= set(schema_registry.get_supported_types())
WORD = re.compile(r"[A-Za-z]{3,}")
IDENT = re.compile(r"\b\w+(?:[._]\w+)+\b")


def _marker_catalog():
    """Every key -> a marker that keeps the key's {tokens}."""
    out = {}
    for key, english in UI_LANG_DEFAULTS.items():
        if key in ("html_lang", "html_dir"):
            continue
        tokens = re.findall(r"\{\w+\}", str(english))
        # The backtick and ${0} would break out of a JS template literal if a
        # value reached a <script> without tojson.
        out[key] = " ".join([f"⟦{key}⟧`${{0}}`"] + tokens)
    out["html_lang"] = "xx"
    out["html_dir"] = "ltr"
    return out


class _Visible(HTMLParser):
    """Text nodes and user-facing attributes outside <script>, <style> and
    <code> (config snippets and identifiers are never translated)."""

    ATTRS = {"title", "placeholder", "aria-label", "alt"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "code"):
            self.skip += 1
        for name, value in attrs:
            if name in self.ATTRS and value:
                self.chunks.append(value)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "code"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.chunks.append(data)


def _stray_text(page):
    """Visible chunks that still hold English once markers are removed."""
    parser = _Visible()
    parser.feed(page)
    stray = []
    for chunk in parser.chunks:
        rest = MARK.sub(" ", chunk)
        rest = IDENT.sub(" ", rest)  # config keys and code names
        if any(w not in NEVER_TRANSLATED for w in WORD.findall(rest)):
            stray.append(" ".join(chunk.split())[:160])
    return stray


def _script_tables(page):
    """String values of `const T = {...}` tables (per-key tojson output)."""
    values = []
    for body in re.findall(r"const T = \{(.*?)\n\s*\};", page, re.S):
        values += re.findall(r':\s*("(?:[^"\\]|\\.)*")', body)
    return values


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("admin_pages_l10n")
    data_file = create_test_data_file(test_dir, [
        {"id": f"cs{i:02d}", "text": "zqtext"} for i in range(1, 5)
    ])
    config_file = create_test_config(
        test_dir,
        annotation_schemes=[{
            "name": "zqschema",
            "annotation_type": "radio",
            "labels": ["zqpos", "zqneg"],
            "description": "zqschema",
        }],
        data_files=[data_file],
        annotation_task_name="zqtask",
        admin_api_key=ADMIN_KEY,
        additional_config={
            "ui_language": _marker_catalog(),
            "item_properties": {"id_key": "id", "text_key": "text"},
            "review_workflow": {"enabled": True, "reviewers": ["zqadmin"]},
            "collab": {"enabled": True, "who_can_create": "any"},
        },
    )
    srv = FlaskTestServer(port=9187, config_file=config_file)
    if not srv.start():
        pytest.fail("Failed to start Flask test server")
    yield srv
    srv.stop()


@pytest.fixture(scope="module")
def admin(server):
    s = requests.Session()
    s.headers["X-API-Key"] = ADMIN_KEY
    s.post(f"{server.base_url}/register",
           data={"email": "zqadmin", "pass": "x", "action": "signup"})
    s.post(f"{server.base_url}/auth",
           data={"email": "zqadmin", "pass": "x", "action": "login"})
    return s


PAGES = [
    "/admin",
    "/admin/publish",
    "/admin/labeling-engine",
    "/admin/iaa",
    "/collab/admin",
    "/admin/review",
]


@pytest.mark.parametrize("path", PAGES)
def test_visible_text_comes_from_the_catalog(server, admin, path):
    r = admin.get(f"{server.base_url}{path}", headers={"Accept": "text/html"})
    # Without a labeling engine configured, its page is the "engine off"
    # explanation, served with a 404.
    expected = 404 if path == "/admin/labeling-engine" else 200
    assert r.status_code == expected, f"{path}: {r.status_code} {r.text[:200]}"
    assert 'lang="xx"' in r.text, f"{path} does not take html_lang from ui_lang"
    stray = _stray_text(r.text)
    assert stray == [], f"{path} has text outside the catalog: {stray}"


@pytest.mark.parametrize("path", PAGES)
def test_script_tables_hold_catalog_values(server, admin, path):
    page = admin.get(f"{server.base_url}{path}", headers={"Accept": "text/html"}).text
    for raw in _script_tables(page):
        value = json.loads(raw)
        assert MARK.search(value), f"{path}: script string {value!r} is not from the catalog"


def test_admin_dashboard_script_reads_window_ui_lang(server, admin):
    """admin.html's script falls back to English only for a missing key."""
    page = admin.get(f"{server.base_url}/admin", headers={"Accept": "text/html"}).text
    assert "window.UI_LANG = " in page
    used = set(re.findall(r"\bL\.([a-z][a-z0-9_]+)\s*\|\|", page))
    assert used, "admin.html no longer reads L.key || fallback"
    assert used <= set(UI_LANG_DEFAULTS), sorted(used - set(UI_LANG_DEFAULTS))


@pytest.mark.parametrize("path", PAGES)
def test_catalog_text_enters_scripts_only_as_json(server, admin, path):
    """tojson writes the marker's bracket as \\u27e6, so a literal one inside a
    <script> is a catalog value printed without tojson. In a JS template
    literal that lets a backtick or ${...} in a translation run as code."""
    page = admin.get(f"{server.base_url}{path}", headers={"Accept": "text/html"}).text
    for body in re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", page, re.S):
        raw = re.findall(r".{0,60}⟦[a-z0-9_]+⟧.{0,20}", body)
        assert raw == [], f"{path}: catalog text in a script without tojson: {raw[:3]}"
