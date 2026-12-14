"""
The admin login page renders every string from ``ui_lang``.

Commit 580630cd replaced the localized key hint with three English sentences
(one per key source) and left the description line, the page title and the
key form's script messages in English, so ``ui_language: es`` showed a
Spanish heading over English instructions. These tests render the real
template.
"""

import html
import json
import os
import re
from html.parser import HTMLParser

import pytest
from flask import Flask, render_template

from potato.server_utils.i18n import (
    UI_LANG_DEFAULTS,
    available_language_codes,
    resolve_ui_language,
)

NAMES = {
    "config": "admin_api_key",
    "env": "POTATO_ADMIN_API_KEY",
    "file": "admin_api_key.txt",
}
HINT_KEY = {
    "config": "admin_login_help_config",
    "env": "admin_login_help_env",
    "file": "admin_login_help",
}
SCRIPT_KEYS = {
    "verifying": "admin_login_verifying",
    "wrongKey": "admin_login_err_wrong_key",
    "throttled": "admin_login_err_throttled",
    "server": "admin_login_err_server",
    "http": "admin_login_err_http",
    "network": "admin_login_err_network",
}


@pytest.fixture(scope="module")
def app():
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.normpath(os.path.join(here, "..", "..", "potato"))
    return Flask(
        "admin_login_test",
        template_folder=os.path.join(root, "templates"),
        static_folder=os.path.join(root, "static"),
    )


def _render(app, ui_lang, key_source):
    with app.test_request_context("/admin"):
        return render_template(
            "admin_login.html", title="Task", key_source=key_source, ui_lang=ui_lang
        )


class _TextNodes(HTMLParser):
    """Visible text nodes, outside <script>, <style> and <title>."""

    def __init__(self):
        super().__init__()
        self.skip = 0
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "title"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "title"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.nodes.append(data.strip())


def _script_messages(page):
    m = re.search(r"const MSG = (\{.*?\});", page, re.S)
    assert m, "the key form's message table is missing"
    # The values are tojson output; the keys are bare identifiers.
    return json.loads(re.sub(r"(\w+):", r'"\1":', m.group(1)))


@pytest.mark.parametrize("key_source", ["config", "env", "file"])
def test_no_visible_text_bypasses_the_catalog(app, key_source):
    """Give every key a marker value; any text node that is not a marker
    (or the <code> name the template fills in) is hard-coded."""
    ui_lang = {k: f"<{k}>" for k in UI_LANG_DEFAULTS}
    ui_lang.update(html_lang="xx", html_dir="ltr")
    for key in HINT_KEY.values():
        ui_lang[key] = f"<{key}> {{name}}"
    page = _render(app, ui_lang, key_source)

    parser = _TextNodes()
    parser.feed(page)
    stray = [
        n for n in parser.nodes
        if not re.fullmatch(r"<[a-z_]+>", n) and n != NAMES[key_source]
    ]
    assert stray == [], f"hard-coded text on the admin login page: {stray}"

    msgs = _script_messages(page)
    assert msgs == {js: f"<{key}>" for js, key in SCRIPT_KEYS.items()}
    assert f"<title>Task - &lt;admin_login_title&gt;</title>" in page


@pytest.mark.parametrize("code", sorted(available_language_codes()))
@pytest.mark.parametrize("key_source", ["config", "env", "file"])
def test_bundled_catalogs_render_the_hint_with_its_code_name(app, code, key_source):
    ui_lang = resolve_ui_language(code, UI_LANG_DEFAULTS)
    page = _render(app, ui_lang, key_source)

    hint = re.search(r'<p id="apiKeyHint"[^>]*>(.*?)</p>', page, re.S).group(1)
    assert f'<code dir="ltr">{NAMES[key_source]}</code>' in hint
    assert "{name}" not in hint
    # The rest of the hint is the catalog's sentence, not the English one.
    before, after = ui_lang[HINT_KEY[key_source]].split("{name}")
    assert html.unescape(hint).strip() == (
        f'{before}<code dir="ltr">{NAMES[key_source]}</code>{after}'.strip()
    )
    assert ui_lang["admin_login_description"] in html.unescape(page)
    if code != "en":
        english = UI_LANG_DEFAULTS[HINT_KEY[key_source]].split("{name}")[0].strip()
        assert english not in page


def test_override_markup_is_escaped(app):
    """An inline ui_language override is text, not HTML."""
    ui_lang = dict(UI_LANG_DEFAULTS)
    ui_lang["admin_login_help"] = '<img src=x onerror=alert(1)> in {name}'
    page = _render(app, ui_lang, "file")
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt; in " in page
    assert '<code dir="ltr">admin_api_key.txt</code>' in page


def test_override_without_placeholder_still_renders(app):
    """A pre-existing override of admin_login_help has no {name}."""
    ui_lang = dict(UI_LANG_DEFAULTS)
    ui_lang["admin_login_help"] = "Ask the study owner for the key."
    page = _render(app, ui_lang, "file")
    assert "Ask the study owner for the key." in page


def test_script_messages_are_valid_js_strings_in_every_catalog(app):
    for code in available_language_codes():
        msgs = _script_messages(
            _render(app, resolve_ui_language(code, UI_LANG_DEFAULTS), "file")
        )
        assert all(isinstance(v, str) and v for v in msgs.values()), code
        assert "{status}" in msgs["http"], code


def test_hint_and_error_align_to_the_reading_start(app):
    """Under an RTL catalog the hint and the error box sat on the left edge
    of the card (``text-align: left``). The page's own CSS uses logical
    alignment so ``dir="rtl"`` moves them."""
    page = _render(app, resolve_ui_language("ar", UI_LANG_DEFAULTS), "file")
    assert 'dir="rtl"' in page
    style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)
    assert not re.search(r"text-align:\s*(left|right)", style)
