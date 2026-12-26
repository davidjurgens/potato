"""The rest of the i18n sweep: export names that met, config names, survey
imports, usernames with joiners, word counts and @mentions in every script.
"""

import json
from pathlib import Path

import pytest

from potato.export.base import ExportContext
from tests.helpers.test_utils import create_test_directory


def _out(name):
    return Path(create_test_directory(f"i18n_phase2_{name}"))


def _tiered(label):
    return json.dumps({"annotations": {"utt": [
        {"id": "u1", "tier": "utt", "start_time": 0, "end_time": 1000, "label": label}]}})


# --- B. export files that landed on each other -------------------------------

class TestElanPraatNames:
    """Item "a_b" with scheme "c" and item "a" with scheme "b_c" both made
    a_b_c.eaf / a_b_c.TextGrid, and the second replaced the first."""

    @pytest.mark.parametrize("fmt", ["eaf", "textgrid"])
    def test_names_joined_by_underscores_keep_both_files(self, fmt):
        from potato.export.registry import export_registry
        schemas = [{"annotation_type": "tiered_annotation", "name": name,
                    "source_field": "audio_url", "tiers": [{"name": "utt"}]}
                   for name in ("c", "b_c")]
        anns = [{"instance_id": "a_b", "user_id": "u", "labels": {"c": _tiered("first")}},
                {"instance_id": "a", "user_id": "u", "labels": {"b_c": _tiered("second")}}]
        ctx = ExportContext(config={}, annotations=anns,
                            items={"a_b": {"audio_url": ""}, "a": {"audio_url": ""}},
                            schemas=schemas, output_dir="")
        res = export_registry.export(fmt, ctx, str(_out(fmt)))
        assert res.success, res.errors
        names = sorted(Path(p).name for p in res.files_written)
        assert len(set(names)) == 2, names
        written = b"".join(Path(p).read_bytes() for p in res.files_written)
        assert b"first" in written and b"second" in written
        # The first file keeps the name it always had.
        assert names[0] in ("a_b_c.eaf", "a_b_c.TextGrid")

    def test_distinct_names_compare_as_macos_does(self):
        from potato.export.option_safety import DistinctNames
        names = DistinctNames()
        assert [names.take(n) for n in ("Rec1.eaf", "rec1.eaf", "REC1.eaf", "x.eaf")] == \
            ["Rec1.eaf", "rec1_2.eaf", "REC1_3.eaf", "x.eaf"]


class TestCaseOnlyCollisions:
    def test_export_warns_when_two_files_differ_only_in_case(self):
        """On macOS and Windows "Rec1" and "rec1" are one file, so the later
        one replaced the earlier without a word. On Linux they are two, and
        formats pair a label file with its image by name, so the export warns
        rather than renaming."""
        from potato.export.registry import export_registry
        items = {iid: {"image": f"{iid}.jpg", "image_width": 10, "image_height": 10}
                 for iid in ("Rec1", "rec1")}
        anns = [{"instance_id": iid, "user_id": "u", "image_annotations": {"img": [
            {"type": "bbox", "label": "cat", "x": 1, "y": 1, "width": 2, "height": 2}]}}
            for iid in items]
        ctx = ExportContext(config={}, annotations=anns, items=items,
                            schemas=[{"annotation_type": "image_annotation", "name": "img",
                                      "labels": [{"name": "cat"}]}], output_dir="")
        res = export_registry.export("labelme", ctx, str(_out("case")))
        assert res.success, res.errors
        assert any("differ only in upper and lower case" in w for w in res.warnings), res.warnings

    def test_elan_numbers_a_case_only_twin_instead(self):
        from potato.export.registry import export_registry
        schemas = [{"annotation_type": "tiered_annotation", "name": "t",
                    "source_field": "audio_url", "tiers": [{"name": "utt"}]}]
        anns = [{"instance_id": iid, "user_id": "u", "labels": {"t": _tiered(iid)}}
                for iid in ("Rec1", "rec1")]
        ctx = ExportContext(config={}, annotations=anns,
                            items={"Rec1": {"audio_url": ""}, "rec1": {"audio_url": ""}},
                            schemas=schemas, output_dir="")
        res = export_registry.export("eaf", ctx, str(_out("case_eaf")))
        assert sorted(Path(p).name for p in res.files_written) == ["Rec1_t.eaf", "rec1_t_2.eaf"]

    def test_no_warning_for_distinct_names(self):
        from potato.export.option_safety import case_collisions
        assert case_collisions(["/x/a.eaf", "/x/b.eaf", "/y/a.eaf"]) == []
        assert case_collisions(["/x/Café.eaf", "/x/café.eaf"]) != []


# --- C. config names in any script -------------------------------------------

class TestConfigNames:
    @pytest.mark.parametrize("name", ["العمر", "किला", "年龄", "می‌خواهم", "q_1"])
    def test_non_latin_names_are_accepted(self, name):
        from potato.scheduling.questions import _NAME
        from potato.server_utils.schemas.ego_network import _ID_RE
        from potato.server_utils.schemas.peak_picking import _FIELD_NAME
        assert _ID_RE.match(name) and _FIELD_NAME.match(name) and _NAME.match(name)

    @pytest.mark.parametrize("name", ["", "a b", "a/b", "a.b", "‌x", "x" * 65])
    def test_what_was_refused_still_is(self, name):
        from potato.scheduling.questions import _NAME
        from potato.server_utils.schemas.ego_network import _ID_RE
        assert not _ID_RE.match(name) and not _NAME.match(name)

    def test_ascii_names_get_the_old_answer(self):
        import itertools
        import re
        import string
        from potato.scheduling.questions import _NAME
        from potato.server_utils.schemas.ego_network import _ID_RE
        from potato.server_utils.schemas.peak_picking import _FIELD_NAME
        old = [(re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"), _ID_RE),
               (re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,63}$"), _FIELD_NAME),
               (re.compile(r"^[A-Za-z0-9_\-]{1,64}$"), _NAME)]
        alphabet = "aZ09_-. @"
        for n in range(1, 4):
            for chars in itertools.product(alphabet, repeat=n):
                text = "".join(chars)
                for pattern, check in old:
                    assert bool(pattern.match(text)) == bool(check.match(text)), text

    def test_interlinear_tiers_in_any_script(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, _validate_interlinear_gloss)
        _validate_interlinear_gloss({"tiers": ["词性", "टिप्पणी"]}, "s")
        with pytest.raises(ConfigValidationError):
            _validate_interlinear_gloss({"tiers": ["a b"]}, "s")


# --- D. survey importers -----------------------------------------------------

class TestSurveyNames:
    def test_non_latin_question_titles_keep_their_words(self):
        """They all became q, q_2, q_3 ..."""
        from potato.importers.surveys.base import NameAllocator
        names = NameAllocator()
        assert [names.take(t) for t in ("العمر", "年龄", "किला", "केला", "العمر")] == \
            ["العمر", "年龄", "किला", "केला", "العمر_2"]

    def test_latin_titles_unchanged(self):
        from potato.importers.surveys.base import NameAllocator
        names = NameAllocator()
        assert [names.take(t) for t in ("How old?", "3 kids", "", "a-b")] == \
            ["How_old", "q_3_kids", "q", "a_b"]

    def test_network_canvas_variables_stay_apart(self):
        from potato.importers.surveys.network_canvas import _ident
        assert _ident("اسم") != _ident("عمر")
        assert _ident("123") == "v_123"

    def test_beiwe_slugs_a_chinese_question(self):
        from potato.importers.surveys.beiwe import BeiweImporter
        imp = BeiweImporter.__new__(BeiweImporter)
        from potato.importers.surveys.base import NameAllocator
        imp.names = NameAllocator()
        assert imp._qname({"question_text": "你 今天 好吗"}, "", 3) == "你_今天_好吗"
        assert imp._qname({"question_text": "How are you today?"}, "", 4) == "how_are_you_today"


# --- E. usernames with joiners -----------------------------------------------

class TestUsernames:
    def test_persian_name_with_a_non_joiner_is_accepted(self):
        from potato.server_utils.usernames import username_problem
        assert username_problem("می‌خواهم") is None
        assert username_problem("क‍ष") is None

    @pytest.mark.parametrize("name", ["al‌ice", "‌علي", "علي‌", "a‮b"])
    def test_joiner_that_only_hides_is_refused(self, name):
        from potato.server_utils.usernames import username_problem
        assert username_problem(name)

    def test_two_spellings_of_one_name_are_one_account(self):
        from potato.server_utils.usernames import colliding_username
        assert colliding_username("میخواهم", ["می‌خواهم"]) == "می‌خواهم"


# --- F. spoken word counts ---------------------------------------------------

class TestSpokenWords:
    def test_a_chinese_sentence_is_not_one_word(self):
        from potato.server_utils.schemas.video_annotation import description_fit
        fit = description_fit("一个男人走进了房间然后坐下来看书", 2.0, 2.5)   # 16 characters
        assert fit["words"] == 8
        assert not fit["fits"]

    def test_english_counts_as_before(self):
        from potato.server_utils.schemas.video_annotation import description_fit, spoken_words
        assert spoken_words("A man walks in — and sits.") == 7
        assert description_fit("one two three", 10, 2.5)["words"] == 3

    def test_mixed_and_thai(self):
        from potato.server_utils.schemas.video_annotation import spoken_words
        assert spoken_words("iPhone手机") == 2
        assert spoken_words("สวัสดี") == pytest.approx(4 / 3)   # ส ว ส ด; the marks do not count


# --- G. @mentions ------------------------------------------------------------

class TestMentions:
    def _session(self, members):
        class S:
            pass
        s = S()
        s.members = members
        return s

    def test_names_in_any_script_are_found(self):
        from potato.collab.manager import CollabManager
        s = self._session(["علي", "किला", "ana", "Zoë"])
        text = "@علي look, @किला. and @ANA, @zoë"
        assert CollabManager.mentions_in(s, text) == ["علي", "किला", "ana", "Zoë"]

    def test_an_email_or_double_at_is_not_a_mention(self):
        from potato.collab.manager import _mention_names
        assert _mention_names("mail x@y.org or @@z") == []


# --- keyword highlights and corpus search ------------------------------------

class TestWholeWordsInEveryScript:
    """\\b fell before a Hindi word's final vowel sign, and never inside a
    Chinese sentence, so neither kind of keyword ever matched."""

    def _patterns(self, rows):
        from potato import flask_server
        d = _out("kw")
        path = d / "kw.tsv"
        path.write_text("keyword\tlabel\tschema\n" + "".join(f"{w}\tl\ts\n" for w in rows),
                        encoding="utf-8")
        flask_server.load_highlights_data({"keyword_highlights_file": str(path)})
        return {p["pattern"]: p["regex"] for p in flask_server.get_keyword_highlight_patterns()}

    def test_keyword_highlights(self):
        pats = self._patterns(["किला", "猫", "cat", "fort*"])
        text = "यह किला है; 我的猫很可爱; cat concat Cat; fortress forts"
        found = {w: [m.group() for m in r.finditer(text)] for w, r in pats.items()}
        assert found == {"किला": ["किला"], "猫": ["猫"], "cat": ["cat", "Cat"],
                         "fort*": ["fortress", "forts"]}

    def test_corpus_phrase_search(self):
        from potato.codebook.corpus import find_phrase, phrase_pattern
        text = "यह किला है। 我的猫很可爱。 The commuters commute; recommute"

        def hits(q):
            return [text[a:b] for a, b in find_phrase(text, phrase_pattern(q))]

        assert hits("किला") == ["किला"]
        assert hits("猫") == ["猫"]
        assert hits("commut") == ["commuters", "commute"]
        assert hits("the commut") == ["The commuters"]

    def test_corpus_word_counts_keep_hindi_words_whole(self):
        from potato.codebook.corpus import _word_tokens
        assert _word_tokens("यह किला है") == ["यह", "किला", "है"]


# --- second sweep: deploy names, search, AI checks ---------------------------

class TestProviderAppNames:
    """str.isalnum() is true for "任务", so the app name held letters Fly
    and Heroku refuse."""

    @pytest.mark.parametrize("module, limit", [("fly", 63), ("heroku", 30)])
    def test_names_are_ascii_and_distinct(self, module, limit):
        import importlib
        app_name = importlib.import_module(f"potato.deploy.providers.{module}").app_name
        a, b = app_name("任务"), app_name("项目")
        assert a != b
        for name in (a, b, app_name("Café study")):
            assert name.isascii() and len(name) <= limit
            assert all(c.isalnum() or c == "-" for c in name)
        assert app_name("my-task") == "potato-my-task"


class TestFullTextSearch:
    def test_a_hindi_query_stays_one_word(self):
        """[^\\w]+ split "किला" at its vowel signs into the prefixes "क" and
        "ल", which also matched "लड़का"."""
        import sqlite3
        from potato.search.fts5 import _to_match_query
        db = sqlite3.connect(":memory:")
        db.execute("CREATE VIRTUAL TABLE t USING fts5(body)")
        db.executemany("INSERT INTO t VALUES (?)", [("यह किला है",), ("लड़का",)])
        q = _to_match_query("किला")
        assert q == '"किला"*'
        assert db.execute("SELECT body FROM t WHERE t MATCH ?", (q,)).fetchall() == [("यह किला है",)]


class TestRationaleCopies:
    def test_a_copied_chinese_item_is_caught(self):
        """\\w+ read the Chinese explanation as one word, under the six-word
        floor, so copying the item passed."""
        from potato.ai.rationale_check import copies_item
        item = "这部电影的剧情非常精彩演员的表演也很出色"
        assert copies_item("这部电影的剧情非常精彩演员的表演", item)
        assert not copies_item("我觉得是正面评价", item)

    def test_english_unchanged(self):
        from potato.ai.rationale_check import copies_item
        assert copies_item("the movie plot was great and acting superb",
                           "the movie plot was great and acting superb overall")
        assert not copies_item("it praises the plot", "the movie plot was great and acting superb")


class TestCandidateLabels:
    def test_labels_inside_chinese_and_hindi_candidates_are_found(self):
        from potato.ai.candidate_ranking import _names_labels
        assert _names_labels([{"text": "这是正面评价"}, {"text": "这是负面评价"}], {"正面", "负面"})
        assert _names_labels([{"text": "अच्छा किला"}, {"text": "बुरा"}], {"किला", "बुरा"})
        assert _names_labels([{"text": "a positive review"}, {"text": "negative one"}],
                             {"positive", "negative"})
        assert not _names_labels([{"text": "positively fine"}, {"text": "ok"}],
                                 {"positive", "negative"})


class TestDeploymentNames:
    """Every task named only in other scripts deployed as "potato-task", so
    two of them shared one app."""

    def _config(self, name, task="x", folder=None):
        d = _out(f"deploy_{folder or name}")
        path = d / f"{name}.yaml"
        path.write_text(f"annotation_task_name: {task}\n", encoding="utf-8")
        return str(path)

    def test_non_latin_tasks_get_their_own_names(self):
        from potato.deploy.state import deployment_name
        a = deployment_name("دراسة", self._config("a"))
        b = deployment_name("研究", self._config("b"))
        assert a != b and a.startswith("potato-task-") and a.isascii()

    def test_latin_names_unchanged(self):
        from potato.deploy.state import deployment_name
        assert deployment_name("My Study", self._config("c")) == "my-study"
        assert deployment_name("", self._config("d")) == "potato-task"

    def test_a_project_already_deployed_as_potato_task_keeps_it(self):
        from potato.deploy.state import DeploymentRecord, DeploymentStore, deployment_name
        config = self._config("e", task="دراسة")
        DeploymentStore(config).upsert(DeploymentRecord(name="potato-task", provider="local"))
        assert deployment_name("دراسة", config) == "potato-task"


    def test_a_decomposed_spelling_is_the_same_task(self):
        import unicodedata
        from potato.deploy.state import deployment_name
        config = self._config("nfd", task="한국")
        nfd = unicodedata.normalize("NFD", "한국")
        assert nfd != "한국"
        assert deployment_name(nfd, config) == deployment_name("한국", config)

    def test_another_config_in_the_same_folder_gets_its_own_name(self):
        """Two configs share a folder, and so a state file."""
        from potato.deploy.state import DeploymentRecord, DeploymentStore, deployment_name
        first = self._config("first", task="دراسة", folder="shared")
        DeploymentStore(first).upsert(DeploymentRecord(name="potato-task", provider="local"))
        second = self._config("second", task="研究", folder="shared")
        assert deployment_name("研究", second).startswith("potato-task-")

    def test_an_older_record_without_a_task_name_is_kept(self):
        import json
        from pathlib import Path
        from potato.deploy.state import deployment_name
        config = self._config("old", task="研究")
        state = Path(config).parent / ".potato" / "deployments.json"
        state.parent.mkdir(exist_ok=True)
        state.write_text(json.dumps({"version": 1, "deployments": {
            "potato-task": {"name": "potato-task", "provider": "local"}}}), encoding="utf-8")
        assert deployment_name("研究", config) == "potato-task"


# --- remaining items ---------------------------------------------------------

class TestSearchUnspacedScripts:
    """unicode61 read a Chinese clause as one word, so "猫" was never found
    inside "我的猫很可爱"."""

    def _backend(self):
        import sqlite3
        from potato.search import fts5

        class Memory(fts5.FTS5Backend):
            def __init__(self):
                self.c = sqlite3.connect(":memory:")
                self.c.row_factory = sqlite3.Row
                self._available, self.task_dir = None, "memory"

            def _conn(self):
                return self.c
        return Memory()

    def test_words_inside_chinese_and_japanese_text(self):
        b = self._backend()
        # A table built by an earlier release is rebuilt.
        b.c.execute("CREATE VIRTUAL TABLE instance_fts USING fts5(instance_id UNINDEXED, body)")
        b.index([("zh", "我的猫很可爱，我们都喜欢它。"), ("ja", "東京の猫カフェに行きました"),
                 ("hi", "यह किला है"), ("en", "The commuters commute daily")])
        hits = lambda q: sorted(h.instance_id for h in b.query(q))   # noqa: E731
        assert hits("猫") == ["ja", "zh"]
        assert hits("可爱") == ["zh"]
        assert hits("猫カフェ") == ["ja"]
        assert hits("我们喜欢") == []          # not next to each other
        assert hits("commut") == ["en"]
        assert hits("किला") == ["hi"]

    def test_vowel_signs_are_part_of_the_word(self):
        """unicode61 made combining marks separators: กิน (eat) found กน,
        and कुल found किला."""
        b = self._backend()
        b.index([("a", "ฉันกินข้าว"), ("b", "ฉันกนข้าว"), ("hi", "यह किला है")])
        hits = lambda q: sorted(h.instance_id for h in b.query(q))   # noqa: E731
        assert hits("กิน") == ["a"]
        assert hits("กน") == ["b"]
        assert hits("कुल") == []
        assert hits("किला") == ["hi"]

    def test_a_table_built_with_the_previous_tokenizer_is_rebuilt(self):
        b = self._backend()
        b.c.execute("CREATE VIRTUAL TABLE instance_fts USING fts5(instance_id UNINDEXED, body, "
                    "tokenize=\"unicode61 separators '\u2063'\")")
        b.index([("a", "ฉันกินข้าว"), ("b", "ฉันกนข้าว")])
        assert sorted(h.instance_id for h in b.query("กิน")) == ["a"]

    def test_snippets_are_clean(self):
        from potato.search.fts5 import SNIPPET_CLOSE, SNIPPET_OPEN
        b = self._backend()
        b.index([("zh", "我的猫很可爱"), ("hi", "यह किला है")])
        assert b.query("猫")[0].snippet == f"我的{SNIPPET_OPEN}猫{SNIPPET_CLOSE}很可爱"
        assert b.query("किला")[0].snippet == f"यह {SNIPPET_OPEN}किला{SNIPPET_CLOSE} है"


class TestLengthsAsTheBrowserCounts:
    def test_line_breaks_and_emoji(self):
        """A form posts a textarea's line breaks as CR LF; maxlength counts
        each as one, and an emoji as two."""
        from potato.server_utils.unicode_names import browser_length
        assert browser_length("a\r\nb") == 3
        assert browser_length("\U0001F600") == 2
        assert browser_length("abc") == 3

    def test_scheduling_accepts_what_the_page_accepted(self):
        from potato.scheduling.questions import parse_answers, validate_questions
        qs = validate_questions([{"name": "note", "annotation_type": "text", "description": "Note", "max_length": 5}], "q")
        answers, errors = parse_answers(qs, {"note": ["ab\r\ncd"]})
        assert not errors and answers["note"] == "ab\r\ncd"
        answers, errors = parse_answers(qs, {"note": ["ab\r\ncde"]})
        assert "note" in errors


class TestNavKeybindings:
    def test_rtl_swaps_the_arrows(self):
        from potato.server_utils.front_end import nav_keybindings
        assert nav_keybindings({}) == [("&#8592;", "Move backward"), ("&#8594;", "Move forward")]
        assert nav_keybindings({"ui_language": {"html_dir": "rtl"}}) == \
            [("&#8594;", "Move backward"), ("&#8592;", "Move forward")]
