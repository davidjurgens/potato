"""
Meta-test: Verify every registered annotation schema type that stores user
annotations has a corresponding Selenium persistence test.

This acts as a CI gate — adding a new schema without a persistence test fails
the build, preventing the class of bugs where annotations silently don't persist.
"""

import os
import pytest

from potato.server_utils.schemas.registry import schema_registry

# Schema types that are display-only or do not store user annotations directly.
# These do not need persistence tests.
DISPLAY_ONLY_TYPES = {
    "pure_display",  # Read-only content (instructions, headers)
    "video",         # Video player display, no annotation stored
}

# Schema types that are composite (depend on another schema for storage)
# and whose persistence is tested through their parent schema's tests.
COMPOSITE_TYPES = {
    "span_link",         # Stores via span schema
    "coreference",       # Stores via span schema
    "event_annotation",  # Stores via span schema
}

# Mapping from schema type name to the Selenium test file that covers
# its annotation persistence. This is the authoritative registry.
PERSISTENCE_TEST_MAP = {
    "radio": "tests/selenium/test_annotation_persistence.py",
    "multiselect": "tests/selenium/test_annotation_persistence.py",
    "likert": "tests/selenium/test_annotation_persistence.py",
    "text": "tests/selenium/test_annotation_persistence.py",
    "number": "tests/selenium/test_annotation_persistence.py",
    "slider": "tests/selenium/test_annotation_persistence.py",
    "select": "tests/selenium/test_annotation_persistence.py",
    "multirate": "tests/selenium/test_annotation_persistence.py",
    "span": "tests/selenium/test_format_span_ui.py",
    "image_annotation": "tests/selenium/test_annotation_persistence.py",
    "spatial_annotation": "tests/jest/pc-viewer-state.test.js",
    "volume_annotation": "tests/playwright/test_volume_annotation.py",
    # Navigate-away-and-back, never a refresh: browsers cache form state
    # across reload and produce false positives (invariant 2).
    "episode_annotation": "tests/playwright/test_episode_annotation.py",
    "rollout_evaluation": "tests/playwright/test_rollout_evaluation.py",
    "grounding_eval": "tests/playwright/test_grounding_eval.py",
    "region_caption": "tests/playwright/test_region_caption.py",
    "audio_annotation": "tests/selenium/test_audio_annotation_ui.py",
    "video_annotation": "tests/selenium/test_annotation_persistence.py",
    "pairwise": "tests/selenium/test_pairwise_ui.py",
    "tree_annotation": "tests/selenium/test_conversation_tree_ui.py",
    "triage": "tests/selenium/test_triage_ui.py",
    "tiered_annotation": "tests/selenium/test_tiered_annotation_ui.py",
    "bws": "tests/selenium/test_bws_ui.py",
    "soft_label": "tests/selenium/test_soft_label_ui.py",
    "confidence": "tests/selenium/test_confidence_ui.py",
    "constant_sum": "tests/selenium/test_constant_sum_ui.py",
    "semantic_differential": "tests/selenium/test_semantic_differential_ui.py",
    "ranking": "tests/selenium/test_ranking_ui.py",
    "range_slider": "tests/selenium/test_range_slider_ui.py",
    "hierarchical_multiselect": "tests/selenium/test_hierarchical_ui.py",
    # Batch 2 schemas — Selenium persistence tests to be created
    "vas": "tests/selenium/test_vas_ui.py",
    "extractive_qa": "tests/selenium/test_extractive_qa_ui.py",
    "rubric_eval": "tests/selenium/test_rubric_eval_ui.py",
    "text_edit": "tests/selenium/test_text_edit_ui.py",
    "cloze": "tests/selenium/test_cloze_ui.py",
    # Navigate-away-and-back with the visual state (rated sliders, heard marks).
    "listening_test": "tests/playwright/test_listening_test_ui.py",
    "list_experiment": "tests/playwright/test_survey_experiments_ui.py",
    "randomized_response": "tests/playwright/test_survey_experiments_ui.py",
    "interlinear_gloss": "tests/playwright/test_interlinear_gloss_ui.py",
    "ego_network": "tests/playwright/test_ego_network_ui.py",
    "free_list": "tests/playwright/test_cultural_domain_ui.py",
    "triad_test": "tests/playwright/test_cultural_domain_ui.py",
    "price_list": "tests/playwright/test_incentive_elicitation_ui.py",
    "bdm": "tests/playwright/test_incentive_elicitation_ui.py",
    "belief_elicitation": "tests/playwright/test_incentive_elicitation_ui.py",
    "math_input": "tests/playwright/test_math_input_ui.py",
    "graph_annotation": "tests/playwright/test_graph_annotation_ui.py",
    "phylo_tree": "tests/playwright/test_phylo_tree_ui.py",
    "web_replay": "tests/playwright/test_web_replay_ui.py",
    "sequence_alignment": "tests/playwright/test_sequence_alignment_ui.py",
    "spectrogram_annotation": "tests/playwright/test_spectrogram_annotation_ui.py",
    "geo_annotation": "tests/playwright/test_geo_annotation_ui.py",
    "gene_model": "tests/playwright/test_gene_model_ui.py",
    "viewer_selection": "tests/playwright/test_protein_structure_ui.py",
    "peak_picking": "tests/playwright/test_spectrum_peak_picking_ui.py",
    "chemical_structure": "tests/playwright/test_chemical_structure_ui.py",
    "interval_label": "tests/playwright/test_time_series_ui.py",
    "microscopy": "tests/playwright/test_microscopy_ui.py",
    "error_span": "tests/selenium/test_error_span_ui.py",
    "record_audio": "tests/selenium/test_record_audio_ui.py",
    "click_reveal": "tests/selenium/test_click_reveal_ui.py",
    "tap_along": "tests/selenium/test_tap_along_ui.py",
    "cursor_reveal": "tests/selenium/test_cursor_reveal_ui.py",
    "card_sort": "tests/selenium/test_card_sort_ui.py",
    "conjoint": "tests/selenium/test_conjoint_ui.py",
    "trajectory_eval": "tests/playwright/test_trajectory_eval.py",
    "trajectory_edit": "tests/selenium/test_trajectory_edit_ui.py",
    # Agent-evaluation schemas — Selenium persistence tests to be created
    "process_reward": "tests/selenium/test_process_reward_ui.py",
    "code_review": "tests/selenium/test_code_review_ui.py",
    # M-series multi-agent + multimodal schemas (each has a dedicated UI test)
    "agent_interaction_graph": "tests/selenium/test_agent_interaction_graph_ui.py",
    "agent_scorecard": "tests/selenium/test_agent_scorecard_ui.py",
    "emergent_behavior": "tests/selenium/test_emergent_behavior_ui.py",
    "failure_attribution": "tests/selenium/test_failure_attribution_ui.py",
    "gui_trajectory": "tests/selenium/test_gui_trajectory_ui.py",
    "handoff_review": "tests/selenium/test_handoff_review_ui.py",
    "multimodal_reasoning": "tests/selenium/test_multimodal_reasoning_ui.py",
    "speech_transcript": "tests/selenium/test_speech_transcript_ui.py",
    "table_grid": "tests/selenium/test_table_grid_ui.py",
    "temporal_grounding": "tests/selenium/test_temporal_grounding_ui.py",
    "tool_call_review": "tests/selenium/test_tool_call_review_ui.py",
    "retrieval_relevance": "tests/selenium/test_retrieval_relevance_ui.py",
    "tool_contention": "tests/selenium/test_tool_contention_ui.py",
    "voice_interaction": "tests/selenium/test_voice_interaction_ui.py",
    # Multi-document event schema (hidden-input JSON persistence)
    "multi_document_event": "tests/selenium/test_multi_document_event_ui.py",
    # Agent-eval turn/session schemas (hidden-input JSON persistence; each
    # reads the server-restored hidden value before wiring events)
    "consensus_tracking": "tests/selenium/test_consensus_tracking_ui.py",
    "context_attribution": "tests/selenium/test_context_attribution_ui.py",
    # Real click, Next then Previous, drawn marker + /get_annotations; the
    # survey-page path; the continuous trace in tests/playwright/test_affect_grid_ui.py.
    "affect_grid": "tests/selenium/test_affect_grid_ui.py",
}

# Types that are exempt from the file-existence check because their
# persistence is covered by a generic test file that may not exist yet.
# When the generic test is created, remove entries from this set.
EXEMPT_FROM_FILE_CHECK = {
    "radio", "multiselect", "likert", "text", "number", "slider",
    "select", "multirate", "image_annotation", "video_annotation",
    "soft_label", "confidence", "constant_sum", "semantic_differential",
    "range_slider", "hierarchical_multiselect",
    "vas", "extractive_qa", "rubric_eval", "text_edit", "error_span",
    "card_sort", "conjoint", "trajectory_eval", "trajectory_edit",
    "process_reward", "code_review",
    # Selenium persistence tests still to be written (hidden-input JSON
    # persistence contract is unit-covered in the meantime):
    "multi_document_event", "consensus_tracking", "context_attribution",
    # 3D needs a WebGL context, which neither jsdom nor a headless Selenium
    # run reliably provides, so its save/restore contract is covered by a Jest
    # test that drives the manager against a stub scene. The rendering itself
    # is verified in a real browser instead -- see the Wave 8 plan.
    "spatial_annotation",
}


#: Mapped test files that do not exist (found 2026-12-23). These types have
#: no persistence test at that path; most have none at all. Frozen: the list
#: may only shrink, as tests are written and the map pointed at them.
KNOWN_MISSING_FILES = frozenset({
    "tests/selenium/test_annotation_persistence.py",
    "tests/selenium/test_card_sort_ui.py",
    "tests/selenium/test_code_review_ui.py",
    "tests/selenium/test_confidence_ui.py",
    "tests/selenium/test_conjoint_ui.py",
    "tests/selenium/test_consensus_tracking_ui.py",
    "tests/selenium/test_constant_sum_ui.py",
    "tests/selenium/test_context_attribution_ui.py",
    "tests/selenium/test_error_span_ui.py",
    "tests/selenium/test_extractive_qa_ui.py",
    "tests/selenium/test_hierarchical_ui.py",
    "tests/selenium/test_process_reward_ui.py",
    "tests/selenium/test_range_slider_ui.py",
    "tests/selenium/test_rubric_eval_ui.py",
    "tests/selenium/test_semantic_differential_ui.py",
    "tests/selenium/test_soft_label_ui.py",
    "tests/selenium/test_text_edit_ui.py",
    "tests/selenium/test_vas_ui.py",
})


def test_mapped_persistence_tests_exist():
    """A map entry is a claim that a navigate-away-and-back test exists.
    The key-only check above passed with 18 named files missing."""
    import os
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    missing = {f for f in PERSISTENCE_TEST_MAP.values() if not os.path.exists(os.path.join(root, f))}
    assert missing <= KNOWN_MISSING_FILES, (
        f"persistence tests named in the map but not on disk: {sorted(missing - KNOWN_MISSING_FILES)}")
    fixed = KNOWN_MISSING_FILES - missing
    assert not fixed, f"these now exist or are no longer mapped; drop them from KNOWN_MISSING_FILES: {sorted(fixed)}"


class TestPersistenceCoverage:
    """Ensure every schema type that stores annotations has persistence tests."""

    def test_all_schema_types_have_persistence_mapping(self):
        """Every non-display, non-composite schema type must appear in PERSISTENCE_TEST_MAP."""
        all_types = set(schema_registry.get_supported_types())
        exempt = DISPLAY_ONLY_TYPES | COMPOSITE_TYPES
        types_needing_tests = all_types - exempt

        missing = types_needing_tests - set(PERSISTENCE_TEST_MAP.keys())
        assert not missing, (
            f"Schema types missing persistence test mapping: {sorted(missing)}. "
            f"Add entries to PERSISTENCE_TEST_MAP in {__file__} and write "
            f"Selenium persistence tests. See internal/annotation-persistence.md."
        )

    def test_persistence_test_files_exist(self):
        """The test files referenced in PERSISTENCE_TEST_MAP must actually exist."""
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        missing_files = {}

        for schema_type, test_file in PERSISTENCE_TEST_MAP.items():
            if schema_type in EXEMPT_FROM_FILE_CHECK:
                continue
            full_path = os.path.join(repo_root, test_file)
            if not os.path.isfile(full_path):
                missing_files[schema_type] = test_file

        assert not missing_files, (
            f"Persistence test files not found: {missing_files}. "
            f"Create these files or update PERSISTENCE_TEST_MAP."
        )

    def test_display_only_types_are_actually_display_only(self):
        """Sanity check: types in DISPLAY_ONLY_TYPES should exist in the registry."""
        all_types = set(schema_registry.get_supported_types())
        unknown = DISPLAY_ONLY_TYPES - all_types
        assert not unknown, (
            f"DISPLAY_ONLY_TYPES contains unknown schema types: {sorted(unknown)}. "
            f"Update the set or register the schema."
        )

    def test_composite_types_are_registered(self):
        """Sanity check: types in COMPOSITE_TYPES should exist in the registry."""
        all_types = set(schema_registry.get_supported_types())
        unknown = COMPOSITE_TYPES - all_types
        assert not unknown, (
            f"COMPOSITE_TYPES contains unknown schema types: {sorted(unknown)}. "
            f"Update the set or register the schema."
        )
