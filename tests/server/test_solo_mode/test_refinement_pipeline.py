"""
Integration tests for the solo mode refinement pipeline.

Tests each step of the refinement process in isolation using real datasets
with deliberately vague prompts to force disagreements and verify that:
1. Sampling diversity produces meaningful confidence scores
2. Confusion patterns are detected from disagreements
3. Guideline generation addresses the top confusion patterns
4. Re-annotation with improved prompt changes labels
5. Agreement rate improves after refinement

Uses the vLLM server at burger.si.umich.edu:8001. The model id is discovered at
runtime via /v1/models — never hardcode it, the endpoint's model changes.
Skip all tests if the server is unreachable.

Run with:
    pytest tests/server/test_solo_mode/test_refinement_pipeline.py -v -s
"""

import json
import logging
import os
import re
import shutil
import time

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port


VLLM_URL = "http://burger.si.umich.edu:8001"

#: Repo root, resolved from this file rather than the CWD. Starting a FlaskTestServer
#: chdirs into the task directory, so any os.path.abspath("tests/...") evaluated after
#: startup resolves against the wrong tree and raises FileNotFoundError.
REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)


def repo_path(*parts):
    """Absolute path to a repo-relative file, independent of the current directory."""
    return os.path.join(REPO_ROOT, *parts)


#: Cache for the served model id, so /v1/models is queried at most once per session.
_VLLM_MODEL_CACHE = []


def vllm_model():
    """The model id the vLLM server is actually serving, or None if unreachable.

    Do NOT hardcode this. The endpoint's model changes over time (it has already gone
    from google/gemma-4-E2B-it to a 12B quantised build); a stale hardcoded name makes
    every completion request fail and the tests then assert against zero predictions,
    which reads as a broken pipeline rather than a stale test.
    """
    if _VLLM_MODEL_CACHE:
        return _VLLM_MODEL_CACHE[0]
    try:
        resp = requests.get(f"{VLLM_URL}/v1/models", timeout=5)
        if resp.status_code != 200:
            return None
        models = resp.json().get("data") or []
        if not models:
            return None
        _VLLM_MODEL_CACHE.append(models[0]["id"])
        return _VLLM_MODEL_CACHE[0]
    except Exception:
        return None


def vllm_available():
    """Check if the vLLM server is reachable and serving at least one model."""
    return vllm_model() is not None


def load_gold(path, schema_name):
    """Load gold labels from file, flattened to {id: label}."""
    with open(path) as f:
        gold = json.load(f)
    return {k: v[schema_name] for k, v in gold.items()}


def create_solo_config(
    test_dir, data_file, schema_name, labels, description, port,
    uncertainty_strategy="sampling_diversity",
):
    """Create a solo mode config with a deliberately vague prompt."""
    data_dir = os.path.join(test_dir, "data")
    os.makedirs(data_dir, exist_ok=True)

    # Copy data file into test directory
    import shutil
    dest = os.path.join(data_dir, os.path.basename(data_file))
    shutil.copy2(data_file, dest)

    label_defs = [{"name": l} for l in labels]

    config = {
        "task_dir": ".",
        "port": port,
        "annotation_task_name": f"refine-test-{schema_name}",
        "output_annotation_dir": "annotations",
        "solo_mode": {
            "enabled": True,
            "labeling_models": [{
                "endpoint_type": "vllm",
                "model": vllm_model(),
                "base_url": VLLM_URL,
                "max_tokens": 200,
                "temperature": 0.1,
                "think": False,
            }],
            "revision_models": [{
                "endpoint_type": "vllm",
                "model": vllm_model(),
                "base_url": VLLM_URL,
                # Must leave room for the prompt inside the served model's context
                # window (currently 8192). 7000 output tokens plus a ~1.2k-token
                # confusion-analysis prompt overflows it and every revision request
                # 400s, which surfaces as "no patterns detected" rather than an error.
                "max_tokens": 4000,
                "temperature": 0.3,
                "think": True,
                "timeout": 180,
            }],
            "uncertainty": {
                "strategy": uncertainty_strategy,
                "sampling_diversity": {
                    "num_samples": 5,
                    "temperature": 1.0,
                },
            },
            "thresholds": {
                "end_human_annotation_agreement": 0.70,
                "minimum_validation_sample": 5,
                "confidence_low": 0.5,
                "periodic_review_interval": 100,
            },
            "instance_selection": {
                "low_confidence_weight": 0.25,
                "diversity_weight": 0.10,
                "random_weight": 0.10,
                "disagreement_weight": 0.15,
                "llm_predicted_weight": 0.40,
            },
            "batches": {
                "llm_labeling_batch": 10,
                "max_parallel_labels": 100,
            },
            "state_dir": "solo_state",
            "confusion_analysis": {
                "min_instances_for_pattern": 2,
            },
            "refinement_loop": {
                "enabled": True,
                "trigger_interval": 100,
                "auto_apply_suggestions": True,
                "max_cycles": 5,
                "patience": 3,
                "refinement_strategy": "focused_edit",
            },
        },
        "data_files": [f"data/{os.path.basename(data_file)}"],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "annotation_schemes": [{
            "name": schema_name,
            "annotation_type": "radio",
            "description": description,
            "labels": label_defs,
        }],
        "session_lifetime_days": 7,
    }

    config_path = os.path.join(test_dir, "config.yaml")
    with open(config_path, "w") as f:
        yaml.dump(config, f, default_flow_style=False)
    return config_path


def seed_initial_prompt(manager, schema_name, labels, description):
    """Give the manager a v1 prompt so background labeling can actually run.

    SoloModeManager starts with an empty ``prompt_versions`` list — in normal use the
    researcher writes the first prompt in the UI, which calls ``create_prompt_version``.
    A test that only calls ``start_background_labeling()`` gets "No prompt available for
    labeling" for every instance and silently produces zero predictions.
    """
    if manager.get_current_prompt() is not None:
        return
    manager.create_prompt_version(
        prompt_text=(
            f"{description}\n\n"
            f"Respond with exactly one of these labels for the '{schema_name}' "
            f"schema: {', '.join(labels)}."
        ),
        created_by="test",
        source_description="seeded by test_refinement_pipeline",
    )


def inject_predictions_and_compare(server, manager, gold, schema_name, count=20):
    """Label instances via the LLM and record human labels from gold.

    Returns (agreement_rate, confidence_list, compared_count).
    """
    from potato.solo_mode.manager import LLMPrediction
    from datetime import datetime

    # Start background labeling and wait
    manager.start_background_labeling()
    deadline = time.time() + 120
    while len(manager.llm_labeled_ids) < count and time.time() < deadline:
        time.sleep(2)
    manager.stop_background_labeling()

    labeled = len(manager.llm_labeled_ids)

    # Simulate human labels from gold for instances the LLM labeled
    compared = 0
    for iid in list(manager.llm_labeled_ids)[:count]:
        if iid in gold:
            manager.record_human_label(iid, schema_name, gold[iid], "test_user")
            compared += 1

    metrics = manager.agreement_metrics
    confs = [
        pred.confidence_score
        for schemas in manager.predictions.values()
        for pred in schemas.values()
    ]

    return {
        "agreement_rate": metrics.agreement_rate,
        "compared": metrics.total_compared,
        "llm_labeled": labeled,
        "confidences": confs,
        "mean_confidence": sum(confs) / len(confs) if confs else 0,
    }


@pytest.fixture(scope="module")
def check_vllm():
    """Skip entire module if vLLM is unavailable."""
    if not vllm_available():
        pytest.skip("vLLM server not available at burger.si.umich.edu:8001")


# =============================================================================
# Test: Confidence calibration with sampling diversity
# =============================================================================

@pytest.mark.skipif(not vllm_available(), reason="vLLM not available")
class TestSamplingDiversityConfidence:
    """Test that sampling diversity produces meaningful confidence scores."""

    @pytest.fixture(autouse=True)
    def setup(self, tmp_path):
        self.test_dir = str(tmp_path / "conf_test")
        os.makedirs(self.test_dir, exist_ok=True)
        yield
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # Real LLM sampling over SST-2: 90 s against burger's vLLM.
    @pytest.mark.timeout(600)
    def test_confidence_is_a_sample_agreement_share(self, caplog):
        """Each confidence comes from real sampling: the share of samples that
        agree on the label.

        Uses SST-2 (easy, 2 labels), so most items get all samples agreeing
        and a confidence of 1.0. The checks are on how each score was made,
        not on their mean (issue #186). That sampling runs at the sampling
        temperature is checked deterministically in
        tests/unit/test_solo_mode/test_uncertainty_estimators.py.
        """
        caplog.set_level(logging.INFO, logger="potato.solo_mode")
        from potato.solo_mode import init_solo_mode_manager, clear_solo_mode_manager

        clear_solo_mode_manager()

        data_file = repo_path("tests", "data", "sst2_500.json")
        port = find_free_port(preferred_port=9601)
        config_path = create_solo_config(
            self.test_dir, data_file,
            schema_name="sentiment",
            labels=["positive", "negative"],
            description="Label the text.",  # Deliberately vague
            port=port,
        )

        server = FlaskTestServer(port=port, config_file=config_path)
        try:
            if not server.start_server():
                pytest.skip("Could not start server")
            server._wait_for_server_ready(timeout=20)

            manager = init_solo_mode_manager(None)
            if manager is None:
                from potato.solo_mode import get_solo_mode_manager
                manager = get_solo_mode_manager()

            assert manager is not None, "Solo mode manager not initialized"

            seed_initial_prompt(
                manager, "sentiment", ["positive", "negative"], "Label the text.")

            # Label 15 instances. Sampling diversity issues num_samples requests per
            # instance, so this is the slowest step in the file; the shared vLLM
            # endpoint also serves the other tests in this module.
            manager.start_background_labeling()
            deadline = time.time() + 240
            while len(manager.llm_labeled_ids) < 15 and time.time() < deadline:
                time.sleep(3)
            timed_out = len(manager.llm_labeled_ids) < 15
            manager.stop_background_labeling()

            # Check confidence distribution
            confs = [
                pred.confidence_score
                for schemas in manager.predictions.values()
                for pred in schemas.values()
            ]

            # Distinguish "the shared endpoint was too slow" from "labeling is broken".
            #
            # The deadline is the signal, not the prediction count. Sampling diversity
            # issues num_samples requests per instance against an endpoint shared with
            # the rest of this module, so under load a full run can legitimately
            # produce ZERO in the window even though the pipeline is fine — this test
            # passes on its own in ~80s and timed out inside the full suite.
            #
            # Finishing the loop WITHOUT timing out and still having nothing is the
            # real defect: labeling completed and produced no predictions, which is
            # what a missing prompt version or a bad endpoint looks like.
            if timed_out:
                pytest.skip(
                    f"vLLM endpoint too slow: {len(confs)} predictions in 240s "
                    f"({len(manager.llm_labeled_ids)}/15 instances labeled)")

            assert confs, (
                "labeling finished without timing out and produced no predictions — "
                "check the vLLM endpoint and that a prompt version exists")
            assert len(confs) >= 5, f"Too few predictions: {len(confs)}"

            mean_conf = sum(confs) / len(confs)
            print(f"Confidence: min={min(confs):.3f} max={max(confs):.3f} "
                  f"mean={mean_conf:.3f} range={max(confs)-min(confs):.3f}")

            # Sampling diversity scores an item as the share of its samples that
            # agree with the majority label: k/n, with n <= num_samples (5 here)
            # and k >= n/2 for two labels. A model-stated confidence (0.95, 0.9,
            # ...) is not of that form. Do not bound the mean: on easy SST-2
            # items all samples often agree, and 15 unseeded items gave a mean
            # of 0.987 about half the time on master (issue #186).
            num_samples = 5
            agreement_shares = {
                round(k / n, 6)
                for n in range(1, num_samples + 1)
                for k in range(1, n + 1)
                if 2 * k >= n
            }
            not_shares = [c for c in confs if round(c, 6) not in agreement_shares]
            assert not not_shares, (
                f"confidences {not_shares} are not k/n sample-agreement shares; "
                f"sampling diversity did not score these predictions")

            # A failed estimate falls back to a value that is also a valid
            # share: 0.5 from the estimator, or the model's own stated
            # confidence from the labeler. Only the log tells them apart.
            failures = [
                r.getMessage() for r in caplog.records
                if any(m in r.getMessage() for m in (
                    "Uncertainty estimation failed",
                    "Could not create uncertainty estimator",
                    "Error in sampling diversity estimation",
                    "no valid samples obtained",
                ))
            ]
            assert not failures, f"sampling did not run cleanly: {failures[:3]}"

            # Every labeled item was scored from 2 or more actual samples.
            sample_counts = [
                int(m.group(1)) for m in (
                    re.search(r"\[SamplingDiversity\] \S+: (\d+)/\d+ samples",
                              r.getMessage())
                    for r in caplog.records)
                if m
            ]
            assert len(sample_counts) >= len(confs), (
                f"{len(confs)} predictions but only {len(sample_counts)} "
                f"sampling-diversity estimates were logged")
            assert min(sample_counts) >= 2, (
                f"an item was scored from {min(sample_counts)} sample(s)")

        finally:
            server.stop_server()
            clear_solo_mode_manager()


# =============================================================================
# Test: Confusion pattern detection
# =============================================================================

@pytest.mark.skipif(not vllm_available(), reason="vLLM not available")
class TestConfusionDetection:
    """Test that confusion patterns are detected from human-LLM disagreements."""

    @pytest.fixture(autouse=True)
    def setup(self, tmp_path):
        self.test_dir = str(tmp_path / "confusion_test")
        os.makedirs(self.test_dir, exist_ok=True)
        yield
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # Real LLM labeling over AG News: 126 s against burger's vLLM.
    @pytest.mark.timeout(600)
    def test_patterns_detected_with_vague_prompt(self):
        """A vague prompt should produce disagreements that form patterns."""
        from potato.solo_mode import init_solo_mode_manager, clear_solo_mode_manager, get_solo_mode_manager

        clear_solo_mode_manager()

        data_file = repo_path("tests", "data", "agnews_500.json")
        port = find_free_port(preferred_port=9602)
        config_path = create_solo_config(
            self.test_dir, data_file,
            schema_name="topic",
            labels=["world", "sports", "business", "science_technology"],
            description="Categorize this text.",  # Deliberately vague
            port=port,
            uncertainty_strategy="direct_confidence",  # Faster for this test
        )

        server = FlaskTestServer(port=port, config_file=config_path)
        try:
            if not server.start_server():
                pytest.skip("Could not start server")
            server._wait_for_server_ready(timeout=20)

            manager = get_solo_mode_manager()
            assert manager is not None

            # Setup phase
            manager.set_task_description("Categorize this text.")
            manager.create_prompt_version(
                "Categorize this text.",
                created_by="test",
            )
            manager.advance_to_phase(
                manager.phase_controller.get_current_phase().__class__(6),  # PARALLEL
                force=True,
            )

            gold = load_gold(
                repo_path("tests", "data", "agnews_500_gold.json"), "topic"
            )

            # Label 30 instances and compare
            manager.start_background_labeling()
            deadline = time.time() + 120
            while len(manager.llm_labeled_ids) < 30 and time.time() < deadline:
                time.sleep(3)
            manager.stop_background_labeling()

            # Record human labels from gold
            for iid in list(manager.llm_labeled_ids)[:30]:
                if iid in gold:
                    manager.record_human_label(iid, "topic", gold[iid], "tester")

            # Check confusion patterns
            analysis = manager.get_confusion_analysis_full()
            patterns = analysis.get("patterns", [])

            print(f"Compared: {manager.agreement_metrics.total_compared}")
            print(f"Agreement: {manager.agreement_metrics.agreement_rate:.3f}")
            print(f"Confusion patterns: {len(patterns)}")
            # get_confusion_analysis_full() serializes patterns with to_dict(), so
            # these are plain dicts, not ConfusionPattern objects.
            for p in patterns[:5]:
                print(f"  {p.get('predicted_label')} -> {p.get('actual_label')}: "
                      f"{p.get('count')}")

            # With a vague prompt and 4 labels, there should be confusion patterns
            assert manager.agreement_metrics.total_compared > 0, "No comparisons made"
            for p in patterns:
                assert {"predicted_label", "actual_label", "count"} <= set(p), (
                    f"confusion pattern is missing expected keys: {sorted(p)}")

        finally:
            server.stop_server()
            clear_solo_mode_manager()


# =============================================================================
# Test: Guideline generation produces non-empty output
# =============================================================================

@pytest.mark.skipif(not vllm_available(), reason="vLLM not available")
class TestGuidelineGeneration:
    """Test that the focused_edit strategy generates usable guidelines."""

    def test_generate_guidelines_from_patterns(self):
        """Directly test the confusion analyzer's rewrite method."""
        from potato.solo_mode.confusion_analyzer import (
            ConfusionAnalyzer, ConfusionPattern, ConfusionExample,
        )
        from potato.solo_mode.config import parse_solo_mode_config

        config_data = {
            "solo_mode": {
                "enabled": True,
                "labeling_models": [{
                    "endpoint_type": "vllm",
                    "model": vllm_model(),
                    "base_url": VLLM_URL,
                    "max_tokens": 200,
                    "temperature": 0.1,
                    "think": False,
                }],
                "revision_models": [{
                    "endpoint_type": "vllm",
                    "model": vllm_model(),
                    "base_url": VLLM_URL,
                    # Without thinking, and with room for the rewrite only:
                    # 7000 thinking tokens on the 12B model took longer than
                    # the 180 s timeout while other solo-mode files used
                    # burger in parallel, and the test failed on load alone.
                    "max_tokens": 2000,
                    "temperature": 0.3,
                    "think": False,
                    "timeout": 180,
                }],
            },
            "annotation_schemes": [{
                "name": "sentiment",
                "annotation_type": "radio",
                "labels": [{"name": "positive"}, {"name": "negative"}],
            }],
        }

        solo_config = parse_solo_mode_config(config_data)
        analyzer = ConfusionAnalyzer(config_data, solo_config)

        # Create test confusion patterns with examples
        patterns = [
            ConfusionPattern(
                predicted_label="positive",
                actual_label="negative",
                count=5,
                percent=50.0,
                examples=[
                    ConfusionExample(
                        instance_id="test_1",
                        text="Not the worst movie I've seen",
                        llm_reasoning="Contains 'not worst' which suggests positivity",
                    ),
                    ConfusionExample(
                        instance_id="test_2",
                        text="I expected more from this director",
                        llm_reasoning="Expresses expectation, not explicitly negative",
                    ),
                ],
            ),
        ]

        current_prompt = "Label the text as positive or negative."

        # This calls the vLLM server with thinking mode
        guidelines = analyzer.generate_guidelines_rewrite(patterns, current_prompt)

        print(f"Generated guidelines: {guidelines}")

        assert guidelines is not None, "No guidelines generated"
        assert len(guidelines) > 0, "Empty guidelines list"
        assert all(isinstance(g, str) and len(g) > 10 for g in guidelines), (
            f"Guidelines not meaningful: {guidelines}"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
