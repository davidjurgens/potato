"""
Unit tests for `pre_annotation`'s display and lock keys and for
`agreement_metrics.refresh_interval`.

Before these were wired, `allow_modification`, `show_confidence` and
`highlight_low_confidence` reached the template as `pre_annotation_config` and
nothing read them, and `agreement_metrics.refresh_interval` was validated and
unread. The end-to-end checks are in
tests/server/test_pre_annotation_display_lock.py and
tests/selenium/test_pre_annotation_display_lock_ui.py.
"""

from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from potato.quality_control import (
    QualityControlManager, prediction_confidence, seeded_label_values,
)
from potato.server_utils.schemas.likert import generate_likert_layout
from potato.server_utils.schemas.multiselect import generate_multiselect_layout
from potato.server_utils.schemas.radio import generate_radio_layout
from potato.server_utils.schemas.slider import generate_slider_layout

RADIO = {"annotation_type": "radio", "name": "sentiment", "description": "S",
         "labels": ["positive", "negative"]}
MULTI = {"annotation_type": "multiselect", "name": "topics", "description": "T",
         "labels": ["price", "quality", "service"]}
LIKERT = {"annotation_type": "likert", "name": "agree", "description": "A", "size": 5,
          "min_label": "no", "max_label": "yes"}
SLIDER = {"annotation_type": "slider", "name": "level", "description": "L",
          "min_value": 0, "max_value": 10, "starting_value": 5}


def _manager(**pre):
    config = {"annotation_schemes": [RADIO, MULTI, LIKERT, SLIDER],
              "pre_annotation": {"enabled": True, **pre}}
    return QualityControlManager(config, ".")


def _page():
    html = "".join(gen(s)[0] for gen, s in ((generate_radio_layout, RADIO),
                                             (generate_multiselect_layout, MULTI),
                                             (generate_likert_layout, LIKERT),
                                             (generate_slider_layout, SLIDER)))
    return BeautifulSoup(html, "html.parser")


PREDICTIONS = {
    "sentiment": {"label": "positive", "confidence": 0.42},
    "topics": [{"label": "price", "confidence": 0.9}, {"label": "service", "confidence": 0.6}],
    "agree": 4,
    "level": {"label": "7", "confidence": 0.8},
    "confidence": 0.95,
}


class TestConfig:

    def test_highlight_is_off_unless_a_threshold_is_given(self):
        assert _manager().qc_config.pre_annotation_highlight_threshold is None
        assert _manager(highlight_low_confidence=False).qc_config \
            .pre_annotation_highlight_threshold is None
        assert _manager(highlight_low_confidence=0.6).qc_config \
            .pre_annotation_highlight_threshold == 0.6

    @pytest.mark.parametrize("block, message", [
        ({"highlight_low_confidence": True}, "highlight_low_confidence must be between 0 and 1"),
        ({"highlight_low_confidence": 1.5}, "highlight_low_confidence must be between 0 and 1"),
        ({"allow_modification": "no"}, "allow_modification must be true or false"),
        ({"show_confidence": 1}, "show_confidence must be true or false"),
    ])
    def test_bad_values_are_refused(self, block, message):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_quality_control_config)
        with pytest.raises(ConfigValidationError, match=message):
            validate_quality_control_config({"pre_annotation": {"enabled": True, **block}})

    def test_good_values_pass(self):
        from potato.server_utils.config_module import validate_quality_control_config
        validate_quality_control_config({
            "pre_annotation": {"enabled": True, "allow_modification": False,
                               "show_confidence": True, "highlight_low_confidence": 0.7},
            "agreement_metrics": {"enabled": True, "min_overlap": 2, "refresh_interval": 60}})

    def test_known_keys(self):
        from potato.server_utils.config_module import KNOWN_CONFIG_KEYS
        assert KNOWN_CONFIG_KEYS["pre_annotation"] == {
            "enabled", "field", "highlight_low_confidence", "predictions_file",
            "allow_modification", "show_confidence"}
        assert {"refresh_interval", "enabled"} <= KNOWN_CONFIG_KEYS["agreement_metrics"]

    def test_the_keys_are_documented(self):
        from potato.server_utils.config_key_docs import CONFIG_KEY_DOCS
        for key in ("pre_annotation.allow_modification", "pre_annotation.show_confidence",
                    "pre_annotation.highlight_low_confidence",
                    "agreement_metrics.refresh_interval", "agreement_metrics.enabled"):
            assert key in CONFIG_KEY_DOCS, key


class TestConfidence:

    def test_a_label_carries_its_own_confidence(self):
        assert prediction_confidence(PREDICTIONS, "sentiment") == (0.42, {"positive": 0.42})

    def test_a_list_takes_its_lowest(self):
        assert prediction_confidence(PREDICTIONS, "topics") == (
            0.6, {"price": 0.9, "service": 0.6})

    def test_the_item_level_number_is_the_fallback(self):
        assert prediction_confidence(PREDICTIONS, "agree") == (0.95, {})
        assert prediction_confidence(PREDICTIONS, "agree", item_level=False) == (None, {})

    def test_out_of_range_and_non_numbers_are_ignored(self):
        assert prediction_confidence({"s": {"label": "a", "confidence": 7}}, "s") == (None, {})
        assert prediction_confidence({"s": {"label": "a", "confidence": True}}, "s") == (None, {})


class TestSeededValues:

    def test_matches_what_the_page_prefills(self):
        assert seeded_label_values(RADIO, PREDICTIONS["sentiment"]) == {"positive": "positive"}
        assert seeded_label_values(MULTI, PREDICTIONS["topics"]) == {
            "price": "price", "service": "service"}
        assert seeded_label_values(LIKERT, 4.0) == {"4": "4"}
        assert seeded_label_values(SLIDER, PREDICTIONS["level"]) == {"slider": "7"}
        assert seeded_label_values({"annotation_type": "number", "name": "n"}, 3) == {"number": "3"}
        assert seeded_label_values({"annotation_type": "text", "name": "t"}, "hi") == {"text_box": "hi"}

    def test_unknown_labels_prefill_nothing(self):
        assert seeded_label_values(RADIO, "angry") == {}

    def test_a_radio_keeps_one_choice(self):
        assert seeded_label_values(RADIO, ["positive", "negative"]) == {"negative": "negative"}


class TestDecorate:

    def test_nothing_is_added_when_no_key_asks_for_it(self):
        soup = _page()
        before = str(soup)
        _manager().decorate_pre_annotations(soup, PREDICTIONS)
        assert str(soup) == before

    def test_badges_highlight_and_lock(self):
        soup = _page()
        _manager(allow_modification=False, show_confidence=True,
                 highlight_low_confidence=0.7).decorate_pre_annotations(soup, PREDICTIONS)
        badges = {b.find_parent("label")["for"]: b.get_text(strip=True)
                  for b in soup.find_all("span", class_="pre-annotation-badge")}
        assert badges == {"sentiment_positive_radio": "Model 42%, low",
                          "topics_price_checkbox": "Model 90%",
                          "topics_service_checkbox": "Model 60%, low",
                          "agree_4_radio": "Model 95%"}
        level = soup.find("form", {"data-schema-name": "level"})
        assert "Model confidence: 80%." in level.get_text(" ", strip=True)
        assert soup.find("form", {"data-schema-name": "sentiment"})["class"][-2:] == [
            "pre-annotation-low-confidence", "pre-annotation-locked"]
        for name in ("sentiment", "topics", "agree", "level"):
            form = soup.find("form", {"data-schema-name": name})
            assert all(i.has_attr("disabled") for i in form.find_all("input")
                       if i.get("type") != "hidden"), name

    def test_highlight_without_show_confidence_gives_no_number(self):
        soup = _page()
        _manager(highlight_low_confidence=0.7).decorate_pre_annotations(soup, PREDICTIONS)
        assert soup.find("span", class_="pre-annotation-badge") is None
        note = soup.find("form", {"data-schema-name": "sentiment"}).find(
            "p", class_="pre-annotation-note")
        assert note.get_text(" ", strip=True) == "Low model confidence: check this answer."
        assert not soup.find_all(attrs={"disabled": True})


class TestRefusal:

    def _refusal(self, per_schema, cleared=(), complete_set=True, allow=False):
        manager = _manager(allow_modification=allow)
        with patch.object(manager, "locked_pre_annotations",
                          return_value={"topics": {"price": "price", "service": "service"},
                                        "level": {"slider": "7"}}):
            return manager.pre_annotation_lock_refusal("u", "i1", per_schema, cleared,
                                                       complete_set)

    def test_unchanged_is_allowed(self):
        assert self._refusal({"topics": {"price": "price", "service": "service"},
                              "level": {"slider": "7.0"}, "other": {"x": "y"}}) is None

    def test_a_change_is_refused(self):
        assert "pre-filled by a model" in self._refusal({"topics": {"price": "price"}})
        assert self._refusal({"level": {"slider": "3"}})

    def test_clearing_is_refused(self):
        assert self._refusal({}, cleared=["topics"])

    def test_one_input_format(self):
        assert self._refusal({"topics": {"price": "price"}}, complete_set=False) is None
        assert self._refusal({"topics": {"quality": "quality"}}, complete_set=False)
        assert self._refusal({"topics": {"price": ""}}, complete_set=False)

    def test_nothing_is_refused_when_modification_is_allowed(self):
        assert self._refusal({"topics": {}}, allow=True) is None


class TestAgreementRefresh:

    @pytest.mark.parametrize("block, seconds", [
        (None, 0),
        ({}, 0),
        ({"refresh_interval": 60}, 60),
        ({"refresh_interval": 60, "enabled": False}, 0),
        ({"refresh_interval": 5}, 0),
        ({"refresh_interval": True}, 0),
    ])
    def test_seconds(self, block, seconds):
        from potato.admin import agreement_refresh_seconds
        config = {} if block is None else {"agreement_metrics": block}
        assert agreement_refresh_seconds(config) == seconds


def test_a_radio_lock_keeps_the_option_the_page_checks():
    """Of several predicted names the page checks each in scheme order and
    the browser keeps the last; the lock kept the last in prediction order."""
    from potato.quality_control import seeded_label_values
    scheme = {"annotation_type": "radio", "name": "s",
              "labels": ["positive", "negative", "neutral"]}
    assert seeded_label_values(scheme, ["negative", "positive"]) == {"negative": "negative"}


def test_a_text_prediction_record_prefills_its_label_not_its_repr():
    from potato.quality_control import prelabel_text, seeded_label_values
    scheme = {"annotation_type": "text", "name": "t"}
    record = {"label": "hello", "confidence": 0.3}
    assert prelabel_text(record) == "hello"
    assert seeded_label_values(scheme, record) == {"text_box": "hello"}


def test_seeds_in_effect_follows_what_is_stored():
    from potato.quality_control import seeds_in_effect
    schemes = {"a": {"annotation_type": "radio", "labels": ["x", "y"]},
               "b": {"annotation_type": "radio", "labels": ["x", "y"]}}
    pre = {"a": "x", "b": "y"}
    assert seeds_in_effect(schemes, {}, pre) == {"a", "b"}
    assert seeds_in_effect(schemes, {"a": {"x": "x"}}, pre) == {"a"}
    assert seeds_in_effect(schemes, {"a": {"y": "y"}}, pre) == set()
