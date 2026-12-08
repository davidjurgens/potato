"""retrieval_relevance: annotators judge retrieved items; the retrieval
metrics score against their judgements.

The chain under test: the scheme stores ``{item_id: grade}``; curating a
dataset aggregates several annotators per item; ``set_precision`` and the
rest find those labels under the scheme's name in ``reference_outputs``.
"""

import json

import pytest

from potato.evaluators.retrieval import (
    MRREvaluator, NDCGEvaluator, SetPrecisionEvaluator, SetRecallEvaluator,
)
from potato.eval_datasets.annotation_aggregation import (
    aggregate_instance_annotations, consensus_reference_outputs,
)
from potato.server_utils.schemas.retrieval_relevance import (
    answer_problem, settings_problem,
)
from potato.trace_converter.retrieval import parse_relevance_answer, retrieval_set

SCHEME = {"annotation_type": "retrieval_relevance", "name": "doc_rel", "description": "d"}

TRACE = {
    "id": "t1",
    "retrieval": [
        retrieval_set([{"id": "a", "content": "A"}, {"id": "b", "content": "B"},
                       {"id": "c", "content": "C"}], query="q"),
    ],
}


def stored(grades):
    """The hidden-input value the page saves."""
    return json.dumps({"v": 1, "kind": "retrieval_relevance", "relevance": grades})


class TestSettings:
    def test_defaults_are_usable(self):
        assert settings_problem(SCHEME) is None

    @pytest.mark.parametrize("grades", [["only"], [], "relevant", ["a", "a"], ["a", " "],
                                        ["1", "2", "3", "4", "5", "6"]])
    def test_bad_grades_are_refused(self, grades):
        assert settings_problem({**SCHEME, "grades": grades})

    def test_three_grades_are_allowed(self):
        assert settings_problem({**SCHEME, "grades": ["no", "partly", "yes"]}) is None

    def test_retrieval_key_must_name_a_field(self):
        assert settings_problem({**SCHEME, "retrieval_key": ""})


class TestAnswerCheck:
    def test_a_valid_answer_is_kept(self):
        assert answer_problem(SCHEME, stored({"a": 1, "b": 0}), TRACE) is None

    def test_an_item_the_trace_did_not_retrieve_is_refused(self):
        problem = answer_problem(SCHEME, stored({"a": 1, "zzz": 1}), TRACE)
        assert problem and "'zzz'" in problem

    @pytest.mark.parametrize("grade", [2, -1, True, 0.5, "1"])
    def test_a_grade_outside_the_scale_is_refused(self, grade):
        assert answer_problem(SCHEME, stored({"a": grade}), TRACE)

    def test_the_top_grade_follows_the_configured_scale(self):
        three = {**SCHEME, "grades": ["no", "partly", "yes"]}
        assert answer_problem(three, stored({"a": 2}), TRACE) is None
        assert answer_problem(three, stored({"a": 3}), TRACE)

    @pytest.mark.parametrize("value", [
        "not json", json.dumps({"relevance": {"a": 1}}),
        json.dumps({"v": 1, "kind": "retrieval_relevance", "relevance": {"a": 1}, "x": 1}),
        json.dumps({"v": 1, "kind": "retrieval_relevance", "relevance": ["a"]}),
    ])
    def test_malformed_answers_are_refused(self, value):
        assert answer_problem(SCHEME, value, TRACE)

    def test_the_check_reads_the_configured_field(self):
        moved = {"id": "t", "docs": TRACE["retrieval"]}
        scheme = {**SCHEME, "retrieval_key": "docs"}
        assert answer_problem(scheme, stored({"a": 1}), moved) is None
        # The default field is absent here, so no item can be judged.
        assert answer_problem(SCHEME, stored({"a": 1}), moved)

    def test_the_save_paths_route_this_type_to_the_check(self):
        from potato.server_utils.selection_caps import JSON_ANSWER_TYPES, json_answer_problem
        assert "retrieval_relevance" in JSON_ANSWER_TYPES
        assert json_answer_problem(SCHEME, {"doc_rel": stored({"zzz": 1})}, None, TRACE)
        assert json_answer_problem(SCHEME, {"doc_rel": stored({"a": 1})}, None, TRACE) is None


class TestParse:
    def test_reads_the_string_the_dict_and_the_label_map(self):
        raw = stored({"a": 1})
        assert parse_relevance_answer(raw) == {"a": 1}
        assert parse_relevance_answer(json.loads(raw)) == {"a": 1}
        assert parse_relevance_answer({"doc_rel": raw}) == {"a": 1}

    def test_other_answers_are_not_relevance(self):
        assert parse_relevance_answer({"quality": "good"}) is None
        assert parse_relevance_answer(json.dumps({"relevance": {"a": 1}})) is None
        assert parse_relevance_answer("good") is None


def annotations(by_user):
    """A get_user_annotations over ``{user: {scheme: {label: value}}}``."""
    return lambda user, iid: by_user.get(user, {})


class TestAggregation:
    def test_each_item_takes_the_lower_median_of_its_grades(self):
        by_user = {
            "u1": {"doc_rel": {"doc_rel": stored({"a": 1, "b": 0, "c": 1})}},
            "u2": {"doc_rel": {"doc_rel": stored({"a": 1, "b": 1})}},
            "u3": {"doc_rel": {"doc_rel": stored({"a": 0, "b": 0})}},
        }
        ref, meta = aggregate_instance_annotations("t1", list(by_user), annotations(by_user))
        assert parse_relevance_answer(ref["doc_rel"]) == {"a": 1, "b": 0, "c": 1}
        votes = meta["votes"]["doc_rel"]
        assert votes["method"] == "per_item_median" and votes["annotators"] == 3
        assert votes["item_agreement"]["a"] == 0.6667

    def test_a_tie_goes_to_not_relevant(self):
        by_user = {"u1": {"doc_rel": {"doc_rel": stored({"a": 1})}},
                   "u2": {"doc_rel": {"doc_rel": stored({"a": 0})}}}
        ref, _ = aggregate_instance_annotations("t1", list(by_user), annotations(by_user))
        assert parse_relevance_answer(ref["doc_rel"]) == {"a": 0}

    def test_whole_answer_voting_would_have_found_no_majority(self):
        """Why per item: three different answers, so exact-match voting
        keeps whichever came first and drops the other two annotators."""
        by_user = {
            "u1": {"doc_rel": {"doc_rel": stored({"a": 1, "b": 0})}},
            "u2": {"doc_rel": {"doc_rel": stored({"a": 1, "c": 1})}},
            "u3": {"doc_rel": {"doc_rel": stored({"c": 1, "b": 0})}},
        }
        ref, _ = aggregate_instance_annotations("t1", list(by_user), annotations(by_user))
        assert parse_relevance_answer(ref["doc_rel"]) == {"a": 1, "b": 0, "c": 1}

    def test_other_schemes_still_vote_on_whole_answers(self):
        by_user = {"u1": {"q": {"good": "true"}}, "u2": {"q": {"good": "true"}},
                   "u3": {"q": {"bad": "true"}}}
        ref, meta = aggregate_instance_annotations("t1", list(by_user), annotations(by_user))
        assert ref["q"] == {"good": "true"}
        assert meta["votes"]["q"]["winner_votes"] == 2

    def test_dawid_skene_curation_votes_relevance_per_item_too(self):
        by_user = {
            "u1": {"doc_rel": {"doc_rel": stored({"a": 1, "b": 0})}},
            "u2": {"doc_rel": {"doc_rel": stored({"a": 1, "c": 1})}},
        }
        refs, meta = consensus_reference_outputs(["t1"], list(by_user), annotations(by_user))
        assert parse_relevance_answer(refs["t1"]["doc_rel"]) == {"a": 1, "b": 0, "c": 1}
        assert meta["reliability"]["doc_rel"] == {"method": "per_item_median"}


class TestMetricsReadAnnotatorLabels:
    def curated(self, grades):
        """reference_outputs as curation writes them."""
        return {"doc_rel": json.loads(stored(grades)), "quality": {"good": "true"}}

    def test_set_metrics_score_against_the_scheme_labels(self):
        ref = self.curated({"a": 1, "b": 0, "c": 0})
        assert SetPrecisionEvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == pytest.approx(1 / 3)
        assert SetRecallEvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == 1.0

    def test_rank_metrics_score_against_the_scheme_labels(self):
        ref = self.curated({"b": 1})
        assert MRREvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == 0.5
        assert NDCGEvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score < 1.0

    def test_the_raw_label_map_works_too(self):
        """An example built from one annotator's stored answer, unaggregated."""
        ref = {"doc_rel": {"doc_rel": stored({"c": 1})}}
        assert MRREvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == pytest.approx(1 / 3)

    def test_two_relevance_schemes_need_labels_key(self):
        ref = {"rel_a": json.loads(stored({"a": 1})), "rel_b": json.loads(stored({"c": 1}))}
        skipped = MRREvaluator().evaluate(outputs=TRACE, reference_outputs=ref)
        assert skipped.score is None and "labels_key" in skipped.comment
        assert MRREvaluator(labels_key="rel_b").evaluate(
            outputs=TRACE, reference_outputs=ref).score == pytest.approx(1 / 3)

    def test_a_missing_labels_key_says_so(self):
        r = MRREvaluator(labels_key="nope").evaluate(
            outputs=TRACE, reference_outputs=self.curated({"a": 1}))
        assert r.score is None and "'nope'" in r.comment

    def test_hand_written_labels_still_win_at_the_top_level(self):
        ref = {"relevant_ids": ["c"], "doc_rel": json.loads(stored({"a": 1}))}
        assert MRREvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == pytest.approx(1 / 3)

    def test_a_scheme_named_relevance_is_read_as_an_answer(self):
        """A scheme called "relevance" puts {label: json} at the top-level
        "relevance" key; it must not be mistaken for a numeric map."""
        ref = {"relevance": {"relevance": stored({"b": 1})}}
        assert MRREvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == 0.5
        # ...and after curation, where the value is the aggregated answer.
        ref = {"relevance": json.loads(stored({"b": 1}))}
        assert MRREvaluator().evaluate(outputs=TRACE, reference_outputs=ref).score == 0.5


class TestJudgedCounts:
    """Labels made on one run, scoring a later run that retrieved new documents."""

    LATER = {"retrieval": [retrieval_set([{"id": "a", "content": ""}, {"id": "new1", "content": ""},
                                          {"id": "new2", "content": ""}])]}
    LABELS = {"doc_rel": json.loads(stored({"a": 1, "b": 0}))}

    @pytest.mark.parametrize("metric", [SetPrecisionEvaluator(), SetRecallEvaluator(),
                                        MRREvaluator(), NDCGEvaluator()])
    def test_every_metric_counts_judged_and_unjudged_documents(self, metric):
        r = metric.evaluate(outputs=self.LATER, reference_outputs=self.LABELS)
        assert (r.metadata["judged"], r.metadata["unjudged"]) == (1, 2)

    def test_the_precision_drop_is_explained_by_the_counts(self):
        r = SetPrecisionEvaluator().evaluate(outputs=self.LATER, reference_outputs=self.LABELS)
        assert r.score == pytest.approx(1 / 3)
        assert r.metadata["unjudged"] == 2

    def test_ndcg_counts_only_the_ranks_it_scores(self):
        r = NDCGEvaluator(k=1).evaluate(outputs=self.LATER, reference_outputs=self.LABELS)
        assert (r.metadata["judged"], r.metadata["unjudged"]) == (1, 0)

    def test_rank_metrics_do_not_count_unranked_sets(self):
        mixed = {"retrieval": self.LATER["retrieval"] + [
            retrieval_set([{"id": "x", "content": ""}], ranked=False)]}
        assert MRREvaluator().evaluate(outputs=mixed, reference_outputs=self.LABELS).metadata["unjudged"] == 2
        assert SetPrecisionEvaluator().evaluate(outputs=mixed, reference_outputs=self.LABELS).metadata["unjudged"] == 3


class TestTraceDisplay:
    def render(self, data, sets):
        from potato.server_utils.displays.agent_trace_display import AgentTraceDisplay
        return AgentTraceDisplay().render({"key": "conversation", "_retrieval": sets}, data)

    def test_items_are_listed_under_the_turn_that_searched(self):
        sets = [retrieval_set([{"id": "doc-<a>", "content": "<b>bold</b>", "score": 0.25}])]
        html = self.render([{"speaker": "User", "text": "hi"},
                            {"speaker": "Retrieval", "text": "Retrieved 1", "retrieval_index": 0}], sets)
        step = html.split('data-step-index="1"', 1)[1]
        assert 'class="agent-trace-retrieval"' in step
        assert "doc-&lt;a&gt;" in step and "&lt;b&gt;bold&lt;/b&gt;" in step and "<b>bold" not in html
        assert "0.250" in step
        assert 'class="agent-trace-retrieval"' not in html.split('data-step-index="1"', 1)[0]

    def test_an_unrecorded_search_lists_nothing(self):
        """Its turn text already says the results were not recorded."""
        sets = [retrieval_set([{"id": "a", "content": "A"}], status="unavailable")]
        html = self.render([{"speaker": "Retrieval", "text": "x", "retrieval_index": 0}], sets)
        assert '<details class="agent-trace-retrieval"' not in html

    @pytest.mark.parametrize("index", [True, 5, -1, "0"])
    def test_a_bad_index_shows_nothing(self, index):
        sets = [retrieval_set([{"id": "a", "content": "A"}])]
        html = self.render([{"speaker": "Retrieval", "text": "x", "retrieval_index": index}], sets)
        assert '<details class="agent-trace-retrieval"' not in html

    def test_the_expanded_format_gives_the_index_to_the_observation_only(self):
        from potato.server_utils.displays._trace_normalize import normalize_steps
        steps = normalize_steps([{"thought": "look it up", "action": "search(q)",
                                  "observation": "Retrieved 1", "retrieval_index": 0}])
        assert [s.get("retrieval_index") for s in steps] == [None, None, 0]

    def test_only_agent_trace_fields_get_the_sets(self):
        from potato.server_utils.instance_display import InstanceDisplayRenderer
        r = InstanceDisplayRenderer.__new__(InstanceDisplayRenderer)
        item = {"retrieval": TRACE["retrieval"]}
        assert r._with_retrieval({"type": "agent_trace", "key": "c"}, item)["_retrieval"] == item["retrieval"]
        assert "_retrieval" not in r._with_retrieval({"type": "dialogue", "key": "c"}, item)
        assert "_retrieval" not in r._with_retrieval({"type": "agent_trace", "key": "c"}, {})


class TestLayout:
    def test_the_hidden_input_carries_the_schema_and_label(self):
        from potato.server_utils.schemas.registry import schema_registry
        html, keys = schema_registry.generate(SCHEME)
        assert keys == []
        assert 'class="annotation-input retrieval-relevance-input"' in html
        assert 'schema="doc_rel"' in html and 'label_name="doc_rel"' in html

    def test_configured_grades_reach_the_page(self):
        from potato.server_utils.schemas.registry import schema_registry
        html, _ = schema_registry.generate({**SCHEME, "grades": ["no", "partly", "</script>yes"]})
        assert '"grades": ["no", "partly", "<\\/script>yes"]' in html

    def test_config_validation_runs_the_settings_check(self):
        from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
        with pytest.raises(ConfigValidationError, match="grades"):
            validate_single_annotation_scheme({**SCHEME, "grades": ["only"]}, "annotation_schemes[0]")
