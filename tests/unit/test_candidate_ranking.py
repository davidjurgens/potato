"""Candidate ranking (AI assistance wave 2, idea 9): order averaging across
two presentations, the mention mark, the per-question limit, gates and the
record."""

from unittest.mock import patch

import pytest

from potato.ai import candidate_ranking as cr
from potato.ai.decision_endpoint import DecisionAnswer
from potato.ai.exposure import exposures


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    """The per-annotator throttle is tested in test_ai_assist_hardening.py;
    here calls come faster than it allows."""
    monkeypatch.setattr(cr, "MIN_INTERVAL", 0.0)
    cr._last_call.clear()
    cr._per_item.clear()

TEXT = "Ann met Bea at the bank. She paid the fee."


class Endpoint:
    max_options = 52

    def __init__(self, scores, first_bonus=0.0):
        self.scores, self.first_bonus, self.calls = scores, first_bonus, []

    def decide(self, state, questions):
        q = questions[0]
        self.calls.append((state, q))
        raw = {o: self.scores.get(o.split(" (")[0], 0.01) for o in q.options}
        raw[q.options[0]] += self.first_bonus        # a model that favours the first option
        total = sum(raw.values())
        probs = {o: v / total for o, v in raw.items()}
        top = max(probs, key=probs.get)
        return [DecisionAnswer(q.id, top, probs[top], probs)]


class Assist:
    model_version = "laya:test"

    def __init__(self, endpoint):
        self._endpoint = endpoint

    def endpoint(self):
        return self._endpoint

    def _text(self, iid):
        return TEXT


class Span:
    def __init__(self, start, end):
        self.start, self.end = start, end

    def get_start(self):
        return self.start

    def get_end(self):
        return self.end


class State:
    """An annotator who saved spans at these offsets on every item."""

    def __init__(self, spans=((0, 3), (8, 11), (15, 23), (25, 28))):
        self.spans = [Span(*o) for o in spans]
        self.instance_id_to_behavioral_data = {}

    def get_span_annotations(self, iid):
        return {s: 1 for s in self.spans}


def _config(**extra):
    return {"annotation_schemes": [],
            "decision_assist": {"enabled": True, "candidate_ranking": {"enabled": True, **extra}}}


CANDS = [{"id": "s1", "text": "Ann", "start": 0, "end": 3},
         {"id": "s2", "text": "Bea", "start": 8, "end": 11},
         {"id": "s3", "text": "the bank", "start": 15, "end": 23}]


@pytest.fixture(autouse=True)
def plain():
    cr._cache.clear()
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: i == "held"):
        yield


def test_candidates_come_back_in_the_models_order_and_are_recorded():
    state = State()
    assist = Assist(Endpoint({"Bea": 0.6, "Ann": 0.3, "the bank": 0.1}))
    result = cr.ranking(_config(), state, "u1", "i1", "coreference", "She", CANDS, assist, 25, 28)
    assert result["order"] == ["s2", "s1", "s3"] and result["chips"] == 3
    [record] = exposures(state, "i1", "candidate_ranking")
    assert record["top"] == ["s2", "s1", "s3"] and record["timing"] == "before_answer"
    state_text, question = assist._endpoint.calls[0]
    assert "[[She]] paid" in state_text and "[[She]]" in question.text


def test_asking_in_both_orders_cancels_a_first_position_bias():
    # Alone, the bonus would put whichever candidate is listed first on top.
    endpoint = Endpoint({"Ann": 0.3, "Bea": 0.35, "the bank": 0.35}, first_bonus=0.5)
    order = cr.rank(_config(), Assist(endpoint), "i1", "entity", "Bea", CANDS)
    assert [q.options for _s, q in endpoint.calls] == [["Ann", "Bea", "the bank"],
                                                       ["the bank", "Bea", "Ann"]]
    assert order[-1] == "s2" and set(order[:2]) == {"s1", "s3"}


def test_candidates_past_the_limit_keep_their_search_order_after_the_ranked_ones():
    endpoint = Endpoint({"Bea": 0.9})
    many = [{"id": f"c{i}", "text": f"term {i}"} for i in range(4)] + [{"id": "b", "text": "Bea"}]
    order = cr.rank(_config(max_candidates=3), Assist(endpoint), "i1", "ontology", "", many)
    assert order[3:] == ["c3", "b"] and len(endpoint.calls[0][1].options) == 3


def test_duplicate_labels_are_told_apart_by_id():
    options = cr._options([{"id": "Q1", "text": "Paris"}, {"id": "Q2", "text": "Paris"}])
    assert options == {"Paris": "Q1", "Paris (Q2)": "Q2"}


def test_the_mark_stays_inside_the_window_the_model_reads():
    text = "x" * 10000 + "target" + "y" * 10000
    marked = cr.marked_text(text, 10000, 10006)
    assert "[[target]]" in marked and len(marked) <= cr.MAX_STATE_CHARS


@pytest.mark.parametrize("case", ["held", "kind off", "one candidate", "off"])
def test_gates(case):
    config = _config(kinds=["entity"]) if case == "kind off" else _config()
    if case == "off":
        config["decision_assist"]["candidate_ranking"]["enabled"] = False
    endpoint = Endpoint({"Bea": 0.9})
    cands = CANDS[:1] if case == "one candidate" else CANDS
    iid = "held" if case == "held" else "i1"
    assert cr.ranking(config, State(), "u1", iid, "coreference", "She", cands,
                      Assist(endpoint))["order"] == []
    assert endpoint.calls == []


@pytest.mark.parametrize("block, match", [({"kinds": ["people"]}, "kinds"), ({"chips": 0}, "chips")])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        cr.validate({"decision_assist": {"candidate_ranking": block}})



# -- what the page may ask (potato-skill review) --------------------------------

LABELLED = {"annotation_schemes": [{"name": "sentiment", "annotation_type": "radio",
                                    "labels": ["positive", "negative", "neutral"]}],
            "decision_assist": {"enabled": True, "candidate_ranking": {"enabled": True}}}


def test_a_list_of_a_schemes_labels_is_refused():
    endpoint = Endpoint({"Bea": 0.9})
    labels = [{"id": "a", "text": "Positive"}, {"id": "b", "text": "negative"}]
    result = cr.ranking(LABELLED, State(), "u1", "i1", "entity", "", labels, Assist(endpoint), 25, 28)
    assert result == {"order": [], "reason": "the candidates are a scheme's labels"}
    assert endpoint.calls == []


@pytest.mark.parametrize("kind, start, end, cands, reason", [
    ("coreference", 0, 43, CANDS, "the mention is not a saved span"),          # the whole item
    ("entity", None, None, CANDS, "the mention is not a saved span"),
    ("coreference", 25, 28, CANDS[:2] + [{"id": "x", "text": "fee", "start": 38, "end": 41}],
     "a candidate is not a saved earlier span"),
    ("coreference", 8, 11, CANDS, "a candidate is not a saved earlier span"),  # the bank is later
])
def test_mentions_and_antecedents_must_be_saved_spans(kind, start, end, cands, reason):
    endpoint = Endpoint({"Bea": 0.9})
    result = cr.ranking(_config(), State(), "u1", "i1", kind, "She", cands, Assist(endpoint), start, end)
    assert result["reason"] == reason and endpoint.calls == []


def test_the_server_takes_mention_texts_from_the_item_not_the_page():
    endpoint = Endpoint({"Bea": 0.9})
    forged = [dict(c, text="positive") if c["id"] == "s1" else c for c in CANDS]
    cr.ranking(_config(), State(), "u1", "i1", "coreference", "anything", forged,
               Assist(endpoint), 25, 28)
    state_text, question = endpoint.calls[0]
    assert sorted(question.options) == ["Ann", "Bea", "the bank"]
    assert "[[She]]" in state_text and "[[She]]" in question.text


def test_ontology_candidates_must_be_terms_of_the_schemes_ontology():
    config = {"annotation_schemes": [{"name": "cells", "annotation_type": "radio", "labels": [],
                                      "label_source": {"ontology": "scl", "service": "file",
                                                       "file": "x.obo"}}],
              "decision_assist": {"enabled": True, "candidate_ranking": {"enabled": True}}}

    class Source:
        def get_term(self, obo_id):
            return {"T:1": {"label": "T cell", "definition": "A lymphocyte."},
                    "T:2": {"label": "B cell"}}.get(obo_id)

    endpoint = Endpoint({"T cell: A lymphocyte.": 0.9})
    with patch("potato.ontology.source.source_for_scheme", lambda scheme, cfg: Source()):
        bad = cr.ranking(config, State(), "u1", "i1", "ontology", "",
                         [{"id": "T:1", "text": "T cell"}, {"id": "Z:9", "text": "made up"}],
                         Assist(endpoint), scheme_name="cells")
        good = cr.ranking(config, State(), "u1", "i1", "ontology", "item text as anchor",
                          [{"id": "T:1", "text": "x"}, {"id": "T:2", "text": "y"}],
                          Assist(endpoint), scheme_name="cells")
    assert bad["reason"] == "a candidate is not a term of the scheme's ontology"
    assert good["order"][0] == "T:1"
    _state, question = endpoint.calls[0]
    assert question.options == ["T cell: A lymphocyte.", "B cell"]
    assert "item text as anchor" not in question.text
