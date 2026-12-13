"""
Markdown images did not render in a codebook definition.

Audit 27 (d). `![street](/media/street1.png)` came out as a literal `!`
followed by a link reading "street". There was no image rule at all: the link
pattern matched the `[street](/media/street1.png)` tail of the image syntax and
left the bang behind as text.

Bold, italic, inline code, bullet lists and links all rendered, which is what
made it look like a path problem rather than a missing rule -- and the same
`/media/` path works everywhere else on the page.

`img` and its `src`/`alt` are already in the sanitizer's allowlist, so nothing
else had to move.
"""

import pytest

from potato.codebook.markdown import render_markdown


class TestImagesInDefinitions:

    def test_an_image_renders_as_an_image(self):
        html = render_markdown("![street](/media/street1.png)")
        assert '<img src="/media/street1.png"' in html, html
        assert 'alt="street"' in html, html
        assert "!" not in html, html

    def test_an_image_inline_with_text(self):
        html = render_markdown("See ![x](/media/a.png) for the layout.")
        assert '<img src="/media/a.png"' in html, html
        assert "See " in html and "for the layout." in html, html

    def test_an_empty_alt_is_allowed(self):
        """A decorative screenshot has no useful alt text, and `![](...)` is
        how markdown says so."""
        html = render_markdown("![](/media/a.png)")
        assert '<img src="/media/a.png"' in html, html

    @pytest.mark.parametrize("url", ["https://example.com/a.png",
                                     "http://example.com/a.png",
                                     "//example.com/a.png",
                                     "/\\example.com/a.png"])
    def test_an_image_from_another_site_is_a_link_not_a_fetch(self, url):
        """Every reader's browser would fetch it, telling that site who read
        the codebook and when; anyone who may edit the codebook can add one.
        It stays reachable as a link."""
        html = render_markdown(f"![chart]({url})")
        assert "<img" not in html, html
        assert "<a href=" in html and ">chart</a>" in html, html

    def test_an_unlabelled_remote_image_still_has_link_text(self):
        html = render_markdown("![](https://example.com/a.png)")
        assert "<img" not in html and ">image</a>" in html, html

    def test_a_link_to_an_image_is_still_a_link(self):
        """The control. Without the `!` it must not become an image."""
        html = render_markdown("[a link](/media/a.png)")
        assert "<a href=" in html, html
        assert "<img" not in html, html

    def test_an_unsafe_target_is_refused_the_same_way_a_link_is(self):
        """Images and links share one URL check so they cannot drift: an
        image pointing at `javascript:` has to be refused on the same terms."""
        html = render_markdown("![bad](javascript:alert(1))")
        assert "<img" not in html, html
        assert "javascript:" not in html, html

    def test_the_other_inline_rules_still_work(self):
        """Images are substituted before links, so the ordering change had to
        leave everything else alone."""
        html = render_markdown(
            "**bold** and *italic* and `code` and [link](/a).")
        assert "<strong>bold</strong>" in html, html
        assert "<em>italic</em>" in html, html
        assert "<code>code</code>" in html, html
        assert '<a href="/a"' in html, html



class TestEmphasisLeavesTagsAlone:
    """The italic rule paired the underscores of two links' target="_blank"
    and cut both tags apart; it did the same to `snake_case` in a code span
    and to a URL with underscores."""

    def test_two_links_on_one_line(self):
        html = render_markdown("[a](http://x) and [b](http://y)")
        assert html.count('target="_blank"') == 2 and "<em>" not in html, html
        assert ">a</a>" in html and ">b</a>" in html, html

    def test_a_link_beside_italic_text(self):
        html = render_markdown("[a](/x_y_z) and _it_")
        assert '<a href="/x_y_z"' in html and "<em>it</em>" in html, html

    def test_underscores_in_code_stay_literal(self):
        html = render_markdown("use `snake_case_name` here")
        assert "<code>snake_case_name</code>" in html, html

    def test_emphasis_inside_a_link_label_still_renders(self):
        html = render_markdown("[**bold** `c_d`](/a)")
        assert "<strong>bold</strong>" in html and "<code>c_d</code>" in html, html



class TestRawHtmlMediaStaysOnThisSite:
    """The markdown rule alone left raw HTML open: the sanitizer keeps
    <img src>, <video poster> and the media src attributes, so one line of
    HTML fetched from another site for every reader (potato-skill)."""

    @pytest.mark.parametrize("url", ["https://x.example/raw.png", "//x.example/a.png",
                                     "/\\x.example/a.png", " //x.example/a.png",
                                     "HTTPS://X.EXAMPLE/a.png"])
    def test_an_off_site_img_becomes_a_link(self, url):
        html = render_markdown(f'<img src="{url}" alt="fig">')
        assert "<img" not in html, html
        assert ">fig</a>" in html, html

    def test_an_on_site_img_stays(self):
        html = render_markdown('<img src="/media/a.png" alt="fig">')
        assert '<img src="/media/a.png"' in html, html

    def test_an_off_site_poster_is_dropped_and_a_local_src_kept(self):
        html = render_markdown('<video poster="https://x.example/v.png" src="/v.mp4" controls></video>')
        assert "x.example" not in html, html
        assert 'src="/v.mp4"' in html, html

    @pytest.mark.parametrize("markup", [
        '<video src="https://x.example/v.mp4"></video>',
        '<audio src="https://x.example/a.mp3"></audio>',
        '<video><source src="https://x.example/s.mp4" type="video/mp4"></video>',
        '<video><source srcset="/a.png 1x, https://x.example/b.png 2x"></video>',
        '<video><track src="//x.example/t.vtt" kind="captions"></video>',
    ])
    def test_off_site_media_sources_are_dropped(self, markup):
        assert "x.example" not in render_markdown(markup)

    def test_on_site_media_sources_stay(self):
        html = render_markdown('<audio src="/media/a.mp3" controls></audio>')
        assert 'src="/media/a.mp3"' in html, html
