"""Only a first-try correct answer counts toward passing training.

With retries allowed (the default) every question was eventually answered
correctly, and a correct retry counted, so `min_correct` was met by anyone who
tried each option in turn: with the default settings nobody failed training.
`passing_criteria.count_retries: true` keeps the old scoring.
"""

import copy
import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

GOLD = {"t1": "positive", "t2": "negative", "t3": "positive"}
WRONG = {"positive": "negative", "negative": "positive"}


class TestFirstAttemptScoring:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("training_first_attempt")
        create_test_data_file(d, [{"id": "item_1", "text": "Item 1"}])
        with open(os.path.join(d, "training_data.json"), "w") as f:
            json.dump({"training_instances": [
                {"id": tid, "text": f"Practice {tid}",
                 "correct_answers": {"sentiment": gold}, "explanation": "Because."}
                for tid, gold in GOLD.items()]}, f)
        cfg = create_test_config(
            d, [{"annotation_type": "radio", "name": "sentiment",
                 "description": "Sentiment?", "labels": ["positive", "negative"]}],
            data_files=["test_data.jsonl"],
            annotation_task_name="Training First Attempt",
            phases={"order": ["training", "annotation"], "training": {"type": "training"}},
            additional_config={"training": {
                "enabled": True, "data_file": "training_data.json", "allow_retry": True}})
        srv = FlaskTestServer(port=find_free_port(), config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.base = srv.base_url
        yield
        srv.stop()
        cleanup_test_directory(d)

    @pytest.fixture
    def training(self):
        """Set this test's training settings on the live config, then restore them."""
        from potato.server_utils.config_module import config
        saved = copy.deepcopy(config["training"])

        def apply(**settings):
            config["training"].update(settings)
        yield apply
        config["training"].clear()
        config["training"].update(saved)

    def _login(self, user):
        s = requests.Session()
        s.post(f"{self.base}/register", data={"email": user, "pass": "pw"}, timeout=10)
        s.post(f"{self.base}/auth", data={"email": user, "pass": "pw"}, timeout=10)
        s.get(f"{self.base}/", timeout=10)
        return s

    def _answer(self, s, tid, right):
        label = GOLD[tid] if right else WRONG[GOLD[tid]]
        s.post(f"{self.base}/updateinstance", timeout=10, headers={"Origin": self.base},
               json={"instance_id": "__phase_page__",
                     "annotations": {f"sentiment:{label}": label}, "span_annotations": []})
        s.post(f"{self.base}/annotate", timeout=10, headers={"Origin": self.base},
               json={"action": "next_instance", "instance_id": "__phase_page__"})
        return s.get(f"{self.base}/", timeout=10).text

    @staticmethod
    def _state(user):
        from potato.user_state_management import get_user_state_manager
        us = get_user_state_manager().get_user_state(user)
        return us.get_phase().name.lower(), us.get_training_state()

    def test_retrying_into_every_answer_no_longer_passes(self, training):
        # Defaults: min_correct is every question, retries allowed, move_to_done.
        training(passing_criteria={})
        s = self._login("fa_brute")
        page = self._answer(s, "t1", right=False)
        phase, ts = self._state("fa_brute")
        # Three first tries are needed and only two remain, so the task ends at
        # the mistake: a retry here could never count, and offering one sent
        # the worker from "Try Again" straight to "Training Not Passed".
        assert ts.failed and phase == "done", page[:1500]
        assert "Try Again" not in page
        assert ts.get_scored_correct_count() == 0

    def test_the_result_page_explains_the_question_that_ended_it(self, training):
        training(passing_criteria={})
        s = self._login("fa_explained")
        s.post(f"{self.base}/updateinstance", timeout=10, headers={"Origin": self.base},
               json={"instance_id": "__phase_page__",
                     "annotations": {"sentiment:negative": "negative"},
                     "span_annotations": []})
        r = s.post(f"{self.base}/annotate", timeout=10, headers={"Origin": self.base},
                   json={"action": "next_instance", "instance_id": "__phase_page__"})
        assert "on the first try" in r.text and "Because." in r.text, r.text[:2000]

    def test_a_counted_retry_is_still_offered(self, training):
        # With count_retries the question can still be rescued, so not lost.
        training(passing_criteria={"count_retries": True})
        s = self._login("fa_rescue")
        self._answer(s, "t1", right=False)
        phase, ts = self._state("fa_rescue")
        assert phase == "training" and not ts.failed

    def test_without_retries_a_mistake_moves_on_when_passing_is_still_possible(
            self, training):
        # A wrong answer ended the task under move_to_done whatever min_correct
        # said, so 2-of-3 failed on one mistake.
        training(passing_criteria={"min_correct": 2}, allow_retry=False)
        s = self._login("fa_noretry")
        page = self._answer(s, "t1", right=False)
        assert "Practice t2" in page, page[:1500]
        self._answer(s, "t2", right=True)
        self._answer(s, "t3", right=True)
        phase, ts = self._state("fa_noretry")
        assert ts.passed and phase == "annotation"

    def test_without_retries_a_settling_mistake_ends_it(self, training):
        training(passing_criteria={"min_correct": 3}, allow_retry=False)
        s = self._login("fa_noretry_lost")
        self._answer(s, "t1", right=False)
        phase, ts = self._state("fa_noretry_lost")
        assert ts.failed and phase == "done"

    def test_right_first_time_still_passes(self, training):
        training(passing_criteria={})
        s = self._login("fa_clean")
        for tid in GOLD:
            self._answer(s, tid, right=True)
        phase, ts = self._state("fa_clean")
        assert ts.passed and phase == "annotation"

    def test_count_retries_keeps_the_old_scoring(self, training):
        training(passing_criteria={"count_retries": True})
        s = self._login("fa_legacy")
        self._answer(s, "t1", right=False)
        self._answer(s, "t1", right=True)
        self._answer(s, "t2", right=True)
        self._answer(s, "t3", right=True)
        phase, ts = self._state("fa_legacy")
        assert ts.passed and phase == "annotation"

    def test_a_retry_that_does_not_count_says_so(self, training):
        training(passing_criteria={"min_correct": 1})
        s = self._login("fa_told")
        self._answer(s, "t1", right=False)
        page = self._answer(s, "t1", right=True)
        assert "Only first answers count toward passing" in page
        assert "Practice t2" in page          # still reachable: carries on
        # The on-page count is the scored one, not the retried one.
        assert "Correct:\n" in page or "Correct:" in page
        progress = page.split("training-progress-score", 1)[1][:300]
        assert " 0" in progress.split("&middot;")[0], progress
        page = self._answer(s, "t2", right=True)
        phase, ts = self._state("fa_told")
        assert ts.passed and phase == "annotation"

    def test_a_round_that_will_be_repeated_is_played_to_the_end(self, training):
        training(passing_criteria={"min_correct": 3}, failure_action="repeat_training")
        s = self._login("fa_repeat")
        self._answer(s, "t1", right=False)
        page = self._answer(s, "t1", right=True)
        assert "Practice t2" in page          # lost, but sees every question
        self._answer(s, "t2", right=True)
        page = self._answer(s, "t3", right=True)
        phase, ts = self._state("fa_repeat")
        assert phase == "training" and not ts.failed and ts.rounds_started == 2
        assert "on the first try" in page and "Practice t1" in page

    def test_the_last_round_ends_as_soon_as_it_is_lost(self, training):
        training(passing_criteria={"min_correct": 3, "max_attempts": 1},
                 failure_action="repeat_training")
        s = self._login("fa_lastround")
        self._answer(s, "t1", right=False)
        phase, ts = self._state("fa_lastround")
        assert ts.failed and phase == "done"


class TestScoringFromSavedState:
    def test_a_state_saved_before_the_change_scores_first_tries(self):
        from potato.user_state_management import TrainingState
        ts = TrainingState.from_dict({
            "total_correct": 3,
            "completed_questions": {
                "t1": {"correct": True, "attempts": 1},
                "t2": {"correct": True, "attempts": 3},
                "t3": {"correct": True, "attempts": 1},
                "t4": {"correct": False, "attempts": 2}}})
        assert ts.get_scored_correct_count() == 2
        assert ts.get_scored_correct_count(count_retries=True) == 3

    @pytest.mark.parametrize("cfg,expected", [
        ({}, False), ({"training": {}}, False),
        ({"training": {"passing_criteria": {"count_retries": True}}}, True),
        ({"training": {"passing_criteria": {"count_retries": "yes"}}}, False),
        ({"training": {"passing_criteria": None}}, False)])
    def test_counts_retries_reads_only_a_true_setting(self, cfg, expected):
        from potato.user_state_management import TrainingState
        assert TrainingState.counts_retries(cfg) is expected

    def test_a_non_boolean_count_retries_is_refused(self):
        from potato.server_utils.config_module import (ConfigValidationError,
                                                       validate_training_config)
        d = create_test_directory("training_count_retries_validation")
        try:
            with open(os.path.join(d, "t.json"), "w") as f:
                json.dump({"training_instances": [{"id": "t1", "text": "x",
                           "correct_answers": {"s": "a"}}]}, f)
            for value, refused in (("yes", True), (True, False), (False, False)):
                cfg = {"training": {"enabled": True, "data_file": "t.json",
                                    "passing_criteria": {"count_retries": value}}}
                if refused:
                    with pytest.raises(ConfigValidationError, match="count_retries"):
                        validate_training_config(cfg, project_dir=d)
                else:
                    validate_training_config(cfg, project_dir=d)
            # `potato start` and `potato validate` both report this as a
            # configuration error, not a traceback from data loading.
            with pytest.raises(ConfigValidationError, match="min_correct is 2.*1 question"):
                validate_training_config({"training": {
                    "enabled": True, "data_file": "t.json",
                    "passing_criteria": {"min_correct": 2}}}, project_dir=d)
        finally:
            cleanup_test_directory(d)

    def test_the_methods_text_says_which_answers_counted(self):
        from potato.paper import report
        from tests.unit.test_paper_data_quality import STYLE, metrics_for

        def text(criteria):
            return report.data_quality_paragraph(metrics_for({"training": {
                "enabled": True, "passing_criteria": criteria}}), STYLE)
        assert "3 correct answers on the first try" in text({"min_correct": 3})
        assert "a correct retry counted" in text({"min_correct": 3,
                                                  "count_retries": True})
        # Unset min_correct means every question: the strictest screen.
        assert "perfect score on the first try" in text({})
        assert "perfect score" not in text({"count_retries": True})


class TestTheTrainingDataIsCheckedAtStartup:
    @pytest.fixture
    def study(self):
        d = create_test_directory("training_min_correct_startup")
        path = os.path.join(d, "t.json")
        with open(path, "w") as f:
            json.dump({"training_instances": [
                {"id": f"t{i}", "text": "x", "correct_answers": {"s": "a"}}
                for i in (1, 2, 3)]}, f)
        yield path
        from potato.flask_server import load_training_data
        load_training_data({})
        cleanup_test_directory(d)

    @staticmethod
    def _config(path, criteria):
        return {"training": {"enabled": True, "data_file": path,
                             "passing_criteria": criteria},
                "annotation_schemes": [{"name": "s", "annotation_type": "radio",
                                        "labels": ["a", "b"]}]}

    def test_a_min_correct_no_one_can_reach_is_refused(self, study):
        from potato.flask_server import load_training_data
        with pytest.raises(Exception, match="min_correct is 4.*3 question"):
            load_training_data(self._config(study, {"min_correct": 4}))
        load_training_data(self._config(study, {"min_correct": 3}))

    def test_the_log_states_the_rule_in_force(self, study, caplog):
        import logging
        from potato.flask_server import load_training_data
        with caplog.at_level(logging.INFO):
            load_training_data(self._config(study, {}))
        assert "all 3 question(s) answered correctly on the first try" in caplog.text
        caplog.clear()
        with caplog.at_level(logging.INFO):
            load_training_data(self._config(study, {"min_correct": 2,
                                                    "count_retries": True}))
        assert "2 of 3 question(s) answered correctly, retries counted" in caplog.text
