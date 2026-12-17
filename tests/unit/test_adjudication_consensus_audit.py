"""Majority consensus and the audit sample of agreed items."""

import pytest

from potato.adjudication import AdjudicationDecision, AdjudicationManager
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SCHEMES = [{"annotation_type": "radio", "name": "stance",
            "labels": ["favor", "against", "none"]},
           {"annotation_type": "text", "name": "note"}]


@pytest.fixture
def out():
    path = create_test_directory("adjudication_consensus_audit")
    yield path
    cleanup_test_directory(path)


def _manager(out, **adj):
    block = {"enabled": True, "adjudicator_users": ["adj"]}
    block.update(adj)
    return AdjudicationManager({"adjudication": block, "annotation_schemes": SCHEMES,
                                "output_annotation_dir": out})


def _votes(*labels):
    return {f"r{i}": {"stance": {label: label}} for i, label in enumerate(labels)}


class TestMajority:
    def test_two_of_three_settle_a_one_answer_scheme(self, out):
        labels, voters = _manager(out, consensus="majority")._majority_labels(
            _votes("favor", "favor", "against"), ["stance"])
        assert labels == {"stance": {"favor": "favor"}}
        assert voters == {"r0", "r1"}

    def test_a_three_way_split_is_not_settled(self, out):
        assert _manager(out, consensus="majority")._majority_labels(
            _votes("favor", "against", "none"), ["stance"]) is None

    def test_half_is_not_a_majority(self, out):
        assert _manager(out, consensus="majority")._majority_labels(
            _votes("favor", "favor", "against", "against"), ["stance"]) is None

    def test_a_free_text_scheme_still_has_to_be_unanimous(self, out):
        votes = {"a": {"note": {"text_box": "x"}}, "b": {"note": {"text_box": "x"}},
                 "c": {"note": {"text_box": "y"}}}
        assert _manager(out, consensus="majority")._majority_labels(
            votes, ["note"]) is None

    def test_majority_counts_as_agreement_only_when_configured(self, out):
        votes = _votes("favor", "favor", "against")
        assert _manager(out, consensus="majority")._agreed(0.33, votes, ["stance"])
        assert not _manager(out)._agreed(0.33, votes, ["stance"])


class TestAuditSample:
    def test_the_draw_is_stable_and_near_the_rate(self, out):
        mgr = _manager(out, audit_unanimous_rate=0.2, audit_seed=7)
        ids = [f"item_{i}" for i in range(2000)]
        first = [i for i in ids if mgr._in_audit_sample(i)]
        again = [i for i in ids if _manager(out, audit_unanimous_rate=0.2,
                                            audit_seed=7)._in_audit_sample(i)]
        assert first == again
        assert 300 < len(first) < 500

    def test_another_seed_draws_another_sample(self, out):
        ids = [f"item_{i}" for i in range(200)]
        a = {i for i in ids if _manager(out, audit_unanimous_rate=0.5,
                                        audit_seed=1)._in_audit_sample(i)}
        b = {i for i in ids if _manager(out, audit_unanimous_rate=0.5,
                                        audit_seed=2)._in_audit_sample(i)}
        assert a != b

    def test_no_rate_draws_nothing(self, out):
        assert not _manager(out)._in_audit_sample("item_1")


class TestAuditFlagOnDecisions:
    def test_the_flag_survives_a_round_trip(self):
        d = AdjudicationDecision(
            instance_id="i", adjudicator_id="adj", timestamp="t",
            label_decisions={"stance": "favor"}, span_decisions=[], source={},
            confidence="high", notes="", error_taxonomy=[], audit=True)
        assert AdjudicationDecision.from_dict(d.to_dict()).audit is True

    def test_a_request_cannot_mark_a_decision_as_an_audit(self, out):
        mgr = _manager(out, audit_unanimous_rate=0.5)
        d = AdjudicationDecision(
            instance_id="not_queued", adjudicator_id="adj", timestamp="t",
            label_decisions={"stance": "favor"}, span_decisions=[], source={},
            confidence="high", notes="", error_taxonomy=[], audit=True)
        mgr.submit_decision(d)
        assert mgr.decisions["not_queued"].audit is False
