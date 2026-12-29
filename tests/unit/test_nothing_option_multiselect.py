"""
"None of these apply" on a multiselect (nothing_option, opt-in).

An annotator who ticks no label on a multiselect looks the same as one who
skipped it. With `nothing_option` set, a checkbox records "nothing applies"
apart from the labels, so judge calibration and agreement can score an empty
answer. Without it, a multiselect behaves as before: no checkbox, and a
required one needs a ticked label.
"""

from potato.item_state_management import Label
from potato.server_utils.iaa import dispatcher
from potato.server_utils.schemas.nothing_option import (
    nothing_option_text, offers_nothing_option)
from tests.unit.test_iaa_dispatcher_gathering import (
    FakeISM, FakeUSM, FakeUserState)
from tests.unit.test_nothing_option import IID, _state, _unsatisfied

TOPICS = {"annotation_type": "multiselect", "name": "topics",
          "description": "Which topics come up?", "labels": ["sport", "politics"]}
OFFERED = {**TOPICS, "nothing_option": True}


class TestWhenItIsOffered:
    def test_only_when_the_scheme_asks(self):
        assert not offers_nothing_option(TOPICS)
        assert not offers_nothing_option({**TOPICS, "required": True})
        assert not offers_nothing_option({**TOPICS, "nothing_option": False})
        assert not offers_nothing_option({**TOPICS, "nothing_option": "  "})

    def test_required_or_not(self):
        assert nothing_option_text(OFFERED) == "None of these apply"
        assert nothing_option_text({**OFFERED, "required": True}) == "None of these apply"

    def test_its_own_text(self):
        assert nothing_option_text({**TOPICS, "nothing_option": "No topic"}) == "No topic"

    def test_the_page_shows_it_inside_the_form(self):
        from potato.server_utils.schemas.registry import schema_registry
        html, _ = schema_registry.generate(dict(OFFERED))
        box = html.index('class="nothing-here-checkbox"')
        assert html.index('<form') < box < html.rindex('</form>')
        assert "None of these apply" in html
        plain, _ = schema_registry.generate(dict(TOPICS))
        assert "nothing-here-checkbox" not in plain


class TestTheGate:
    def test_it_answers_a_required_multiselect(self):
        scheme = {**OFFERED, "required": True}
        us = _state()
        assert _unsatisfied([scheme], us) == ["topics"]
        us.set_nothing_schemas(IID, ["topics"])
        assert _unsatisfied([scheme], us) == []

    def test_not_without_the_option(self):
        scheme = {**TOPICS, "required": True}
        us = _state()
        us.set_nothing_schemas(IID, ["topics"])
        assert _unsatisfied([scheme], us) == ["topics"]


# --- judge calibration ------------------------------------------------------

class _User:
    def __init__(self, uid, labels, nothing=()):
        self.uid, self.labels, self.nothing = uid, labels, dict(nothing)

    def get_user_id(self):
        return self.uid

    def get_annotated_instance_ids(self):
        return set(self.labels) | set(self.nothing)

    def get_label_annotations(self, iid):
        return {Label("topics", name): "true" for name in self.labels.get(iid, ())}

    def get_nothing_schemas(self, iid):
        return set(self.nothing.get(iid, ()))


class _USM:
    def __init__(self, users):
        self.users = users

    def get_all_users(self):
        return self.users


def _human_labels(monkeypatch, scheme, users):
    from potato.judge_calibration.report import collect_metric_inputs
    from potato.judge_calibration.storage import ResultStore
    monkeypatch.setattr("potato.user_state_management.get_user_state_manager",
                        lambda: _USM(users))
    return collect_metric_inputs(ResultStore(state_dir=None), scheme)[2]


class TestJudgeCalibration:
    USERS = [_User("h1", {"i1": ["sport"]}, {"i2": ["topics"]}),
             _User("h2", {"i1": ["sport"]})]

    def test_nothing_applies_is_an_empty_answer(self, monkeypatch):
        human = _human_labels(monkeypatch, OFFERED, self.USERS)
        assert human["h1"] == {"i1": ["sport"], "i2": []}
        # h2 did not answer i2: skipped, not empty.
        assert human["h2"] == {"i1": ["sport"]}

    def test_without_the_option_it_is_not_read(self, monkeypatch):
        human = _human_labels(monkeypatch, TOPICS, self.USERS)
        assert human["h1"] == {"i1": ["sport"]}

    def test_a_judge_that_selects_nothing_is_scored_right(self):
        from potato.judge_calibration.metrics import compute_multiselect_report
        report = compute_multiselect_report(
            "topics", ["sport", "politics"],
            llm_modal={"m": {"i1": ["sport"], "i2": []}},
            llm_conf={"m": {"i1": 0.9, "i2": 0.9}},
            human_labels={"h1": {"i1": ["sport"], "i2": []}})
        assert report["per_model"]["m"]["exact_match_accuracy"] == 1.0
        assert report["per_model"]["m"]["n"] == 2

    def test_no_warning_or_note_when_it_is_offered(self):
        from potato.judge_calibration.report import (
            NO_NOTHING_ANSWER_NOTE, offers_nothing_answer)
        assert offers_nothing_answer(["sport", "politics"], OFFERED)
        assert not offers_nothing_answer(["sport", "politics"], TOPICS)
        assert "nothing_option: true" in NO_NOTHING_ANSWER_NOTE


# --- agreement ---------------------------------------------------------------

class _State(FakeUserState):
    def __init__(self, per_item, nothing=()):
        super().__init__(per_item)
        self.nothing = dict(nothing)

    def get_nothing_schemas(self, iid):
        return set(self.nothing.get(iid, ()))


def _metrics(scheme, a_nothing):
    # i1: both tick sport. i2: a says "none of these", b ticks nothing either
    # way (also "none of these").
    states = {
        "a": _State({"i1": {("topics", "sport"): "true"}}, {"i2": a_nothing}),
        "b": _State({"i1": {("topics", "sport"): "true"}}, {"i2": ["topics"]}),
    }
    report = dispatcher.compute_overlap_iaa(
        FakeISM(["i1", "i2"], ["a", "b"]), FakeUSM(states),
        {"annotation_schemes": [scheme]})
    return report["schemas"]["topics"]["metrics"]


class TestAgreement:
    def test_two_who_found_nothing_agree(self):
        m = _metrics(OFFERED, ["topics"])
        assert m["n_items"] == 2 and m["mean_jaccard"] == 1.0

    def test_one_label_against_nothing_disagrees(self):
        states = {
            "a": _State({"i1": {("topics", "sport"): "true"},
                         "i2": {("topics", "politics"): "true"}}),
            "b": _State({"i1": {("topics", "sport"): "true"}}, {"i2": ["topics"]}),
        }
        report = dispatcher.compute_overlap_iaa(
            FakeISM(["i1", "i2"], ["a", "b"]), FakeUSM(states),
            {"annotation_schemes": [OFFERED]})
        m = report["schemas"]["topics"]["metrics"]
        assert m["n_items"] == 2 and m["mean_jaccard"] == 0.5

    def test_without_the_option_the_empty_item_is_left_out(self):
        m = _metrics(TOPICS, ["topics"])
        assert m["n_items"] == 1
