"""Solo mode audit fixes, December 2026.

30a  edge_case_rules.confidence_threshold reaches the prompt and gates rules.
30b  thresholds.textbox_embedding_threshold is named as inert at load.
30c  span agreement is per-label character IoU, in the manager and the
     DisagreementDetector alike, so an over-long LLM span disagrees.
31   confusion_analysis.auto_suggest_guidelines is named as inert at load.
32   an over-long optimized prompt is rejected, not cut and applied.
33   a legacy refinement cycle awaiting approval is queued for review, can be
     approved or rejected, survives a restart, and does not count toward the
     plateau while it waits.
34   on reaching PROMPT_VALIDATION the saved prompt labels the edge cases, and
     the cases it got wrong can be sent to the revision model.
"""

import json
import logging
import os
import shutil
import time
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from potato.solo_mode.config import parse_solo_mode_config
from potato.solo_mode.disagreement_resolver import DisagreementDetector
from potato.solo_mode.edge_case_synthesizer import EdgeCase
from potato.solo_mode.llm_labeler import LabelingResult, LLMLabelingThread
from potato.solo_mode.manager import LLMPrediction, SoloModeManager
from potato.solo_mode.phase_controller import SoloPhase
from tests.helpers.test_utils import create_test_directory

SCHEMES = [{'name': 'sentiment', 'annotation_type': 'radio',
            'labels': ['positive', 'negative', 'neutral']}]


@pytest.fixture
def state_dir():
    d = create_test_directory(f"solo_audit_{uuid.uuid4().hex[:8]}")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _manager(state_dir, schemes=SCHEMES, **solo):
    cfg = parse_solo_mode_config({'solo_mode': {
        'enabled': True, 'labeling_models': [], 'state_dir': state_dir, **solo,
    }, 'annotation_schemes': schemes})
    return SoloModeManager(cfg, {'annotation_schemes': schemes})


def _result(iid='i1', label='positive', confidence=0.9, **kw):
    return LabelingResult(instance_id=iid, schema_name='sentiment', label=label,
                          confidence=confidence, uncertainty=1 - confidence,
                          reasoning='r', prompt_version=1, model_name='m', **kw)


def _wait(job, timeout=10):
    end = time.time() + timeout
    while job.status == 'running' and time.time() < end:
        time.sleep(0.02)
    assert job.status != 'running', 'job did not finish'
    return job


# ── 30a: edge-case confidence threshold ─────────────────────────────────

def _labeler(threshold):
    solo = parse_solo_mode_config({'solo_mode': {
        'enabled': True,
        'labeling_models': [{'endpoint_type': 'openai', 'model': 'm'}],
        'edge_case_rules': {'enabled': True, 'auto_extract_on_labeling': True,
                            'confidence_threshold': threshold},
        'uncertainty': {'strategy': 'direct_confidence'},
    }, 'annotation_schemes': SCHEMES})
    t = LLMLabelingThread({'annotation_schemes': SCHEMES}, solo,
                          prompt_getter=lambda: 'Classify.', result_callback=lambda r: None)
    t._get_uncertainty_estimator = lambda: None
    return t


@pytest.mark.parametrize('threshold,shown', [(0.4, '40'), (0.75, '75'), (0.9, '90')])
def test_prompt_states_the_configured_edge_case_cutoff(threshold, shown):
    endpoint = MagicMock()
    endpoint.is_decision_model = False
    endpoint.model = 'm'
    endpoint.query.return_value = {'label': 'neutral', 'confidence': 50, 'reasoning': ''}
    _labeler(threshold)._label_instance('i1', 'meh', 'sentiment', endpoint)
    prompt = endpoint.query.call_args[0][0]
    assert f'confidence below {shown})' in prompt


def test_a_confident_edge_case_records_no_rule(state_dir):
    mgr = _manager(state_dir, edge_case_rules={'confidence_threshold': 0.6})
    mgr._edge_case_rule_manager = MagicMock()
    mgr._edge_case_rule_manager.get_unclustered_rules.return_value = []
    mgr._handle_labeling_result(_result(confidence=0.8, is_edge_case=True,
                                        edge_case_rule='When X -> Y'))
    mgr._edge_case_rule_manager.record_rule_from_labeling.assert_not_called()


def test_an_unsure_edge_case_records_a_rule(state_dir):
    mgr = _manager(state_dir, edge_case_rules={'confidence_threshold': 0.6})
    mgr._edge_case_rule_manager = MagicMock()
    mgr._edge_case_rule_manager.get_unclustered_rules.return_value = []
    mgr._handle_labeling_result(_result(confidence=0.5, is_edge_case=True,
                                        edge_case_rule='When X -> Y'))
    mgr._edge_case_rule_manager.record_rule_from_labeling.assert_called_once()


# ── 30b / 31: inert keys are named at load ───────────────────────────────

def test_inert_keys_are_named_at_load(caplog):
    with caplog.at_level(logging.WARNING, logger='potato.solo_mode.config'):
        parse_solo_mode_config({'solo_mode': {
            'enabled': True, 'labeling_models': [],
            'thresholds': {'textbox_embedding_threshold': 0.8},
            'confusion_analysis': {'auto_suggest_guidelines': True},
        }, 'annotation_schemes': SCHEMES})
    text = ' '.join(r.getMessage() for r in caplog.records)
    assert 'solo_mode.thresholds.textbox_embedding_threshold' in text
    assert 'solo_mode.confusion_analysis.auto_suggest_guidelines' in text
    assert 'status page' not in text
    assert 'POST /solo/api/optimize-prompt' in text


# ── 30c: span IoU ────────────────────────────────────────────────────────

HUMAN = [{'start': 10, 'end': 20, 'label': 'PER'}]
OVERLONG = [{'start': 0, 'end': 40, 'label': 'PER'}]   # covers all of HUMAN


def test_an_overlong_llm_span_disagrees_in_the_manager(state_dir):
    mgr = _manager(state_dir, schemes=[{'name': 'sentiment', 'annotation_type': 'span',
                                        'labels': ['PER', 'ORG']}])
    # Coverage of the human span is 1.0; IoU is 10/40.
    assert mgr._check_agreement(json.dumps(OVERLONG), json.dumps(HUMAN), 'sentiment') is False
    # Symmetric: the human over-marking disagrees the same way.
    assert mgr._check_agreement(json.dumps(HUMAN), json.dumps(OVERLONG), 'sentiment') is False


def test_an_overlong_llm_span_disagrees_in_the_detector():
    is_dis, _ = DisagreementDetector({'span_overlap_threshold': 0.5}).detect(
        'span', HUMAN, OVERLONG)
    assert is_dis is True


def test_detector_matches_labels():
    is_dis, _ = DisagreementDetector().detect(
        'span', HUMAN, [{'start': 10, 'end': 20, 'label': 'ORG'}])
    assert is_dis is True


def test_iou_is_counted_per_label():
    from potato.solo_mode.span_agreement import span_iou
    human = [{'start': 0, 'end': 10, 'label': 'A'}, {'start': 20, 'end': 30, 'label': 'B'}]
    llm = [{'start': 0, 'end': 10, 'label': 'A'}, {'start': 20, 'end': 30, 'label': 'A'}]
    # A: 10 shared of 20; B: 0 shared of 10 -> 10/30.
    assert span_iou(human, llm) == pytest.approx(1 / 3)


def test_manager_and_detector_give_the_same_answer(state_dir):
    mgr = _manager(state_dir, schemes=[{'name': 'sentiment', 'annotation_type': 'span',
                                        'labels': ['PER']}])
    det = DisagreementDetector({'span_overlap_threshold': 0.5})
    for llm in ([{'start': 10, 'end': 18, 'label': 'PER'}],
                [{'start': 5, 'end': 15, 'label': 'PER'}],
                [{'start': 12, 'end': 22, 'label': 'PER'}]):
        agrees = mgr._check_agreement(json.dumps(llm), json.dumps(HUMAN), 'sentiment')
        assert agrees is (not det.detect('span', HUMAN, llm)[0])


# ── 32: an over-long optimized prompt is rejected ────────────────────────

def test_an_overlong_optimized_prompt_is_rejected():
    from potato.solo_mode.prompt_optimizer import PromptOptimizer
    applied = []
    solo = parse_solo_mode_config({'solo_mode': {'enabled': True, 'labeling_models': []},
                                   'annotation_schemes': SCHEMES})
    opt = PromptOptimizer({'annotation_schemes': SCHEMES}, solo,
                          prompt_getter=lambda: 'old prompt',
                          prompt_setter=lambda *a, **k: applied.append(a),
                          examples_getter=lambda: [])
    endpoint = MagicMock()
    endpoint.query.return_value = {'improved_prompt': 'x' * (opt.opt_config.max_prompt_length + 1),
                                   'changes_made': ['longer'], 'rationale': ''}
    result = opt._generate_optimized_prompt('old prompt', [], [], endpoint, 0.5)
    assert result is None
    assert applied == []


# ── 33: legacy refinement approval ───────────────────────────────────────

def _refinement_manager(state_dir):
    mgr = _manager(state_dir, refinement_loop={
        'enabled': True, 'refinement_strategy': 'focused_edit',
        'auto_apply_suggestions': False, 'patience': 1, 'trigger_interval': 1})
    mgr.create_prompt_version('Classify sentiment.', 'user')
    mgr.get_confusion_analysis_full = lambda: {'enabled': True, 'patterns': [{
        'predicted_label': 'positive', 'actual_label': 'neutral', 'count': 3,
        'percent': 30.0, 'examples': []}]}
    analyzer = MagicMock()
    analyzer.generate_guidelines_rewrite.return_value = ['Hedged praise is neutral.']
    mgr._confusion_analyzer = analyzer
    return mgr


def test_awaiting_cycle_is_queued_with_its_suggestions(state_dir):
    mgr = _refinement_manager(state_dir)
    out = mgr.trigger_refinement_cycle()
    assert out['status'] == 'awaiting_approval'
    pending = mgr.get_pending_refinements()
    assert len(pending) == 1
    assert pending[0]['kind'] == 'legacy_guidelines'
    assert pending[0]['suggestions'] == ['Hedged praise is neutral.']
    assert mgr.current_prompt_version == 1


def test_approving_writes_the_guidelines_into_a_new_prompt(state_dir):
    mgr = _refinement_manager(state_dir)
    mgr.trigger_refinement_cycle()
    out = mgr.approve_pending_refinement(0)
    assert out['success'] and out['new_prompt_version'] == 2
    assert 'Hedged praise is neutral.' in mgr.get_current_prompt_text()
    assert mgr.get_pending_refinements() == []
    cycle = mgr.refinement_loop.get_cycle(1)
    assert cycle.status == 'completed' and cycle.prompt_version_after == 2


def test_rejecting_discards_and_keeps_the_prompt(state_dir):
    mgr = _refinement_manager(state_dir)
    mgr.trigger_refinement_cycle()
    out = mgr.reject_pending_refinement(0)
    assert out['success'] and out['kind'] == 'legacy_guidelines'
    assert mgr.current_prompt_version == 1
    assert mgr.get_pending_refinements() == []
    assert mgr.refinement_loop.get_cycle(1).status == 'rejected'


def test_a_waiting_cycle_does_not_stop_the_loop_as_plateaued(state_dir):
    mgr = _refinement_manager(state_dir)
    mgr._per_version_agreement[1] = {'compared': 10, 'agreements': 5}
    mgr.trigger_refinement_cycle()
    # patience is 1: before the fix this second call recorded "no
    # improvement" against the waiting cycle and stopped the loop.
    second = mgr.trigger_refinement_cycle()
    assert second.get('awaiting_approval') is True
    assert mgr.refinement_loop.is_stopped is False
    assert len(mgr.get_pending_refinements()) == 1


def test_pending_review_survives_a_restart(state_dir):
    mgr = _refinement_manager(state_dir)
    mgr.trigger_refinement_cycle()
    mgr._save_state()

    again = _manager(state_dir, refinement_loop={
        'enabled': True, 'refinement_strategy': 'focused_edit',
        'auto_apply_suggestions': False})
    assert again.load_state()
    pending = again.get_pending_refinements()
    assert [p['kind'] for p in pending] == ['legacy_guidelines']
    assert again.refinement_loop.get_cycle(1).suggestions == ['Hedged praise is neutral.']
    assert again.approve_pending_refinement(0)['success']
    assert again.refinement_loop.get_cycle(1).status == 'completed'


def test_an_old_pending_entry_without_a_kind_is_a_validated_candidate(state_dir):
    mgr = _manager(state_dir)
    mgr._pending_refinements.append({'applied_candidate': None, 'strategy': 's'})
    assert mgr.get_pending_refinements()[0]['kind'] == 'validated_candidate'


# ── 34: edge-case check and revision ─────────────────────────────────────

def _with_edge_cases(state_dir):
    mgr = _manager(state_dir)
    mgr.create_prompt_version('Classify sentiment.', 'user')
    synth = mgr.edge_case_synthesizer
    for cid, text, human in (('edge_0001', 'great, I guess', 'neutral'),
                             ('edge_0002', 'I loved it', 'positive')):
        synth.edge_cases[cid] = EdgeCase(id=cid, text=text, boundary_labels=[],
                                         difficulty_reason='', which_aspect='')
        synth.record_label(cid, human, 'hedged praise' if cid == 'edge_0001' else None)
    model_labels = {'edge_0001': 'positive', 'edge_0002': 'positive'}
    thread = MagicMock()
    thread._label_instance.side_effect = lambda iid, text, schema, prompt_override=None: \
        _result(iid, model_labels[iid])
    mgr._llm_labeling_thread = thread
    return mgr


def test_reaching_prompt_validation_checks_the_edge_cases(state_dir):
    mgr = _with_edge_cases(state_dir)
    mgr.start_background_labeling = lambda: None
    mgr.phase_controller.state.current_phase = SoloPhase.EDGE_CASE_LABELING
    assert mgr.advance_to_phase(SoloPhase.PROMPT_VALIDATION)
    job = mgr._jobs.latest('edge_case_check')
    assert job is not None
    result = _wait(job).result
    assert result['n_compared'] == 2 and result['n_agree'] == 1
    rows = {r['case_id']: r for r in result['rows']}
    assert rows['edge_0001']['agrees'] is False
    assert rows['edge_0001']['human_label'] == 'neutral'
    assert rows['edge_0001']['llm_label'] == 'positive'


def test_revise_sends_the_missed_cases_and_saves_a_version(state_dir):
    mgr = _with_edge_cases(state_dir)
    _wait(mgr.start_edge_case_check())
    reviser = MagicMock()
    reviser.query.return_value = {'prompt': 'Classify sentiment. Hedged praise is neutral.',
                                  'changes_made': ['hedging'], 'explanation': 'e'}
    mgr.prompt_manager._get_revision_endpoint = lambda: reviser
    job = _wait(mgr.start_edge_case_revision())
    assert job.status == 'done', job.error
    sent = reviser.query.call_args[0][0]
    assert 'great, I guess' in sent and 'Expected: neutral, Got: positive' in sent
    assert "Annotator's note: hedged praise" in sent
    assert 'I loved it' not in sent       # the case it got right is not sent
    assert mgr.current_prompt_version == 2
    pv = mgr.get_current_prompt()
    assert pv.created_by == 'llm_revision'
    assert 'Hedged praise is neutral.' in pv.prompt_text


def test_revise_refuses_when_every_case_matched(state_dir):
    mgr = _with_edge_cases(state_dir)
    mgr._llm_labeling_thread._label_instance.side_effect = \
        lambda iid, text, schema, prompt_override=None: _result(
            iid, {'edge_0001': 'neutral', 'edge_0002': 'positive'}[iid])
    _wait(mgr.start_edge_case_check())
    with pytest.raises(ValueError, match='nothing to revise'):
        mgr.start_edge_case_revision()


# ── instance selector warning names the real key ────────────────────────

def test_low_confidence_warning_names_confidence_low(caplog):
    from potato.solo_mode.instance_selector import InstanceSelector, SelectionWeights
    sel = InstanceSelector(SelectionWeights(low_confidence=0.4, diverse=0.3,
                                            random=0.3, disagreement=0.0),
                           {'annotation_schemes': SCHEMES})
    with caplog.at_level(logging.WARNING, logger='potato.solo_mode.instance_selector'):
        sel.refresh_pools({'i1'}, {'i1': {'sentiment': {'confidence_score': 0.95}}},
                          confidence_threshold=0.5)
    text = ' '.join(r.getMessage() for r in caplog.records)
    assert 'solo_mode.thresholds.confidence_low' in text
    assert 'solo_mode.confidence_threshold' not in text
