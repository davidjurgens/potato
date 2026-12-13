"""Follow-ups to the December 2026 solo audit fixes (review findings).

- Edge-case revision saves only a real JSON ``prompt`` within the length
  limit, and never over a prompt the owner saved while it ran.
- A check that labeled no edge case is an error, not "nothing to revise".
- Span IoU uses interval arithmetic; zero-length spans are ignored and
  invalid spans never agree.
- The edge-case rule cutoff applies to the model's stated confidence.
- Edge-case rows are matched by case id; approve/reject refuse a moved list;
  focused_edit keeps the sections after the guidelines; the optimizer states
  its limit and reports why it made no change.
"""

import json
import time
from unittest.mock import MagicMock

import pytest

from potato.solo_mode.config import parse_solo_mode_config
from potato.solo_mode.disagreement_resolver import DisagreementDetector
from potato.solo_mode.edge_case_synthesizer import EdgeCase
from potato.solo_mode.llm_labeler import LabelingResult, LLMLabelingThread
from potato.solo_mode.span_agreement import span_iou, spans_agree
from tests.unit.test_solo_mode.test_solo_audit_fixes_2026_12 import (
    SCHEMES, _manager, _refinement_manager, _result, _wait, state_dir,  # noqa: F401
)


def _cases(mgr, cases, model_labels):
    mgr.create_prompt_version('Classify sentiment.', 'user')
    synth = mgr.edge_case_synthesizer
    for cid, text, human in cases:
        synth.edge_cases[cid] = EdgeCase(id=cid, text=text, boundary_labels=[],
                                         difficulty_reason='', which_aspect='')
        synth.record_label(cid, human)
    thread = MagicMock()

    def label(iid, text, schema, prompt_override=None):
        lbl = model_labels[iid]
        if lbl is None:
            return LabelingResult(instance_id=iid, schema_name='sentiment', label=None,
                                  confidence=0, uncertainty=1, reasoning='',
                                  prompt_version=0, model_name='m', error='no endpoint')
        return _result(iid, lbl)
    thread._label_instance.side_effect = label
    mgr._llm_labeling_thread = thread
    return mgr


TWO = (('edge_0001', 'great, I guess', 'neutral'), ('edge_0002', 'I loved it', 'positive'))


def _checked(state_dir):
    mgr = _cases(_manager(state_dir), TWO, {'edge_0001': 'positive', 'edge_0002': 'positive'})
    _wait(mgr.start_edge_case_check())
    return mgr


def _reviser(mgr, reply):
    reviser = MagicMock()
    if callable(reply):
        reviser.query.side_effect = reply
    else:
        reviser.query.return_value = reply
    mgr.prompt_manager._get_revision_endpoint = lambda: reviser
    return reviser


# ── revision: strict JSON, length cap ────────────────────────────────────

@pytest.mark.parametrize('reply', [
    "I'm sorry, I can't help with rewriting this prompt.",
    "Here is a better prompt: classify carefully.",
    '{"changes_made": ["x"]}',
])
def test_a_reply_without_a_json_prompt_is_not_saved(state_dir, reply):
    mgr = _checked(state_dir)
    _reviser(mgr, reply)
    job = _wait(mgr.start_edge_case_revision())
    assert job.status == 'failed'
    assert 'JSON' in job.error and '"prompt"' in job.error
    assert mgr.current_prompt_version == 1


def test_an_overlong_revision_is_not_saved(state_dir):
    mgr = _checked(state_dir)
    _reviser(mgr, json.dumps({'prompt': 'x' * 3_000_000}))
    job = _wait(mgr.start_edge_case_revision())
    assert job.status == 'failed'
    assert '3000000 characters' in job.error and '2000-character limit' in job.error
    assert mgr.current_prompt_version == 1


def test_the_revision_prompt_states_the_limit(state_dir):
    mgr = _checked(state_dir)
    reviser = _reviser(mgr, {'prompt': 'Classify. Hedged praise is neutral.'})
    assert _wait(mgr.start_edge_case_revision()).status == 'done'
    assert 'under 2000 characters' in reviser.query.call_args[0][0]


# ── revision: never over a prompt saved meanwhile ────────────────────────

def test_a_prompt_saved_during_the_revision_is_kept(state_dir):
    mgr = _checked(state_dir)

    def reply(*_a, **_k):
        mgr.update_prompt('Owner edit made while the model worked.', 'manual_edit')
        return {'prompt': 'Model revision of v1.'}
    _reviser(mgr, reply)
    job = _wait(mgr.start_edge_case_revision())
    assert job.status == 'failed'
    assert 'v2' in job.error and 'not saved' in job.error
    assert mgr.get_current_prompt_text() == 'Owner edit made while the model worked.'
    assert mgr.current_prompt_version == 2


# ── a check that labeled nothing is an error ─────────────────────────────

def test_an_all_error_check_cannot_be_revised_from(state_dir):
    mgr = _cases(_manager(state_dir), TWO, {'edge_0001': None, 'edge_0002': None})
    result = _wait(mgr.start_edge_case_check()).result
    assert result['n_compared'] == 0 and result['n_errors'] == 2
    with pytest.raises(ValueError, match='could not be checked'):
        mgr.start_edge_case_revision()


# ── rows keyed by case id ────────────────────────────────────────────────

def test_cases_with_the_same_text_stay_apart(state_dir):
    same = (('edge_0001', 'fine', 'neutral'), ('edge_0002', 'fine', 'positive'))
    mgr = _cases(_manager(state_dir), same, {'edge_0001': 'positive', 'edge_0002': 'positive'})
    _wait(mgr.start_edge_case_check())
    cases = mgr.edge_cases_for_revision()
    assert [(c['case_id'], c['expected_label'], c['actual_label']) for c in cases] == \
        [('edge_0001', 'neutral', 'positive')]


# ── spans ────────────────────────────────────────────────────────────────

def test_a_huge_offset_is_instant():
    start = time.perf_counter()
    agrees = spans_agree([{'start': 0, 'end': 5, 'label': 'A'}],
                         [{'start': 0, 'end': 10 ** 10, 'label': 'A'}], 0.5)
    assert time.perf_counter() - start < 0.05
    assert agrees is False
    assert span_iou([{'start': 0, 'end': 10 ** 10, 'label': 'A'}],
                    [{'start': 0, 'end': 10 ** 10, 'label': 'A'}]) == 1.0


def test_overlapping_and_duplicate_spans_merge():
    human = [{'start': 0, 'end': 10, 'label': 'A'}]
    llm = [{'start': 0, 'end': 6, 'label': 'A'}, {'start': 4, 'end': 10, 'label': 'A'},
           {'start': 0, 'end': 6, 'label': 'A'}]
    assert span_iou(human, llm) == 1.0


def test_identical_zero_length_spans_agree():
    point = [{'start': 5, 'end': 5, 'label': 'A'}]
    assert spans_agree(point, point, 0.5) is True
    assert spans_agree(point, [], 0.5) is True


@pytest.mark.parametrize('bad', [
    [{'start': 9, 'end': 3, 'label': 'A'}],
    [{'start': 'x', 'end': 3}],
    [{'label': 'A'}],
    'not json',
    [{'start': -1, 'end': 3}],
])
def test_invalid_spans_never_agree(bad):
    assert spans_agree(bad, [], 0.5) is False
    assert spans_agree([], bad, 0.5) is False
    assert DisagreementDetector().detect('span', bad, [])[0] is True


# ── rule cutoff uses the model's stated confidence ───────────────────────

def test_stated_confidence_survives_the_estimator():
    solo = parse_solo_mode_config({'solo_mode': {
        'enabled': True, 'labeling_models': [{'endpoint_type': 'openai', 'model': 'm'}],
        'edge_case_rules': {'enabled': True, 'auto_extract_on_labeling': True},
    }, 'annotation_schemes': SCHEMES})
    t = LLMLabelingThread({'annotation_schemes': SCHEMES}, solo,
                          prompt_getter=lambda: 'Classify.', result_callback=lambda r: None)
    estimator = MagicMock()
    estimator.estimate_uncertainty.return_value = MagicMock(
        uncertainty_score=0.7, confidence_score=0.3, method='m')
    t._get_uncertainty_estimator = lambda: estimator
    endpoint = MagicMock()
    endpoint.is_decision_model = False
    endpoint.model = 'm'
    endpoint.query.return_value = {'label': 'neutral', 'confidence': 90, 'reasoning': '',
                                   'is_edge_case': True, 'edge_case_rule': 'When X -> Y'}
    result = t._label_instance('i1', 'meh', 'sentiment', endpoint)
    assert result.confidence == pytest.approx(0.3)
    assert result.stated_confidence == pytest.approx(0.9)


def test_the_gate_uses_the_stated_confidence(state_dir):
    mgr = _manager(state_dir, edge_case_rules={'confidence_threshold': 0.75})
    mgr._edge_case_rule_manager = MagicMock()
    mgr._edge_case_rule_manager.get_unclustered_rules.return_value = []
    mgr._handle_labeling_result(_result(confidence=0.3, is_edge_case=True,
                                        edge_case_rule='When X -> Y',
                                        stated_confidence=0.9))
    mgr._edge_case_rule_manager.record_rule_from_labeling.assert_not_called()


# ── approve/reject refuse a moved list ───────────────────────────────────

def test_a_stale_created_at_is_a_conflict(state_dir):
    mgr = _refinement_manager(state_dir)
    mgr.trigger_refinement_cycle()
    for fn in (mgr.approve_pending_refinement, mgr.reject_pending_refinement):
        out = fn(0, 'not-the-entry-you-saw')
        assert out.get('conflict') is True
    assert len(mgr.get_pending_refinements()) == 1
    created = mgr.get_pending_refinements()[0]['created_at']
    assert mgr.approve_pending_refinement(0, created)['success']


def test_suggestions_for_an_older_prompt_are_a_conflict(state_dir):
    mgr = _refinement_manager(state_dir)
    mgr.trigger_refinement_cycle()
    mgr.update_prompt('Owner rewrote the prompt.', 'manual_edit')
    out = mgr.approve_pending_refinement(0)
    assert out.get('conflict') is True and 'v1' in out['error']
    assert mgr.get_current_prompt_text() == 'Owner rewrote the prompt.'


# ── focused_edit replaces only the guidelines section ────────────────────

def test_focused_edit_keeps_the_sections_after_the_guidelines(state_dir):
    mgr = _manager(state_dir)
    mgr.create_prompt_version(
        "Classify.\n\n## Annotation Guidelines\n\n- old rule\n\n## Output\n\nAnswer with JSON.\n",
        'user')
    mgr._apply_guideline_suggestions(['new rule'], 'focused_edit')
    text = mgr.get_current_prompt_text()
    assert '- new rule' in text and '- old rule' not in text
    assert '## Output\n\nAnswer with JSON.' in text
    assert text.index('## Annotation Guidelines') < text.index('## Output')


# ── optimizer: states its limit, says why it did nothing ─────────────────

def _optimizer(current):
    from potato.solo_mode.prompt_optimizer import PromptOptimizer
    solo = parse_solo_mode_config({'solo_mode': {'enabled': True, 'labeling_models': []},
                                   'annotation_schemes': SCHEMES})
    return PromptOptimizer({'annotation_schemes': SCHEMES}, solo,
                           prompt_getter=lambda: current, prompt_setter=lambda *a, **k: None,
                           examples_getter=lambda: [])


def test_optimizer_tells_the_model_the_limit():
    opt = _optimizer('old')
    endpoint = MagicMock()
    endpoint.query.return_value = {'improved_prompt': 'new', 'changes_made': [], 'rationale': ''}
    opt._generate_optimized_prompt('old', [], [], endpoint, 0.5)
    assert 'under 2000 characters' in endpoint.query.call_args[0][0]


def test_a_long_current_prompt_can_still_be_optimized():
    current = 'y' * 2500
    opt = _optimizer(current)
    endpoint = MagicMock()
    endpoint.query.return_value = {'improved_prompt': 'z' * 2400, 'changes_made': [],
                                   'rationale': ''}
    assert opt._generate_optimized_prompt(current, [], [], endpoint, 0.5) is not None
    assert 'under 2500 characters' in endpoint.query.call_args[0][0]


def test_optimizer_records_why_it_made_no_change():
    opt = _optimizer('old')
    assert opt.optimize() is None
    assert 'labeled examples' in opt.last_skip_reason


# ── a validated candidate built from an older prompt is a conflict ───────

class _FakeRefinement:
    def to_dict(self):
        return {"strategy": "prompt_edit", "created_at": "t0",
                "applied_candidate": {"payload": {"new_prompt_text": "Candidate prompt."}}}


def test_a_candidate_for_an_older_prompt_is_a_conflict(state_dir):
    """A PROMPT_EDIT candidate carries a whole prompt built from the version
    at cycle time; approving it after the owner saved a newer one replaced
    their prompt without a word (potato-skill F4b review)."""
    mgr = _manager(state_dir)
    mgr.create_prompt_version("Original prompt.", "user")
    mgr._queue_refinement_for_approval(_FakeRefinement())
    queued_at = mgr.current_prompt_version
    assert mgr.get_pending_refinements()[0]["prompt_version_before"] == queued_at
    mgr.update_prompt("Owner rewrote the prompt.", "manual_edit")
    out = mgr.approve_pending_refinement(0)
    assert out.get("conflict") is True and f"v{queued_at}" in out["error"]
    assert mgr.get_current_prompt_text() == "Owner rewrote the prompt."
    assert len(mgr.get_pending_refinements()) == 1


def test_an_entry_queued_before_the_version_was_recorded_is_not_a_conflict(state_dir):
    mgr = _manager(state_dir)
    mgr.create_prompt_version("Original prompt.", "user")
    mgr._pending_refinements.append({"kind": "validated_candidate", "created_at": "t0"})
    mgr.update_prompt("Owner rewrote the prompt.", "manual_edit")
    assert mgr.approve_pending_refinement(0).get("conflict") is not True


def test_revision_needs_a_check_of_the_current_prompt(state_dir):
    """The API sent every labeled case marked "not checked" when no check of
    the current prompt had finished; the editor's button was disabled then."""
    mgr = _manager(state_dir)
    mgr.create_prompt_version("Prompt.", "user")
    with pytest.raises(ValueError, match="Check the edge cases"):
        mgr.edge_cases_for_revision()
