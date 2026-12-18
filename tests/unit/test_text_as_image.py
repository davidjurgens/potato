"""Tests for ``text_as_image``: the item text rendered to a PNG.

The feature exists to stop an annotator from pasting an item into a chatbot.
That only holds if the words are absent from the whole page, not merely hidden,
so the leak tests below check the rendered HTML rather than the visible box.
"""

from pathlib import Path

import pytest

from potato.server_utils import text_to_image

REPO_ROOT = Path(__file__).resolve().parents[2]
FLASK_SERVER = REPO_ROOT / "potato" / "flask_server.py"

#: Nonsense tokens on purpose. Ordinary words such as "the" occur in the
#: template's own comments, so only a distinctive string proves a leak.
SECRET = "Zorbaxil qynthorp veldrammic Wuxlotte 88271."
SECRET_TOKENS = ["Zorbaxil", "qynthorp", "veldrammic", "Wuxlotte", "88271"]


def _render(app, **overrides):
    """Render the annotation template with the context the server supplies."""
    context = dict(
        username="user",
        annotation_task_name="Task",
        annotation_status="unlabeled",
        finished=0,
        total_count=1,
        instance_index=0,
        instance="",
        instance_plain_text="",
        instance_id="i1",
        instance_record={},
        is_annotation_page=True,
        can_go_back=True,
        frontend_assets={},
        annotation_schemes=[],
        ui_config={},
    )
    context.update(overrides)
    with app.test_request_context("/"):
        return app.jinja_env.get_template("base_template_v2.html").render(**context)


class TestSettings:
    def test_the_feature_is_off_unless_asked_for(self):
        assert text_to_image.settings({}) is None
        assert text_to_image.settings({"text_as_image": False}) is None
        assert text_to_image.settings({"text_as_image": {"enabled": False}}) is None

    def test_true_and_the_mapping_both_work(self):
        assert text_to_image.settings({"text_as_image": True}) == text_to_image.DEFAULTS
        assert text_to_image.settings(
            {"text_as_image": {"enabled": True, "font_size": 24, "max_width": 700}}
        ) == {"font_size": 24, "max_width": 700}

    @pytest.mark.parametrize("bad", [0, -5, "20", True, 2.5])
    def test_a_bad_size_falls_back_to_the_default(self, bad):
        resolved = text_to_image.settings({"text_as_image": {"font_size": bad}})
        assert resolved["font_size"] == text_to_image.DEFAULTS["font_size"]


class TestApplicability:
    def test_a_plain_text_project_gets_the_picture(self):
        assert text_to_image.applies(
            {"text_as_image": True}, [{"annotation_type": "radio"}]
        ) == text_to_image.DEFAULTS

    @pytest.mark.parametrize("scheme", [
        {"annotation_type": "video_annotation"},
        {"annotation_type": "audio_annotation"},
        {"annotation_type": "image_annotation"},
        {"annotation_type": "tiered_annotation", "media_type": "video"},
        # media_type defaults to audio and is read case-insensitively by the
        # schema, so both of these still drive a player.
        {"annotation_type": "tiered_annotation"},
        {"annotation_type": "tiered_annotation", "media_type": "Video"},
    ])
    def test_a_media_project_is_left_alone(self, scheme):
        """These displays own the page. The text box is a hidden fallback."""
        assert text_to_image.applies({"text_as_image": True}, [scheme]) is None

    def test_an_instance_display_project_is_left_alone(self):
        assert text_to_image.applies(
            {"text_as_image": True, "instance_display": {}},
            [{"annotation_type": "radio"}],
        ) is None

    def test_span_schemes_are_reported_so_the_validator_can_warn(self):
        assert text_to_image.span_schemes([
            {"annotation_type": "span"},
            {"annotation_type": "radio"},
            {"annotation_type": "extractive_qa"},
        ]) == ["extractive_qa", "span"]


class TestRendering:
    def test_the_markup_carries_a_png_and_none_of_the_words(self):
        markup = text_to_image.image_html(SECRET, text_to_image.DEFAULTS)
        assert markup.startswith('<img src="data:image/png;base64,')
        for token in SECRET_TOKENS:
            assert token not in markup

    @pytest.mark.parametrize("blank", ["", "   ", "<p></p>"])
    def test_empty_text_produces_no_image(self, blank):
        assert text_to_image.image_html(blank, text_to_image.DEFAULTS) == ""

    def test_paragraph_breaks_survive_but_html_does_not(self):
        plain = text_to_image.to_plain("<p>One &amp; two.</p><p>Three.</p>")
        assert plain == "One & two.\nThree."

    def test_a_word_wider_than_the_image_is_broken_not_clipped(self):
        from PIL import ImageFont

        font = ImageFont.load_default(size=36)
        width = 800
        lines = text_to_image._wrap("z" * 400, font, width)
        assert len(lines) > 1
        assert all(font.getlength(line) <= width for line in lines)
        assert "".join(lines) == "z" * 400

    def test_the_item_record_loses_every_field_that_holds_the_text(self):
        record = {"id": "7", "text": SECRET, "displayed_text": SECRET, "topic": "fauna"}
        assert text_to_image.without_text(record, "text") == {"id": "7", "topic": "fauna"}


class TestThePageCarriesNoText:
    def test_the_rendered_page_holds_the_image_and_not_the_words(self):
        """The server sets `instance_image` and blanks `instance` and
        `instance_plain_text` together. Rendered that way, no branch of the
        template can put the words back."""
        from potato.flask_server import create_app

        rendered = _render(
            create_app(),
            instance_image=text_to_image.image_html(SECRET, text_to_image.DEFAULTS),
        )
        assert 'src="data:image/png;base64,' in rendered
        for token in SECRET_TOKENS:
            assert token not in rendered

    def test_the_template_branch_is_inert_when_the_feature_is_off(self):
        from potato.flask_server import create_app

        rendered = _render(create_app(), instance=SECRET, instance_plain_text=SECRET)
        assert "data:image/png" not in rendered
        assert SECRET in rendered


class TestBothRenderPathsApplyIt:
    """Two functions put real item text into the annotation template.

    A change applied to one of them is a silent no-op on the other, so this
    holds both in place. See tests/unit/test_annotation_sidebar_gating.py for
    the same guard on the sidebar flags.
    """

    @pytest.mark.parametrize("function_name", [
        "render_page_with_annotations",
        "_training_page_context",
    ])
    def test_the_path_asks_text_to_image_whether_it_applies(self, function_name):
        source = FLASK_SERVER.read_text(encoding="utf-8")
        start = source.index("def " + function_name + "(")
        end = source.index("\ndef ", start + 1)
        body = source[start:end]
        assert "text_to_image.applies(" in body, (
            function_name + " renders real item text but never consults "
            "text_to_image.applies(), so text_as_image does nothing there"
        )
        assert "text_to_image.image_html(" in body


class TestValidation:
    @pytest.mark.parametrize("value", ["yes", 3, [1, 2]])
    def test_a_wrong_shape_is_rejected(self, value):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError):
            validate_text_as_image_config({"text_as_image": value})

    @pytest.mark.parametrize("block", [
        {"font_size": 0},
        {"max_width": -1},
        {"font_size": "big"},
        {"enabled": "true"},
    ])
    def test_a_wrong_option_is_rejected(self, block):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError):
            validate_text_as_image_config({"text_as_image": block})

    def test_a_good_config_passes(self):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({})
        validate_text_as_image_config({"text_as_image": False})
        validate_text_as_image_config({
            "text_as_image": {"enabled": True, "font_size": 20, "max_width": 800},
            "annotation_schemes": [{"annotation_type": "radio"}],
        })

class TestSpanSchemesAreRefused:
    """A span scheme plus text_as_image must not start.

    The failure is silent otherwise: the annotator sees a picture, selects
    nothing, and the study collects empty spans. It looks like it worked. The
    same reasoning is written out in validate_live_ingestion_assignment_compat.
    """

    @pytest.mark.parametrize("scheme_type", sorted(text_to_image.SPAN_SCHEME_TYPES))
    def test_every_span_scheme_is_refused(self, scheme_type):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError) as caught:
            validate_text_as_image_config({
                "text_as_image": True,
                "annotation_schemes": [{"annotation_type": scheme_type}],
            })
        assert scheme_type in str(caught.value)
        assert "text_as_image" in str(caught.value)

    def test_a_span_scheme_beside_a_safe_one_is_still_refused(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError):
            validate_text_as_image_config({
                "text_as_image": True,
                "annotation_schemes": [
                    {"annotation_type": "radio"},
                    {"annotation_type": "span"},
                ],
            })

    def test_a_span_scheme_is_fine_while_the_feature_is_off(self):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "annotation_schemes": [{"annotation_type": "span"}],
        })
        validate_text_as_image_config({
            "text_as_image": False,
            "annotation_schemes": [{"annotation_type": "span"}],
        })
        validate_text_as_image_config({
            "text_as_image": {"enabled": False},
            "annotation_schemes": [{"annotation_type": "span"}],
        })

    def test_the_refusal_runs_from_the_top_level_validator(self):
        """The check must be wired into validate_yaml_structure, not only
        callable on its own."""
        from potato.server_utils import config_module

        source = Path(config_module.__file__).read_text(encoding="utf-8")
        start = source.index("def validate_yaml_structure(")
        end = source.index("\ndef ", start + 1)
        assert "validate_text_as_image_config(config_data)" in source[start:end]


class TestPocketModeIsRefused:
    """Pocket Mode feeds its cards from /pocket/api/batch, which returns the
    text of every item in the batch, and the cards show it as words. The
    picture never reaches that surface."""

    def test_pocket_beside_the_feature_is_refused(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError) as caught:
            validate_text_as_image_config({
                "text_as_image": True,
                "pocket": {"enabled": True},
                "annotation_schemes": [{"annotation_type": "radio"}],
            })
        assert "pocket" in str(caught.value)

    @pytest.mark.parametrize("pocket", [{"enabled": False}, {}, None])
    def test_pocket_switched_off_is_fine(self, pocket):
        from potato.server_utils.config_module import validate_text_as_image_config

        config = {
            "text_as_image": True,
            "annotation_schemes": [{"annotation_type": "radio"}],
        }
        if pocket is not None:
            config["pocket"] = pocket
        validate_text_as_image_config(config)

    def test_pocket_is_fine_where_the_feature_is_inert(self):
        """A media project shows no picture, so Pocket hides nothing less."""
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "text_as_image": True,
            "pocket": {"enabled": True},
            "annotation_schemes": [{"annotation_type": "image_annotation"}],
        })


class TestRoomsIsRefused:
    """/rooms/api/disagreements and /rooms/api/<room_id>/state return the item
    text, and the room page shows it as words. The picture never reaches it."""

    def test_rooms_beside_the_feature_is_refused(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError) as caught:
            validate_text_as_image_config({
                "text_as_image": True,
                "rooms": {"enabled": True},
                "annotation_schemes": [{"annotation_type": "radio"}],
            })
        assert "rooms" in str(caught.value)

    @pytest.mark.parametrize("rooms", [{"enabled": False}, {}, None])
    def test_rooms_switched_off_is_fine(self, rooms):
        from potato.server_utils.config_module import validate_text_as_image_config

        config = {
            "text_as_image": True,
            "annotation_schemes": [{"annotation_type": "radio"}],
        }
        if rooms is not None:
            config["rooms"] = rooms
        validate_text_as_image_config(config)

    def test_rooms_is_fine_where_the_feature_is_inert(self):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "text_as_image": True,
            "rooms": {"enabled": True},
            "annotation_schemes": [{"annotation_type": "image_annotation"}],
        })


class TestMediaShowingTextIsRefused:
    """An audio or video scheme shows the item text in a box beside the player
    unless that text is the media path. The feature does not replace the box."""

    TIERED = {"annotation_type": "tiered_annotation", "name": "tiers",
              "media_type": "audio", "source_field": "audio_url"}
    AUDIO = {"annotation_type": "audio_annotation", "name": "sound",
             "source_field": "audio_url"}
    VIDEO = {"annotation_type": "video_annotation", "name": "clip",
             "source_field": "video_url"}

    def _validate(self, config):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config(config)

    @pytest.mark.parametrize("scheme", [TIERED, AUDIO, VIDEO])
    def test_text_beside_the_player_is_refused(self, scheme):
        from potato.server_utils.config_module import ConfigValidationError

        with pytest.raises(ConfigValidationError) as caught:
            self._validate({
                "text_as_image": True,
                "item_properties": {"text_key": "text"},
                "annotation_schemes": [scheme],
            })
        assert scheme["name"] in str(caught.value)

    def test_the_default_text_key_counts_as_text(self):
        from potato.server_utils.config_module import ConfigValidationError

        with pytest.raises(ConfigValidationError):
            self._validate({"text_as_image": True,
                            "annotation_schemes": [self.AUDIO]})

    def test_a_legacy_media_key_counts_as_the_media_field(self):
        from potato.server_utils.config_module import ConfigValidationError

        with pytest.raises(ConfigValidationError):
            self._validate({
                "text_as_image": True,
                "annotation_schemes": [{"annotation_type": "video_annotation",
                                        "name": "clip", "video_key": "video_url"}],
            })

    @pytest.mark.parametrize("scheme,text_key", [
        (TIERED, "audio_url"),
        (AUDIO, "audio_url"),
        (VIDEO, "video_url"),
    ])
    def test_text_key_on_the_media_field_is_inert_and_fine(self, scheme, text_key):
        self._validate({
            "text_as_image": True,
            "item_properties": {"text_key": text_key},
            "annotation_schemes": [scheme],
        })

    def test_tiered_defaults_its_media_field_to_audio_url(self):
        self._validate({
            "text_as_image": True,
            "item_properties": {"text_key": "audio_url"},
            "annotation_schemes": [{"annotation_type": "tiered_annotation",
                                    "name": "tiers", "media_type": "audio"}],
        })

    def test_tiered_without_a_media_type_is_still_refused(self):
        """The schema defaults media_type to audio, so leaving it out still
        puts the text box beside a player."""
        from potato.server_utils.config_module import ConfigValidationError

        with pytest.raises(ConfigValidationError, match="tiers"):
            self._validate({
                "text_as_image": True,
                "item_properties": {"text_key": "text"},
                "annotation_schemes": [{"annotation_type": "tiered_annotation",
                                        "name": "tiers"}],
            })

    @pytest.mark.parametrize("kind", ["audio_annotation", "video_annotation"])
    def test_no_media_field_means_the_text_is_the_path(self, kind):
        """The player reads the media path from the item text, so the box is
        hidden and nothing is exposed."""
        self._validate({
            "text_as_image": True,
            "item_properties": {"text_key": "text"},
            "annotation_schemes": [{"annotation_type": kind, "name": "media"}],
        })

    @pytest.mark.parametrize("scheme", [TIERED, AUDIO, VIDEO])
    def test_instance_display_owns_the_page_and_is_fine(self, scheme):
        self._validate({
            "text_as_image": True,
            "instance_display": {},
            "item_properties": {"text_key": "text"},
            "annotation_schemes": [scheme],
        })

    def test_the_feature_switched_off_is_fine(self):
        self._validate({
            "item_properties": {"text_key": "text"},
            "annotation_schemes": [self.TIERED, self.AUDIO, self.VIDEO],
        })

    def test_image_annotation_hides_the_box_and_is_fine(self):
        self._validate({
            "text_as_image": True,
            "item_properties": {"text_key": "text"},
            "annotation_schemes": [{"annotation_type": "image_annotation",
                                    "source_field": "image_url"}],
        })


class TestSchemesReadingTheRemovedFieldAreRefused:
    """A scheme that reads the blanked data field must not start either.

    text_edit, card_sort, conjoint, pairwise and others name the field they
    read with an attribute of their own. When that field is the item text, the
    feature removes it and the scheme renders empty.
    """

    def test_the_check_reads_values_not_attribute_names(self):
        """Roughly thirty attribute names point at a data field across the
        registry. The check looks at values so a new schema needs no edit."""
        hits = text_to_image.schemes_reading_removed_fields([
            {"annotation_type": "text_edit", "name": "post_edit", "source_field": "text"},
            {"annotation_type": "card_sort", "name": "sort", "items_field": "body"},
            {"annotation_type": "pairwise", "name": "pref", "items_key": "text"},
        ], "body")
        assert hits == [
            "post_edit (source_field: text)",
            "pref (items_key: text)",
            "sort (items_field: body)",
        ]

    def test_a_scheme_pointing_elsewhere_is_fine(self):
        assert text_to_image.schemes_reading_removed_fields([
            {"annotation_type": "text_edit", "name": "e", "source_field": "mt_output"},
            {"annotation_type": "radio", "name": "r", "labels": ["a", "b"]},
        ], "text") == []

    def test_the_conflict_is_refused(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError) as caught:
            validate_text_as_image_config({
                "text_as_image": True,
                "item_properties": {"text_key": "text"},
                "annotation_schemes": [
                    {"annotation_type": "text_edit", "name": "e", "source_field": "text"},
                ],
            })
        assert "source_field: text" in str(caught.value)

    def test_a_media_project_is_not_refused_for_its_own_source_field(self):
        """Regression: an image project sets text_key to image_url and its
        scheme reads source_field: image_url. That is not a conflict, because
        the feature never runs on a media project. Checking the conflict before
        checking applicability rejected every image example."""
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "text_as_image": True,
            "item_properties": {"text_key": "image_url"},
            "annotation_schemes": [{
                "annotation_type": "image_annotation",
                "name": "objects",
                "source_field": "image_url",
                "labels": [{"name": "car"}],
            }],
        })

    def test_a_media_project_is_not_refused_for_a_span_scheme_either(self):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "text_as_image": True,
            "annotation_schemes": [
                {"annotation_type": "image_annotation", "name": "o"},
                {"annotation_type": "span", "name": "s"},
            ],
        })


#: German text with every letter Pillow's default font (Aileron) lacks.
GERMAN = "Grüße aus Zürich – „Straße“, Bär, Öl, Übung"


def _is_notdef(font, char):
    """Whether ``font`` draws ``char`` as its missing-glyph box.

    U+10FFFD is a private-use code point that no ordinary font maps, so its
    bitmap is the font's ``.notdef`` box.
    """
    def bitmap(c):
        mask = font.getmask(c)
        return mask.size, bytes(mask)
    return bitmap(char) == bitmap("\U0010FFFD")


def _system_font_or_skip():
    font, name = text_to_image.load_font(36)
    if name is None:
        pytest.skip("none of text_to_image.FALLBACK_FONTS is installed here")
    return font, name


class TestFont:
    """Pillow's default font has ASCII glyphs only, so German came out as boxes."""

    @pytest.fixture(autouse=True)
    def _fresh_cache(self):
        text_to_image.load_font.cache_clear()
        text_to_image.render_png.cache_clear()
        yield
        text_to_image.load_font.cache_clear()
        text_to_image.render_png.cache_clear()

    def test_the_check_itself_sees_the_boxes_of_the_default_font(self):
        """Holds the helper honest: Aileron has no ü, so it must report one."""
        from PIL import ImageFont

        default = ImageFont.load_default(size=36)
        if not hasattr(default, "getmask2"):
            pytest.skip("this Pillow has no scalable default font")
        assert _is_notdef(default, "ü")
        assert not _is_notdef(default, "u")

    def test_the_fallback_font_draws_german(self):
        font, _ = _system_font_or_skip()
        missing = sorted({c for c in GERMAN if not c.isspace() and _is_notdef(font, c)})
        assert missing == []

    def test_font_path_is_the_font_that_draws(self):
        _, name = _system_font_or_skip()
        path = name if Path(name).is_file() else _resolve_system_font(name)
        font, used = text_to_image.load_font(36, path)
        assert used == path
        assert not _is_notdef(font, "ß")
        options = text_to_image.settings(
            {"text_as_image": {"enabled": True, "font_path": path}})
        assert options["font_path"] == path
        assert text_to_image.image_html(GERMAN, options).startswith("<img")

    def test_no_system_font_falls_back_to_the_default(self, monkeypatch):
        monkeypatch.setattr(text_to_image, "FALLBACK_FONTS", ("no-such-font.ttf",))
        font, name = text_to_image.load_font(36)
        assert name is None
        assert font.getlength("abc") > 0

    def test_the_validator_warns_when_only_the_default_is_left(self, monkeypatch, caplog):
        from potato.server_utils.config_module import validate_text_as_image_config

        monkeypatch.setattr(text_to_image, "FALLBACK_FONTS", ("no-such-font.ttf",))
        with caplog.at_level("WARNING"):
            validate_text_as_image_config({
                "text_as_image": True,
                "annotation_schemes": [{"annotation_type": "radio"}],
            })
        assert "ASCII letters only" in caplog.text
        assert "font_path" in caplog.text


def _resolve_system_font(name):
    """The file Pillow opened for a font it found by name."""
    from PIL import ImageFont

    return ImageFont.truetype(name, 12).path


class TestFontPathValidation:
    def _validate(self, block):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "text_as_image": dict({"enabled": True}, **block),
            "annotation_schemes": [{"annotation_type": "radio"}],
        })

    @pytest.mark.parametrize("bad", ["", 12, None])
    def test_a_wrong_type_is_rejected(self, bad):
        from potato.server_utils.config_module import ConfigValidationError

        with pytest.raises(ConfigValidationError, match="font_path"):
            self._validate({"font_path": bad})

    def test_a_missing_file_is_rejected(self, tmp_path):
        from potato.server_utils.config_module import ConfigValidationError

        with pytest.raises(ConfigValidationError, match="no file at"):
            self._validate({"font_path": str(tmp_path / "missing.ttf")})

    def test_a_file_that_is_no_font_is_rejected(self, tmp_path):
        from potato.server_utils.config_module import ConfigValidationError

        text_to_image.load_font.cache_clear()
        fake = tmp_path / "fake.ttf"
        fake.write_text("not a font", encoding="utf-8")
        with pytest.raises(ConfigValidationError, match="not a font"):
            self._validate({"font_path": str(fake)})

    def test_a_relative_path_is_read_from_task_dir(self, tmp_path):
        from potato.server_utils.config_module import _absolute_text_as_image_font

        config = {"task_dir": str(tmp_path),
                  "text_as_image": {"font_path": "fonts/DejaVuSans.ttf"}}
        _absolute_text_as_image_font(config)
        assert config["text_as_image"]["font_path"] == str(
            tmp_path / "fonts" / "DejaVuSans.ttf")


class TestPillowMissing:
    """Without Pillow every annotation page returned HTTP 500."""

    def test_startup_refuses_and_names_the_extra(self, monkeypatch):
        import importlib.util

        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        real = importlib.util.find_spec
        monkeypatch.setattr(importlib.util, "find_spec",
                            lambda name, *a: None if name == "PIL" else real(name, *a))
        with pytest.raises(ConfigValidationError, match=r"potato-annotation\[text-image\]"):
            validate_text_as_image_config({
                "text_as_image": True,
                "annotation_schemes": [{"annotation_type": "radio"}],
            })

    def test_the_extra_in_the_message_installs_a_pillow_that_can_draw(self):
        """The extra exists, is in `all`, and asks for a Pillow whose
        load_default takes a size, which the ASCII fallback needs (10.1)."""
        from packaging.requirements import Requirement

        from tests.unit.test_deploy_install_extras import _extras

        extras = _extras()
        pillow = [Requirement(r) for r in extras["text-image"]
                  if Requirement(r).name.lower() == "pillow"]
        assert len(pillow) == 1
        assert not pillow[0].specifier.contains("10.0.1")
        assert pillow[0].specifier.contains("10.1.0")
        assert any(Requirement(r).name.lower() == "pillow" for r in extras["all"])


def _display_types():
    from potato.server_utils.displays.registry import display_registry

    return display_registry.get_supported_types()


class TestInstanceDisplayTextIsWarned:
    """instance_display owns the page, so its text fields stay readable.

    A warning, not an error: a config that starts on 2.14.0 must keep
    starting. ``potato validate --strict`` turns the warning into a stop.
    """

    def _validate(self, fields):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            "text_as_image": True,
            "instance_display": {"fields": fields},
            "annotation_schemes": [{"annotation_type": "radio", "name": "q"}],
        })

    @pytest.mark.parametrize("kind", sorted(
        set(_display_types()) - text_to_image.NON_TEXT_DISPLAY_TYPES) + ["not_a_type_yet"])
    def test_a_text_field_is_warned_by_name(self, kind, caplog):
        """Every registered type that is not exempt, and one nobody has
        registered yet: a new trace or chat display must not slip through."""
        with caplog.at_level("WARNING"):
            self._validate([{"key": "comment", "type": kind},
                            {"key": "issue", "type": kind}])
        assert "comment, issue" in caplog.text
        assert "can be copied" in caplog.text

    @pytest.mark.parametrize("kind", sorted(text_to_image.NON_TEXT_DISPLAY_TYPES))
    def test_a_media_only_display_gets_no_text_warning(self, kind, caplog):
        with caplog.at_level("WARNING"):
            self._validate([{"key": "media", "type": kind}])
        assert "can be copied" not in caplog.text

    def test_only_the_text_fields_are_named(self, caplog):
        with caplog.at_level("WARNING"):
            self._validate([{"key": "photo", "type": "image"},
                            {"key": "steps", "type": "agent_trace"}])
        assert "can be copied: steps." in caplog.text

    def test_every_exempt_type_is_a_registered_display(self):
        """A misspelt exemption would exempt nothing and hide the typo."""
        assert sorted(text_to_image.NON_TEXT_DISPLAY_TYPES - set(_display_types())) == []


#: A plain-text project the picture applies to.
_ON = {"text_as_image": True,
       "item_properties": {"id_key": "id", "text_key": "text"},
       "annotation_schemes": [{"annotation_type": "radio", "name": "s",
                               "labels": ["a", "b"]}]}


class TestOtherSurfacesThatShowTheTextAreRefused:
    """Grid view, Boundary Lab, Solo Mode, the chat sidebar and admin keyword
    highlights each hand the annotator the item text on a surface the picture
    never reaches, so the setting would look on and protect nothing."""

    FEATURES = [
        ("grid_view", {"enabled": True, "scheme": "s"}),
        ("boundary_probing", {"enabled": True}),
        ("solo_mode", {"enabled": True}),
        ("chat_support", {"enabled": True}),
        ("keyword_highlights_file", "keywords.tsv"),
    ]

    @pytest.mark.parametrize("key,value", FEATURES)
    def test_the_feature_beside_the_picture_is_refused(self, key, value):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError) as caught:
            validate_text_as_image_config({**_ON, key: value})
        assert key in str(caught.value)

    @pytest.mark.parametrize("key,value", [
        ("grid_view", {"enabled": False}), ("boundary_probing", {}),
        ("solo_mode", {"enabled": False}), ("chat_support", {"enabled": False}),
        ("keyword_highlights_file", None), ("keyword_highlights_file", "")])
    def test_the_feature_switched_off_is_fine(self, key, value):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({**_ON, key: value})

    @pytest.mark.parametrize("key,value", FEATURES)
    def test_the_feature_is_fine_where_the_picture_is_inert(self, key, value):
        from potato.server_utils.config_module import validate_text_as_image_config

        validate_text_as_image_config({
            **_ON, key: value,
            "annotation_schemes": [{"annotation_type": "image_annotation"}]})

    def test_every_feature_named_is_listed_in_one_refusal(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_text_as_image_config)

        with pytest.raises(ConfigValidationError) as caught:
            validate_text_as_image_config({**_ON, **dict(self.FEATURES)})
        for key, _ in self.FEATURES:
            assert key in str(caught.value)


class _Item:
    def get_data(self):
        return {"id": "i1", "text": SECRET}


class _ISM:
    def get_item(self, instance_id):
        return _Item()


class TestPreviewsCarryNoText:
    """The review queue and the sessions page show a preview of each item to
    any signed-in user. Under the picture that preview is the hidden text."""

    @pytest.fixture
    def live_config(self, monkeypatch):
        from potato.server_utils import config_module

        def use(config):
            monkeypatch.setattr(config_module, "config", config)
        monkeypatch.setattr("potato.item_state_management.get_item_state_manager",
                            lambda: _ISM())
        return use

    def test_the_review_preview_is_blank(self, live_config):
        from potato.review_workflow import _preview

        live_config(dict(_ON))
        assert _preview("i1") == ""

    def test_the_review_preview_still_works_without_the_picture(self, live_config):
        from potato.review_workflow import _preview

        live_config({k: v for k, v in _ON.items() if k != "text_as_image"})
        assert _preview("i1") == SECRET[:140]

    def _session_members(self, monkeypatch, config):
        from flask import Flask

        from potato.cases import annotations as case_annos
        from potato.cases import store as case_store
        from potato.sessions import api

        monkeypatch.setattr(api, "_config", lambda: config)
        monkeypatch.setattr(case_store, "get_case",
                            lambda task_dir, cid: {"project": api.sessions_project(config),
                                                   "name": "c"})
        monkeypatch.setattr(case_store, "instances_for_case", lambda d, c: ["i1"])
        monkeypatch.setattr(case_store, "attributes", lambda d, c: {})
        monkeypatch.setattr(case_annos, "annotations_for_case", lambda d, c: [])
        # The annotator's queue holds i1: a participant sees the sessions and
        # previews of their own items only.
        monkeypatch.setattr(api, "_my_items", lambda username: {"i1"})

        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(api.sessions_bp)
        client = app.test_client()
        with client.session_transaction() as flask_session:
            flask_session["username"] = "annotator"
        response = client.get("/api/sessions/case1")
        assert response.status_code == 200, response.get_data(as_text=True)
        return response

    def test_the_session_preview_is_blank(self, monkeypatch, live_config):
        response = self._session_members(
            monkeypatch, {**_ON, "sessions": {"enabled": True}})
        assert response.get_json()["members"] == [{"instance_id": "i1", "preview": ""}]
        body = response.get_data(as_text=True)
        assert not any(token in body for token in SECRET_TOKENS)

    def test_the_session_preview_still_works_without_the_picture(
            self, monkeypatch, live_config):
        config = {k: v for k, v in _ON.items() if k != "text_as_image"}
        response = self._session_members(
            monkeypatch, {**config, "sessions": {"enabled": True}})
        assert response.get_json()["members"][0]["preview"] == SECRET[:160]


class TestKeywordRoutesCarryNoText:
    """Admin keyword highlights and the AI keyword assistant both answer with
    words copied out of the item."""

    @pytest.fixture
    def routes(self, monkeypatch):
        from potato import routes

        monkeypatch.setattr(routes, "config", {**_ON, "ai_support": {"enabled": True}})
        monkeypatch.setattr(routes.app, "secret_key", "test")
        monkeypatch.setattr("potato.assist_holdout.assist_withheld",
                            lambda *a, **k: False)
        return routes

    def test_keyword_highlights_return_no_words(self, routes, monkeypatch):
        # Highlight every word as a distractor: the route would otherwise
        # return the whole item.
        monkeypatch.setattr(routes, "get_keyword_highlight_settings",
                            lambda: {"random_word_probability": 1.0})
        class _Holder:
            """An annotator whose queue holds i1: the route serves only the
            caller's own items (GHSA-m7j5)."""
            flow_record = {}

            def get_phase(self):
                from potato.phase import UserPhase
                return UserPhase.ANNOTATION

            def get_assigned_instance_ids(self):
                return {"i1"}

        monkeypatch.setattr(routes, "get_user_state", lambda u: _Holder())
        with routes.app.test_request_context("/api/keyword_highlights/i1"):
            routes.session["username"] = "annotator"
            response = routes.get_keyword_highlights("i1")
        assert response.get_json()["keywords"] == []
        assert not any(t in response.get_data(as_text=True) for t in SECRET_TOKENS)

    def test_the_ai_keyword_assistant_is_refused(self, routes, monkeypatch):
        called = []

        class _UserState:
            def get_current_instance_id(self):
                return "i1"

        class _Cache:
            def get_ai_help(self, *args):
                called.append(args)
                return {"keywords": [{"text": SECRET}]}

        monkeypatch.setattr(routes, "get_user_state", lambda u: _UserState())
        monkeypatch.setattr(routes, "_engine_blind_refusal", lambda *a: None)
        monkeypatch.setattr(routes, "get_ai_cache_manager", lambda: _Cache())
        monkeypatch.setattr(routes, "get_ai_prompt",
                            lambda: {"radio": {"keyword": {}, "hint": {}}})
        with routes.app.test_request_context(
                "/get_ai_suggestion?annotationId=0&aiAssistant=keyword"):
            routes.session["username"] = "annotator"
            response, status = routes.get_ai_suggestion()
        assert status == 409
        assert called == []

        # The refusal is for the keyword assistant only; a hint is still served.
        with routes.app.test_request_context(
                "/get_ai_suggestion?annotationId=0&aiAssistant=hint"):
            routes.session["username"] = "annotator"
            routes.get_ai_suggestion()
        assert len(called) == 1


class TestAdjudicationCarriesNoText:
    """Adjudicators are annotators too. The queue preview, the item detail and
    the similar-item previews carried the words; the item detail now carries
    the picture in their place."""

    @pytest.fixture
    def routes(self, monkeypatch):
        from types import SimpleNamespace

        from potato import routes

        class _QueueItem:
            instance_id = "i1"
            annotations = {"u1": {}, "u2": {}}

            def to_dict(self):
                return {"instance_id": "i1", "annotations": {}}

        manager = SimpleNamespace(
            adj_config=SimpleNamespace(show_annotator_names=True,
                                       similarity_enabled=True),
            get_queue=lambda **k: [_QueueItem()],
            get_item=lambda iid: _QueueItem(),
            open_item=lambda iid, who: _QueueItem(),
            get_item_text=lambda iid: SECRET,
            get_item_data=lambda iid: {"id": "i1", "text": SECRET, "source": "web"},
            get_decision=lambda iid: None,
            get_annotator_signals=lambda u, iid: {},
            get_similar_items=lambda iid: [{"instance_id": "i2", "similarity": 0.9,
                                            "text_preview": SECRET}],
        )
        monkeypatch.setattr(routes, "config", dict(_ON))
        monkeypatch.setattr(routes, "_check_adjudicator_auth",
                            lambda: (True, "adj", None))
        monkeypatch.setattr(routes, "get_adjudication_manager", lambda: manager)
        return routes

    def _get(self, routes, view, *args):
        with routes.app.test_request_context("/"):
            response = view(*args)
        return response.get_json(), response.get_data(as_text=True)

    def test_the_queue_has_no_preview(self, routes):
        body, raw = self._get(routes, routes.adjudicate_api_queue)
        assert body["items"][0]["text_preview"] == ""
        assert not any(token in raw for token in SECRET_TOKENS)

    def test_the_item_is_a_picture(self, routes):
        body, raw = self._get(routes, routes.adjudicate_api_item, "i1")
        assert not any(token in raw for token in SECRET_TOKENS)
        assert body["item_text"] == ""
        assert body["item_data"] == {"id": "i1", "source": "web"}
        assert body["item_display_html"].startswith('<img src="data:image/png;base64,')
        assert body["similar_items"][0]["text_preview"] == ""

    def test_similar_items_have_no_preview(self, routes):
        body, raw = self._get(routes, routes.adjudicate_api_similar, "i1")
        assert body["similar_items"] == [
            {"instance_id": "i2", "similarity": 0.9, "text_preview": ""}]

    def test_without_the_picture_the_text_is_there(self, routes, monkeypatch):
        monkeypatch.setattr(routes, "config",
                            {k: v for k, v in _ON.items() if k != "text_as_image"})
        body, _ = self._get(routes, routes.adjudicate_api_item, "i1")
        assert body["item_text"] == SECRET
        assert body["similar_items"][0]["text_preview"] == SECRET
