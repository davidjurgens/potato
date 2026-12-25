"""Names built from user text keep working in every script.

ASCII-only cleaners turned every Arabic, Chinese or Russian name into the same
fallback, and Python's ``\\w`` and ``str.isalnum`` drop the combining marks
Hindi and vowelled Arabic are written with ("किला" and "केला" both became
"क_ल_"). Two annotators, items, labels or teams then shared a file, a user,
an element id or a layout, and the last one written won.
"""

import json
import os
import unicodedata
from pathlib import Path

import pytest

from potato.export.base import ExportContext
from tests.helpers.test_utils import create_test_directory

HINDI_PAIR = ("किला", "केला")            # fort, banana: differ only in a vowel sign
ARABIC_PAIR = ("علي", "زينب")
ARABIC_SAME_LENGTH = ("تصنيف", "تحليل")
CHINESE_PAIR = ("图1", "照片1")
EMOJI_PAIR = ("🐱", "🐶")


def _out(name):
    return Path(create_test_directory(f"i18n_names_{name}"))


# --- option_safety -----------------------------------------------------------

class TestExportNameHelpers:
    def test_latin_names_do_not_change(self):
        from potato.export.option_safety import safe_path_part, safe_user_part
        for name in ("ann1", "rec_01", "case-2.v1"):
            assert safe_path_part(name) == name
            assert safe_user_part(name) == name
        assert safe_user_part("a.b@lab.org") == "a.b@lab.org"

    @pytest.mark.parametrize("name", ["हिंदी", "مُحَمَّد", "می‌خواهم", "ภาษาไทย", "Ольга", "王伟"])
    def test_letters_and_marks_of_every_script_stay(self, name):
        from potato.export.option_safety import safe_path_part, safe_user_part
        assert safe_path_part(name) == name
        assert safe_user_part(name) == name

    def test_names_differing_in_a_vowel_sign_stay_apart(self):
        from potato.export.option_safety import safe_path_part
        assert safe_path_part(HINDI_PAIR[0]) != safe_path_part(HINDI_PAIR[1])

    def test_decomposed_spelling_gets_its_own_name(self):
        # macOS treats the two spellings of "café" as one file name.
        from potato.export.option_safety import safe_path_part, safe_user_part
        composed = "café"
        decomposed = unicodedata.normalize("NFD", composed)
        for helper in (safe_path_part, safe_user_part):
            a, b = helper(composed), helper(decomposed)
            assert unicodedata.normalize("NFC", a) != unicodedata.normalize("NFC", b)

    def test_long_chinese_ids_fit_a_file_name(self):
        from potato.export.option_safety import safe_path_part
        a, b = "文" * 120, "文" * 119 + "字"
        name_a, name_b = safe_path_part(a), safe_path_part(b)
        assert name_a != name_b
        # Two parts and a suffix, as volume_exporter joins them.
        assert len(f"{name_a}__{name_b}__rtstruct.dcm".encode("utf-8")) <= 255


# --- TEI -----------------------------------------------------------------------

class TestTEI:
    def test_xml_ids_of_non_latin_items_are_kept_and_unique(self):
        from potato.export.tei_exporter import xml_id_for
        assert xml_id_for("علي") == "علي"
        assert xml_id_for("中文") == "中文"
        assert xml_id_for("a b") != xml_id_for("a_b")

    def test_two_arabic_source_files_get_two_tei_files(self):
        from potato.export.tei_exporter import TEIExporter
        items = {f"p{n}": {"text": f"نص رقم {n}", "source_file": f"{name}.xml"}
                 for n, name in enumerate(("مقالة", "رسالة"))}
        anns = [{"user_id": "u", "instance_id": iid,
                 "spans": {"ner": [{"start": 0, "end": 2, "name": "X"}]}} for iid in items]
        ctx = ExportContext(config={"item_properties": {"text_key": "text"}}, annotations=anns,
                            items=items, schemas=[], output_dir="")
        out = _out("tei")
        res = TEIExporter().export(ctx, str(out))
        assert res.success, res.errors
        assert len(set(res.files_written)) == 2
        assert all(os.path.exists(p) for p in res.files_written)


# --- importers, collab, cohorts ---------------------------------------------------

class TestImportedNames:
    def test_non_latin_creators_stay_separate_users(self):
        from potato.importers.projects.writer import safe_username
        assert safe_username(ARABIC_PAIR[0]) != safe_username(ARABIC_PAIR[1])
        assert safe_username(HINDI_PAIR[0]) != safe_username(HINDI_PAIR[1])
        assert safe_username(ARABIC_PAIR[0]) == ARABIC_PAIR[0]
        assert safe_username("Jane Doe") == "Jane_Doe"
        assert safe_username("…") == "annotator"

    def test_project_importer_ids_do_not_depend_on_other_files(self):
        # "slide", "slide-2", "slide-3" in sorted order: one more file
        # renumbered the rest and annotations moved to other slides.
        from potato.importers.projects._dh import slug
        assert [slug(n) for n in ("肺", "肝", "Лёгкое")] == ["肺", "肝", "Лёгкое"]
        assert slug("my slide 1.svs") == "my-slide-1.svs"
        # The same folder gives the same ids whichever form a tool wrote.
        assert slug(unicodedata.normalize("NFD", "café.svs")) == slug("café.svs")
        # Names with nothing to keep, or cut short, get a hash, not a number.
        assert slug("🐱") != slug("🐶")
        assert slug("x" * 100) != slug("x" * 99 + "y")

    def test_non_latin_file_stems_give_distinct_instance_ids(self):
        from potato.importers._common import safe_instance_id
        assert safe_instance_id(CHINESE_PAIR[0]) != safe_instance_id(CHINESE_PAIR[1])
        assert safe_instance_id("seq/frame 1") == "seq_frame_1"


class TestCollabAndCohorts:
    def test_teams_with_non_latin_ids_get_their_own_user(self):
        from potato.collab.config import team_user_for
        assert team_user_for("فريق1") != team_user_for("فريق2")
        assert team_user_for("Team A") == "team-team-a"

    def test_cohorts_with_non_latin_names_get_their_own_layout(self):
        from potato.server_utils.cohort_schemes import _slugify
        assert _slugify("عربي") != _slugify("中文")
        assert _slugify("Group A") == "group-a"


# --- element ids, FiftyOne fields --------------------------------------------------

class TestIdentifiers:
    def test_ontology_picker_ids_differ_for_same_length_arabic_schemes(self):
        from potato.ontology.picker import slug
        assert slug(ARABIC_SAME_LENGTH[0]) != slug(ARABIC_SAME_LENGTH[1])
        assert slug("GO:0008150") == "GO_0008150"

    def test_pre_annotation_note_ids_differ(self):
        from potato.quality_control import _dom_safe
        assert _dom_safe(ARABIC_SAME_LENGTH[0]) != _dom_safe(ARABIC_SAME_LENGTH[1])
        assert _dom_safe("my scheme") == "my-scheme"

    def test_fiftyone_fields_stay_ascii_and_distinct(self):
        pytest.importorskip("fiftyone")
        from potato.integrations.fiftyone_backend import annotator_field
        a, b = (annotator_field("gt", u) for u in ARABIC_PAIR)
        assert a != b and a.isascii() and b.isascii()
        assert annotator_field("gt", "ann1") == "gt_ann1"


# --- caption agreement -----------------------------------------------------------

class TestCaptionTokens:
    def test_different_non_latin_captions_are_not_perfect_agreement(self):
        from potato.server_utils.iaa.captions import token_distance
        assert token_distance("قطة سوداء", "كلب أبيض") == 1.0
        assert token_distance("Чёрная кошка", "Белая собака") == 1.0
        assert 0.0 < token_distance("一只黑猫", "一只黑狗") < 1.0

    def test_emoji_only_captions_are_compared(self):
        from potato.server_utils.iaa.captions import token_distance
        assert token_distance("🔥🔥", "😀") == 1.0
        assert token_distance("🔥", "🔥") == 0.0

    def test_a_joiner_between_emoji_is_not_a_token(self):
        from potato.server_utils.iaa.captions import tokens
        assert tokens("👨\u200d👩\u200d👧 home") == {"👨", "👩", "👧", "home"}
        assert tokens("می\u200cخواهم") == {"می\u200cخواهم"}

    def test_curly_and_straight_apostrophes_are_one_word(self):
        from potato.server_utils.iaa.captions import tokens
        assert tokens("don\u2019t stop") == tokens("don't stop") == {"don't", "stop"}

    def test_same_caption_agrees_across_case(self):
        from potato.server_utils.iaa.captions import token_distance
        assert token_distance("Чёрная кошка", "чёрная КОШКА") == 0.0

    def test_english_tokens_unchanged(self):
        from potato.server_utils.iaa.captions import tokens
        assert tokens("The dog's ball and a DOG") == {"dog's", "ball", "dog"}


# --- download headers ------------------------------------------------------------

class TestAttachmentHeader:
    def test_non_latin_file_name_is_a_latin1_header(self):
        from potato.server_utils.unicode_names import attachment_header
        value = attachment_header("دراسة-20261225.tar.gz")
        value.encode("latin-1")
        assert "filename*=UTF-8''%D8%AF" in value

    def test_ascii_file_name_unchanged(self):
        from potato.server_utils.unicode_names import attachment_header
        assert attachment_header("a-1.jsonl") == 'attachment; filename="a-1.jsonl"'


# --- exporters that named files with isalnum -----------------------------------------

class TestExportFiles:
    def test_every_emoji_and_hindi_label_keeps_its_mask(self):
        pytest.importorskip("PIL")
        from potato.export.mask_exporter import MaskExporter
        labels = [*EMOJI_PAIR, *HINDI_PAIR, "road", "road"]
        anns = [{"instance_id": "img1", "user_id": "u1", "image_annotations": {"img": [
            {"type": "mask", "label": lab, "rle": {"counts": [0, 4], "size": [2, 2]}}
            for lab in labels]}}]
        ctx = ExportContext(config={}, annotations=anns,
                            items={"img1": {"image": "scene.jpg", "image_width": 2, "image_height": 2}},
                            schemas=[{"annotation_type": "image_annotation", "name": "img",
                                      "labels": [{"name": n} for n in labels]}], output_dir="")
        res = MaskExporter().export(ctx, str(_out("mask")))
        assert res.success, res.errors
        assert len(set(res.files_written)) == len(labels)
        assert res.files_written[-2].endswith("scene_road_mask.png")

    def test_every_hindi_annotator_keeps_an_eaf_file(self):
        from potato.export.eaf_exporter import EAFExporter
        schema = {"annotation_type": "tiered_annotation", "name": "tiers", "source_field": "audio_url",
                  "tiers": [{"name": "utt"}]}

        def stored(n):
            return json.dumps({"annotations": {"utt": [
                {"id": "u1", "tier": "utt", "start_time": 0, "end_time": 1000, "label": f"mark-{n}"}]}})

        anns = [{"instance_id": "r", "user_id": u, "labels": {"tiers": stored(n)}}
                for n, u in enumerate(HINDI_PAIR)]
        ctx = ExportContext(config={}, annotations=anns, items={"r": {"audio_url": ""}},
                            schemas=[schema], output_dir="")
        res = EAFExporter().export(ctx, str(_out("eaf")))
        assert res.success, res.errors
        written = b"".join(Path(p).read_bytes() for p in res.files_written)
        assert b"mark-0" in written and b"mark-1" in written

    @pytest.mark.parametrize("fmt", ["darwin", "labelme"])
    def test_every_emoji_named_image_keeps_its_file(self, fmt):
        from potato.export.registry import export_registry
        items = {f"i{n}": {"image": f"{name}.jpg", "image_width": 10, "image_height": 10}
                 for n, name in enumerate(EMOJI_PAIR)}
        anns = [{"instance_id": iid, "user_id": "u", "image_annotations": {"img": [
            {"type": "bbox", "label": "cat", "x": 1, "y": 1, "width": 2, "height": 2}]}}
            for iid in items]
        ctx = ExportContext(config={}, annotations=anns, items=items,
                            schemas=[{"annotation_type": "image_annotation", "name": "img",
                                      "labels": [{"name": "cat"}]}], output_dir="")
        res = export_registry.export(fmt, ctx, str(_out(fmt)))
        assert res.success, res.errors
        assert len(set(res.files_written)) == 2


# --- codebook runtime option ids --------------------------------------------------

class _State:
    def __init__(self, names):
        from potato.item_state_management import Label
        self.labels = {Label("themes", n): n for n in names}

    def get_label_annotations(self, _iid):
        return self.labels

    def get_span_annotations(self, _iid):
        return {}


class TestCodebookRuntimeIds:
    def test_non_latin_codes_get_distinct_option_ids(self):
        from potato.codebook.saved_labels import _slug
        assert _slug("حب") != _slug("كره")
        assert _slug("Gam ma") == "Gam_ma"

    def test_coding_saved_under_a_unicode_id_gets_the_code_name(self):
        from potato.codebook.saved_labels import normalize_runtime_names
        state = _State(["themes__cb__حب"])
        assert normalize_runtime_names(state, "i1", {"themes"}, ["حب", "كره"])
        assert {k.get_name() for k in state.labels} == {"حب"}

    def test_coding_saved_under_the_old_ascii_id_still_resolves(self):
        from potato.codebook.saved_labels import _ascii_slug, normalize_runtime_names
        # One non-Latin code: its old id "__" is unambiguous.
        state = _State(["themes__cb__ze_ta"])
        assert normalize_runtime_names(state, "i1", {"themes"}, ["ze ta", "حب"])
        assert {k.get_name() for k in state.labels} == {"ze ta"}
        # The old JS regex had no u flag: an emoji was two UTF-16 units, two _.
        assert _ascii_slug("😀x") == "__x"
        state = _State(["themes__cb____x"])
        assert normalize_runtime_names(state, "i1", {"themes"}, ["😀x"])
        assert {k.get_name() for k in state.labels} == {"😀x"}
        # Two codes shared the old id; which one was meant is unknown.
        assert _ascii_slug("حبّ") == _ascii_slug("كره") == "___"
        state = _State(["themes__cb_____"])
        assert not normalize_runtime_names(state, "i1", {"themes"}, ["حبّ", "كره"])
        assert {k.get_name() for k in state.labels} == {"themes__cb_____"}
        # With only one of them in the codebook, the old id is its own.
        assert normalize_runtime_names(state, "i1", {"themes"}, ["حبّ", "Gam ma"])
        assert {k.get_name() for k in state.labels} == {"حبّ"}
