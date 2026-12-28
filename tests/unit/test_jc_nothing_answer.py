"""A multiselect question with no "nothing applies" label.

An annotator who ticks nothing stores no labels, the same as one who skipped
the question, so the report leaves those answers out and a judge that selects
nothing can never be scored as right. The author is told at startup and in the
report, and can add a label such as "None of these".
"""

import logging
import os

import pytest

from potato.judge_calibration.manager import JudgeCalibrationManager
from potato.judge_calibration.report import build_report, offers_nothing_answer, render_html
from tests.helpers.test_utils import create_test_directory

TAGS = {"name": "tags", "annotation_type": "multiselect", "description": "Tags",
        "labels": ["spam", "abuse"]}
TAGS_WITH_NONE = dict(TAGS, labels=["spam", "abuse", "None of these"])
SENT = {"name": "sent", "annotation_type": "radio", "description": "Sentiment",
        "labels": ["pos", "neg"]}


def _manager(schemes, name):
    d = create_test_directory(f"jc_nothing_answer_{name}")
    return JudgeCalibrationManager({
        "annotation_schemes": schemes,
        "judge_calibration": {
            "enabled": True,
            "models": [{"endpoint_type": "openai", "model": "m1", "temperature": 0.7}],
            "state_dir": os.path.join(d, "state"),
            "output": {"dir": os.path.join(d, "out")},
        },
    })


@pytest.mark.parametrize("label", [
    "None of these", "None_of_the_above", "none_of_these", "(none)", "Other / none",
    "N/A", "n/a", "N.A.", "NA", "Not applicable", "not_applicable",
    "nothing applies", "nothing_applies", "Neither", "Does not apply",
    "No issues", "no_emotion",
])
def test_a_nothing_label_is_recognized(label):
    assert offers_nothing_answer(["spam", label])


@pytest.mark.parametrize("label", [
    "spam", "Other", "Nonexistent", "Nonetheless", "Nothingness", "Notable",
    "Neitherland", "NA region", "Na (sodium)", "No smoking area sign",
])
def test_other_labels_are_not(label):
    assert not offers_nothing_answer(["spam", label])


class TestStartupWarning:
    def test_a_multiselect_without_one_is_named(self, caplog):
        with caplog.at_level(logging.WARNING, logger="potato.judge_calibration.manager"):
            _manager([TAGS, SENT], "warn")
        warned = [r.getMessage() for r in caplog.records if "nothing applies" in r.getMessage()]
        assert len(warned) == 1 and "'tags'" in warned[0]

    def test_no_warning_when_it_has_one(self, caplog):
        with caplog.at_level(logging.WARNING, logger="potato.judge_calibration.manager"):
            _manager([TAGS_WITH_NONE, SENT], "quiet")
        assert not [r for r in caplog.records if "nothing applies" in r.getMessage()]


class TestReportNote:
    @pytest.fixture(autouse=True)
    def no_users(self, monkeypatch):
        class USM:
            def get_all_users(self):
                return []
        monkeypatch.setattr("potato.user_state_management.get_user_state_manager", lambda: USM())

    def test_the_report_says_so(self):
        report = build_report(_manager([TAGS, SENT], "report"))
        assert "nothing applies" in report["schemas"]["tags"]["note"]
        assert "note" not in report["schemas"]["sent"]
        html = render_html(report)
        assert html.count("class='note'") == 1
        assert "None of these" in html

    def test_no_note_when_it_has_one(self):
        report = build_report(_manager([TAGS_WITH_NONE], "report_quiet"))
        assert "note" not in report["schemas"]["tags"]
