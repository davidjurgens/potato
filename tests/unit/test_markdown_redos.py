"""Codebook markdown and the HTML sanitizer take text from any signed-in user
(POST /codebook/render, PUT /codebook/blocks), and CPython's re holds the GIL
for a whole match. Three patterns backtracked polynomially (CodeQL
py/polynomial-redos): a 2 KB heading line took 10 s, 50 KB of "![" 11 s, and
an unclosed 50 KB tag 17 s. Each input below is far past those sizes; the
limit is generous so a slow CI machine doesn't flake."""

import re
import time

import pytest

from potato.codebook import markdown as md
from potato.server_utils.html_sanitizer import sanitize_html

LIMIT_S = 3.0


@pytest.mark.parametrize("label,render,text", [
    ("heading", md.render_markdown, "# a" + " " * 20000 + "b"),
    ("image", md.render_markdown, "![" * 50000),
    ("link", md.render_markdown, "[" * 50000),
    # Full-size bodies just under the cap; every start finds a "(" but no ")".
    ("link starts", md.render_markdown, "[a](" * (md.MAX_MARKDOWN_CHARS // 4)),
    ("image starts", md.render_markdown, "![a](" * (md.MAX_MARKDOWN_CHARS // 5)),
    ("unclosed tag", sanitize_html, "<0" + "00" * 50000),
    # Many unclosed tags: linear only because the scan stops at the last ">"
    # (93 s without that bound).
    ("many unclosed tags", sanitize_html, "<a " * 50000),
    ("many unclosed tags, one close", sanitize_html, "<a " * 50000 + ">"),
])
def test_adversarial_input_renders_quickly(label, render, text):
    start = time.monotonic()
    render(text)
    assert time.monotonic() - start < LIMIT_S, label


@pytest.mark.parametrize("line", [
    "# Title", "## Title ##", "### a # b ###", "# abc#", "#   ", "# ###",
    "#\tTabbed  ", "####### seven", "#nospace", "  # indented",
])
def test_heading_matches_the_old_pattern(line):
    old = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$").match(line)
    new = md._HEADING_RE.match(line)
    assert bool(old) == bool(new)
    if old:
        assert (old.group(1), old.group(2).strip()) == (new.group(1), md._heading_text(new))


def test_rendering_is_unchanged_for_ordinary_text():
    html = md.render_markdown("## Title ##\n\n[a](http://x) ![i](/y.png)\n")
    assert "<h2>Title</h2>" in html
    assert '<a href="http://x"' in html and '<img src="/y.png" alt="i">' in html
    assert str(sanitize_html("<b>ok</b> <script>x</script> <0000")) == \
        "<b>ok</b> &lt;script&gt;x&lt;/script&gt; &lt;0000"


def test_markdown_over_the_cap_is_shown_as_text_not_parsed():
    """Even bounded, bracket runs cost about 4 microseconds a character, so
    an unbounded body still held a worker for seconds (potato-skill: 2 MB of
    "[" took 8.4 s). Over the cap, the text is escaped, not parsed."""
    big = "[a](" * (md.MAX_MARKDOWN_CHARS // 4 + 1)
    start = time.monotonic()
    html = md.render_markdown(big + "<script>x</script>")
    assert time.monotonic() - start < LIMIT_S
    assert html.startswith("<pre>") and "&lt;script&gt;" in html


def test_a_long_signed_url_still_renders_as_an_image():
    url = "/media/a.png?sig=" + "x" * 2100
    assert '<img src="' + url in md.render_markdown(f"![fig]({url})")


def test_a_long_signed_url_on_another_site_is_a_whole_link():
    url = "https://example.org/a.png?sig=" + "x" * 2100
    assert '<a href="' + url + '"' in md.render_markdown(f"![fig]({url})")
