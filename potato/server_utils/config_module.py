"""
Config module with enhanced security validation and error handling.
"""

import yaml
import math
import os
import shlex
import sys
import logging
import re
import codecs
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse
import json

config = {}


def clear_config():
    """Clear the global config dictionary. Used for testing to ensure clean state."""
    global config
    config.clear()


# Use centralized logging - avoid duplicate basicConfig
logger = logging.getLogger(__name__)


class ConfigValidationError(Exception):
    """Custom exception for configuration validation errors."""
    pass


class ConfigSecurityError(Exception):
    """Custom exception for configuration security violations."""
    pass


import difflib

# The localizable UI string keys (single source of truth). The ui_language
# whitelist below is derived from these so a new string never needs a duplicate
# whitelist edit. Safe import: i18n has no dependency back on this module.
from potato.server_utils.i18n import UI_LANG_DEFAULTS as _UI_LANG_DEFAULTS
_UI_LANG_KEYS = set(_UI_LANG_DEFAULTS)

# ============================================================================
# Known config key schema (hierarchical)
# Keys map to None (leaf), set (known sub-keys), or dict (nested schema).
# Used by validate_unknown_keys() to warn about typos at all nesting levels.
# ============================================================================
#: Every key an endpoint reads under ai_support.ai_config (and the visual
#: endpoint's visual_ai_config).
_AI_CONFIG_KEYS = {
    "model": None, "base_url": None, "api_base": None,
    "api_key": None, "max_tokens": None, "temperature": None,
    "timeout": None, "enabled": None,
    "detail": None, "json_mode": None, "max_image_size": None,
    "think": None,
    "classes": None, "custom_classes": None,
    "confidence_threshold": None, "iou_threshold": None,
    "device": None, "max_frames": None, "default_video_fps": None,
    # `include.all` is the switch most authors want and the one whose
    # absence is silent, so a typo in it must not pass either.
    "include": {"all", "special_include"},
}


KNOWN_CONFIG_KEYS = {
    # === Core / required ===
    "item_properties": {
        "id_key", "text_key", "category_key", "kwargs",
        # The image counterpart of text_key, for AI support on a multimodal
        # item. `ai_support.image_key` overrides it.
        "image_key",
        # Item fields kept out of everything the annotator's browser receives.
        "private_keys",
    },
    "data_files": None,
    "task_dir": None,
    "output_annotation_dir": None,
    # Deprecated; folded onto export_annotation_format at load time. Kept here
    # so an old config gets the deprecation warning rather than "unrecognized".
    "output_annotation_format": None,
    "annotation_task_name": None,
    "task_description": None,
    "annotation_task_description": None,

    # === Dataset publishing (HuggingFace / Zenodo / archive) ===
    # Descriptive metadata for the auto-generated dataset card / Zenodo deposit,
    # and feature/runtime options. Both optional; publishing works with neither.
    "dataset_metadata": None,
    "publish": None,

    # === Data sources ===
    "data_directory": None,
    "data_directory_encoding": None,
    "data_sources": None,
    "data_cache": {"enabled", "ttl_seconds", "max_size_mb"},
    "watch_data_directory": None,
    "watch_poll_interval": None,
    "partial_loading": None,

    # === Annotation ===
    "annotation_schemes": None,
    "phases": None,

    # === Auth / login ===
    "authentication": {
        "method", "providers", "user_identity_field", "database_url",
        "user_config_path", "auto_register", "allow_local_login",
        "allowed_domain", "allowed_domains", "allowed_org", "saml",
    },
    "login": {"type", "url_argument", "allow_registration"},
    # Read at top level by routes.py and every crowd provider, never under
    # `login` — they sat in that block for releases, so a config that put them
    # where the allowlist implied got no warning and no redirect.
    "auto_redirect_on_completion": None,
    "auto_redirect_delay": None,
    "user_config": {"allow_all_users", "users"},
    "require_password": None,
    "require_no_password": None,
    "secret_key": None,

    # === Server ===
    "server": {"port", "host", "debug"},
    "port": None,
    "host": None,
    "session_timeout_minutes": None,
    "customjs": None,
    "customjs_hostname": None,
    "site_dir": None,
    "site_file": None,
    "persist_sessions": None,
    "session_lifetime_days": None,
    "session_cookie_samesite": None,
    "session_cookie_secure": None,
    # Personal API tokens (server_utils/user_tokens.py).
    "api_tokens": {"enabled": None, "max_days": None},
    # Opt-in HTTP security headers (server_utils/security_headers.py).
    "security_headers": {"enabled": None, "hsts_max_age": None,
                         "hsts_include_subdomains": None, "referrer_policy": None,
                         "https_redirect": None, "redirect_host": None},
    # Admin action audit log (server_utils/admin_audit.py): bool or a path.
    "admin_audit_log": None,
    "max_request_mb": None,
    "media_access": None,
    "ai_requests_per_minute": None,
    "base_html_template": None,

    # === Quality control ===
    "attention_checks": {
        "enabled", "items_file", "frequency", "probability",
        "min_response_time", "failure_handling", "geometry_iou_tolerance",
    },
    "gold_standards": {
        "enabled": None, "items_file": None, "mode": None, "frequency": None,
        "accuracy": {"min_threshold", "evaluation_count",
                     "on_below_threshold", "block_message"},
        "auto_promote": None, "feedback": None, "geometry_iou_tolerance": None,
    },
    "gold_standards_file": None,
    "pre_annotation": {
        "enabled", "field", "highlight_low_confidence",
        "predictions_file", "allow_modification", "show_confidence",
    },
    "agreement_metrics": {"min_overlap", "refresh_interval", "enabled"},
    "quality_control": None,

    # === AI ===
    "ai_support": {
        "enabled": None, "endpoint_type": None, "ai_config_file": None,
        "option_highlighting": None, "features": None, "cache_config": None,
        # The study's no-assistance comparison group (assist_holdout.py).
        "holdout": {"fraction", "salt"},
        # Which item field holds the picture. The AI path reads exactly one
        # field -- `item_properties.text_key` -- and sniffs it to decide
        # whether the item is an image, so a multimodal item could send its
        # text or its photograph but never both.
        "image_key": None,
        # Spelled out rather than left opaque so `ai_support.ai_config.modle`
        # is caught. The union of every key any endpoint reads: the shared
        # ones first, then the per-endpoint ones (openai_vision's detail /
        # json_mode / max_image_size, vllm's think, yolo and sam's detection
        # settings). An `ai_config_file` merges its keys in here flat, so the
        # same list covers that file's contents.
        "ai_config": _AI_CONFIG_KEYS,
        # A second endpoint for image and video items (ai_cache.py), with its
        # own settings; without visual_ai_config it reuses ai_config. Both
        # were read but not declared, so the documented setup failed
        # `validate --strict`.
        "visual_endpoint_type": None,
        "visual_ai_config": _AI_CONFIG_KEYS,
    },
    "chat_support": {
        "enabled", "endpoint_type", "ai_config", "ui",
        # Read at chat_manager.py:52. It was not ignored -- a template set here
        # took effect -- but it was rejected here, so the only way to change
        # what the chat assistant is told, including the default's instruction
        # not to name a label, could not pass `validate --strict`.
        "system_prompt",
    },

    # === Advanced features ===
    "training": {
        # allow_retry is read at routes.py `training_config.get('allow_retry', True)`
        # but was missing here, so every config that set it got an "unrecognized key"
        # warning and the reader had to fall back to the default.
        "enabled", "data_file", "annotation_schemes",
        "passing_criteria", "feedback", "failure_action", "allow_retry",
    },
    "active_learning": {
        "enabled", "classifier", "vectorizer",
        "min_annotations_per_instance", "min_instances_for_training",
        "max_instances_to_reorder", "update_frequency",
        "resolution_strategy", "random_sample_percent", "schema_names",
        "database", "model_persistence", "llm", "query_strategy",
        "hybrid_weights", "cold_start_strategy", "confidence_method",
        # Read for the LLM cold start (llm.consistency_samples wins).
        "consistency_samples",
        "classifier_params", "vectorizer_params", "calibrate_probabilities",
        "bald_params", "use_icl_ensemble", "icl_ensemble_params",
        "annotation_routing", "routing_thresholds",
        # Flat spellings of the dataclass fields. parse_active_learning_config
        # reads any ActiveLearningConfig field and the active-learning guides
        # use these, but they were missing here, so --strict rejected them.
        "classifier_name", "classifier_kwargs", "vectorizer_name",
        "vectorizer_kwargs", "cold_start_batch_size", "verification_sample_rate",
        "model_persistence_enabled", "model_save_directory",
        "model_retention_count", "llm_enabled", "llm_config",
    },
    "category_assignment": {
        "enabled": None,
        # Accepted as the other spelling of item_properties.category_key,
        # which is where the code used to look and only there -- so a config
        # putting it in the block named after the feature ran with every item
        # uncategorized and looked healthy.
        "category_key": None,
        "qualification": None,
        "fallback": None,
        "dynamic": {
            "enabled": None,
            "min_annotations_for_consensus": None,
            "agreement_method": None,
            "learning_rate": None,
            "update_interval_seconds": None,
            "base_probability": None,
        },
    },
    "batch_assignment": {
        "groups", "annotator_key", "auto_assign_annotators", "group_by_condition",
        "randomize_within_list",
    },
    "diversity_ordering": {
        "enabled", "model_name", "num_clusters", "items_per_cluster",
        "auto_clusters", "prefill_count", "batch_size",
        "recluster_threshold", "preserve_visited",
        "trigger_ai_prefetch", "cache_dir",
    },
    "embedding_visualization": {
        "enabled", "sample_size", "include_all_annotated",
        "embedding_model", "image_embedding_model", "umap", "label_source",
    },
    # The project-wide embedder (corpus map, diversity ordering, duplicate
    # detection). Backend-specific extras (entrypoint, endpoint, headers,
    # batch_size, modality, frames…) are passed through to the backend, so this
    # block deliberately does not enumerate them.
    "embeddings": None,
    "adjudication": {
        "enabled", "adjudicator_users", "min_annotations",
        "agreement_threshold", "fast_decision_warning_ms",
        "error_taxonomy", "similarity",
        "require_notes_on_override", "show_agreement_scores",
        "show_annotator_names",
        "output_subdir", "require_confidence",
        "show_all_items", "show_timing_data",
        "include_machine_annotators", "min_human_annotations",
        # Read by the adjudication queue (adjudication.py) but undeclared, so
        # a real setting warned "unrecognized" and failed `validate --strict`.
        "require_fully_annotated",
        # How agreement resolves an item without adjudication, and the share
        # of agreed items sent to the adjudicator anyway as an audit.
        "consensus", "audit_unanimous_rate", "audit_seed",
    },
    "annotator_dashboard": {
        "enabled", "show_project_progress", "show_personal_progress",
        "show_active_annotators",
    },
    "database": {"type", "host", "database", "username", "password", "port",
                 "pool_size", "pool_timeout", "connection_string"},
    "bws_config": {
        "tuple_size", "num_tuples", "seed", "min_item_appearances", "scoring",
    },
    "ibws_config": {
        "tuple_size", "max_rounds", "seed", "scoring_method",
        "tuples_per_item_per_round",
    },
    "mace": {
        "enabled", "min_annotations_per_item", "trigger_every_n", "num_restarts",
        "min_items", "num_iters",
    },
    # Recorded three levels deep because that is where icl_labeling is
    # actually configured. It was `None` -- sub-keys unchecked -- and its real
    # shape is nested, so the flat block a reader would naturally write
    # (`min_confidence`, `num_examples`, `schema_names`) validated clean,
    # booted clean and did nothing at all.
    "icl_labeling": {
        "enabled": None,
        "example_selection": {
            "min_agreement_threshold", "min_annotators_per_instance",
            "max_examples_per_schema", "refresh_interval_seconds",
        },
        "llm_labeling": {
            "batch_size", "trigger_threshold", "confidence_threshold",
            "batch_interval_seconds", "max_total_labels",
            "max_unlabeled_ratio", "pause_on_low_accuracy",
            "min_accuracy_threshold",
        },
        "verification": {"enabled", "sample_rate", "selection_strategy",
                         "mix_with_regular_assignments", "assignment_mix_rate"},
        "persistence": {"predictions_file"},
    },
    # `llm_labeling` is deliberately NOT here. It was a recognized top-level
    # key that nothing read: the only reader is icl_labeler.py:188, which
    # reads it as a sub-block of `icl_labeling`, and that is where the bundled
    # example puts it. Recognized-but-inert is the worst of both -- a config
    # naming a made-up model with a nonsense batch size validated clean,
    # booted clean, logged nothing and registered no route. Unlisted, the
    # unknown-key check points the author at `icl_labeling` instead.

    # === UI & layout ===
    "ui": None,
    "ui_config": None,
    # Third level recorded because it is where the form layout is actually
    # configured, and an undeclared key is invisible to the JSON Schema, the
    # config reference and `validate --strict` alike.
    "layout": {
        "grid": {"columns", "gap", "row_gap", "align_items"},
        "breakpoints": {"mobile", "tablet"},
        "groups": {"id", "schemas", "title", "description", "collapsible",
                   "collapsed_default", "background_color"},
        "order": None,
        "styling": {"align_items", "content_align", "group_background_odd",
                    "group_background_even", "group_padding", "form_padding"},
    },
    "instance_display": {"fields", "layout", "resizable"},
    "format_handling": {"enabled", "default_format", "pdf", "spreadsheet"},
    # Derived from the shared English defaults (single source of truth) plus
    # the "_base" control key, which selects a bundled catalog to layer inline
    # overrides on top of. Adding a UI string in i18n.py auto-updates this.
    "ui_language": {"_base", *_UI_LANG_KEYS},
    "base_css": None,
    "ui_debug": None,
    "hide_navbar": None,
    "task_layout": None,

    # === Content ===
    "annotation_instructions": None,
    # A list of entries; the sub-keys belong to each entry (see prior_answers.py).
    "prior_answers": {"schema", "title", "collapsible", "collapsed_default"},
    # Read by CredentialManager.from_config(). The top-level
    # `env_substitution` alias that used to sit here was read by nothing;
    # the working form has always been nested under this key.
    "credentials": {"env_substitution", "env_file"},
    "annotation_codebook_url": None,
    "custom_footer_html": None,
    "header_file": None,
    "header_logo": None,

    # === Annotation features ===
    "keyword_highlight_settings": None,
    "keyword_highlights_file": None,
    "highlight_linebreaks": None,
    "list_as_text": {"text_list_prefix_type", "horizontal", "alternating_shading"},
    "jumping_to_id_disabled": None,
    "review_mode": {"enabled", "auto_advance", "advance_on", "delay_ms"},
    "horizontal_key_bindings": None,
    "completion_code": None,
    "allow_phase_back_navigation": None,
    "require_fully_annotated": None,
    "export_include_phase_data": None,
    # Write annotation_changes.csv — the timestamped record of every answer revision.
    # Off by default: it is much larger than the annotations and carries fine-grained
    # interaction detail not every study wants to distribute.
    "export_include_annotation_changes": None,
    # Sidecar files of per-item behavioural measurements. Off by default for
    # the same reason as annotation changes, and because they describe
    # identifiable annotators.
    "export_include_typing_dynamics": None,
    "export_include_authenticity": None,
    "export_annotation_format": None,
    "auto_export_interval": None,

    # === Media ===
    "audio_annotation": {
        "waveform_cache_dir", "waveform_look_ahead", "waveform_cache_max_size",
        "client_fallback_max_duration",
    },
    "media_directory": None,
    "serve_raw_medical_files": None,
    # Series fetched from DICOMweb servers (potato/media/dicomweb.py).
    "dicomweb": {"servers", "cache_dir"},
    # MONAI Label servers a volume scheme's prefill_model runs on, and the
    # loop that sends them images and labels (potato/media/monai_loop.py).
    "monai_label": {
        "servers": None,
        "loop": {"server", "model", "schema", "trigger", "min_annotators", "consensus",
                 "train_after", "train_params", "strategy", "strategy_params",
                 "strategy_timeout", "timeout", "push_images_on_start"},
    },

    # === External integrations ===
    # Crowd-provider selection + per-provider sub-blocks (validated by the
    # provider registry in potato/crowdsourcing/registry.py at init time).
    "crowdsourcing": None,
    "mturk": None,
    "prolific": {
        "config_file_path", "token", "study_id",
        "max_concurrent_sessions", "workload_checker", "workload_checker_period",
        "completion_code", "sandbox_mode",
    },
    "webhooks": {"enabled", "endpoints"},
    # Model Context Protocol control surface. Absent or disabled means the
    # blueprint is never registered, so the endpoints do not exist at all.
    "mcp": {
        "enabled": None, "tools": None, "destructive": None, "scope": None,
        "auth": None, "audit_log": None, "allow_debug": None,
        # Show annotators' real usernames to operator tools instead of stable
        # pseudonyms (potato/mcp_server/pseudonyms.py).
        "expose_usernames": None,
        # Streamable HTTP at /mcp inside the study server (wsgi_bridge.py).
        "http": {"enabled", "public_url", "allowed_hosts", "allowed_origins"},
        # Potato as its own OAuth 2.1 authorization server (oauth.py).
        "oauth": {"enabled", "max_role", "max_grant_days", "access_token_minutes",
                  "allow_dynamic_registration", "allowed_client_hosts"},
        "rate_limit": {"calls_per_minute", "writes_per_minute"},
        # The inline review form linked from propose_annotation.
        "app": {"enabled"},
    },
    "trace_ingestion": {
        "enabled": None, "sources": None, "api_key": None, "notify_annotators": None,
        # Opt back in to an unauthenticated receiver. Without an api_key the
        # webhook endpoints now reject every request; this re-opens them.
        "allow_unauthenticated": None,
        # Mask personal data in a trace before it is stored (routes_trace_ingestion).
        "pii_redaction": {"enabled", "categories"},
        # Scores back to Langfuse / LangSmith, or gen_ai.evaluation.result
        # records to an OTLP collector (trace_ingestion/writeback.py).
        "writeback": {
            "trigger": None, "score_prefix": None, "min_annotators": None,
            "langfuse": {"host", "public_key_env", "secret_key_env", "score_configs"},
            "langsmith": {"api_url", "api_key_env"},
            "otel": {"endpoint", "headers_env"},
        },
        # Pull traces on request from services that keep them (trace_ingestion/pull.py).
        "pull": {"phoenix": {"url", "api_key_env"}, "logfire": {"url", "token_env"}},
    },
    "cot_segmentation": {
        "source_key", "target_key", "strategy", "min_step_chars", "max_steps",
        "markers", "sentences_per_step", "llm_max_chars",
    },
    # Agreement drift tracking: agreement scored per time window, plus the
    # re-calibration prompt that fires when the latest window falls below the
    # project baseline. See potato/server_utils/iaa/drift.py.
    # Cost estimate + spend cap for AI actions. See potato/ai/cost.py.
    "ai_budget": {"cap_usd", "prices"},
    # Decision models on the annotation page and what uses them
    # (potato/ai/decision_assist.py; plans/ai-assistance-ideas.md wave 1).
    "decision_assist": {
        "enabled": None,
        "source": {"endpoint_type", "base_url", "model", "calibration", "api_key_env",
                   "timeout", "state_key", "device", "max_options"},
        "min_calibration_labels": None,
        "schemes": None,
        "second_look": {"enabled", "schemes", "model_threshold", "annotator_threshold",
                        "reveal", "placebo_rate", "max_rate"},
        "option_sets": {"enabled", "schemes", "coverage", "min_options", "show", "score",
                        "min_coverage_labels"},
        "reference_monitor": {"enabled", "schemes", "confident", "implausible", "alpha",
                              "min_labels", "every"},
        "rationale_check": {"enabled", "pairs", "model_threshold", "label_threshold",
                            "min_chars"},
        "where_to_look": {"enabled", "schemes", "top", "min_paragraphs"},
        "code_fit_check": {"enabled", "threshold", "min_definition_chars", "max_rate"},
        "candidate_ranking": {"enabled", "kinds", "chips", "max_candidates"},
        "trace_locator": {"enabled", "schemes", "verdict", "region_mass"},
        "adapt": {"enabled", "scheme", "promote", "min_eval_labels"},
        "disagreement_explainer": {"enabled", "confident", "unsure", "top", "max_sentences"},
    },
    # Named assistance arms: which annotator gets which help on which item
    # (potato/assist_holdout.py).
    "assist_experiment": {"unit": None, "salt": None, "arms": None, "block_size": None,
                          "adaptive": {**{k: None for k in (
                                          "enabled", "surfaces", "explore", "min_answers",
                                          "margin", "refit_seconds")},
                                       "per_class": {"enabled", "scheme", "min_answers",
                                                     "confident"}}},
    # The model_review strategy's audit sample (potato/model_review.py).
    "model_review": {"audit_rate", "empty_rate", "audit_share", "seed"},
    # Informative pairs for pairwise ranking (potato/active_pairs.py).
    "active_pairs": {"scheme", "pairs_per_round", "max_rounds", "random_share", "audit_rate",
                     "confident", "seed", "prior_weight"},
    # A calibrated label chip for drawn regions (potato/ai/region_label.py).
    "region_labels": {"enabled", "schemes", "confident", "critique_below", "min_labels",
                      "model", "context_ratio"},
    # Span boundary snapping (potato/ai/span_snap.py).
    "span_snapping": {"enabled", "schemes", "threshold", "max_tokens"},
    # Ghost segments for audio and video (potato/ai/segment_proposals.py).
    "segment_proposals": {"enabled": None, "schemes": None, "source": None, "min_seconds": None,
                          "label_sets": {"enabled", "coverage", "min_labels", "asr_model",
                                         "language"}},
    # Where item text may go for assistance (potato/ai/assist_router.py).
    "assist_policy": {"data_locality", "remote_fields", "escalation"},
    "calibration": {"enabled", "windows", "window_by", "drop_threshold"},
    "judge_alignment": {"enabled", "ai_support", "schemas", "few_shot", "inline"},
    # Programmatic and judge evaluators (potato/evaluators). pii_redaction masks
    # personal data in a prompt before it goes to a remote judge.
    "evaluators": {"pii_redaction": {"enabled", "categories"}, "cache": {"enabled", "path"},
                   # Named judge panels: {name: [ai_support block, ...]}.
                   "judge_panels": None},
    # Boundary Lab: counterfactual boundary probing (decision boundaries,
    # contrast-set export, invariance-probe quality control).
    "boundary_probing": {
        "enabled", "schema", "probes_per_item", "include_invariance",
        "sources", "precomputed_key", "rationale_on_flip", "debounce_ms",
        "ai_support",
    },
    # Truth Serum: surprisingly-popular scoring (peer-prediction micro-question).
    "truth_serum": {"enabled", "schema", "question", "min_annotators"},
    # Think-Aloud: local voice rationales + rule-based spoken-label phrases.
    "thinkaloud": {"enabled", "schema", "stt", "model", "chunk_seconds",
                   "stems", "fillers", "require_spoken_label", "language"},
    # Pocket Mode: mobile-first annotation surface (PWA) at /pocket.
    "pocket": {"enabled", "batch_size", "auto_redirect"},
    # text_as_image: the item text is rendered to a PNG server-side, so an
    # annotator cannot copy it into a chatbot. Accepts `true` as well as this
    # mapping. See potato/server_utils/text_to_image.py.
    "text_as_image": {"enabled", "font_size", "max_width", "font_path"},
    # KaTeX math rendering in item text, display fields and trace steps.
    # Validated in detail by potato.math_rendering.validate_math_config().
    "math": {"enabled", "delimiters", "fields", "macros"},
    # Keystroke logging: content-blind typing dynamics on free-text fields, and
    # the composed/transcribed/pasted detection built on them. Validated in
    # detail by validate_keystroke_logging_config().
    "keystroke_logging": {
        "enabled", "fidelity", "include_schemas", "exclude_schemas",
        "store_events", "classify_paste_source", "idle_session_ms",
        "flush_interval_ms", "pause_thresholds_ms", "disclose_to_annotators",
        "disclosure_text", "detection", "phases",
    },
    # Annotation telemetry: content-blind drawing dynamics on geometry schemas,
    # and the rubber-stamping screening built on them. Validated in detail by
    # validate_annotation_telemetry_config().
    "annotation_telemetry": {
        "enabled", "fidelity", "include_schemas", "exclude_schemas",
        "store_events", "idle_ms", "flush_interval_ms",
        "disclose_to_annotators", "disclosure_text", "detection", "phases",
    },
    # Authenticity paradata: page-level, content-blind signals of outsourced or
    # automated work (leaving the page, copying the item, external pastes,
    # webdriver) for every task type. Validated by validate_authenticity_config().
    "authenticity": {
        "enabled", "flush_interval_ms", "min_away_ms", "track_pointer",
        "disclose_to_annotators", "disclosure_text", "detection", "phases",
    },
    # The always-on interaction tracker (clicks, focus, scroll, shortcut keys).
    "interaction_tracking": {"enabled", "disclose_to_annotators", "disclosure_text",
                             "phases"},
    # Incentive payments for price_list / bdm / belief_elicitation answers.
    # Validated by potato.incentives.validate_incentives_config().
    "incentives": {"enabled", "currency", "rules", "pay", "max_bonus", "seed", "only_finished"},
    # Scheduled sessions and their messages. Validated in full (unknown keys
    # refused, credentials refused inline) by
    # potato.scheduling.config.validate_schedule_config().
    "schedule": {"timezone", "seed", "poll_seconds", "scheduler", "waves",
                 "experience_sampling", "delphi"},
    "notifications": {"dry_run", "base_url", "channels", "contact", "templates"},
    # Between-subjects conditions for experiment designs. Validated by
    # experiment_conditions.validate_conditions_config().
    "conditions": {"factors", "assignment", "balance_on", "max_per_cell", "cells",
                   "in_progress_minutes"},
    # Timed trials on the annotation page. Validated by
    # potato.trial_timing.validate_trial_timing_config().
    "trial_timing": {"enabled", "fixation_ms", "fixation_symbol", "stimulus_duration_ms",
                     "trial_duration_ms", "iti_ms", "response", "item_overrides",
                     "disable_back_navigation", "show_response_options", "presentation"},
    # Psychometrics: live IRT (labels with error bars) + adaptive routing.
    "psychometrics": {**{k: None for k in (
                          "enabled", "schema", "refit_interval", "min_observations",
                          "min_annotators_per_item", "confidence_threshold",
                          "cost_per_judgment", "discrimination_flag_threshold",
                          "include_machine_annotators")},
                      "model_prior": {"source", "floor_rate", "min_annotators"}},
    # Multiplayer Rooms: live norming sessions, adjudication huddles, shadowing.
    "rooms": {"enabled", "who_can_create", "persist_votes", "poll_interval_ms",
              "max_members", "schema"},
    # Live collaborative sessions: teams annotating the same items together.
    # Validated in depth by potato.collab.config.validate_collab_block().
    "collab": {"enabled", "who_can_create", "max_members", "default_mode",
               "conflict_policy", "require_signoff", "blind_first", "sync_view",
               "exclude_members_from_solo", "transport",
               "poll_interval_ms", "hidden_poll_interval_ms", "sse", "max_items",
               "teams"},
    # Judge Calibration: LLM-as-judge auto-labeling + blind human calibration.
    # Leaf sub-dicts (sampling/human/calibration/output) are validated by
    # validate_judge_calibration_config(); kept shallow here to avoid
    # unknown-key churn while the feature stabilizes.
    "judge_calibration": {
        "enabled", "prompt", "models", "k_samples", "max_items", "fraction",
        "sampling", "human", "schemas", "calibration", "output", "state_dir",
    },
    # Machine annotators: raters that are tools or models rather than people.
    # Declaring one is what separates a legitimate machine rater from the
    # fabricated user the importers refuse to write. Leaf validation of
    # `annotators` lives in validate_machine_annotators_config(); kept shallow
    # here for the same reason as judge_calibration above.
    "machine_annotators": {"enabled", "require_declaration", "annotators",
                           "phases"},
    # People's codes from outside Potato (a spreadsheet from an earlier
    # round), loaded at boot as those people's work (machine_raters.py).
    "human_annotations_file": None,
    "triage": {"enabled", "order", "default_priority", "show_badge",
               "signal_field", "invert_signal", "rules"},
    # Datasets / Experiments: versioned eval datasets + experiment runs.
    "datasets": {"enabled", "storage", "agents", "tool_simulations", "tools_url"},
    # Automation rules: filter -> sample -> actions over incoming items.
    "automation": {"enabled", "rules"},
    # Semantic curation: embedding index, similarity search, dynamic slices.
    "curation": {"enabled", "model_name", "embed_on_ingest", "text_key"},
    # Multi-model arena: fan a prompt out to N providers side by side.
    "arena": {"enabled", "models"},
    # Read only by `potato validate`, never by the server.
    "validation": {"acknowledge"},
    "grid_view": {"enabled", "scheme", "page_size"},
    # Installed plugins to load (a list of entry-point names).
    "plugins": None,
    # Trace cost/latency analytics: optional per-model pricing + alert thresholds.
    "analytics": {"pricing", "thresholds"},
    "huggingface_backup": None,
    # Off-host backup to HuggingFace and/or S3, with restore on boot.
    "backup": {"enabled", "sinks", "schedule_minutes", "restore_on_boot"},

    # === Debug / logging ===
    "debug": None,
    "debug_phase": None,
    "server_debug": None,
    "verbose": None,
    "very_verbose": None,
    "debug_log": None,

    # === Agent ===
    "live_agent": None,
    # Live coding agent. `sandbox_*` and `container_*` govern the boundary the
    # agent's tool calls run inside -- see potato/sandbox/__init__.py for the
    # ladder. Declared explicitly because a typo in a sandbox key is a security
    # setting that silently does nothing.
    "live_coding_agent": {
        "backend_type", "ai_config", "working_dir", "max_turns",
        "system_prompt",
        "sandbox_mode", "container_cli", "container_runtime", "sandbox_image",
        "sandbox_network", "sandbox_user", "sandbox_memory", "sandbox_cpus",
        "sandbox_pids_limit", "sandbox_root",
        "acknowledge_untrusted_code_execution",
    },
    "agent_proxy": None,

    # === Legacy / multi-task ===
    "surveyflow": None,
    "prestudy": None,
    "automatic_assignment": None,

    # === Other ===
    "random_seed": None,
    "max_annotations_per_user": None,
    # Deprecated alias of num_annotators_per_item (int form). Still accepted
    # for backwards compatibility; emits a warning when both are set.
    "max_annotations_per_item": None,
    # Canonical key for heterogeneous coverage. Accepts either:
    #   int   — same cap for every item (legacy behavior)
    #   dict  — { default, overlap_sample: {fraction, count, stratify_by, seed},
    #            adaptive: {enabled, disagreement_threshold, boost_to}, min }
    "num_annotators_per_item": None,
    "min_annotators_per_instance": None,
    # Per-annotator workload caps:
    #   { default: int, by_user: {user_id: int}, by_user_role: {role: int} }
    "per_annotator_quota": None,
    # Role labels: { user_id: role }. Drives per_annotator_quota.by_user_role
    # and (when the label names a permissioned RBAC role) confers permissions.
    "user_roles": None,
    # Role-based access control: role -> permissions, user/SSO role assignment.
    "rbac": {
        "enabled", "roles", "user_role_assignments", "sso_role_mapping",
    },
    # Named, reusable annotation-scheme sets referenced by batch_assignment
    # groups for per-cohort schema assignment.
    "scheme_sets": None,
    # Multi-document corpus map: embed -> cluster -> UMAP -> KNN at ingest,
    # exposed to annotators as a 2D navigation surface. Heavy compute is lazy
    # (never at boot). Sub-keys clustering/umap/knn/cluster_labeling are leaf
    # (None) — parsed by parse_corpus_map_config, not recursed here.
    # Consensus export (format `consensus`): vote fractions, point clusters
    # and box groups across annotators. Parsed by potato/aggregation/config.py.
    "consensus_aggregation": {
        "agreement_threshold": None,
        "min_classifiers": None,
        "schemes": None,
        "points": {"eps", "eps_unit", "min_samples"},
        "boxes": {"iou_threshold"},
    },
    "corpus_map": {
        "enabled": None,
        "build_on_start": None,
        "embedding_model": None,
        "clustering": None,
        "umap": None,
        "knn": None,
        "cluster_labeling": None,
        "sample_size": None,
    },
    # Cross-document event registry: admin-defined template slots that
    # annotators fill with evidence drawn from many documents.
    "event_template": {
        "enabled": None,
        "name": None,
        "allow_annotator_create": None,
        "seed_events": None,
        "slots": None,
    },
    # qda_mode sub-keys are deliberately leaf (None): validation stops at
    # memos/codebook and does NOT recurse into their sub-keys. This is
    # intentional: parse_qda_mode_config() keeps unrecognized qda_mode.*
    # keys in `extras` (unread). The tradeoff: a typo like
    # qda_mode.memos.enabledd is silently accepted.
    "qda_mode": {
        "enabled": None,
        "memos": None,
        "codebook": None,
    },
    # Universal annotation UI feature toggles (not QDA-gated). `memos`
    # turns the memo sidebar on/off (default off in standard mode, on for
    # qda_mode/solo_mode); `visibility` is the default new-memo visibility.
    "annotation_ui": {
        "memos": None,
        "visibility": None,
    },
    # Universal full-text search (FTS5). Read-only admin search is always
    # safe; `annotator_claim` opt-in is governed by a startup
    # compatibility guard (see validate_search_assignment_compat).
    "search": {
        "enabled": None,
        "backend": None,
        "max_instances": None,
        "annotator_claim": None,
    },
    # Universal codebook. `mode` (fixed|extensible|open) governs whether
    # annotators may add codes on the fly; resolved via
    # get_codebook_mode() (defaults: qda/solo -> open, standard -> fixed;
    # a crowd backend force-locks fixed). Per-scheme opt-in is the
    # scheme-level `codebook: true` key.
    "codebook": {
        "enabled": None,
        "mode": None,
        # Consumed by potato/codebook/distiller.py::DistillerConfig.from_config.
        "distiller": {
            "include", "include_types", "include_doc_sections",
            "scope", "procedure", "max_chars",
        },
    },
    # Top-level convenience scalar mirroring codebook.mode.
    "codebook_mode": None,
    # In-vivo coding (D): single key that, with text selected in a
    # codebook-backed span scheme, opens the "code from selection"
    # composer. Default 'i'; only meaningful when a codebook span
    # scheme exists. (Schema value is None = scalar/any-value key; the
    # 'i' default lives in the defaults map, not here.)
    "codebook_invivo_key": None,
    # Universal cases: group instances into units of analysis. `key`
    # names the item-data field to group on; `auto_detect` lets QDA
    # scan participant_id/respondent_id/case_id; `attributes` lifts
    # item fields onto the case for crosstabs.
    "cases": {
        "enabled": None,
        "key": None,
        "auto_detect": None,
        "attributes": None,
    },
    # Session-level scoring: group traces by session_id/thread_id and
    # score whole sessions on /sessions (schemes opt in with
    # `session_level: true`). `key` overrides the detected field;
    # `attributes` lifts item fields onto the session.
    "sessions": {
        "enabled": None,
        "key": None,
        "attributes": None,
    },
    # Reviewer routing + kanban board (/admin/review). A parallel review-
    # state store (pending/in_review/needs_second/adjudication/done) with
    # first-match routing rules over the shared condition grammar.
    "review_workflow": {
        "enabled": None,
        "reviewers": None,
        "auto_enroll": None,
        "routing": None,
    },
    # In-tool model training (potato/training). Read by training/manager.py
    # and training/writeback.py.
    "model_training": {
        "enabled": None,
        "retain_runs": None,
        "grace_seconds": None,
        "queue_max": None,
        "split_seed": None,
        "splits": None,
        "aggregation": None,
        "auto_retrain": None,
        "max_wall_seconds": None,
        "max_ram_mb": None,
        "device": None,
        "num_threads": None,
        "writeback": {"schemas", "min_confidence", "field", "include_unlabeled"},
        # Where runs execute (training/backends.py). Entries are validated by
        # validate_backends_config, which knows the per-type keys.
        "backend": None,
        "backends": None,
        "max_predictions_mb": None,
        # Per-trainer parameter defaults, merged under a run's own params.
        "trainer_params": None,
        # Large images cut into tiles at bundle time (training/tiling.py).
        "tiling": {"enabled", "auto_min_side", "tile_size", "overlap",
                   "downsample", "mpp", "background", "max_predict_tiles",
                   "min_visible", "tissue_threshold"},
    },
    # The labeling engine (potato/labeling_engine): machines label, humans
    # calibrate and certify. Sources, cascade and contracts are lists of
    # mappings validated by labeling_engine.config.parse_engine_config.
    "labeling_engine": {
        "enabled": None,
        "schemas": None,
        "sources": None,
        "cascade": None,
        "contracts": None,
        "humans": {"pools", "dev_fraction", "calibration_rate",
                   "min_calibration_per_class", "audit_rate", "overlap",
                   "overlap_k", "verify_visibility", "distribution_k", "truth"},
        "crowd": {"provider", "study_id", "reward_usd", "per_worker_quota"},
        "budgets": {"model_usd", "human_usd", "human_labels"},
        "runtime": {"batch_size", "concurrency", "cache", "retries",
                    "planner_interval", "hold_minutes"},
        "features": {"distill", "optimize", "drift", "crowd_recruit",
                     "crowd_live_spend", "pii_redaction", "payload_capture"},
        "redaction": {"categories"},
        "distill": {"trainer", "min_labels", "every", "include_silver", "modality",
                    "image_field"},
    },
    "solo_mode": {
        "enabled": None,
        "owner": None,
        "labeling_models": None,
        "revision_models": None,
        "embedding": None,
        "uncertainty": None,
        "thresholds": None,
        "instance_selection": None,
        "batches": None,
        "prompt_optimization": None,
        "edge_case_rules": None,
        "labeling_functions": None,
        "confidence_routing": None,
        "confusion_analysis": None,
        "suggestions": {"display", "blind_rate", "minimum_blind_sample"},
        "cache": {"enabled"},
        "gold": {"file", "id_key", "label_key", "text_key"},
        "jury": {"enabled", "models", "early_stop"},
        "state_dir": None,
        "refinement_loop": {
            "enabled",
            "trigger_interval",
            "min_improvement",
            "max_cycles",
            "patience",
            "auto_apply_suggestions",
            "refinement_strategy",
            "validation_split_ratio",
            "eval_sample_size",
            "num_candidates",
            "min_val_size",
            "max_consecutive_failures",
            "dry_run",
            "require_approval",
            "min_val_improvement",
            "eval_temperature",
            "prefer_consistent_disagreements",
        },
    },
    "admin_api_key": None,
    "alert_time_each_instance": None,
    "assignment_strategy": None,
    "instance_reclaim": None,
    "assignment_hold_minutes": None,
    # Where item payloads live. In-memory by default; see potato/item_store.py
    # for the measurement that makes that the right default and the scale at
    # which "paged" starts to pay for itself.
    "item_store": {"backend", "path", "cache_size"},
    "max_session_seconds": None,

    # === Internal (set by system, not user) ===
    "config_file": None,
    "__config_file__": None,
    "_bws_pool_items": None,
}

#: Keys `attention_checks.failure_handling` actually reads. The unknown-key pass
#: stops at the top level, so nothing else was checking inside this block.
ATTENTION_FAILURE_HANDLING_KEYS = {
    "warn_threshold", "warn_message", "block_threshold", "block_message",
}


# --- Deprecated config keys ------------------------------------------------- #

# Keys the loader still accepts, with a warning, and will stop reading in a
# later release. `output_annotation_format` was live until the v2 storage
# rewrite (commit 5eef51d, March 2025) deleted save_all_annotations(), the only
# code that read it. Annotations have gone to
# `<output_annotation_dir>/<user>/user_state.json` regardless of its value ever
# since, so a config carrying it gets a setting that does nothing. Folding it
# onto `export_annotation_format` writes a periodic export in that format under
# `<output_annotation_dir>/exports/<format>/`, which is close to what the name
# suggests.
DEPRECATED_KEY_ALIASES = {
    "output_annotation_format": "export_annotation_format",
}

# `json` was one of four values the old key accepted, and the export registry
# has no exporter under that name -- `jsonl` is the JSON-shaped one. Without
# this mapping every folded config would log "not registered, skipping" on each
# save. Deliberately a static table: importing the export registry here would
# pull 29 exporters onto the boot path.
DEPRECATED_KEY_VALUE_ALIASES = {
    "output_annotation_format": {"json": "jsonl"},
}

_DEPRECATION_REMOVAL_NOTE = "It will stop being read in a later release."


_PLACEHOLDER_MARKERS = ("demo", "example", "replace", "your-", "your_", "changeme",
                        "change-me", "placeholder", "xxxx")


def _looks_like_placeholder(value: Any) -> bool:
    text = str(value or "").lower()
    return any(marker in text for marker in _PLACEHOLDER_MARKERS)


def _value_at(config_data: Dict[str, Any], key_path: str) -> Any:
    """The value at a literal_secrets key path (``a.b[2].c``)."""
    node: Any = config_data
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", key_path):
        try:
            node = node[int(part[1:-1])] if part.startswith("[") else node[part]
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    return node


def warn_on_literal_secrets(config_data: Dict[str, Any]) -> List[str]:
    """Warn for every value that looks like a pasted credential (an API key,
    a client secret, a token) instead of a ``${VAR}`` reference. The same test
    the deploy preflight refuses a deploy over (D006). Returns the key paths."""
    try:
        from potato.deploy.preflight import literal_secrets
        found = literal_secrets(config_data)
    except Exception:  # noqa: BLE001 - a check that cannot run is not a finding
        return []
    # A value that announces itself as a stand-in ("demo-admin-key",
    # "replace-with-your-token") is not a leaked credential; the shipped
    # examples carry such values, and warning on them taught people to
    # ignore the warning. `potato deploy` still refuses them (D006).
    found = [k for k in found if not _looks_like_placeholder(_value_at(config_data, k))]
    for key_path in found:
        leaf = key_path.split(".")[-1].split("[")[0]
        logger.warning(
            "%s holds what looks like a literal credential. Anyone with the "
            "config file has it. Put it in an environment variable and write "
            "%s: ${%s} instead (`potato deploy` refuses this, D006).",
            key_path, leaf, leaf.upper())
    return found


def normalize_config_before_validation(
    config_data: Dict[str, Any], config_file_dir: str
) -> Dict[str, Any]:
    """Apply everything the server does to a config before validating it.

    `potato validate` used to skip these steps and so reported errors a running
    server does not have: a config whose `ai_support.endpoint_type` came from an
    environment variable was rejected as an unknown endpoint type, because
    nothing had expanded the `${...}` yet. One function, both callers.
    """
    # Before any ${VAR} is expanded: a literal credential in the file is one
    # that ends up in version control, backups and the deploy upload.
    warn_on_literal_secrets(config_data)

    # Merge external AI config file if specified (before validation)
    config_data = _merge_ai_config_file(config_data, config_file_dir)

    # Substitute ${ENV_VAR} references in LLM endpoint config blocks
    # (live_agent, solo_mode, judge_calibration, agent_proxy, ...)
    config_data = _substitute_llm_block_env_vars(config_data)

    # Apply default values for common configuration options
    if 'task_dir' not in config_data:
        config_data['task_dir'] = '.'
        logger.debug("task_dir not specified, defaulting to '.'")
    if 'site_dir' not in config_data:
        config_data['site_dir'] = 'default'
        logger.debug("site_dir not specified, defaulting to 'default'")

    # Resolve task_dir relative to config file directory if it's '.' or a relative path
    task_dir = config_data.get('task_dir')
    if isinstance(task_dir, str) and (task_dir == '.' or not os.path.isabs(task_dir)):
        task_dir = os.path.normpath(os.path.join(config_file_dir, task_dir))
        config_data['task_dir'] = task_dir
        logger.debug(f"Resolved task_dir to: {task_dir}")

    _absolute_calibration_paths(config_data)
    _absolute_text_as_image_font(config_data)

    _apply_require_fully_annotated(config_data)
    _normalize_runtime_phases(config_data)
    expand_label_sources(config_data, config_file_dir)

    return config_data


def expand_label_sources(config_data: Dict[str, Any], config_file_dir: str) -> None:
    """Read every scheme's labels that live in another file into the config.

    ``taxonomy_file`` into ``taxonomy``, a volume scheme's ``label_lut`` into
    ``labels`` with each label's ``value``, and a select's ``labels`` file
    into a list. The server does this at load; a tool that reads the YAML
    itself (``potato export``, ``preview``) has to do the same, or it works
    from different labels: the volume exports numbered a ``label_lut``
    scheme's labels 1, 2, ... while the viewer used the table's values.
    ``task_dir`` must already be resolved.
    """
    from potato.server_utils.taxonomy_files import apply_taxonomy_files
    apply_taxonomy_files(config_data, config_file_dir)
    from potato.media.label_luts import apply_label_luts
    apply_label_luts(config_data, config_file_dir)
    from potato.server_utils.select_label_files import (
        config_schemes, resolve_select_label_files)
    resolve_select_label_files(config_schemes(config_data),
                               config_data['task_dir'], config_file_dir)


def _normalize_runtime_phases(config_data: Dict[str, Any]) -> None:
    """Give each runtime phase (`type: jspsych`, `type: osweb`, ...) a survey
    slot to run in.

    The phase sequence has one slot per phase type, and a runtime task sits
    either before the annotation phase (prestudy) or after it (poststudy).
    The entry keeps `_kind: <runtime>` so the loader and renderer know what it
    is; everything else -- ordering, `show_when`, counterbalancing,
    `--debug-phase` -- treats it as an ordinary survey page.
    """
    from potato.runtimes.phase import is_runtime_type
    from potato.server_utils.phase_flow import phases_dict
    phases = config_data.get("phases")
    if not phases:
        return
    entries = phases_dict(config_data)
    if isinstance(phases, dict) and isinstance(phases.get("order"), list):
        order = list(phases["order"])
    else:
        order = list(entries)

    def _is_annotation(name):
        if name == "annotation":
            return True
        entry = entries.get(name) or {}
        return str(entry.get("type", "")).lower() == "annotation"

    first_annotation = next((i for i, n in enumerate(order) if _is_annotation(n)), None)
    for name, entry in entries.items():
        if not is_runtime_type(entry.get("type")):
            continue
        kind = str(entry.get("type")).lower()
        slot = entry.get("slot")
        pos = order.index(name) if name in order else None
        inferred = ("poststudy" if (first_annotation is not None and pos is not None
                                    and pos > first_annotation) else "prestudy")
        if slot is None:
            slot = inferred
        elif slot != inferred:
            logger.warning(
                "phases.%s: slot is '%s', but its place in phases.order is %s the "
                "annotation phase. The page runs with the other %s pages, not where "
                "the order lists it.", name, slot,
                "after" if inferred == "poststudy" else "before", slot)
        if slot not in ("prestudy", "poststudy"):
            raise ConfigValidationError(
                f"phases.{name}.slot must be 'prestudy' or 'poststudy', not '{slot}'")
        entry["_kind"] = kind
        entry["type"] = slot
        from potato.runtimes.registry import get_adapter
        get_adapter(kind).normalize(name, entry)


def _scheme_is_required_for_test(scheme: Dict[str, Any]) -> bool:
    """Mirror of `flask_server._scheme_is_required`, importable without booting.

    Re-exported so the wiring test can assert the stamped key is the one the
    gate reads, rather than asserting the stamp exists and calling it done.
    """
    from potato.flask_server import _scheme_is_required

    return _scheme_is_required(scheme)


def _apply_require_fully_annotated(config_data: Dict[str, Any]) -> None:
    """Turn the top-level flag into the per-scheme key everything already reads.

    `require_fully_annotated` was documented, accepted, type-validated,
    published in the JSON schema and set to `true` in Potato's own
    full-study-skeleton -- and read by nothing at top level. An annotator could
    skip every question on every item while the config said they could not.
    (The same name inside the `adjudication` block is a different, working
    feature: "only queue items every expected annotator has finished".)

    Wired here rather than at the gate so the browser gets it too. The gate
    reads `_scheme_is_required`, but the `required` attribute on the rendered
    input comes from `label_requirement`, so wiring only the gate would have
    produced a server refusal on a page that never told the annotator which
    question was missing.

    Applied in `normalize_config_before_validation` so `potato validate` and
    the running server agree about what the config means.

    An explicit per-scheme `label_requirement` always wins, in both directions:
    the flag cannot un-require a scheme, and a scheme that opts out with
    `required: false` stays optional.
    """
    if config_data.get("require_fully_annotated") is not True:
        return

    stamped = 0
    for scheme in _collect_all_annotation_schemes(config_data):
        if not isinstance(scheme, dict):
            continue
        if "label_requirement" in scheme or "required" in scheme:
            continue
        # A display-only scheme stores nothing, so "required" would refuse
        # every item for good.
        from potato.server_utils.annotation_values import ANSWERLESS_TYPES
        if scheme.get("annotation_type") in ANSWERLESS_TYPES:
            continue
        scheme["label_requirement"] = {"required": True}
        stamped += 1

    if stamped:
        logger.debug(
            "require_fully_annotated: made %d scheme(s) required", stamped)


#: Keys a config may carry that nothing reads. They stay accepted, so an old
#: config still boots, but each one is named at boot and by `potato validate`
#: (and fails `--strict`): a config that looks like it sets up a screener or an
#: assignment policy and silently does neither is the failure being avoided.
#: Dotted keys are nested; the message says what to use instead.
UNREAD_CONFIG_KEYS = {
    "surveyflow": (
        "Its survey pages are not shown. Move them into `phases` "
        "(docs/workflow/surveyflow.md, \"Moving from surveyflow\", maps the "
        "old keys)."
    ),
    "prestudy": (
        "Add a phase with `type: prestudy` under `phases`; `exit_when` on it "
        "screens people out."
    ),
    "automatic_assignment": (
        "Items are assigned by `assignment_strategy`. Use "
        "`num_annotators_per_item` for annotators per item "
        "(`labels_per_instance`, `annotators_per_instance`) and "
        "`max_annotations_per_user` for items per annotator "
        "(`instance_per_annotator`)."
    ),
    "active_learning.annotation_routing": (
        "Nothing routes items past annotators on model confidence. Accepting "
        "machine labels above a confidence is a `labeling_engine` contract "
        "(docs/labeling-engine/contracts.md)."
    ),
    "active_learning.routing_thresholds": (
        "See `active_learning.annotation_routing`."
    ),
    "active_learning.verification_sample_rate": (
        "The spot-check rate for auto-labels is "
        "`icl_labeling.verification.sample_rate`."
    ),
    "alert_time_each_instance": (
        "Only the Potato 1.x page warned an annotator about time spent on an "
        "item; remove the key."
    ),
    "max_session_seconds": (
        "Nothing limits the length of an annotation session. The limit for a "
        "conversation with an agent is `agent_proxy.sandbox.max_session_seconds`."
    ),
}


def unread_key_warnings(config_data: Dict[str, Any]) -> List[str]:
    """Describe every key in UNREAD_CONFIG_KEYS that the config sets."""
    messages: List[str] = []
    if not isinstance(config_data, dict):
        return messages
    for dotted, advice in UNREAD_CONFIG_KEYS.items():
        node: Any = config_data
        for part in dotted.split("."):
            node = node.get(part, _MISSING) if isinstance(node, dict) else _MISSING
        if node is not _MISSING:
            messages.append(
                f"Config key '{dotted}' is not read, so it has no effect. {advice}")
    return messages


_MISSING = object()


def deprecated_key_warnings(config_data: Dict[str, Any]) -> List[str]:
    """Describe every deprecated key present in the config.

    Pure: builds the messages `apply_deprecated_key_aliases()` logs, so
    `potato validate` can report the same thing without touching the config.
    """
    messages: List[str] = []
    if not isinstance(config_data, dict):
        return messages

    for legacy, replacement in DEPRECATED_KEY_ALIASES.items():
        if legacy not in config_data:
            continue
        value = config_data[legacy]

        if replacement in config_data:
            messages.append(
                f"'{legacy}' is deprecated and is being ignored here, because "
                f"'{replacement}' is also set. Delete '{legacy}'."
            )
            continue

        if not value:
            messages.append(
                f"'{legacy}' is deprecated and empty, so it does nothing. "
                f"Delete it, or set '{replacement}' to the format you want "
                f"exported."
            )
            continue

        folded = _fold_deprecated_value(legacy, value)
        if folded != value:
            messages.append(
                f"'{legacy}' is deprecated and never changed where annotations "
                f"are stored. Reading it as '{replacement}: {folded}', which "
                f"writes a periodic export to "
                f"'<output_annotation_dir>/exports/{folded}/'. The value "
                f"changed because no exporter is called '{value}'. Replace it "
                f"with '{replacement}: {folded}' (renaming the key alone leaves "
                f"'{value}', which no exporter handles). {_DEPRECATION_REMOVAL_NOTE}"
            )
        else:
            messages.append(
                f"'{legacy}' is deprecated and never changed where annotations "
                f"are stored. Reading it as '{replacement}: {folded}', which "
                f"writes a periodic export to "
                f"'<output_annotation_dir>/exports/{folded}/'. Rename the key "
                f"to '{replacement}'. {_DEPRECATION_REMOVAL_NOTE}"
            )
    return messages


def _fold_deprecated_value(legacy: str, value: Any) -> Any:
    """Map a legacy value onto one the replacement key understands."""
    value_map = DEPRECATED_KEY_VALUE_ALIASES.get(legacy, {})
    if isinstance(value, str):
        return value_map.get(value, value)
    if isinstance(value, list):
        return [value_map.get(v, v) if isinstance(v, str) else v for v in value]
    return value


def apply_deprecated_key_aliases(config_data: Dict[str, Any]) -> List[str]:
    """Fold deprecated keys onto their replacements, warning once for each.

    Mutates `config_data`: the legacy key is removed after its value moves, so
    nothing downstream reads a key whose meaning has changed. An explicitly set
    replacement always wins.
    """
    messages = deprecated_key_warnings(config_data)
    if not isinstance(config_data, dict):
        return messages

    for legacy, replacement in DEPRECATED_KEY_ALIASES.items():
        if legacy not in config_data:
            continue
        value = config_data.pop(legacy)
        if replacement in config_data or not value:
            continue
        config_data[replacement] = _fold_deprecated_value(legacy, value)

    for message in messages:
        logger.warning(message)
    return messages


def validate_ui_language_config(config_data):
    """Warn (never raise) about an unresolvable ``ui_language`` setting.

    Accepts a bundled language-code string (``ui_language: es``), the legacy
    inline dict, or a dict with ``_base`` naming a bundled catalog. Unknown
    codes degrade to English at render time, so this only surfaces a warning to
    help the author catch typos.
    """
    if not isinstance(config_data, dict) or "ui_language" not in config_data:
        return

    from potato.server_utils.i18n import (
        available_language_codes,
        resolve_language_code,
    )

    value = config_data["ui_language"]

    def _warn_unknown(code):
        available = ", ".join(sorted(available_language_codes())) or "(none)"
        logger.warning(
            "ui_language references unknown language code '%s'. Falling back "
            "to English. Available bundled languages: %s", code, available,
        )

    if isinstance(value, str):
        if resolve_language_code(value) is None:
            _warn_unknown(value)
    elif isinstance(value, dict):
        base = value.get("_base")
        if base is not None:
            if resolve_language_code(base) is None:
                _warn_unknown(base)
    else:
        logger.warning(
            "ui_language must be a language-code string or a mapping; got %s. "
            "It will be ignored.", type(value).__name__,
        )


def validate_unknown_keys(config_data, schema=None, path=""):
    """Recursively warn about unrecognized config keys and suggest corrections.

    Args:
        config_data: The config dict (or sub-dict) to validate.
        schema: The known-keys schema for this level (defaults to KNOWN_CONFIG_KEYS).
        path: Dot-separated path prefix for nested key reporting (e.g., "training").
    """
    if schema is None:
        schema = KNOWN_CONFIG_KEYS

    if not isinstance(config_data, dict):
        return

    known_keys = set(schema.keys()) if isinstance(schema, dict) else schema
    unknown_keys = set(config_data.keys()) - known_keys

    for key in sorted(unknown_keys, key=str):
        full_key = f"{path}.{key}" if path else str(key)
        if not isinstance(key, str):
            # YAML 1.1 reads bare on/off/yes/no (and numbers) as non-strings,
            # keys included. difflib cannot compare them, and the author wrote
            # a word: say which one and how to keep it a word.
            logger.warning(
                "Config key %r at %s is not a string, which happens when YAML "
                "reads a bare on/off/yes/no or a number as a value. Quote the "
                "key (\"%s\":) to keep it as text.",
                key, path or "the top level", key)
            continue
        matches = difflib.get_close_matches(key, [k for k in known_keys if isinstance(k, str)],
                                            n=3, cutoff=0.6)
        if matches:
            suggestions = ", ".join(f"'{m}'" for m in matches)
            logger.warning(
                "Unrecognized config key '%s'. Did you mean: %s?",
                full_key, suggestions
            )
        else:
            logger.warning(
                "Unrecognized config key '%s'. This key will be ignored.",
                full_key
            )

    # Recurse into nested dicts that have sub-key schemas
    if isinstance(schema, dict):
        for key, sub_schema in schema.items():
            if sub_schema is not None and key in config_data:
                value = config_data[key]
                if isinstance(value, dict):
                    child_path = f"{path}.{key}" if path else key
                    if isinstance(sub_schema, dict):
                        validate_unknown_keys(value, sub_schema, child_path)
                    elif isinstance(sub_schema, set):
                        validate_unknown_keys(
                            value, {k: None for k in sub_schema}, child_path
                        )


def config_outside_cwd_message(config_file: str, cwd: str) -> str:
    """What to do when the config is outside the folder Potato started in."""
    folder = os.path.dirname(os.path.abspath(config_file)) or "."
    return (f"{config_file} is outside the folder Potato was started from "
            f"({cwd}). Potato reads files only from inside that folder, so "
            "start it from the config's own folder, or from a folder that "
            f"contains it:\n  cd {shlex.quote(folder)}\n  potato start "
            f"{shlex.quote(os.path.basename(config_file))}")


def _outside_message(path: str, real_path: str, project: str) -> str:
    """The error for a path outside the project. A config checked for a remote
    caller (validate_config over /mcp) is told only what it wrote: the
    resolved path names symlink targets and the server's own directories."""
    from potato.data_sources.credentials import environment_sealed

    if environment_sealed():
        return (f"Path '{path}' is outside the project directory. A config "
                "checked here may name files inside its own directory only.")
    return (f"Path '{path}' resolves to '{real_path}' which is outside the "
            f"project directory '{project}'")


def validate_path_security(path: str, base_dir: str, project_dir: str = None) -> str:
    """
    Validate that a path is secure and contained within the base directory.

    Args:
        path: The path to validate
        base_dir: The base directory that should contain the path
        project_dir: The project directory for final security check (if different from base_dir)

    Returns:
        The normalized absolute path if valid

    Raises:
        ConfigSecurityError: If the path is not secure
    """
    # Check for encoded traversal patterns before normalization
    if '....' in path or '..%2F' in path or '..%5C' in path:
        raise ConfigSecurityError(f"Encoded path traversal detected in '{path}'. Encoded traversal patterns are not allowed for security reasons.")

    # Normalize the path
    normalized_path = os.path.normpath(path)

    # Check for malicious path traversal attempts
    # Allow legitimate relative paths like "../data/file.json" but block excessive traversal
    path_parts = normalized_path.split(os.sep)
    if path_parts.count('..') > 2:  # Allow up to 2 levels of ".." for legitimate relative paths
        raise ConfigSecurityError(f"Excessive path traversal detected in '{path}'. Too many '..' components for security reasons.")

    # Check for absolute paths that might escape the project directory
    if os.path.isabs(normalized_path):
        # Only allow absolute paths that are within the base directory
        try:
            real_path = os.path.realpath(normalized_path)
            real_base = os.path.realpath(base_dir)
            if not (real_path == real_base or real_path.startswith(real_base + os.sep)):
                raise ConfigSecurityError(_outside_message(path, real_path, real_base))
        except (OSError, ValueError) as e:
            raise ConfigSecurityError(f"Invalid path '{path}': {str(e)}")

    # Resolve relative paths against base directory
    if not os.path.isabs(normalized_path):
        resolved_path = os.path.join(base_dir, normalized_path)
        normalized_path = os.path.normpath(resolved_path)

    # Final security check - ensure the resolved path is within the project directory
    try:
        real_path = os.path.realpath(normalized_path)
        # Use project_dir for final check if provided, otherwise use base_dir
        check_dir = project_dir if project_dir else base_dir
        real_check_dir = os.path.realpath(check_dir)
        if not (real_path == real_check_dir or real_path.startswith(real_check_dir + os.sep)):
            raise ConfigSecurityError(_outside_message(path, real_path, real_check_dir))
    except (OSError, ValueError) as e:
        raise ConfigSecurityError(f"Invalid path '{path}': {str(e)}")

    return normalized_path


# Optional field type specifications for validation.
# Maps config key -> (expected_type, human description, allow_negative).
# Only fields that are commonly misconfigured and cause silent failures.
_OPTIONAL_INT_FIELDS = {
    "max_annotations_per_item": ("max annotations per item", True),  # -1 = unlimited
    "max_annotations_per_user": ("max annotations per user", True),
    "min_annotators_per_instance": (
        "deprecated spelling of num_annotators_per_item", False),
    "random_seed": ("random seed", True),
}
# num_annotators_per_item validated separately — it may be int OR dict.

_OPTIONAL_BOOL_FIELDS = {
    "highlight_linebreaks": "whether to highlight linebreaks",
    "jumping_to_id_disabled": "whether jumping to ID is disabled",
    "require_fully_annotated": "whether full annotation is required",
    "require_password": "whether password is required",
    "require_no_password": "whether no-password mode is enabled",
    "customjs": "ignored; potato validate reports it when set",
    "watch_data_directory": "whether to watch data directory for changes",
    "persist_sessions": "whether to persist sessions across restarts",
    "session_cookie_secure": "whether the session cookie is sent over HTTPS only",
}

_VALID_ASSIGNMENT_STRATEGIES = [
    "random", "fixed_order", "active_learning", "llm_confidence",
    "max_diversity", "least_annotated", "category_based", "diversity_clustering",
    "batch", "priority", "psychometric", "model_review", "engine",
]


def validate_num_annotators_per_item(value: Any) -> None:
    """
    Validate the shape of ``num_annotators_per_item``.

    Accepts either an int (legacy form) or a dict with optional keys
    ``default``, ``overlap_sample``, ``adaptive``, and ``min``.
    """
    if value is None:
        return
    if isinstance(value, bool):
        raise ConfigValidationError(
            "'num_annotators_per_item' must be an integer or a structured mapping, "
            f"got bool: {value!r}"
        )
    if isinstance(value, int):
        if value < 0:
            raise ConfigValidationError(
                "'num_annotators_per_item' as integer must be non-negative; "
                "use 0 or omit the key for unlimited (legacy used -1)."
            )
        return
    if not isinstance(value, dict):
        raise ConfigValidationError(
            "'num_annotators_per_item' must be an integer or a mapping, "
            f"got {type(value).__name__}: {value!r}"
        )

    allowed = {"default", "overlap_sample", "adaptive", "min"}
    unknown = set(value) - allowed
    if unknown:
        raise ConfigValidationError(
            f"Unknown keys in num_annotators_per_item: {sorted(unknown)}. "
            f"Allowed: {sorted(allowed)}"
        )

    default = value.get("default", 1)
    if not isinstance(default, int) or isinstance(default, bool) or default < 1:
        raise ConfigValidationError(
            f"num_annotators_per_item.default must be a positive integer, got {default!r}"
        )

    minimum = value.get("min")
    if minimum is not None:
        if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 1:
            raise ConfigValidationError(
                f"num_annotators_per_item.min must be a positive integer, got {minimum!r}"
            )
        if minimum > default:
            raise ConfigValidationError(
                "num_annotators_per_item.min cannot exceed num_annotators_per_item.default"
            )

    overlap = value.get("overlap_sample")
    if overlap is not None:
        if not isinstance(overlap, dict):
            raise ConfigValidationError(
                "num_annotators_per_item.overlap_sample must be a mapping"
            )
        unknown = set(overlap) - {"fraction", "count", "stratify_by", "seed"}
        if unknown:
            raise ConfigValidationError(
                f"Unknown keys in overlap_sample: {sorted(unknown)}"
            )
        frac = overlap.get("fraction")
        if not isinstance(frac, (int, float)) or isinstance(frac, bool) or not (0 < frac <= 1):
            raise ConfigValidationError(
                f"overlap_sample.fraction must be in (0, 1], got {frac!r}"
            )
        count = overlap.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 2:
            raise ConfigValidationError(
                f"overlap_sample.count must be an integer >= 2, got {count!r}"
            )
        if count <= default:
            raise ConfigValidationError(
                "overlap_sample.count must be greater than num_annotators_per_item.default "
                f"({count} <= {default})"
            )
        stratify_by = overlap.get("stratify_by")
        if stratify_by is not None and not isinstance(stratify_by, str):
            raise ConfigValidationError(
                f"overlap_sample.stratify_by must be a string or omitted, got {stratify_by!r}"
            )
        seed = overlap.get("seed")
        if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool)):
            raise ConfigValidationError(
                f"overlap_sample.seed must be an integer, got {seed!r}"
            )

    adaptive = value.get("adaptive")
    if adaptive is not None:
        if not isinstance(adaptive, dict):
            raise ConfigValidationError(
                "num_annotators_per_item.adaptive must be a mapping"
            )
        unknown = set(adaptive) - {"enabled", "disagreement_threshold", "boost_to"}
        if unknown:
            raise ConfigValidationError(
                f"Unknown keys in adaptive: {sorted(unknown)}"
            )
        if "enabled" in adaptive and not isinstance(adaptive["enabled"], bool):
            raise ConfigValidationError(
                f"adaptive.enabled must be a boolean, got {adaptive['enabled']!r}"
            )
        thr = adaptive.get("disagreement_threshold")
        if thr is not None and (not isinstance(thr, (int, float)) or isinstance(thr, bool) or not (0 <= thr <= 1)):
            raise ConfigValidationError(
                f"adaptive.disagreement_threshold must be in [0, 1], got {thr!r}"
            )
        boost = adaptive.get("boost_to")
        if boost is not None:
            if not isinstance(boost, int) or isinstance(boost, bool) or boost < 2:
                raise ConfigValidationError(
                    f"adaptive.boost_to must be an integer >= 2, got {boost!r}"
                )
            if boost <= default:
                raise ConfigValidationError(
                    f"adaptive.boost_to must exceed default ({boost} <= {default})"
                )


def validate_per_annotator_quota(value: Any) -> None:
    """Validate the shape of ``per_annotator_quota``."""
    if value is None:
        return
    if not isinstance(value, dict):
        raise ConfigValidationError(
            "'per_annotator_quota' must be a mapping, "
            f"got {type(value).__name__}: {value!r}"
        )
    allowed = {"default", "by_user", "by_user_role"}
    unknown = set(value) - allowed
    if unknown:
        raise ConfigValidationError(
            f"Unknown keys in per_annotator_quota: {sorted(unknown)}. Allowed: {sorted(allowed)}"
        )
    default = value.get("default")
    if default is not None and (not isinstance(default, int) or isinstance(default, bool) or default < 0):
        raise ConfigValidationError(
            f"per_annotator_quota.default must be a non-negative integer, got {default!r}"
        )
    for key in ("by_user", "by_user_role"):
        mapping = value.get(key)
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            raise ConfigValidationError(
                f"per_annotator_quota.{key} must be a mapping of name -> integer"
            )
        for k, v in mapping.items():
            if not isinstance(k, str) or not k:
                raise ConfigValidationError(
                    f"per_annotator_quota.{key} keys must be non-empty strings, got {k!r}"
                )
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise ConfigValidationError(
                    f"per_annotator_quota.{key}[{k!r}] must be a non-negative integer, got {v!r}"
                )


def resolve_num_annotators_per_item(config_data: Dict[str, Any]) -> int:
    """
    Resolve the *default* cap (used as ``ItemStateManager.max_annotations_per_item``).

    Resolution order:
        1. num_annotators_per_item (int form)            → that value
        2. num_annotators_per_item.default               → that value
        3. max_annotations_per_item (legacy)             → that value
        4. min_annotators_per_instance (legacy)          → that value
        5. otherwise                                     → -1 (unlimited)

    ``min_annotators_per_instance`` is a deprecated spelling of the same
    setting, not a second one. It named a coverage floor that was parsed,
    stored on ``ItemStateManager.min_annotations_per_item``, and read
    nowhere: no assignment or retirement decision consulted it, so a study
    asking for three annotators an item got as many as it got. Reading it
    as the cap is what the author meant by writing it, and it is the only
    number in the config with a claim on that slot.

    This changes behaviour for a config that sets it alone: the cap moves
    from unlimited to the stated number, and items now retire when they
    reach it. Setting it alongside a canonical spelling that disagrees is
    refused in ``validate_optional_field_types`` rather than resolved
    here -- silently picking one of two numbers an author wrote down is
    the failure this key already caused once.
    """
    # 0 means unlimited, as the validation message for this key promises. The
    # cap checks treat any cap >= 0 as a limit, so a 0 passed through retired
    # every item before anyone saw it.
    def cap(value: int) -> int:
        return -1 if value == 0 else value

    val = config_data.get("num_annotators_per_item")
    if isinstance(val, int) and not isinstance(val, bool):
        return cap(val)
    if isinstance(val, dict) and val.get("default") is not None:
        return cap(int(val["default"]))
    legacy = config_data.get("max_annotations_per_item")
    if isinstance(legacy, int) and not isinstance(legacy, bool):
        return cap(legacy)
    renamed = config_data.get("min_annotators_per_instance")
    if isinstance(renamed, int) and not isinstance(renamed, bool):
        return cap(renamed)
    return -1


def validate_ai_budget_prices(config_data: Dict[str, Any]) -> None:
    """Refuse a malformed `ai_budget.prices` rather than pricing against it.

    Raised, not warned. Every other shape check in this module can afford to
    warn because the wrong value produces a visible wrong result. This one
    does not: a price is read by the spend cap and by nothing else, so a
    transposed pair or a bare number becomes a cap that refuses affordable
    runs or permits expensive ones, and the config that caused it looks fine.
    """
    budget = config_data.get("ai_budget")
    if not isinstance(budget, dict) or "prices" not in budget:
        return

    prices = budget["prices"]
    if not isinstance(prices, dict):
        raise ConfigValidationError(
            "ai_budget.prices must be a mapping of model name to "
            "[input, output] USD per million tokens, got "
            f"{type(prices).__name__}: {prices!r}"
        )

    for model, pair in prices.items():
        where = f"ai_budget.prices[{model!r}]"
        if not isinstance(model, str) or not model.strip():
            raise ConfigValidationError(
                f"{where}: model names must be non-empty strings.")
        if isinstance(pair, (str, bytes)) or not isinstance(pair, (list, tuple)):
            raise ConfigValidationError(
                f"{where} must be a two-item [input, output] list of USD per "
                f"million tokens, got {type(pair).__name__}: {pair!r}"
            )
        if len(pair) != 2:
            raise ConfigValidationError(
                f"{where} must have exactly two entries "
                f"[input, output], got {len(pair)}: {pair!r}"
            )
        for value, role in zip(pair, ("input", "output")):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigValidationError(
                    f"{where}: the {role} price must be a number, got "
                    f"{type(value).__name__}: {value!r}"
                )
            if value < 0:
                raise ConfigValidationError(
                    f"{where}: the {role} price must not be negative, got "
                    f"{value!r}. Use an ai_support endpoint_type Potato knows "
                    "is local if the run is free."
                )
        if pair[1] < pair[0]:
            # True of every published rate from all three vendors that
            # PRICE_TABLE covers. Warned rather than raised: it is evidence of
            # a swap, not proof of one, and refusing a real price nobody can
            # override is worse than saying so.
            logger.warning(
                "%s has output (%s) cheaper than input (%s). Every published "
                "rate Potato ships is the other way round, so check the pair "
                "is not reversed -- the cap is the only thing that reads it.",
                where, pair[1], pair[0],
            )


def validate_optional_field_types(config_data: Dict[str, Any]) -> None:
    """
    Validate types for commonly misconfigured optional fields.

    Catches issues like string values for integer fields (e.g., max_annotations_per_user: "30")
    or wrong types for booleans, which would silently produce incorrect behavior at runtime.

    Args:
        config_data: The parsed configuration dictionary

    Raises:
        ConfigValidationError: If a field has the wrong type
    """
    # Validate integer fields
    for field, (desc, allow_negative) in _OPTIONAL_INT_FIELDS.items():
        if field in config_data:
            val = config_data[field]
            if not isinstance(val, int) or isinstance(val, bool):
                raise ConfigValidationError(
                    f"'{field}' must be an integer ({desc}), "
                    f"got {type(val).__name__}: {val!r}"
                )
            if not allow_negative and val < 0:
                raise ConfigValidationError(
                    f"'{field}' must be a non-negative integer ({desc}), got {val}"
                )

    # Validate boolean fields (None/null is allowed as "not set")
    for field, desc in _OPTIONAL_BOOL_FIELDS.items():
        if field in config_data:
            val = config_data[field]
            if val is not None and not isinstance(val, bool):
                raise ConfigValidationError(
                    f"'{field}' must be a boolean ({desc}), "
                    f"got {type(val).__name__}: {val!r}"
                )

    # Validate num_annotators_per_item (int OR structured dict)
    if 'num_annotators_per_item' in config_data:
        validate_num_annotators_per_item(config_data['num_annotators_per_item'])

    # Validate per_annotator_quota structured dict
    if 'per_annotator_quota' in config_data:
        validate_per_annotator_quota(config_data['per_annotator_quota'])

    validate_ai_budget_prices(config_data)

    # Emit a deprecation warning if max_annotations_per_item is set alongside
    # num_annotators_per_item; reject silent inconsistencies (both set to
    # conflicting values).
    if 'max_annotations_per_item' in config_data and 'num_annotators_per_item' in config_data:
        legacy = config_data['max_annotations_per_item']
        canonical = config_data['num_annotators_per_item']
        canonical_int = canonical if isinstance(canonical, int) else canonical.get('default')
        if canonical_int is not None and legacy != canonical_int:
            raise ConfigValidationError(
                "'max_annotations_per_item' and 'num_annotators_per_item' are both "
                f"set with conflicting values ({legacy} vs {canonical_int}). "
                "Drop 'max_annotations_per_item' — 'num_annotators_per_item' is the canonical key."
            )
        import warnings as _w
        _w.warn(
            "'max_annotations_per_item' is deprecated; use 'num_annotators_per_item' "
            "instead. Setting both is redundant.",
            DeprecationWarning,
            stacklevel=2,
        )

    # `min_annotators_per_instance` is the same setting under an older,
    # worse name. It was parsed and never read, so every study that set it
    # got unlimited coverage while its config said three. Treating it as a
    # deprecated spelling of `num_annotators_per_item` is the only reading
    # under which the number the author wrote reaches the assigner.
    #
    # Refused rather than resolved when it disagrees with a canonical
    # spelling: two different numbers for one slot is a question only the
    # author can answer, and guessing is what produced the original defect.
    if 'min_annotators_per_instance' in config_data:
        renamed = config_data['min_annotators_per_instance']
        if not isinstance(renamed, int) or isinstance(renamed, bool) or renamed < 1:
            raise ConfigValidationError(
                "'min_annotators_per_instance' must be a positive integer "
                f"(annotators per item), got {renamed!r}."
            )
        for other_key in ('num_annotators_per_item', 'max_annotations_per_item'):
            if other_key not in config_data:
                continue
            other = config_data[other_key]
            other_int = other.get('default') if isinstance(other, dict) else other
            if other_int is not None and other_int != renamed:
                raise ConfigValidationError(
                    f"'min_annotators_per_instance' and '{other_key}' are both set "
                    f"with conflicting values ({renamed} vs {other_int}). They are "
                    "the same setting: annotators collected per item. "
                    "'min_annotators_per_instance' never named a separate floor -- "
                    "it was read and never enforced. Drop it and keep "
                    "'num_annotators_per_item', which is the canonical key."
                )
        import warnings as _w
        _w.warn(
            "'min_annotators_per_instance' is deprecated; use "
            "'num_annotators_per_item' instead. It is now read as the "
            "annotators-per-item count rather than being ignored, so an item "
            f"retires at {renamed} annotators where it previously had no cap.",
            DeprecationWarning,
            stacklevel=2,
        )
        logger.warning(
            "min_annotators_per_instance: %s is deprecated and has been read as "
            "num_annotators_per_item: %s. Until now it was parsed and never "
            "consulted, so this study collected an unlimited number of "
            "annotators per item; it will now retire an item at %s. Rename the "
            "key to num_annotators_per_item to silence this.",
            renamed, renamed, renamed,
        )

    # Validate assignment_strategy enum
    if 'assignment_strategy' in config_data:
        strat = config_data['assignment_strategy']
        # Can be a string or a dict with a 'name' key
        strat_name = strat
        if isinstance(strat, dict):
            strat_name = strat.get('name', '')
        if isinstance(strat_name, str) and strat_name.lower() not in _VALID_ASSIGNMENT_STRATEGIES:
            raise ConfigValidationError(
                f"'assignment_strategy' value '{strat_name}' is not recognized. "
                f"Valid strategies: {', '.join(_VALID_ASSIGNMENT_STRATEGIES)}"
            )


def validate_machine_annotators_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``machine_annotators`` block when enabled.

    The failure worth catching at load is a declaration that never matches a
    participant. The study then runs, the machine annotates, and its rows are
    counted as a person's because the id did not line up -- which is the exact
    contamination the block exists to prevent, arriving silently.

    An unrecognized ``kind`` is not an error. It still is not human, and
    ``annotator_origin`` treats it as a machine, which is the reading that
    cannot corrupt a published agreement number.
    """
    block = config_data.get("machine_annotators")
    if not isinstance(block, dict) or not block.get("enabled"):
        return

    errors = []
    declared = block.get("annotators")

    if declared is None:
        errors.append(
            "machine_annotators is enabled but declares no 'annotators', so no "
            "participant would be recorded as a machine"
        )
    elif not isinstance(declared, list):
        errors.append(
            f"machine_annotators.annotators must be a list, got "
            f"{type(declared).__name__}"
        )
    else:
        seen = set()
        for index, entry in enumerate(declared):
            where = f"machine_annotators.annotators[{index}]"
            if not isinstance(entry, dict):
                errors.append(
                    f"{where} must be a mapping, got {type(entry).__name__}"
                )
                continue
            entry_id = entry.get("id")
            if entry_id is None or not str(entry_id).strip():
                errors.append(
                    f"{where} has no 'id', so no user state can be matched to it"
                )
                continue
            entry_id = str(entry_id).strip()
            if "predictions_file" in entry and (
                    not isinstance(entry["predictions_file"], str)
                    or not entry["predictions_file"].strip()):
                errors.append(
                    f"{where}.predictions_file must be a path to a JSON or "
                    f"JSON Lines file, got {entry['predictions_file']!r}")
            if "web_login" in entry and not isinstance(entry["web_login"], bool):
                errors.append(
                    f"{where}.web_login must be true or false, got "
                    f"{entry['web_login']!r}")
            if entry_id in seen:
                errors.append(
                    f"{where} repeats id {entry_id!r}; one participant cannot "
                    f"have two declarations"
                )
            seen.add(entry_id)

    phases = block.get("phases")
    if phases is not None:
        switchable = ("consent", "prestudy", "instructions", "training",
                      "poststudy")
        if not isinstance(phases, dict):
            errors.append(
                f"machine_annotators.phases must be a mapping of phase to "
                f"true/false, got {type(phases).__name__}")
        else:
            for name, value in phases.items():
                if name not in switchable:
                    errors.append(
                        f"machine_annotators.phases.{name}: only "
                        f"{', '.join(switchable)} can be switched off for "
                        f"machines")
                elif not isinstance(value, bool):
                    errors.append(
                        f"machine_annotators.phases.{name} must be true or "
                        f"false, got {value!r}")

    # A guard that cannot tell anyone apart is worse than no guard, because it
    # reads as protection and provides none. `require_declaration` refuses
    # writes from a participant who is neither a declared machine nor a listed
    # person, so it needs a list of people to check against. Under open
    # registration every username that registers becomes a valid account, so
    # there would be nothing left for it to refuse -- and the study would
    # believe it was protected.
    if block.get("require_declaration"):
        from potato.authentication import _parse_authorized_users

        user_config = config_data.get("user_config") or {}
        allow_all = user_config.get("allow_all_users", True)
        listed = _parse_authorized_users(user_config)
        # A roster can arrive either inline or as a JSONL file. The file is not
        # read here -- a validator has no business doing I/O -- so this asks
        # whether one is configured, not how many people it holds.
        roster_file = (config_data.get("authentication") or {}).get(
            "user_config_path")
        if allow_all or not (listed or roster_file):
            errors.append(
                "machine_annotators.require_declaration is set, but this study "
                "accepts any username that registers, so there is no list of "
                "people to check a participant against and the setting would "
                "refuse nothing. Set user_config.allow_all_users: false and "
                "name your annotators in user_config.users or "
                "authentication.user_config_path, or remove require_declaration"
            )

    if errors:
        raise ConfigValidationError(
            "Invalid machine_annotators configuration:\n  - "
            + "\n  - ".join(errors)
        )


def validate_solo_mode_config(config_data: Dict[str, Any]) -> None:
    """Refuse to start on an invalid ``solo_mode`` block.

    The manager used to log these errors and leave solo mode off, so a typo
    started a study whose solo pages said "Solo Mode is not enabled" with the
    reason only in the server log.
    """
    sm = config_data.get("solo_mode")
    if not isinstance(sm, dict) or not sm.get("enabled"):
        return

    from potato.solo_mode.config import parse_solo_mode_config

    try:
        cfg = parse_solo_mode_config(config_data)
    except (TypeError, ValueError, AttributeError) as e:
        raise ConfigValidationError(f"solo_mode is invalid: {e}") from e
    errors = cfg.validate(config_data.get("annotation_schemes"))
    if cfg.gold.file:
        from potato.solo_mode.evaluation import resolve_gold_path
        try:
            gold_path = resolve_gold_path(cfg.gold.file, config_data.get("task_dir", "."))
        except ConfigSecurityError as e:
            errors.append(f"solo_mode.gold.file: {e}")
        else:
            if not os.path.isfile(gold_path):
                errors.append(f"solo_mode.gold.file not found: {gold_path}")
    if errors:
        raise ConfigValidationError(
            "Invalid solo_mode configuration:\n  - " + "\n  - ".join(errors))


def _warn_engine_budget_too_small(engine_cfg) -> None:
    """Warn when budgets.human_labels cannot certify a selective_risk contract
    even if every machine answer were right: such a study can only stall.
    The first look's test needs n held-out labels with (1 - error)^n at most
    its level, and as many again go to dev."""
    import math
    cap = engine_cfg.budgets.get("human_labels")
    if cap is None:
        return
    dev = float(getattr(engine_cfg.humans, "dev_fraction", 0.5) or 0.5)
    for c in engine_cfg.contracts:
        if c.kind != "selective_risk" or not c.error or c.error >= 1:
            continue
        alpha = (1.0 - float(c.confidence)) * 6 / math.pi ** 2
        cert = math.ceil(math.log(alpha) / math.log(1.0 - float(c.error)))
        need = math.ceil(cert / max(1e-9, 1.0 - dev))
        if cap < need:
            logger.warning(
                f"budgets.human_labels {cap:g} cannot certify {c.id} (error {c.error:g}, "
                f"confidence {c.confidence:g}) even with no machine errors: it needs at "
                f"least {need} human labels ({cert} held out, the rest for choosing the "
                "threshold). Raise the budget or loosen the target.")


def _absolute_text_as_image_font(config_data: Dict[str, Any]) -> None:
    """``text_as_image.font_path``, relative to task_dir like the data files."""
    block = config_data.get("text_as_image")
    task_dir = config_data.get("task_dir")
    if not isinstance(block, dict) or not isinstance(task_dir, str):
        return
    path = block.get("font_path")
    if isinstance(path, str) and path and not os.path.isabs(path):
        block["font_path"] = os.path.normpath(os.path.join(task_dir, path))


#: Deprecation notes already printed in this process.
_DEPRECATION_NOTES_SHOWN = set()

def _absolute_calibration_paths(config_data: Dict[str, Any]) -> None:
    """A decision model's ``calibration`` file, relative to task_dir.

    The endpoint opens the path as given, which is relative to whatever
    directory the server was started from, not the project's.
    """
    task_dir = config_data.get("task_dir")
    if not isinstance(task_dir, str):
        return

    def fix(holder: Dict[str, Any]) -> None:
        path = holder.get("calibration")
        if isinstance(path, str) and path and not os.path.isabs(path):
            holder["calibration"] = os.path.normpath(os.path.join(task_dir, path))

    engine = config_data.get("labeling_engine")
    if isinstance(engine, dict):
        for source in engine.get("sources") or []:
            if isinstance(source, dict) and isinstance(source.get("options"), dict):
                fix(source["options"])
    solo = config_data.get("solo_mode")
    if isinstance(solo, dict):
        for model in solo.get("labeling_models") or []:
            if isinstance(model, dict):
                fix(model)


def validate_training_backends_config(config_data: Dict[str, Any]) -> None:
    """model_training: backends, trainer_params, splits, writeback,
    auto_retrain, and decision-model calibration files (training/config_check.py).

    Checked at boot because the first sign of a misspelt ``pyhton`` would
    otherwise be a failed run, after a bundle build and an ssh connection.
    """
    from potato.training.config_check import training_config_problems
    problems = training_config_problems(config_data)
    training = config_data.get("model_training")
    if not isinstance(training, dict):
        if problems:
            raise ConfigValidationError("; ".join(problems))
        return
    if "backends" in training or "backend" in training:
        from potato.training.backends import (backends_config_warnings,
                                              validate_backends_config)
        problems.extend(validate_backends_config(config_data))
        for warning in backends_config_warnings(config_data):
            logger.warning(warning)
    if "trainer_params" in training:
        from potato.training.registry import validate_trainer_params
        problems.extend(validate_trainer_params(training["trainer_params"]))
    if problems:
        raise ConfigValidationError("; ".join(problems))


def validate_labeling_engine_config(config_data: Dict[str, Any]) -> None:
    """Refuse to start on an invalid ``labeling_engine`` block.

    Every problem is reported at once. An absent block, or one with
    ``enabled: false``, is still parsed so a typo is caught before someone
    turns it on.
    """
    block = config_data.get("labeling_engine")
    engine_on = isinstance(block, dict) and bool(block.get("enabled", False))
    if config_data.get("assignment_strategy") == "engine" and not engine_on:
        # Otherwise every annotator is told the items already have enough
        # annotators, which names the wrong cause.
        raise ConfigValidationError(
            "assignment_strategy: engine serves the labeling engine's requests, but "
            + ("labeling_engine.enabled is false." if isinstance(block, dict)
               else "there is no labeling_engine block.")
            + " Turn the engine on, or choose another assignment_strategy.")
    if block is None:
        # Not a warning: `validate --strict` fails on any warning, and every
        # config using these keys would start failing it.
        # Printed rather than logged: this runs before logging is configured,
        # so a logger.info here reached nobody (potato-skill O1). Once per
        # process, since a config can be validated more than once.
        from potato.labeling_engine.config.translate import deprecation_warnings
        for note in deprecation_warnings(config_data):
            if note not in _DEPRECATION_NOTES_SHOWN:
                _DEPRECATION_NOTES_SHOWN.add(note)
                print(f"NOTE: {note}", file=sys.stderr)
        return
    from potato.labeling_engine.config import EngineConfigError, parse_engine_config
    try:
        engine_cfg = parse_engine_config(config_data)
    except EngineConfigError as e:
        raise ConfigValidationError(str(e)) from e
    if engine_cfg.enabled and not engine_cfg.contracts:
        # Valid, and it accepts nothing: a machine label is only accepted
        # under a contract, so with none the engine labels nothing and the
        # config said nothing about it (potato-skill).
        logger.warning(
            "labeling_engine is enabled with no contracts, so it will accept no "
            "machine label. Add a contract "
            "(for example selective_risk or threshold_legacy) for each scheme "
            "the engine should label, or set labeling_engine.enabled: false.")
    if engine_cfg.enabled:
        # A contract on a scheme type with no family (free text, pairwise)
        # can never be scored: its calibration requests opened and never
        # closed, and it read as an ordinary "insufficient".
        from potato.labeling_engine.families import Unsupported, family_for
        from potato.labeling_engine.schemes import scheme_specs
        specs = {sp.name: sp for sp in scheme_specs(config_data)}
        unscorable = [f"{c.id} ({c.schema}: {specs[c.schema].annotation_type})"
                      for c in engine_cfg.contracts
                      if c.schema in specs and isinstance(family_for(specs[c.schema]),
                                                          Unsupported)]
        if unscorable:
            raise ConfigValidationError(
                "labeling_engine: these contracts are on schemes the engine cannot "
                "score machine answers for: " + ", ".join(unscorable) + ". Free text "
                "and pairwise schemes have no loss: take them out of the contracts "
                "and labeling_engine.schemas (people then answer them on the items "
                "the engine sends them), or judge them with an LLM-judge scheme.")
        _warn_engine_budget_too_small(engine_cfg)
        if config_data.get("assignment_strategy") == "engine":
            # People are served the engine's requests only, so a scheme the
            # engine does not handle (left out of labeling_engine.schemas, or
            # one no source can label, such as free text) is answered on
            # those items and no others. The second case needed no
            # `schemas` key, the commonest shape, and said nothing (A6).
            from potato.labeling_engine.service import unsupported_schemes as _no_source
            left_out = [s.get("name") for s in (config_data.get("annotation_schemes") or [])
                        if isinstance(s, dict) and engine_cfg.schemas
                        and s.get("name") not in engine_cfg.schemas]
            left_out += [n for n in _no_source(config_data, engine_cfg, every_scheme=True)
                         if n not in left_out]
            if left_out:
                logger.warning(
                    f"assignment_strategy: engine serves only the engine's requests, and "
                    f"the engine does not label {', '.join(map(str, left_out))}, so people "
                    "will answer them only on the items the engine sends them for the "
                    "other schemes, not on every item. If every item needs them, use "
                    "another assignment_strategy.")
        # A contract on a scheme no cascade source can label never runs, and
        # its scheme drops out of the engine without a word.
        from potato.labeling_engine.service import unsupported_schemes
        bad = unsupported_schemes(config_data, engine_cfg)
        if bad:
            raise ConfigValidationError(
                "labeling_engine: no cascade source can label "
                + "; ".join(f"{name!r} ({'; '.join(why)})" for name, why in bad.items()))


def validate_dataset_agents_config(config_data: Dict[str, Any]) -> None:
    """``datasets.agents``: the named agents experiments may call.

    Checked at startup so a run started from the API does not fail on a
    typo in the agent's type or settings.
    """
    block = config_data.get("datasets")
    if not isinstance(block, dict) or block.get("agents") is None:
        return
    agents = block["agents"]
    if not isinstance(agents, dict):
        raise ConfigValidationError("datasets.agents must map agent names to settings")
    from potato.experiments.agents import settings_problem
    for name, settings in agents.items():
        problem = settings_problem(str(name), settings)
        if problem:
            raise ConfigValidationError(f"datasets.agents: {problem}")


def validate_tool_simulations_config(config_data: Dict[str, Any]) -> None:
    """``datasets.tool_simulations`` and ``datasets.tools_url``."""
    block = config_data.get("datasets")
    if not isinstance(block, dict):
        return
    url = block.get("tools_url")
    if url is not None and not (isinstance(url, str) and url.startswith(("http://", "https://"))):
        raise ConfigValidationError("datasets.tools_url must be an http(s) URL")
    sims = block.get("tool_simulations")
    if sims is None:
        return
    if not isinstance(sims, dict):
        raise ConfigValidationError("datasets.tool_simulations must map names to settings")
    from potato.experiments.tools import settings_problem
    for name, settings in sims.items():
        problem = settings_problem(str(name), settings)
        if problem:
            raise ConfigValidationError(f"datasets.tool_simulations: {problem}")


def validate_pii_redaction_config(config_data: Dict[str, Any]) -> None:
    """``evaluators.pii_redaction`` and ``trace_ingestion.pii_redaction``.

    A misspelled category would mask nothing and say nothing, so the names are
    checked against the categories the masker knows.
    """
    from potato.labeling_engine.governance.redact import ORDER
    errors = []
    for parent in ("evaluators", "trace_ingestion"):
        block = (config_data.get(parent) or {})
        if not isinstance(block, dict) or "pii_redaction" not in block:
            continue
        where = f"{parent}.pii_redaction"
        pii = block["pii_redaction"]
        if not isinstance(pii, dict):
            errors.append(f"{where} must be a mapping with 'enabled' and 'categories'")
            continue
        if "enabled" in pii and not isinstance(pii["enabled"], bool):
            errors.append(f"{where}.enabled must be true or false")
        cats = pii.get("categories")
        if cats is not None:
            if not isinstance(cats, list) or not all(isinstance(c, str) for c in cats):
                errors.append(f"{where}.categories must be a list of names")
            else:
                unknown = sorted(set(cats) - set(ORDER))
                if unknown:
                    errors.append(f"{where}.categories has unknown {unknown}; "
                                  f"known: {list(ORDER)}")
    if errors:
        raise ConfigValidationError(
            "Invalid pii_redaction configuration:\n  - " + "\n  - ".join(errors))


def validate_evaluator_cache_config(config_data: Dict[str, Any]) -> None:
    """``evaluators.cache``: ``enabled`` a boolean, ``path`` a string."""
    cache = (config_data.get("evaluators") or {}).get("cache")
    if cache is None:
        return
    errors = []
    if not isinstance(cache, dict):
        errors.append("evaluators.cache must be a mapping with 'enabled' and 'path'")
    else:
        if "enabled" in cache and not isinstance(cache["enabled"], bool):
            errors.append("evaluators.cache.enabled must be true or false")
        if "path" in cache and not (isinstance(cache["path"], str) and cache["path"].strip()):
            errors.append("evaluators.cache.path must be a file path")
    if errors:
        raise ConfigValidationError(
            "Invalid evaluators.cache configuration:\n  - " + "\n  - ".join(errors))


def validate_model_review_config(config_data: Dict[str, Any]) -> None:
    """``model_review``: rates and the audit share between 0 and 1, an
    integer seed, and no other keys."""
    block = config_data.get("model_review")
    if block is None:
        return
    if not isinstance(block, dict):
        raise ConfigValidationError("model_review must be a mapping (audit_rate, "
                                    "empty_rate, audit_share, seed)")
    errors = []
    known = ("audit_rate", "empty_rate", "audit_share", "seed")
    for key in block:
        if key not in known:
            errors.append(f"model_review.{key} is not a setting; the settings are "
                          + ", ".join(known))
    for key in ("audit_rate", "empty_rate", "audit_share"):
        if key not in block:
            continue
        value = block[key]
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 0 <= value <= 1:
            errors.append(f"model_review.{key} must be a number from 0 to 1, got {value!r}")
    seed = block.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        errors.append(f"model_review.seed must be a whole number, got {seed!r}")
    if errors:
        raise ConfigValidationError(
            "Invalid model_review configuration:\n  - " + "\n  - ".join(errors))


def validate_judge_calibration_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``judge_calibration`` block when enabled.

    Delegates to the typed config's ``validate()`` (so the rules live in one
    place) and additionally cross-checks that referenced schema names exist in
    ``annotation_schemes``. Raises ConfigValidationError on hard errors.
    """
    jc = config_data.get("judge_calibration")
    if not isinstance(jc, dict) or not jc.get("enabled"):
        return

    from potato.judge_calibration.config import parse_judge_calibration_config

    cfg = parse_judge_calibration_config(config_data)
    errors = cfg.validate()

    # Cross-check schema references against declared annotation_schemes.
    declared = {
        s.get("name")
        for s in (config_data.get("annotation_schemes") or [])
        if isinstance(s, dict)
    }
    for name in cfg.schemas:
        if name not in declared:
            errors.append(
                f"judge_calibration.schemas references unknown scheme '{name}' "
                f"(declared: {sorted(n for n in declared if n)})"
            )

    if errors:
        raise ConfigValidationError(
            "Invalid judge_calibration configuration:\n  - " + "\n  - ".join(errors)
        )


def validate_event_template_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``event_template`` block when enabled."""
    et = config_data.get("event_template")
    if not isinstance(et, dict) or not et.get("enabled"):
        return

    errors = []
    slots = et.get("slots")
    if not isinstance(slots, list) or not slots:
        errors.append("event_template.slots must be a non-empty list")
    else:
        seen = set()
        for i, s in enumerate(slots):
            if not isinstance(s, dict) or not s.get("name"):
                errors.append(f"event_template.slots[{i}] must be a dict with a 'name'")
                continue
            name = s["name"]
            if name in seen:
                errors.append(f"event_template.slots has duplicate slot name '{name}'")
            seen.add(name)

    seed = et.get("seed_events")
    if seed is not None and not isinstance(seed, (str, list)):
        errors.append("event_template.seed_events must be a file path or a list")

    if errors:
        raise ConfigValidationError(
            "Invalid event_template configuration:\n  - " + "\n  - ".join(errors)
        )


def validate_cot_segmentation_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``cot_segmentation`` block when present.

    Splits a long chain-of-thought string into per-step lists for the
    ``cot_trace`` display + ``process_reward`` schema.
    """
    seg = config_data.get("cot_segmentation")
    if seg is None:
        return
    if not isinstance(seg, dict):
        raise ConfigValidationError("cot_segmentation must be a mapping")

    valid_strategies = {"blank_line", "numbered", "markers", "sentence", "llm", "auto"}
    errors = []
    if not seg.get("source_key") or not isinstance(seg.get("source_key"), str):
        errors.append("cot_segmentation.source_key is required and must be a string")
    strategy = seg.get("strategy", "auto")
    if strategy not in valid_strategies:
        errors.append(
            f"cot_segmentation.strategy must be one of: {', '.join(sorted(valid_strategies))}"
        )
    if "target_key" in seg and not isinstance(seg["target_key"], str):
        errors.append("cot_segmentation.target_key must be a string")
    for num_key in ("min_step_chars", "max_steps", "sentences_per_step", "llm_max_chars"):
        if num_key in seg and not isinstance(seg[num_key], int):
            errors.append(f"cot_segmentation.{num_key} must be an integer")
    if "markers" in seg and not isinstance(seg["markers"], list):
        errors.append("cot_segmentation.markers must be a list of strings")
    if strategy == "llm" and not (config_data.get("ai_support") or config_data.get("judge_alignment")):
        logger.warning(
            "cot_segmentation.strategy is 'llm' but no ai_support/judge_alignment "
            "endpoint is configured; segmentation will fall back to heuristics."
        )

    if errors:
        raise ConfigValidationError(
            "Invalid cot_segmentation configuration:\n  - " + "\n  - ".join(errors)
        )


#: Defaults for the ``keystroke_logging`` block. Note ``enabled`` is False: this
#: records how annotators produce free text, so it is opt-in rather than
#: something a project acquires by upgrading Potato.
KEYSTROKE_LOGGING_DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "fidelity": "events",          # off | summary | events
    "include_schemas": [],         # empty = every free-text field
    "exclude_schemas": [],
    "store_events": True,
    "classify_paste_source": True,
    "idle_session_ms": 30000,
    "flush_interval_ms": 5000,
    "pause_thresholds_ms": [500, 1000, 2000, 5000, 10000],
    "disclose_to_annotators": True,
    "disclosure_text": None,       # None = DEFAULT_DISCLOSURE_TEXT below
    "detection": {
        "enabled": True,
        "calibrate": False,
        "on_external_insert": "flag",   # allow | warn | block | flag
        "thresholds": {},
    },
}

VALID_KEYSTROKE_FIDELITIES = {"off", "summary", "events"}
VALID_EXTERNAL_INSERT_ACTIONS = {"allow", "warn", "block", "flag"}

#: Shown on every page that can contain a free-text field when
#: ``disclose_to_annotators`` is true. Deliberately states the limit of the
#: collection as well as its existence: an annotator who is told only "your
#: typing is recorded" will reasonably assume the keys themselves are stored.
#: This is a persistent reminder, not a substitute for consent -- see
#: docs/advanced/keystroke_logging_ethics.md for the consent language.
DEFAULT_DISCLOSURE_TEXT = (
    "This task records the timing and rhythm of your typing in text boxes "
    "(when you pause, revise, or paste) — not the individual keys you press."
)


def validate_text_as_image_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``text_as_image`` key when present.

    Accepts ``true`` and the mapping form. Warns about the two things the
    feature takes away, because neither failure is obvious on screen: a span
    scheme silently loses the offsets it anchors to, and a screen reader gets
    nothing.
    """
    raw = config_data.get("text_as_image")
    if raw is None or raw is False:
        return

    from potato.server_utils import text_to_image

    if not isinstance(raw, (bool, dict)):
        raise ConfigValidationError(
            "text_as_image must be true, false, or a mapping"
        )

    errors = []
    if isinstance(raw, dict):
        if "enabled" in raw and not isinstance(raw["enabled"], bool):
            errors.append("text_as_image.enabled must be a boolean")
        for key in ("font_size", "max_width"):
            if key not in raw:
                continue
            value = raw[key]
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                errors.append(f"text_as_image.{key} must be a positive integer")
        font_path = raw.get("font_path")
        from potato.data_sources.credentials import environment_sealed
        sealed = environment_sealed()
        if "font_path" in raw and (not isinstance(font_path, str) or not font_path):
            errors.append("text_as_image.font_path must be a path to a .ttf or .otf file")
        elif sealed and isinstance(font_path, str):
            # A remote caller's config (validate_config over /mcp): looking
            # the file up would tell it what exists on the study server.
            logger.warning(
                "text_as_image.font_path was not looked for: this validator "
                "runs beside a live study and does not open files a remote "
                "config names.")
        elif isinstance(font_path, str) and not os.path.isfile(font_path):
            errors.append(
                f"text_as_image.font_path: no file at {font_path} (a relative "
                "path is read from task_dir)")
    if errors:
        raise ConfigValidationError(
            "Invalid text_as_image configuration:\n  - "
            + "\n  - ".join(errors)
        )

    options = text_to_image.settings(config_data)
    if options is None:
        return

    schemes = config_data.get("annotation_schemes") or []

    # instance_display owns the page, so the picture never replaces its text
    # fields. A text field there shows the words in the clear: the setting
    # looks on and protects nothing. A warning and not an error, so a config
    # that starts today keeps starting; `potato validate --strict` stops it.
    display = config_data.get("instance_display")
    display_fields = display.get("fields") if isinstance(display, dict) else None
    text_fields = [
        str(field.get("key") or "?")
        for field in display_fields or ()
        if isinstance(field, dict)
        and field.get("type") not in text_to_image.NON_TEXT_DISPLAY_TYPES
    ]
    if text_fields:
        logger.warning(
            "text_as_image does not cover instance_display. It replaces only "
            "the item_properties.text_key text box, so the text of these "
            "instance_display fields stays on the page and can be copied: "
            "%s. To protect the text, remove the instance_display block and "
            "put the text in the text_key field.", ", ".join(text_fields))
        return

    # Applicability first. A media or instance_display project renders the item
    # itself, so the feature never runs there and nothing can conflict with it.
    # Checking conflicts before this would reject, for example, every image
    # project: those set text_key to image_url, and their scheme reads
    # source_field: image_url, which the check below reads as a collision.
    if text_to_image.applies(config_data, schemes) is None:
        # One exception to "nothing can conflict": an audio or video scheme
        # beside a text_key that is not its media field. The page shows that
        # text in a box next to the player, and the feature leaves it alone, so
        # the setting would look on and hide nothing.
        exposed = text_to_image.media_showing_text(config_data, schemes)
        if exposed:
            raise ConfigValidationError(
                "text_as_image is incompatible with these annotation schemes: "
                + ", ".join(exposed)
                + ". An audio_annotation, video_annotation or tiered_annotation "
                "scheme shows the item text in a box beside the player, and "
                "text_as_image does not replace that box, so annotators could "
                "still copy the text. Point item_properties.text_key at the "
                "media field, or turn off text_as_image."
            )
        logger.warning(
            "text_as_image is on, but this project uses instance_display or a "
            "media annotation scheme, which render the item themselves. The "
            "setting has no effect here."
        )
        return

    # Pocket Mode is a second annotation surface with its own item feed:
    # /pocket/api/batch sends the text of every item in the batch as plain
    # JSON, and the Pocket cards show it as words. The picture never reaches
    # that surface, so the combination would look protected and not be.
    pocket = config_data.get("pocket") or {}
    if isinstance(pocket, dict) and pocket.get("enabled"):
        raise ConfigValidationError(
            "text_as_image is incompatible with pocket.enabled. Pocket Mode "
            "shows each item's text as words and returns it from "
            "/pocket/api/batch, so annotators on Pocket could still copy it. "
            "Turn off one of the two."
        )

    # Rooms is the same case: /rooms/api/disagreements and the room state
    # endpoint return the item text, and the room page shows it as words.
    rooms = config_data.get("rooms") or {}
    if isinstance(rooms, dict) and rooms.get("enabled"):
        raise ConfigValidationError(
            "text_as_image is incompatible with rooms.enabled. Rooms show each "
            "item's text as words and return it from /rooms/api/disagreements "
            "and /rooms/api/<room_id>/state, so annotators in a room could "
            "still copy it. Turn off one of the two."
        )

    # The same case again, for every other surface that hands an annotator
    # the item text or sends it to a chatbot on their behalf.
    exposing = text_to_image.features_exposing_text(config_data)
    if exposing:
        raise ConfigValidationError(
            "text_as_image is incompatible with "
            + "; ".join(f"{key} ({why})" for key, why in exposing)
            + ". Each of these shows annotators the item text or sends it to "
            "a chatbot for them, so the picture would protect nothing. Turn "
            "off text_as_image or the features listed."
        )

    # The conflicts below are errors and not warnings, for the same reason as
    # validate_live_ingestion_assignment_compat: each one looks like it worked.
    # The annotator sees a picture, the scheme finds nothing, and the study
    # collects empty annotations. A log line is too easy to miss for a failure
    # that quiet.
    conflicting = text_to_image.span_schemes(schemes)
    if conflicting:
        raise ConfigValidationError(
            "text_as_image is incompatible with these annotation schemes: "
            + ", ".join(conflicting)
            + ". Each one anchors its annotations to character offsets in the "
            "instance text, and text_as_image removes that text from the page, "
            "so an annotator would have nothing to select. Turn off "
            "text_as_image, or use a scheme that does not select text."
        )

    text_key = (config_data.get("item_properties") or {}).get("text_key", "text")
    reading_removed = text_to_image.schemes_reading_removed_fields(schemes, text_key)
    if reading_removed:
        raise ConfigValidationError(
            "text_as_image is incompatible with these annotation schemes: "
            + ", ".join(reading_removed)
            + ". Each one reads a data field that text_as_image removes from "
            "the page, so the scheme would render empty. Point the scheme at a "
            "different field, or turn off text_as_image."
        )

    # Pillow draws the picture. It is not a core dependency, and without it
    # every annotation page failed with HTTP 500 instead of one clear error.
    import importlib.util
    if importlib.util.find_spec("PIL") is None:
        raise ConfigValidationError(
            "text_as_image is on, which needs Pillow to draw the item text. "
            "Install it with: pip install 'potato-annotation[text-image]'")
    from potato.data_sources.credentials import environment_sealed
    try:
        _, font_name = text_to_image.load_font(
            options["font_size"],
            None if environment_sealed() else options.get("font_path"))
    except OSError as error:
        raise ConfigValidationError(
            f"text_as_image.font_path: {options.get('font_path')} is not a font "
            f"Pillow can read ({error}). Use a .ttf or .otf file.") from error
    if font_name is None:
        logger.warning(
            "text_as_image found none of these fonts: %s. It uses Pillow's "
            "default font, which has ASCII letters only, so letters such as "
            "ü, ß or é show as boxes. Set text_as_image.font_path to a .ttf "
            "or .otf file.", ", ".join(text_to_image.FALLBACK_FONTS))

    logger.warning(
        "text_as_image is on. Annotators see a picture of each item, so a "
        "screen reader gets nothing from it. Leave the setting off for a "
        "study that must stay accessible."
    )


def validate_keystroke_logging_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``keystroke_logging`` block when present.

    Records content-blind typing dynamics on free-text fields so a researcher can
    tell composed text from transcribed or pasted text. See
    ``docs/advanced/keystroke_logging.md``.
    """
    ks = config_data.get("keystroke_logging")
    if ks is None:
        return
    if not isinstance(ks, dict):
        raise ConfigValidationError("keystroke_logging must be a mapping")

    errors = []

    fidelity = ks.get("fidelity", "events")
    if fidelity not in VALID_KEYSTROKE_FIDELITIES:
        errors.append(
            "keystroke_logging.fidelity must be one of: "
            + ", ".join(sorted(VALID_KEYSTROKE_FIDELITIES))
        )

    for bool_key in ("enabled", "store_events", "classify_paste_source",
                     "disclose_to_annotators"):
        if bool_key in ks and not isinstance(ks[bool_key], bool):
            errors.append(f"keystroke_logging.{bool_key} must be true or false")

    for list_key in ("include_schemas", "exclude_schemas"):
        if list_key in ks and not isinstance(ks[list_key], list):
            errors.append(f"keystroke_logging.{list_key} must be a list of schema names")

    text = ks.get("disclosure_text")
    if text is not None and (not isinstance(text, str) or not text.strip()):
        errors.append(
            "keystroke_logging.disclosure_text must be a non-empty string "
            "(omit it to use the default notice)"
        )
    errors += _validate_tracker_phases("keystroke_logging", ks, config_data)

    for int_key in ("idle_session_ms", "flush_interval_ms"):
        if int_key in ks and not isinstance(ks[int_key], int):
            errors.append(f"keystroke_logging.{int_key} must be an integer")

    thresholds = ks.get("pause_thresholds_ms")
    if thresholds is not None:
        if not isinstance(thresholds, list) or not thresholds:
            errors.append(
                "keystroke_logging.pause_thresholds_ms must be a non-empty list of "
                "millisecond integers"
            )
        elif not all(isinstance(t, int) and t > 0 for t in thresholds):
            errors.append(
                "keystroke_logging.pause_thresholds_ms entries must be positive integers"
            )

    detection = ks.get("detection")
    if detection is not None:
        if not isinstance(detection, dict):
            errors.append("keystroke_logging.detection must be a mapping")
        else:
            for bool_key in ("enabled", "calibrate"):
                if bool_key in detection and not isinstance(detection[bool_key], bool):
                    errors.append(
                        f"keystroke_logging.detection.{bool_key} must be true or false")
            action = detection.get("on_external_insert", "flag")
            if action not in VALID_EXTERNAL_INSERT_ACTIONS:
                errors.append(
                    "keystroke_logging.detection.on_external_insert must be one of: "
                    + ", ".join(sorted(VALID_EXTERNAL_INSERT_ACTIONS))
                )
            th = detection.get("thresholds")
            if th is not None and not isinstance(th, dict):
                errors.append(
                    "keystroke_logging.detection.thresholds must be a mapping of "
                    "threshold name to number")

    if errors:
        raise ConfigValidationError(
            "Invalid keystroke_logging configuration:\n  - " + "\n  - ".join(errors)
        )

    # Warn rather than fail: the combination is legal, just self-defeating.
    if ks.get("enabled") and fidelity == "summary" and ks.get("store_events"):
        logger.warning(
            "keystroke_logging.store_events is true but fidelity is 'summary'; "
            "no raw event streams will be stored."
        )
    if ks.get("enabled") and not ks.get("disclose_to_annotators", True):
        logger.warning(
            "keystroke_logging.disclose_to_annotators is false. Typing dynamics are "
            "behavioural data about your annotators; check that your consent "
            "documentation and ethics approval cover collecting them silently."
        )


def get_keystroke_logging_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ``keystroke_logging`` block with defaults filled in.

    Always returns a dict that is safe to index. ``enabled`` is False when the
    block is absent, so callers need no separate presence check.
    """
    import copy
    merged = copy.deepcopy(KEYSTROKE_LOGGING_DEFAULTS)
    block = (config_data or {}).get("keystroke_logging")
    if not isinstance(block, dict):
        return merged
    for key, value in block.items():
        if key == "detection" and isinstance(value, dict):
            merged["detection"].update(value)
        else:
            merged[key] = value
    return merged


def get_keystroke_client_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """The subset of the keystroke config the browser needs.

    Detection thresholds are deliberately withheld: they are evaluated
    server-side, and shipping them would tell an annotator exactly how slowly to
    paste in order to stay under the flag.
    """
    ks = get_keystroke_logging_config(config_data)
    return {
        "enabled": ks["enabled"],
        "fidelity": ks["fidelity"],
        "include_schemas": ks["include_schemas"],
        "exclude_schemas": ks["exclude_schemas"],
        "classify_paste_source": ks["classify_paste_source"],
        "idle_session_ms": ks["idle_session_ms"],
        "flush_interval_ms": ks["flush_interval_ms"],
        "on_external_insert": ks["detection"].get("on_external_insert", "flag"),
        # Rendered as a page notice; also readable by the client so a custom
        # layout can place it somewhere better than the default bar.
        "disclose_to_annotators": ks["disclose_to_annotators"],
        "disclosure_text": get_keystroke_disclosure_text(config_data),
    }


def get_keystroke_disclosure_text(config_data: Dict[str, Any]) -> str:
    """The notice shown to annotators, or ``""`` when disclosure is off.

    Returns the empty string both when the feature is disabled and when the
    researcher has explicitly opted out of disclosure, so a caller can treat
    "no text" as "render nothing" without re-checking the flags.
    """
    ks = get_keystroke_logging_config(config_data)
    if not ks["enabled"] or ks["fidelity"] == "off":
        return ""
    if not ks.get("disclose_to_annotators", True):
        return ""
    custom = ks.get("disclosure_text")
    if isinstance(custom, str) and custom.strip():
        return custom.strip()
    return DEFAULT_DISCLOSURE_TEXT


# --------------------------------------------------------------------------
# Annotation telemetry (the drawing-process analogue of keystroke logging)
# --------------------------------------------------------------------------

ANNOTATION_TELEMETRY_DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "fidelity": "events",          # off | summary | events
    "include_schemas": [],         # empty = every geometry schema
    "exclude_schemas": [],
    "store_events": True,
    # Gap above which the annotator is charged to idle rather than active time.
    # Two minutes rather than a tighter bound because inspecting a hard image is
    # real work that produces no events at all.
    "idle_ms": 120000,
    "flush_interval_ms": 10000,
    "disclose_to_annotators": True,
    "disclosure_text": None,       # None = DEFAULT_TELEMETRY_DISCLOSURE below
    "detection": {
        "enabled": True,
        "calibrate": False,
        "thresholds": {},
    },
}

VALID_TELEMETRY_FIDELITIES = {"off", "summary", "events"}

#: Shown on every page that can contain a drawing canvas when
#: ``disclose_to_annotators`` is true. States the limit of the collection as
#: well as its existence, for the same reason as the keystroke notice: an
#: annotator told only "your annotation is recorded" will reasonably assume
#: something more invasive than timing.
DEFAULT_TELEMETRY_DISCLOSURE = (
    "This task records how you work on the images — when you draw, zoom, "
    "revise, and accept AI suggestions — not what you draw or where."
)


def validate_annotation_telemetry_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``annotation_telemetry`` block when present.

    Records content-blind drawing dynamics on geometry schemas so a researcher
    can tell considered annotation from rubber-stamping. See
    ``docs/advanced/annotation_telemetry.md``.
    """
    at = config_data.get("annotation_telemetry")
    if at is None:
        return
    if not isinstance(at, dict):
        raise ConfigValidationError("annotation_telemetry must be a mapping")

    errors = []

    fidelity = at.get("fidelity", "events")
    if fidelity not in VALID_TELEMETRY_FIDELITIES:
        errors.append(
            "annotation_telemetry.fidelity must be one of: "
            + ", ".join(sorted(VALID_TELEMETRY_FIDELITIES))
        )

    for bool_key in ("enabled", "store_events", "disclose_to_annotators"):
        if bool_key in at and not isinstance(at[bool_key], bool):
            errors.append(f"annotation_telemetry.{bool_key} must be true or false")

    for list_key in ("include_schemas", "exclude_schemas"):
        if list_key in at and not isinstance(at[list_key], list):
            errors.append(
                f"annotation_telemetry.{list_key} must be a list of schema names")

    for int_key in ("idle_ms", "flush_interval_ms"):
        if int_key in at and (not isinstance(at[int_key], int)
                              or isinstance(at[int_key], bool)
                              or at[int_key] <= 0):
            errors.append(
                f"annotation_telemetry.{int_key} must be a positive integer")

    text = at.get("disclosure_text")
    if text is not None and (not isinstance(text, str) or not text.strip()):
        errors.append(
            "annotation_telemetry.disclosure_text must be a non-empty string "
            "(omit it to use the default notice)"
        )
    errors += _validate_tracker_phases("annotation_telemetry", at, config_data)

    detection = at.get("detection")
    if detection is not None:
        if not isinstance(detection, dict):
            errors.append("annotation_telemetry.detection must be a mapping")
        else:
            for bool_key in ("enabled", "calibrate"):
                if bool_key in detection and not isinstance(detection[bool_key], bool):
                    errors.append(
                        f"annotation_telemetry.detection.{bool_key} "
                        "must be true or false")
            th = detection.get("thresholds")
            if th is not None and not isinstance(th, dict):
                errors.append(
                    "annotation_telemetry.detection.thresholds must be a mapping "
                    "of threshold name to number")

    if errors:
        raise ConfigValidationError(
            "Invalid annotation_telemetry configuration:\n  - "
            + "\n  - ".join(errors)
        )

    # Warn rather than fail: both combinations are legal, just self-defeating
    # or ethically load-bearing.
    if at.get("enabled") and fidelity == "summary" and at.get("store_events"):
        logger.warning(
            "annotation_telemetry.store_events is true but fidelity is "
            "'summary'; no raw event streams will be stored."
        )
    if at.get("enabled") and not at.get("disclose_to_annotators", True):
        logger.warning(
            "annotation_telemetry.disclose_to_annotators is false. Drawing "
            "dynamics are behavioural data about your annotators; check that "
            "your consent documentation and ethics approval cover collecting "
            "them silently."
        )


def get_annotation_telemetry_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ``annotation_telemetry`` block with defaults filled in.

    Always returns a dict that is safe to index. ``enabled`` is False when the
    block is absent, so callers need no separate presence check.
    """
    import copy
    merged = copy.deepcopy(ANNOTATION_TELEMETRY_DEFAULTS)
    block = (config_data or {}).get("annotation_telemetry")
    if not isinstance(block, dict):
        return merged
    for key, value in block.items():
        if key == "detection" and isinstance(value, dict):
            merged["detection"].update(value)
        else:
            merged[key] = value
    return merged


def get_annotation_telemetry_client_config(
    config_data: Dict[str, Any]
) -> Dict[str, Any]:
    """The subset of the telemetry config the browser needs.

    Screening thresholds are deliberately withheld, for the same reason as the
    keystroke ones: they are evaluated server-side, and shipping them would tell
    an annotator exactly how long to wait before clicking accept.
    """
    at = get_annotation_telemetry_config(config_data)
    return {
        "enabled": at["enabled"],
        "fidelity": at["fidelity"],
        "include_schemas": at["include_schemas"],
        "exclude_schemas": at["exclude_schemas"],
        "flush_interval_ms": at["flush_interval_ms"],
        "disclose_to_annotators": at["disclose_to_annotators"],
        "disclosure_text": get_annotation_telemetry_disclosure_text(config_data),
    }


def get_annotation_telemetry_disclosure_text(config_data: Dict[str, Any]) -> str:
    """The notice shown to annotators, or ``""`` when disclosure is off.

    Returns the empty string both when the feature is disabled and when the
    researcher has explicitly opted out of disclosure, so a caller can treat
    "no text" as "render nothing" without re-checking the flags.
    """
    at = get_annotation_telemetry_config(config_data)
    if not at["enabled"] or at["fidelity"] == "off":
        return ""
    if not at.get("disclose_to_annotators", True):
        return ""
    custom = at.get("disclosure_text")
    if isinstance(custom, str) and custom.strip():
        return custom.strip()
    return DEFAULT_TELEMETRY_DISCLOSURE


# --------------------------------------------------------------------------
# Authenticity paradata (page-level; every task type)
# --------------------------------------------------------------------------

#: Defaults for the ``authenticity`` block. Opt-in, like keystroke logging: it
#: records behaviour of identifiable annotators.
AUTHENTICITY_DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "flush_interval_ms": 10000,
    # Shorter absences are not counted: alt-tabbing past a notification is not
    # leaving the task.
    "min_away_ms": 1000,
    # Pointer movement totals and the teleport-click check. Off removes the
    # pointermove listener entirely.
    "track_pointer": True,
    "disclose_to_annotators": True,
    "disclosure_text": None,       # None = DEFAULT_AUTHENTICITY_DISCLOSURE below
    "detection": {
        "enabled": True,
        "thresholds": {},
    },
}

#: States what is and is not collected, for the same reason as the keystroke
#: notice: "your activity is recorded" invites the assumption that the copied
#: and pasted text itself is stored.
DEFAULT_AUTHENTICITY_DISCLOSURE = (
    "This task records when you leave this page and whether you copy the item "
    "or paste text from elsewhere — not what you copy or paste."
)

INTERACTION_TRACKING_DEFAULTS: Dict[str, Any] = {
    # On by default because existing projects (and the admin Behavioral tab)
    # depend on it; a project can now switch it off.
    "enabled": True,
    "disclose_to_annotators": False,
    "disclosure_text": None,
}

DEFAULT_INTERACTION_TRACKING_DISCLOSURE = (
    "This task records how you use the page — clicks, scrolling and time spent "
    "on each item — not what you type."
)


def _validate_disclosure_block(name: str, block: Dict[str, Any],
                               bool_keys: tuple, int_keys: tuple) -> List[str]:
    errors = []
    for key in bool_keys:
        if key in block and not isinstance(block[key], bool):
            errors.append(f"{name}.{key} must be true or false")
    for key in int_keys:
        v = block.get(key)
        if key in block and (not isinstance(v, int) or isinstance(v, bool) or v <= 0):
            errors.append(f"{name}.{key} must be a positive integer")
    text = block.get("disclosure_text")
    if text is not None and (not isinstance(text, str) or not text.strip()):
        errors.append(
            f"{name}.disclosure_text must be a non-empty string "
            "(omit it to use the default notice)")
    return errors


def validate_authenticity_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``authenticity`` and ``interaction_tracking`` blocks.

    See ``docs/advanced/authenticity_paradata.md``.
    """
    errors = []
    au = config_data.get("authenticity")
    if au is not None:
        if not isinstance(au, dict):
            raise ConfigValidationError("authenticity must be a mapping")
        errors += _validate_disclosure_block(
            "authenticity", au,
            ("enabled", "track_pointer", "disclose_to_annotators"),
            ("flush_interval_ms", "min_away_ms"))
        errors += _validate_tracker_phases("authenticity", au, config_data)
        detection = au.get("detection")
        if detection is not None:
            if not isinstance(detection, dict):
                errors.append("authenticity.detection must be a mapping")
            else:
                if "enabled" in detection and not isinstance(detection["enabled"], bool):
                    errors.append("authenticity.detection.enabled must be true or false")
                th = detection.get("thresholds")
                if th is not None:
                    from potato.authenticity import DEFAULT_THRESHOLDS
                    if not isinstance(th, dict):
                        errors.append(
                            "authenticity.detection.thresholds must be a mapping "
                            "of threshold name to number")
                    else:
                        for key, value in th.items():
                            if key not in DEFAULT_THRESHOLDS:
                                errors.append(
                                    f"authenticity.detection.thresholds.{key} is not a "
                                    "known threshold (known: "
                                    + ", ".join(sorted(DEFAULT_THRESHOLDS)) + ")")
                            elif (isinstance(value, bool)
                                  or not isinstance(value, (int, float))):
                                errors.append(
                                    f"authenticity.detection.thresholds.{key} "
                                    "must be a number")

    it = config_data.get("interaction_tracking")
    if it is not None:
        if not isinstance(it, dict):
            raise ConfigValidationError("interaction_tracking must be a mapping")
        errors += _validate_disclosure_block(
            "interaction_tracking", it, ("enabled", "disclose_to_annotators"), ())
        errors += _validate_tracker_phases("interaction_tracking", it, config_data)

    if errors:
        raise ConfigValidationError(
            "Invalid authenticity / interaction_tracking configuration:\n  - "
            + "\n  - ".join(errors))

    if isinstance(au, dict) and au.get("enabled") \
            and not au.get("disclose_to_annotators", True):
        logger.warning(
            "authenticity.disclose_to_annotators is false. Page-leave, copy and "
            "paste events are behavioural data about your annotators; check that "
            "your consent documentation and ethics approval cover collecting "
            "them silently.")


def get_authenticity_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """The ``authenticity`` block with defaults filled in; always safe to index."""
    import copy
    merged = copy.deepcopy(AUTHENTICITY_DEFAULTS)
    block = (config_data or {}).get("authenticity")
    if not isinstance(block, dict):
        return merged
    for key, value in block.items():
        if key == "detection" and isinstance(value, dict):
            merged["detection"].update(value)
        else:
            merged[key] = value
    return merged


def get_authenticity_client_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """The subset the browser needs.

    Thresholds are withheld, as for keystroke logging: shipping them would tell
    an annotator exactly how long they may stay away.
    """
    au = get_authenticity_config(config_data)
    return {
        "enabled": bool(au["enabled"]),
        "flush_interval_ms": au["flush_interval_ms"],
        "min_away_ms": au["min_away_ms"],
        "track_pointer": bool(au["track_pointer"]),
        "disclosure_text": _disclosure_text(au, DEFAULT_AUTHENTICITY_DISCLOSURE),
    }


def get_interaction_tracking_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """The ``interaction_tracking`` block with defaults filled in."""
    merged = dict(INTERACTION_TRACKING_DEFAULTS)
    block = (config_data or {}).get("interaction_tracking")
    if isinstance(block, dict):
        merged.update(block)
    return merged


def get_interaction_tracking_client_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    it = get_interaction_tracking_config(config_data)
    return {
        "enabled": bool(it["enabled"]),
        "disclosure_text": _disclosure_text(
            it, DEFAULT_INTERACTION_TRACKING_DISCLOSURE, default_disclose=False),
    }


def _disclosure_text(block: Dict[str, Any], default_text: str,
                     default_disclose: bool = True) -> str:
    """The notice to show, or ``""`` when the feature or its disclosure is off."""
    if not block.get("enabled"):
        return ""
    if not block.get("disclose_to_annotators", default_disclose):
        return ""
    custom = block.get("disclosure_text")
    if isinstance(custom, str) and custom.strip():
        return custom.strip()
    return default_text


#: Phase types a tracker's ``phases`` list can name (the UserPhase values whose
#: pages render through base_template_v2.html). A phase name from
#: ``phases.order`` is accepted too, for a study with two pages of one type.
TRACKER_PHASE_TYPES = ("consent", "prestudy", "instructions", "training",
                       "annotation", "poststudy")


def _validate_tracker_phases(name: str, block: Dict[str, Any],
                             config_data: Dict[str, Any]) -> List[str]:
    """Errors for ``<name>.phases``.

    Always an error, not a ``--strict`` warning: a typo such as ``concent``
    would otherwise switch the tracker off on every page without a word.
    """
    value = block.get("phases")
    if value is None:            # absent or null: every page
        return []
    if (not isinstance(value, list) or not value
            or not all(isinstance(p, str) for p in value)):
        return [f"{name}.phases must be a non-empty list of phase types or "
                "phase names (omit it to record on every page)"]
    valid = set(TRACKER_PHASE_TYPES)
    phases_cfg = config_data.get("phases")
    if isinstance(phases_cfg, dict):
        valid.update(k for k, v in phases_cfg.items()
                     if isinstance(v, dict) and k not in ("order", "counterbalance"))
        if isinstance(phases_cfg.get("order"), list):
            valid.update(p for p in phases_cfg["order"] if isinstance(p, str))
    elif isinstance(phases_cfg, list):
        # The list form, `phases: [{name: intake, type: consent}, ...]`, which
        # the phase loader accepts too.
        valid.update(p["name"] for p in phases_cfg
                     if isinstance(p, dict) and isinstance(p.get("name"), str))
    unknown = [p for p in value if p not in valid]
    if unknown:
        return [f"{name}.phases names unknown phase(s) "
                + ", ".join(repr(p) for p in unknown)
                + "; valid values are " + ", ".join(sorted(valid))]
    return []


def tracker_active_in_phase(config_data: Dict[str, Any], block_name: str,
                            phase: Any, page: Any) -> bool:
    """Whether the ``block_name`` tracker records on this phase and page.

    ``phase`` is a UserPhase (or its value) and ``page`` the phase name from
    ``phases.order``. Without a ``phases`` list the tracker records on every
    page, as it did before the key existed. Used both to leave the script off
    the page and to drop posts from a page rendered before the phase changed.
    """
    block = (config_data or {}).get(block_name)
    allowed = block.get("phases") if isinstance(block, dict) else None
    if allowed is None:
        return True
    return getattr(phase, "value", phase) in allowed or page in allowed


def validate_corpus_map_config(config_data: Dict[str, Any]) -> None:
    """Validate the ``corpus_map`` block when enabled and warn on quota conflict.

    Cross-document event annotation needs every annotator to reach the whole
    corpus (the map is the navigator, not the assignment queue). A restrictive
    per-user quota alongside ``corpus_map.enabled`` is almost always a mistake,
    so warn loudly (mirrors validate_search_assignment_compat's spirit).
    """
    cm = config_data.get("corpus_map")
    if not isinstance(cm, dict) or not cm.get("enabled"):
        return

    errors = []
    for key in ("clustering", "umap", "knn", "cluster_labeling"):
        val = cm.get(key)
        if val is not None and not isinstance(val, dict):
            errors.append(f"corpus_map.{key} must be a mapping")
    if errors:
        raise ConfigValidationError(
            "Invalid corpus_map configuration:\n  - " + "\n  - ".join(errors)
        )

    quota = config_data.get("per_annotator_quota")
    if quota:
        logger.warning(
            "corpus_map.enabled is set alongside per_annotator_quota=%s. "
            "Cross-document event annotation expects annotators to browse the "
            "whole corpus via the map; a restrictive per-user quota will hide "
            "documents from the reading pane. Consider removing the quota.",
            quota,
        )


def validate_yaml_structure(config_data: Dict[str, Any], project_dir: str = None, config_file_dir: str = None) -> None:
    """
    Validate the structure and content of the YAML configuration.

    Args:
        config_data: The parsed YAML configuration
        project_dir: The project directory
        config_file_dir: The directory containing the config file

    Raises:
        ConfigValidationError: If the configuration is invalid
    """
    if not isinstance(config_data, dict):
        raise ConfigValidationError("Configuration must be a YAML object (dictionary)")

    # Report deprecated keys without touching them, so `potato validate` says
    # the same thing the server says at boot. On the server path
    # load_and_validate_config() has already folded and removed them.
    for _deprecation in deprecated_key_warnings(config_data):
        logger.warning(_deprecation)
    for _unread in unread_key_warnings(config_data):
        logger.warning(_unread)

    # Plugins register annotation and display types, so they load before
    # anything checks a type name. See potato/plugins.py.
    validate_plugins_config(config_data)
    validate_phase_question_files(config_data, config_file_dir)

    # Required fields validation. NOTE: 'data_files' is intentionally NOT here —
    # it is one of three mutually-acceptable data sources (data_files /
    # data_directory / data_sources), enforced by the dedicated check below.
    # Listing it here unconditionally made data_directory- and data_sources-only
    # configs fail validation before that smarter check could run (F-038).
    required_fields = [
        'item_properties',
        'task_dir',
        'output_annotation_dir',
        'annotation_task_name',
    ]

    missing_fields = [field for field in required_fields if field not in config_data]
    if missing_fields:
        raise ConfigValidationError(f"Missing required configuration fields: {', '.join(missing_fields)}")

    # /register reads this with `is True`, so a quoted "true" would leave
    # registration refused with nothing pointing at the cause.
    _login = config_data.get("login")
    if isinstance(_login, dict) and "allow_registration" in _login \
            and not isinstance(_login["allow_registration"], bool):
        raise ConfigValidationError(
            "login.allow_registration must be true or false, got "
            f"{_login['allow_registration']!r}")

    # Validate item_properties
    item_properties = config_data.get('item_properties', {})
    if not isinstance(item_properties, dict):
        raise ConfigValidationError("item_properties must be a dictionary")

    required_item_props = ['id_key', 'text_key']
    missing_item_props = [prop for prop in required_item_props if prop not in item_properties]
    if missing_item_props:
        raise ConfigValidationError(f"Missing required item_properties: {', '.join(missing_item_props)}")

    # Validate optional category_key (for category-based assignment)
    if 'category_key' in item_properties:
        category_key = item_properties['category_key']
        if not isinstance(category_key, str) or not category_key.strip():
            raise ConfigValidationError("item_properties.category_key must be a non-empty string")

    private_keys = item_properties.get('private_keys')
    if private_keys is not None:
        if (not isinstance(private_keys, list)
                or not all(isinstance(k, str) and k.strip() for k in private_keys)):
            raise ConfigValidationError(
                "item_properties.private_keys must be a list of field names")
        shown = {item_properties.get('id_key'), item_properties.get('text_key')}
        clash = sorted(shown & set(private_keys))
        if clash:
            raise ConfigValidationError(
                f"item_properties.private_keys cannot include {', '.join(clash)}: "
                "the id and text fields are what the page shows")

    # Validate data_files (required unless data_directory or data_sources is provided)
    data_files = config_data.get('data_files', [])
    data_directory = config_data.get('data_directory')
    data_sources = config_data.get('data_sources')

    if not isinstance(data_files, list):
        raise ConfigValidationError("data_files must be a list")

    # data_files can be empty if data_directory, data_sources, or batch
    # assignment group data files are configured.
    if not config_has_data_source(config_data):
        raise ConfigValidationError(DATA_SOURCE_REQUIRED_MESSAGE)

    # Validate data_sources configuration if present
    if data_sources:
        validate_data_sources_config(config_data)

    # Validate server config if present
    validate_server_config(config_data)

    # Validate authentication config if present
    validate_authentication_config(config_data)

    from potato.server_utils.theme import validate_ui_theme
    validate_ui_theme(config_data)

    # Validate data_directory config if present
    validate_data_directory_config(config_data)

    # Validate annotation schemes
    validate_annotation_schemes(config_data)

    # Validate training configuration if present
    validate_training_config(config_data, project_dir, config_file_dir)

    # Validate database configuration if present
    if 'database' in config_data:
        validate_database_config(config_data['database'])

    # Validate active learning configuration if present
    validate_active_learning_config(config_data)

    # Validate automation rules if present
    validate_automation_config(config_data)

    # Validate AI support configuration if present
    validate_ai_support_config(config_data)

    # Validate chat support configuration if present
    validate_chat_support_config(config_data)

    # Validate category assignment configuration if present
    validate_category_assignment_config(config_data)

    # Validate batch assignment configuration if present
    validate_batch_assignment_config(config_data)

    # Validate RBAC configuration if present
    validate_rbac_config(config_data)

    # Validate per-cohort scheme sets / group scheme bindings if present
    validate_cohort_schemes_config(config_data)

    # Validate diversity ordering configuration if present
    validate_diversity_config(config_data)

    # Validate embedding visualization configuration if present
    validate_embedding_visualization_config(config_data)

    # Validate the project-wide embedder if present
    validate_embeddings_config(config_data)

    # Validate adjudication configuration if present
    if 'adjudication' in config_data:
        validate_adjudication_config(config_data)

    # Warn about phases named in the order that no block defines
    validate_phase_order(config_data)

    # Between-subjects conditions, and every condition.<factor> reference
    from potato.server_utils.experiment_conditions import (
        validate_conditions_config, validate_condition_references)
    validate_conditions_config(config_data)
    validate_condition_references(config_data)
    from potato.server_utils.experiment_conditions import validate_group_by_condition
    validate_group_by_condition(config_data)

    # Page-level show_when / exit_when and phases.counterbalance
    validate_phase_flow_config(config_data)
    validate_annotation_phase_present(config_data)

    # Timed trials on the annotation page
    from potato.trial_timing import validate_trial_timing_config
    validate_trial_timing_config(config_data)

    # Embedded jsPsych phase pages (after normalization gave them a slot)
    from potato.runtimes.phase import validate_runtime_config
    validate_runtime_config(config_data)

    # Page rules that name questions in phase files. The server checks these
    # at boot; doing it here too means `potato validate` fails on them.
    validate_phase_flow_files(config_data, config_file_dir)

    # The files a jsPsych page names (timeline, extra scripts, assets).
    from potato.runtimes.phase import validate_runtime_files
    validate_runtime_files(config_data, config_file_dir)

    # Incentive payment rules (price_list / bdm / belief_elicitation)
    from potato.incentives import validate_incentives_config
    validate_incentives_config(config_data, config_file_dir)

    # Scheduled sessions (waves, experience sampling, Delphi) and notifications
    from potato.scheduling.config import validate_schedule_config
    validate_schedule_config(config_data, config_file_dir)

    # Warn about quota / batch-group keys that will never be read
    warn_unreachable_quota_keys(config_data)
    warn_batch_groups_need_the_batch_strategy(config_data)
    warn_category_assignment_cannot_qualify(config_data)
    warn_unenforced_coverage_floor(config_data)

    # Validate quality control configuration if present
    validate_quality_control_config(config_data)

    # Validate assignment reclaim configuration if present
    validate_instance_reclaim_config(config_data)

    # Validate instance display configuration if present
    validate_instance_display_config(config_data)
    validate_mcp_config(config_data)

    # Validate format_handling configuration if present
    validate_format_handling_config(config_data)

    # Validate layout configuration if present
    validate_layout_config(config_data)

    # A bws scheme is inert without the dataset-level tuple generator.
    _validate_bws_scheme_has_config(config_data)
    _validate_answer_locks_without_collab(config_data)
    _validate_event_annotation_labels(config_data)
    _validate_span_link_layers(config_data)

    # Schemes whose whole surface is served by a block or a companion scheme
    # they do not declare themselves.
    _validate_multi_document_event_has_template(config_data)
    _validate_canvas_companion_schemes(config_data)

    # Validate BWS configuration if present
    if 'bws_config' in config_data:
        _validate_bws_config(config_data)

    # Validate IBWS configuration if present
    if 'ibws_config' in config_data:
        _validate_ibws_config(config_data)

    # Validate MACE configuration if present
    if 'mace' in config_data:
        _validate_mace_config(config_data)

    # Validate types for commonly misconfigured optional fields
    validate_optional_field_types(config_data)

    # Fail loud if annotator search-and-claim is combined with an
    # assignment design it would corrupt via self-selection.
    validate_search_assignment_compat(config_data)

    # Fail loud if live ingestion is combined with an assignment strategy
    # that can never serve the items it ingests.
    validate_live_ingestion_assignment_compat(config_data)

    # Validate codebook_mode (and apply the crowd force-lock).
    validate_codebook_config(config_data)

    # Validate judge_calibration configuration if present
    validate_judge_calibration_config(config_data)
    validate_pii_redaction_config(config_data)
    validate_dataset_agents_config(config_data)
    validate_tool_simulations_config(config_data)
    validate_evaluator_cache_config(config_data)
    validate_model_review_config(config_data)

    validate_solo_mode_config(config_data)

    validate_labeling_engine_config(config_data)
    validate_training_backends_config(config_data)

    # Validate declared machine annotators if present.
    validate_machine_annotators_config(config_data)

    # Validate multi-document event annotation blocks if present
    validate_event_template_config(config_data)
    validate_corpus_map_config(config_data)

    # monai_label.servers and monai_label.loop (potato/media/monai_loop.py)
    from potato.media.monai_loop import validate_config as validate_monai_label_config
    validate_monai_label_config(config_data, ConfigValidationError)

    # decision_assist (potato/ai/decision_assist.py) and assistance arms
    # (potato/assist_holdout.py)
    from potato.ai import decision_assist as _decision_assist
    from potato.assist_holdout import validate_experiment as _validate_experiment
    try:
        _decision_assist.validate(config_data)
        _validate_experiment(config_data)
        from potato.ai.assist_router import validate as _validate_assist_policy
        _validate_assist_policy(config_data)
        # Wave 3 and 4 helpers (plans/ai-assistance-ideas.md, ideas 12-17).
        from potato import active_pairs as _active_pairs
        from potato.ai import region_label as _region_label
        from potato.ai import segment_proposals as _segment_proposals
        from potato.ai import span_snap as _span_snap
        for _validate_helper in (_active_pairs.validate, _region_label.validate,
                                 _span_snap.validate, _segment_proposals.validate):
            _validate_helper(config_data)
    except ValueError as exc:
        raise ConfigValidationError(str(exc)) from None

    # Validate the consensus export's parameters (potato/aggregation/config.py)
    from potato.aggregation.config import validate_consensus_aggregation_config
    validate_consensus_aggregation_config(config_data, ConfigValidationError)

    # Validate chain-of-thought segmentation block if present
    validate_cot_segmentation_config(config_data)

    # Validate keystroke logging / typing dynamics block if present
    validate_keystroke_logging_config(config_data)

    # Validate text_as_image (instance text rendered to a PNG) if present
    validate_text_as_image_config(config_data)

    # Validate math rendering (KaTeX) if present
    from potato.math_rendering import MathConfigError, validate_math_config
    try:
        validate_math_config(config_data)
    except MathConfigError as e:
        raise ConfigValidationError(str(e))

    # Validate annotation telemetry (drawing dynamics) block if present
    validate_annotation_telemetry_config(config_data)

    # Validate authenticity paradata and interaction tracking blocks if present
    validate_authenticity_config(config_data)

    # Validate ui_language (bundled code / _base / inline overrides)
    validate_ui_language_config(config_data)

    # Warn about unrecognized keys at all nesting levels
    validate_unknown_keys(config_data)
    validate_scheme_keys(config_data, config_file_dir or project_dir)
    validate_grid_view_config(config_data)


def _phase_file_schemes(config_data: Dict[str, Any],
                        base_dir: Optional[str]) -> List[Tuple[str, Dict[str, Any]]]:
    """Schemes declared in phase page files (`phases.<name>.file`).

    Returns ``(label, scheme)`` pairs. Survey and prestudy questions usually
    live in these files rather than inline, and they are where hand-written
    schemes are commonest. Paths resolve the way the server resolves them:
    against the config's directory, then `task_dir`, then the working
    directory. A file that cannot be found or parsed is skipped here; the path
    checks report a missing one.
    """
    import glob as _glob

    phases = config_data.get("phases") if isinstance(config_data, dict) else None
    if isinstance(phases, dict):
        items = [(n, p) for n, p in phases.items() if n not in ("order", "counterbalance")]
    elif isinstance(phases, list):
        items = [(p.get("name", f"#{i}") if isinstance(p, dict) else f"#{i}", p)
                 for i, p in enumerate(phases)]
    else:
        return []

    roots = []
    if base_dir:
        roots.append(base_dir)
        task_dir = config_data.get("task_dir")
        if isinstance(task_dir, str) and task_dir:
            roots.append(task_dir if os.path.isabs(task_dir)
                         else os.path.normpath(os.path.join(base_dir, task_dir)))
    roots.append(os.getcwd())

    found: List[Tuple[str, Dict[str, Any]]] = []
    for phase_name, phase in items:
        rel = phase.get("file") if isinstance(phase, dict) else None
        if not isinstance(rel, str) or not rel:
            continue
        candidates = [rel] if os.path.isabs(rel) else [os.path.join(r, rel) for r in roots]
        paths: List[str] = []
        from potato.data_sources.credentials import outside_sealed_root
        for candidate in candidates:
            if outside_sealed_root(candidate):
                continue
            paths = [p for p in sorted(_glob.glob(candidate))
                     if not outside_sealed_root(p)]
            if paths:
                break
        for path in paths:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    if path.endswith(".jsonl"):
                        loaded = [json.loads(line) for line in fh if line.strip()]
                    elif path.endswith((".yaml", ".yml")):
                        loaded = yaml.safe_load(fh)
                    else:
                        loaded = json.load(fh)
            except (OSError, ValueError, yaml.YAMLError):
                continue
            for scheme in loaded if isinstance(loaded, list) else [loaded]:
                if isinstance(scheme, dict):
                    found.append((f"phases.{phase_name} ({os.path.basename(path)})", scheme))
    return found


def validate_plugins_config(config_data: Dict[str, Any]) -> None:
    """Load the plugins `plugins:` names, and refuse types from unlisted ones."""
    from potato import plugins
    try:
        plugins.load_plugins(plugins.configured_names(config_data))
    except (ValueError, plugins.PluginError) as exc:
        raise ConfigValidationError(str(exc))
    problems = plugins.unlisted_plugin_types(config_data)
    if problems:
        raise ConfigValidationError("; ".join(problems))


def validate_phase_question_files(config_data: Dict[str, Any],
                                  config_file_dir: Optional[str] = None) -> None:
    """Check the questions in survey-phase files the way the server will at boot.

    A missing file is left to the server, which looks in several places.
    """
    from potato.server_utils.phase_files import (
        check_phase_schemes, load_phase_schemes, question_file_phases, resolve_phase_file)
    for phase_name, filename in question_file_phases(config_data):
        path = resolve_phase_file(filename, config_file_dir)
        if path is None:
            continue
        try:
            schemes = load_phase_schemes(path)
            check_phase_schemes(schemes, filename, phase_name,
                                config_data.get("plugins") or [])
            from potato.server_utils.select_label_files import (
                file_schemes, resolve_select_label_files)
            resolve_select_label_files(file_schemes(schemes, filename),
                                       config_data.get("task_dir") or config_file_dir,
                                       config_file_dir)
        except (ConfigValidationError, ConfigSecurityError):
            raise
        except Exception as exc:
            raise ConfigValidationError(f"phases.{phase_name}.file: {exc}")


def validate_grid_view_config(config_data: Dict[str, Any]) -> None:
    """`grid_view` names one top-level radio, multiselect or triage scheme."""
    grid = config_data.get("grid_view")
    if grid is None:
        return
    if not isinstance(grid, dict):
        raise ConfigValidationError("grid_view must be a mapping")
    if not grid.get("enabled"):
        return
    name = grid.get("scheme")
    schemes = {s.get("name"): s for s in config_data.get("annotation_schemes") or []
               if isinstance(s, dict)}
    if name not in schemes:
        raise ConfigValidationError(
            f"grid_view.scheme must name a top-level annotation scheme; "
            f"'{name}' is not one ({', '.join(map(str, schemes)) or 'none defined'})")
    kind = schemes[name].get("annotation_type")
    if kind not in ("radio", "multiselect", "triage"):
        raise ConfigValidationError(
            f"grid_view.scheme '{name}' is a {kind}. The grid labels many items "
            f"with one click, so it takes a radio, multiselect or triage scheme.")
    size = grid.get("page_size", 24)
    if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= 200:
        raise ConfigValidationError("grid_view.page_size must be a whole number from 1 to 200")
    # An item labelled in the grid counts as done, and the annotator never
    # sees it on the normal page again, so a second *required* scheme would
    # end the study with that scheme unanswered on every grid item.
    from potato.server_utils.annotation_values import ANSWERLESS_TYPES

    def _scheme_is_required(s):  # mirrors flask_server._scheme_is_required
        if s.get("annotation_type") in ANSWERLESS_TYPES:
            return False
        lr = s.get("label_requirement", {})
        return (s.get("required") is True or lr is True
                or (isinstance(lr, dict) and lr.get("required") is True))
    required_others = [n for n, s in schemes.items()
                       if n != name and _scheme_is_required(s)]
    if required_others:
        raise ConfigValidationError(
            f"grid_view labels only '{name}', and an item labelled in the grid counts as "
            f"done, so the required scheme(s) {', '.join(map(str, required_others))} would "
            "never be asked. Make them optional, or drop grid_view for this study.")


def validate_scheme_keys(config_data: Dict[str, Any],
                         base_dir: Optional[str] = None) -> None:
    """Warn about keys an annotation scheme's type does not declare.

    `validate_unknown_keys` stops at `annotation_schemes`, because what a scheme
    may carry depends on its `annotation_type`. Without this, a misspelled or
    invented key on a scheme (`lables`, `default_low` on a range_slider) loaded
    silently and did nothing, and `validate --strict` passed it.

    The accepted set is the registry's: the type's required and optional
    fields, the universal ones, and the keys the server writes itself. Messages
    use the same "Unrecognized config key" prefix, so `--strict` fails on them.
    Unregistered types are left to the type check.
    """
    from potato.server_utils.schemas.registry import (
        INTERNAL_SCHEME_FIELDS,
        schema_registry,
    )

    located = [("annotation_schemes", s)
               for s in _collect_all_annotation_schemes(config_data)]
    located += _phase_file_schemes(config_data, base_dir)
    for index, (where, scheme) in enumerate(located):
        if not isinstance(scheme, dict):
            continue
        scheme_type = scheme.get("annotation_type")
        accepted = schema_registry.get_accepted_fields(scheme_type) \
            if isinstance(scheme_type, str) else None
        if accepted is None:
            continue
        accepted = accepted | INTERNAL_SCHEME_FIELDS
        label = scheme.get("name") or f"#{index}"
        for key in sorted(k for k in scheme if k not in accepted):
            full_key = f"{where}[{label}].{key}"
            matches = difflib.get_close_matches(str(key), accepted, n=3, cutoff=0.6)
            if matches:
                logger.warning(
                    "Unrecognized config key '%s' (a %s scheme does not read it). "
                    "Did you mean: %s?",
                    full_key, scheme_type, ", ".join(f"'{m}'" for m in matches))
            else:
                logger.warning(
                    "Unrecognized config key '%s'. A %s scheme does not read it, "
                    "so it will be ignored.", full_key, scheme_type)
        _check_label_keys(scheme, scheme_type, f"{where}[{label}]")


def _check_label_keys(scheme: Dict[str, Any], scheme_type: str, where: str) -> None:
    """Warn about keys on a dict label that its type does not read.

    The scheme-level check stops at `labels`, so `description:` on an audio
    label or `key_value:` on a select label loaded and did nothing. A dict label
    on a type that prints labels as text is refused: it rendered as the dict's
    Python repr, or raised.
    """
    from potato.server_utils.schemas.registry import (
        LABEL_BASE_FIELDS, LABEL_FIELDS, STRING_LABEL_TYPES)

    labels = scheme.get("labels")
    if not isinstance(labels, list):
        return
    if scheme_type in STRING_LABEL_TYPES:
        for i, entry in enumerate(labels):
            if isinstance(entry, dict):
                raise ConfigValidationError(
                    f"{where}.labels[{i}]: a {scheme_type} scheme takes labels as plain "
                    f"strings, not {{name: ...}} entries (got {sorted(entry)}). Write "
                    f"'{entry.get('name', '...')}' instead.")
        return
    extra = LABEL_FIELDS.get(scheme_type)
    if extra is None:
        return
    accepted = LABEL_BASE_FIELDS | extra
    for i, entry in enumerate(labels):
        if not isinstance(entry, dict):
            continue
        for key in sorted(k for k in entry if k not in accepted):
            full_key = f"{where}.labels[{i}].{key}"
            if key == "key_binding" and "key_value" in accepted:
                matches = ["key_value"]
            else:
                matches = difflib.get_close_matches(str(key), accepted, n=3, cutoff=0.6)
            if matches:
                logger.warning(
                    "Unrecognized config key '%s' (labels on %s schemes do not read "
                    "it). Did you mean: %s?",
                    full_key, scheme_type, ", ".join(f"'{m}'" for m in matches))
            else:
                logger.warning(
                    "Unrecognized config key '%s'. Labels on %s schemes do not read "
                    "it, so it will be ignored; they read %s.",
                    full_key, scheme_type, ", ".join(sorted(accepted)))


def validate_live_ingestion_assignment_compat(config_data: Dict[str, Any]) -> None:
    """
    Hard-fail when live ingestion meets the BATCH assignment strategy.

    BATCH only ever assigns items belonging to a pre-declared annotator/item
    cohort (``_batch_candidate_ids_for_user``). An item ingested at runtime
    belongs to no cohort, so it lands in the pool, appears in admin views and
    exports, and is never offered to a single annotator. Stored but
    unannotatable is the worst kind of failure: it looks like it worked.

    This is an error rather than a warning on purpose -- the closely related
    F-037 bug shipped precisely because the signal was a log line.

    Raises:
        ConfigValidationError: If a live source is combined with BATCH
    """
    live_indices = [
        i for i, source in enumerate(config_data.get("data_sources") or [])
        if isinstance(source, dict)
        and isinstance(source.get("live_ingestion"), dict)
        and source["live_ingestion"].get("enabled")
    ]
    if not live_indices:
        return

    strategy = config_data.get("assignment_strategy")
    if isinstance(strategy, dict):
        strategy = strategy.get("name")

    if strategy and str(strategy).lower() == "batch":
        raise ConfigValidationError(
            f"assignment_strategy 'batch' is incompatible with "
            f"data_sources[{live_indices[0]}].live_ingestion: BATCH assigns only "
            f"items belonging to a configured annotator/item cohort, so "
            f"live-ingested items would be stored but never assigned to any "
            f"annotator. Use a different assignment_strategy, or disable "
            f"live_ingestion on this source."
        )


# Assignment strategies whose sampling/ordering self-selection breaks.
_CLAIM_INCOMPATIBLE_STRATEGIES = {
    "random", "diversity_clustering", "max_diversity",
    "active_learning", "llm_confidence", "least_annotated",
    "category_based", "batch", "psychometric",
    # Serves items in a confidence order the annotator did not choose, so a
    # search-and-claim flow would silently reorder the review queue.
    "model_review",
    # The engine's calibration sample is random; an annotator who picked
    # their own items would make it a sample of what people chose to label.
    "engine",
}


def _overlap_knobs(config_data: Dict[str, Any]) -> List[str]:
    """``"key: value"`` for each setting that asks for more than one
    annotator per item. ``num_annotators_per_item`` may be a dict, read
    through its ``default`` and ``overlap_sample.count``."""
    knobs = []
    for k in ("max_annotations_per_item", "num_annotators_per_item",
              "min_annotators_per_instance"):
        raw = config_data.get(k, -1)
        candidates = []
        if isinstance(raw, dict):
            if raw.get("default") is not None:
                candidates.append(raw["default"])
            overlap = raw.get("overlap_sample") or {}
            if overlap.get("count") is not None:
                candidates.append(overlap["count"])
        else:
            candidates.append(raw)
        for cand in candidates:
            try:
                if int(cand) > 1:
                    knobs.append(f"{k}: {config_data[k]}")
                    break
            except (TypeError, ValueError):
                continue
    return knobs


def validate_search_assignment_compat(config_data: Dict[str, Any]) -> None:
    """Hard-fail when ``search.annotator_claim`` is combined with a
    feature whose integrity depends on the platform — not the annotator —
    choosing the next item. Read-only admin search is unaffected.

    Solo/QDA mode is always allowed; QDA mode logs a warning when the
    config also asks for overlap, since self-selection cannot guarantee it.
    """
    search = config_data.get("search")
    corpus_map = config_data.get("corpus_map")
    if isinstance(search, dict) and search.get("annotator_claim"):
        feature = "search.annotator_claim: true"
    elif isinstance(corpus_map, dict) and corpus_map.get("enabled"):
        # The corpus map's goto assigns any document to whoever clicks it,
        # and its map shows every document: self-selection by another name.
        feature = "corpus_map.enabled: true"
    else:
        return

    # Solo mode is one coder over the whole corpus: no sampling or overlap
    # invariant to protect.
    if (config_data.get("solo_mode") or {}).get("enabled"):
        return

    # QDA mode is exempt too, but a QDA project can still have a team of
    # coders. Someone who also asked for overlap is told it will not hold,
    # rather than finding out at the IAA step.
    if (config_data.get("qda_mode") or {}).get("enabled"):
        knobs = _overlap_knobs(config_data)
        if knobs:
            logger.warning(
                "search.annotator_claim under qda_mode with %s: annotators "
                "who claim their own items decide which items get a second "
                "coder, so the requested overlap is not guaranteed.",
                ", ".join(knobs))
        return

    conflicts = []

    strat = config_data.get("assignment_strategy")
    if isinstance(strat, dict):
        strat = strat.get("name")
    if strat and str(strat).lower() in _CLAIM_INCOMPATIBLE_STRATEGIES:
        conflicts.append(
            f"assignment_strategy: {strat} (self-selection breaks "
            f"sampling/ordering)")

    for knob in _overlap_knobs(config_data):
        conflicts.append(
            f"{knob} (inter-annotator overlap cannot be guaranteed under "
            f"self-selection)")

    if (config_data.get("attention_checks") or {}).get("enabled"):
        conflicts.append("attention_checks.enabled (annotators could "
                          "locate/avoid QC items)")
    if (config_data.get("gold_standards") or {}).get("enabled"):
        conflicts.append("gold_standards.enabled (annotators could "
                         "locate/avoid gold items)")
    if (config_data.get("icl_labeling") or {}).get("enabled"):
        conflicts.append("icl_labeling.enabled (blind LLM-verification "
                         "tasks must not be findable)")
    if (config_data.get("adjudication") or {}).get("enabled"):
        conflicts.append("adjudication.enabled (the adjudication queue "
                         "is curated)")

    # Shared with the codebook force-lock rather than reimplemented. This
    # was a second inline copy of the legacy-only test, so a study naming
    # its platform the documented way (`crowdsourcing.provider`) was
    # allowed a configuration the refusal exists to prevent -- the same
    # miss, one function away.
    if _crowd_backend(config_data):
        conflicts.append("crowdsourcing backend (HIT = the assigned "
                         "unit; self-selection breaks payment/coverage)")

    if conflicts:
        raise ConfigValidationError(
            f"{feature} is incompatible with this "
            "configuration:\n  - " + "\n  - ".join(conflicts) +
            "\n\nAnnotator search-and-claim (and the corpus map, which "
            "lets annotators pick any document) is only supported with "
            "solo_mode/qda_mode, or fixed_order assignment without "
            "overlap, quality-control injection, ICL verification, "
            "adjudication, or a crowdsourcing backend. Use read-only "
            "admin search (no annotator_claim) for those designs."
        )


_CODEBOOK_MODES = ("fixed", "extensible", "open")


#: Crowd providers whose annotators are hired by name and pre-authorized
#: individually, where an open codebook is a legitimate design -- a hired
#: expert coder doing QDA is a collaborator, not an anonymous worker on a
#: HIT. Every other provider force-locks, INCLUDING a name this version
#: does not recognize: a security control that a typo can switch off is
#: not a control, and a provider added later should arrive locked and be
#: trusted deliberately rather than by omission.
_TRUSTED_CROWD_PROVIDERS = frozenset({"expert"})


def _crowd_backend(config_data: Dict[str, Any]) -> bool:
    """Is this a deployment whose annotators are recruited, rather than
    people the researcher knows?

    Reads `crowdsourcing.provider` as well as the legacy spellings. It
    used to read only the legacy ones, so the documented way to name a
    crowd platform -- the key the codebook_mode registry entry itself
    points at -- did not engage the force-lock. Two configs naming the
    same platform, one legacy and one current, gave paid annotators
    opposite protection, and the protected one was the legacy spelling.
    """
    login_type = (config_data.get("login") or {}).get("type")
    if "mturk" in config_data or "prolific" in config_data:
        return True
    if login_type in ("mturk", "prolific"):
        return True

    crowdsourcing = config_data.get("crowdsourcing") or {}
    if "provider" in crowdsourcing:
        # PRESENCE, not truthiness. `provider:` with nothing after it is
        # `None`, and `provider: ""` is the empty string -- both falsy, so both
        # used to skip this branch entirely and resolve to `open`, letting a
        # plain annotator create codes in a shared codebook. Both mean "I was
        # naming a crowd platform and the value is missing": a half-finished
        # edit, or a template whose substitution did not happen.
        #
        # An unrecognized provider NAME already locks, deliberately -- the
        # comment on _TRUSTED_CROWD_PROVIDERS says a security control a typo
        # can switch off is not a control. An absent value is the same kind of
        # mistake and gets the same answer.
        provider = crowdsourcing.get("provider")
        if provider is None or not str(provider).strip():
            return True
        return str(provider).strip().lower() not in _TRUSTED_CROWD_PROVIDERS
    return False


def _requested_codebook_mode(config_data: Dict[str, Any]) -> Tuple[Any, str]:
    """The codebook mode the config asks for, and the key it was written as.

    ``codebook_mode`` wins, then ``codebook.mode``, then
    ``qda_mode.codebook.mode`` (read only while QDA mode is on). The QDA
    spelling is documented as equivalent to ``codebook_mode`` and was read
    by nothing but /qda/status, so a project that set it there got the
    QDA default (``open``) whatever it asked for. ``(None, "")`` when none
    is set.
    """
    raw = config_data.get("codebook_mode")
    if raw is not None:
        return raw, "codebook_mode"
    codebook = config_data.get("codebook")
    if isinstance(codebook, dict) and codebook.get("mode") is not None:
        return codebook["mode"], "codebook.mode"
    qda = config_data.get("qda_mode")
    if isinstance(qda, dict) and qda.get("enabled"):
        qda_codebook = qda.get("codebook")
        if isinstance(qda_codebook, dict) and qda_codebook.get("mode") is not None:
            return qda_codebook["mode"], "qda_mode.codebook.mode"
    return None, ""


def get_codebook_mode(config_data: Dict[str, Any]) -> str:
    """Resolve the effective codebook mode.

    Precedence: explicit ``codebook_mode`` / ``codebook.mode`` /
    ``qda_mode.codebook.mode`` if set (see ``_requested_codebook_mode``);
    else ``open`` when solo/QDA mode is enabled; else ``fixed``. A crowd
    backend force-locks ``fixed`` regardless of the request (annotators
    on a paid HIT must not reshape the shared codebook).
    """
    raw, _ = _requested_codebook_mode(config_data)

    if raw is None:
        single = (
            (config_data.get("qda_mode") or {}).get("enabled")
            or (config_data.get("solo_mode") or {}).get("enabled")
        )
        mode = "open" if single else "fixed"
    else:
        mode = str(raw).strip().lower()

    if _crowd_backend(config_data):
        return "fixed"
    return mode


def validate_codebook_config(config_data: Dict[str, Any]) -> None:
    """Reject an invalid ``codebook_mode`` value, warn when a crowd
    backend overrides a requested non-fixed mode, and warn when an open
    codebook sits behind url_direct self-registration."""
    raw, key = _requested_codebook_mode(config_data)

    if raw is not None:
        mode = str(raw).strip().lower()
        if mode not in _CODEBOOK_MODES:
            raise ConfigValidationError(
                f"{key} must be one of {', '.join(_CODEBOOK_MODES)}; "
                f"got {raw!r}."
            )
    else:
        # The mode the config would have had, computed the same way
        # `get_codebook_mode` computes it, minus the force-lock.
        single = (
            (config_data.get("qda_mode") or {}).get("enabled")
            or (config_data.get("solo_mode") or {}).get("enabled")
        )
        mode = "open" if single else "fixed"

    # The warning used to fire only for an author who wrote the mode
    # explicitly, which is backwards. Someone who wrote `codebook_mode: open`
    # and was overruled at least knows the key exists and can go looking.
    # Someone who never wrote it has nothing in their config to connect the
    # behaviour to -- and QDA is exactly the workflow where an open codebook is
    # the documented default, so it is the case where the surprise is largest.
    if mode != "fixed" and _crowd_backend(config_data):
        logging.warning(
            "codebook_mode=%s%s with a crowdsourcing backend; force-locking "
            "to 'fixed' (recruited annotators must not reshape the shared "
            "codebook).",
            mode, " requested" if raw is not None else " (the default here)")
        return

    # `login.type: url_direct` with no `crowdsourcing.provider` is NOT
    # force-locked -- a public self-registration study is a legitimate
    # design and locking it would change behaviour for people paying
    # nobody. But the registry hands this config a
    # LegacyUrlDirectProvider, i.e. Potato's own answer to "is this a
    # crowd deployment" is yes, and url_direct means any visitor with the
    # link self-registers. So an open codebook here is reachable by a
    # passer-by, which is worth one line in the log rather than silence.
    login_type = (config_data.get("login") or {}).get("type")
    has_provider = bool((config_data.get("crowdsourcing") or {}).get("provider"))
    if mode != "fixed" and login_type == "url_direct" and not has_provider:
        logging.warning(
            "codebook_mode=%s with login.type: url_direct. Anyone who has "
            "the link can self-register, so anyone who has the link can "
            "add, rename and delete codes in the shared codebook. Set "
            "codebook_mode: fixed, or name the platform with "
            "crowdsourcing.provider so the force-lock applies.", mode)


def _reject_duplicate_scheme_names(schemes: Any, path: str) -> None:
    """Refuse two annotation schemes sharing a `name`.

    Storage is keyed by scheme name and so is the rendered form: two schemes
    called `verdict` emit every one of their inputs as `name="verdict"`, which
    in HTML is one mutually exclusive radio group. The annotator answers the
    first question, answers the second, and watches the first clear itself --
    and only one answer reaches the file. Nothing said anything: the config
    validated, the boot log was quiet, and both questions rendered looking
    independent.

    Raised rather than warned. There is no configuration in which this is what
    the author meant -- the second scheme cannot store anything of its own --
    so the study is not degraded, it is broken, and it loses data while
    appearing to work.

    Duplicate LABELS inside one scheme have been caught for a long time, with a
    good message, at render time. This is the same idea one level up, where the
    consequence is worse and nothing was checking.
    """
    if not isinstance(schemes, list):
        return
    seen: Dict[str, int] = {}
    for index, scheme in enumerate(schemes):
        if not isinstance(scheme, dict):
            continue
        name = scheme.get("name")
        if not isinstance(name, str) or not name:
            continue
        if name in seen:
            raise ConfigValidationError(
                f"{path}[{index}].name '{name}' is already used by "
                f"{path}[{seen[name]}]. Two schemes with one name share a "
                f"storage key and one HTML input group, so answering the "
                f"second clears the first and only one answer is saved. "
                f"Give each scheme its own name."
            )
        seen[name] = index


def _reject_second_tracking_video_scheme(schemes: Any, path: str) -> None:
    """Refuse two video schemes in `tracking` or `combined` mode on one page.

    The object tracker is not scoped to its scheme: its keyboard handler is
    document-wide, so `t` creates a track in every tracker on the page, and
    its propagation status is looked up the same way. With tracks now saved,
    the second scheme would store tracks the annotator never meant to draw.
    One tracking scheme per page, with several labels, covers the same need.
    """
    if not isinstance(schemes, list):
        return
    first = None
    for index, scheme in enumerate(schemes):
        if (isinstance(scheme, dict) and scheme.get("annotation_type") == "video_annotation"
                and scheme.get("mode") in ("tracking", "combined")):
            if first is not None:
                raise ConfigValidationError(
                    f"{path}[{index}] is a second video_annotation scheme in "
                    f"tracking or combined mode (the first is {path}[{first}]). "
                    f"The object tracker's keyboard shortcuts act on the whole "
                    f"page, so two trackers would both receive every track you "
                    f"create. Use one tracking scheme with several labels, or "
                    f"put the second one in its own phase.")
            first = index


def validate_annotation_schemes(config_data: Dict[str, Any]) -> None:
    """
    Validate annotation schemes configuration.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If annotation schemes are invalid
    """
    has_top_level = 'annotation_schemes' in config_data
    has_phases = 'phases' in config_data and config_data['phases']

    # Check for conflicting annotation_schemes locations
    if has_top_level and has_phases:
        # Check if any phase also has annotation_schemes
        phases = config_data['phases']
        phases_with_schemes = []
        if isinstance(phases, list):
            phases_with_schemes = [
                phase.get('name', f'phase[{i}]')
                for i, phase in enumerate(phases)
                if 'annotation_schemes' in phase
            ]
        elif isinstance(phases, dict):
            phases_with_schemes = [
                name for name, phase in phases.items()
                if name != 'order' and isinstance(phase, dict) and 'annotation_schemes' in phase
            ]

        if phases_with_schemes:
            raise ConfigValidationError(
                f"Configuration has both top-level 'annotation_schemes' and phase-level "
                f"'annotation_schemes' in: {', '.join(phases_with_schemes)}. "
                f"Use only one location to avoid confusion."
            )

    # Check for annotation schemes in different formats
    if has_top_level:
        schemes = config_data['annotation_schemes']
        if not isinstance(schemes, list):
            raise ConfigValidationError("annotation_schemes must be a list")
        if not schemes:
            raise ConfigValidationError("annotation_schemes cannot be empty")

        _reject_duplicate_scheme_names(schemes, "annotation_schemes")
        _reject_second_tracking_video_scheme(schemes, "annotation_schemes")
        for i, scheme in enumerate(schemes):
            validate_single_annotation_scheme(scheme, f"annotation_schemes[{i}]")
        _reject_shown_answer_fields(config_data, schemes)
        # Survey phases beside the top-level schemes (the usual layout): their
        # instruments and instrument_language are checked here too. Only the
        # branch below used to check them, so `potato validate` passed a
        # config that `potato start` then refused.
        phases = config_data.get('phases')
        if isinstance(phases, list):
            entries = [(p.get('name', f'phase[{i}]'), p) for i, p in enumerate(phases) if isinstance(p, dict)]
        elif isinstance(phases, dict):
            entries = [(k, v) for k, v in phases.items()
                       if k not in ('order', 'counterbalance') and isinstance(v, dict)]
        else:
            entries = []
        for phase_name, phase in entries:
            _validate_phase_instruments(phase, phase_name)

    elif 'phases' in config_data and config_data['phases']:
        phases = config_data['phases']
        if isinstance(phases, list):
            for i, phase in enumerate(phases):
                phase_id = phase.get('name', f'phase[{i}]')
                # Phases can have annotation_schemes, file, type, instrument, or instruments
                if 'annotation_schemes' in phase:
                    schemes = phase['annotation_schemes']
                    if not isinstance(schemes, list):
                        raise ConfigValidationError(f"Phase {phase_id} annotation_schemes must be a list")
                    if not schemes:
                        raise ConfigValidationError(f"Phase {phase_id} annotation_schemes cannot be empty")

                    _reject_duplicate_scheme_names(
                        schemes, f"phases[{i}].annotation_schemes")
                    _reject_second_tracking_video_scheme(schemes, f"phases[{i}].annotation_schemes")
                    for j, scheme in enumerate(schemes):
                        validate_single_annotation_scheme(scheme, f"phases[{i}].annotation_schemes[{j}]")
                elif 'file' in phase or 'type' in phase or 'instrument' in phase or 'instruments' in phase:
                    # Legacy format or instrument-based - validated at runtime
                    _validate_phase_instruments(phase, phase_id)
                else:
                    raise ConfigValidationError(
                        f"Phase {phase_id} requires 'annotation_schemes', 'file', 'type', "
                        f"'instrument', or 'instruments'"
                    )
        else:
            # Dictionary format
            for phase_name, phase in phases.items():
                if phase_name in ('order', 'counterbalance'):
                    continue
                # Phases can have annotation_schemes, file, type, instrument, or instruments
                if 'annotation_schemes' in phase:
                    schemes = phase['annotation_schemes']
                    if not isinstance(schemes, list):
                        raise ConfigValidationError(f"Phase {phase_name} annotation_schemes must be a list")
                    if not schemes:
                        raise ConfigValidationError(f"Phase {phase_name} annotation_schemes cannot be empty")

                    _reject_duplicate_scheme_names(
                        schemes, f"phases.{phase_name}.annotation_schemes")
                    _reject_second_tracking_video_scheme(schemes, f"phases.{phase_name}.annotation_schemes")
                    for j, scheme in enumerate(schemes):
                        validate_single_annotation_scheme(scheme, f"phases.{phase_name}.annotation_schemes[{j}]")
                elif 'file' in phase or 'type' in phase or 'instrument' in phase or 'instruments' in phase:
                    # Legacy format or instrument-based - validated at runtime
                    _validate_phase_instruments(phase, phase_name)
                else:
                    raise ConfigValidationError(
                        f"Phase {phase_name} requires 'annotation_schemes', 'file', 'type', "
                        f"'instrument', or 'instruments'"
                    )
    else:
        raise ConfigValidationError("Config must have either 'annotation_schemes' (top-level) or 'phases' with annotation_schemes")

    # Validate keyword_highlight is not enabled for image-based tasks
    _validate_keyword_highlight_for_images(config_data)

    # prior_answers: shape only; the names are checked at boot (phase files).
    from potato.server_utils.prior_answers import validate_prior_answers_block
    validate_prior_answers_block(config_data)

    # Validate display_logic cross-references (schema references and circular dependencies)
    all_schemes = _collect_all_annotation_schemes(config_data)
    if all_schemes:
        validate_display_logic_references(all_schemes)
        _validate_turn_level_bindings(config_data, all_schemes)
        _validate_session_level_schemes(config_data, all_schemes)
        _validate_rooms_block(config_data)
        _validate_collab_block(config_data)
        _validate_pocket_block(config_data)


def _validate_collab_block(config_data: Dict[str, Any]) -> None:
    """The ``collab`` block: modes, transport, and each configured team."""
    from potato.collab.config import validate_collab_block
    try:
        validate_collab_block(config_data)
    except ValueError as exc:
        raise ConfigValidationError(str(exc)) from exc


def _validate_pocket_block(config_data: Dict[str, Any]) -> None:
    """Cross-check `pocket` against the schemes it would have to render.

    A scheme pocket cannot show turns the whole phone surface off: /pocket
    explains itself instead of degrading, which is the right behaviour, but it
    only says so in the boot log and on a phone. The config validated clean and
    the author found out from a device.
    """
    pocket = config_data.get('pocket') or {}
    if not isinstance(pocket, dict) or not pocket.get('enabled'):
        return

    # The capability rule pocket itself applies, imported rather than restated.
    from potato.pocket.config import pocket_capability

    capable, incompatible = pocket_capability(config_data)
    if not capable:
        logger.warning(
            "pocket.enabled is true but %s cannot be shown on a phone, so "
            "/pocket will explain rather than degrade and nobody will annotate "
            "on a device. Remove the scheme, or set pocket.enabled: false.",
            ", ".join(repr(n) for n in incompatible),
        )
        return

    # Quality control now reaches the phone, and the batch is capped so the
    # configured frequency holds there. Say so, because it costs offline depth
    # and the author chose `batch_size` for a reason.
    qc_frequencies = [
        (name, (config_data.get(name) or {}).get('frequency'))
        for name in ('attention_checks', 'gold_standards')
        if isinstance(config_data.get(name), dict)
        and config_data[name].get('enabled')
        and (config_data[name] or {}).get('frequency')
    ]
    batch_size = pocket.get('batch_size', 25)
    tightest = min((f for _n, f in qc_frequencies), default=None)
    try:
        binds = tightest is not None and int(tightest) < int(batch_size)
    except (TypeError, ValueError):
        binds = False
    if binds:
        logger.warning(
            "pocket.batch_size is %s but %s, so /pocket will serve at most %s "
            "item(s) per request to keep that frequency on the phone. Offline "
            "runs will be shorter than batch_size suggests.",
            batch_size,
            " and ".join(f"{n}.frequency is {f}" for n, f in qc_frequencies),
            tightest,
        )


def _validate_rooms_block(config_data: Dict[str, Any]) -> None:
    """Cross-check the rooms block against the schemes it needs.

    ``rooms.enabled: true`` with nothing to vote on parses to
    ``enabled = False`` and warns at boot, on the rooms logger -- which
    ``potato validate`` does not listen to. So a config that turns rooms on and
    then 404s at /rooms validated clean, and the author's next move was to hunt
    for a typo that was not there.
    """
    rooms = config_data.get('rooms') or {}
    if not isinstance(rooms, dict) or not rooms.get('enabled'):
        return

    # Top-level schemes only, because that is the list rooms itself reads.
    # A scheme declared under `phases` is invisible to rooms, so counting it
    # here would suppress the warning for exactly the config that breaks.
    top_level = [s for s in (config_data.get('annotation_schemes') or [])
                 if isinstance(s, dict)]
    named = rooms.get('schema')
    scheme_names = [s.get('name') for s in top_level]
    if named:
        if named not in scheme_names:
            logger.warning(
                "rooms.schema is '%s' but no annotation scheme has that name — "
                "rooms will refuse to open. Schemes here: %s.",
                named, scheme_names or 'none',
            )
            return
        # The same test room creation applies. A `text` or geometry scheme
        # validated clean here and then every room creation returned 400.
        from potato.rooms.routes import _scheme_labels, votable_schema_error
        blocked = votable_schema_error(config_data, named)
        if blocked:
            raise ConfigValidationError(f"rooms.schema: {blocked}")
        if not _scheme_labels(config_data, named):
            raise ConfigValidationError(
                f"rooms.schema: scheme '{named}' has no labels, so a room has "
                "nothing to vote on.")
        return

    # The autopick rooms itself runs. Imported rather than restated so the two
    # cannot drift into disagreeing about which config is valid.
    from potato.rooms.config import _autopick_schema
    if not _autopick_schema(config_data):
        logger.warning(
            "rooms.enabled is true but no radio or likert annotation scheme "
            "was found and rooms.schema is not set — rooms will be disabled "
            "and /rooms will return 404. Set rooms.schema to the scheme "
            "members should vote on."
        )


def _validate_session_level_schemes(config_data: Dict[str, Any], schemes: List[Dict[str, Any]]) -> None:
    """Cross-check session-level schemes against the sessions block.

    session_level schemes never render on the per-instance form, so a
    config that declares them without enabling sessions would silently
    lose those questions — warn loudly.
    """
    session_schemes = [s for s in schemes
                       if isinstance(s, dict) and s.get('session_level')]
    sessions_on = bool((config_data.get('sessions') or {}).get('enabled'))
    if session_schemes and not sessions_on:
        logger.warning(
            "Schemes %s are session_level but 'sessions.enabled' is not set — "
            "they will not be scoreable anywhere. Add a top-level "
            "sessions: {enabled: true} block.",
            [s.get('name') for s in session_schemes],
        )
    if sessions_on and not session_schemes:
        logger.warning(
            "sessions.enabled is true but no annotation scheme sets "
            "session_level: true — the /sessions page will have no questions."
        )


def _validate_turn_level_bindings(config_data: Dict[str, Any], schemes: List[Dict[str, Any]]) -> None:
    """Cross-check turn-level schemes against instance_display fields.

    Hard error when ``turn_binding.field`` references a field key that does
    not exist; warning when turn slots land on a span_target field (slot
    widget text changes the container textContent, misaligning span offsets —
    same caveat as dialogue per_turn_ratings).
    """
    turn_schemes = [s for s in schemes if isinstance(s, dict) and s.get('turn_level')]
    if not turn_schemes:
        return

    fields = (config_data.get('instance_display') or {}).get('fields') or []
    field_keys = {f.get('key') for f in fields if isinstance(f, dict)}
    span_target_keys = {
        f.get('key') for f in fields
        if isinstance(f, dict) and f.get('span_target')
    }

    for scheme in turn_schemes:
        binding = scheme.get('turn_binding') or {}
        bound_field = binding.get('field')
        if bound_field is not None and field_keys and bound_field not in field_keys:
            raise ConfigValidationError(
                f"annotation scheme '{scheme.get('name')}': turn_binding.field "
                f"'{bound_field}' does not match any instance_display field. "
                f"Available fields: {sorted(k for k in field_keys if k)}"
            )
        # Turn-level widgets and span targets on the same field are supported and
        # tested: the widgets render inside `.turn-anno-slot`, which
        # shouldSkipForOffsets() in static/span-core.js excludes from the offset
        # basis, and reconstruct_dialogue_dom_text() omits it correspondingly on
        # the server. tests/unit/test_dialogue_span_contract.py pins that down.
        # A warning used to be emitted here claiming the offsets would misalign;
        # it was wrong, and it steered people away from a combination — rate each
        # comment AND highlight text in it — that is one of the main reasons to
        # annotate a conversation at all.


def _collect_all_annotation_schemes(config_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Collect all annotation schemes from config, whether top-level or in phases.

    Args:
        config_data: The configuration data

    Returns:
        List of all annotation scheme dictionaries
    """
    schemes = []

    # Called from normalization, which runs BEFORE validation, so every
    # container here may still be whatever the author typed. `annotation_schemes:`
    # with nothing under it is a half-finished edit, not something to crash on.
    def add(value):
        if isinstance(value, list):
            schemes.extend(value)

    if not isinstance(config_data, dict):
        return schemes

    if 'annotation_schemes' in config_data:
        add(config_data['annotation_schemes'])
    elif 'phases' in config_data:
        phases = config_data['phases']
        if isinstance(phases, list):
            for phase in phases:
                if isinstance(phase, dict):
                    add(phase.get('annotation_schemes'))
        elif isinstance(phases, dict):
            for phase_name, phase in phases.items():
                if phase_name != 'order' and isinstance(phase, dict):
                    add(phase.get('annotation_schemes'))

    return schemes


def _validate_keyword_highlight_for_images(config_data: Dict[str, Any]) -> None:
    """
    Validate that keyword_highlight is not enabled for image-based tasks.

    Keyword highlighting highlights text in the instance content, which doesn't
    make sense for images. This validation catches configuration errors early.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If keyword_highlight is enabled for an image task
    """
    # Check if the text_key suggests this is an image-based task
    text_key = config_data.get('item_properties', {}).get('text_key', 'text')
    image_indicators = ['image', 'img', 'photo', 'picture', 'url']
    is_likely_image_task = any(indicator in text_key.lower() for indicator in image_indicators)

    if not is_likely_image_task:
        return  # Not an image task, no need to check

    # Get all annotation schemes
    schemes = []
    if 'annotation_schemes' in config_data:
        schemes = config_data['annotation_schemes']
    elif 'phases' in config_data:
        phases = config_data['phases']
        if isinstance(phases, list):
            for phase in phases:
                schemes.extend(phase.get('annotation_schemes', []))
        elif isinstance(phases, dict):
            for phase_name, phase in phases.items():
                if phase_name != 'order' and isinstance(phase, dict):
                    schemes.extend(phase.get('annotation_schemes', []))

    # Check each scheme for keyword_highlight
    for i, scheme in enumerate(schemes):
        if not isinstance(scheme, dict):
            continue
        ai_support = scheme.get('ai_support', {})
        if not isinstance(ai_support, dict):
            continue
        features = ai_support.get('features', {})
        if not isinstance(features, dict):
            continue

        keyword_highlight = features.get('keyword_highlight', False)
        if keyword_highlight:
            scheme_name = scheme.get('name', f'scheme[{i}]')
            raise ConfigValidationError(
                f"annotation_schemes.{scheme_name}.ai_support.features.keyword_highlight is enabled, "
                f"but item_properties.text_key='{text_key}' suggests this is an image-based task. "
                f"Keyword highlighting only works with text content, not images. "
                f"Set keyword_highlight: false or remove it from the ai_support features."
            )


def _validate_event_annotation_labels(config_data: Dict[str, Any]) -> None:
    """Check an `event_annotation`'s labels against the span schema it names.

    `trigger_labels` and each argument's `entity_types` have to name labels that
    exist in the schema named by `span_schema` -- that is how the widget decides
    which span can be a trigger and which can fill a role. With a mismatch the
    flow simply cannot start: the annotator marks a span, clicks a role, and
    nothing happens, with Create Event staying disabled and no message saying
    why. Validation was quiet about it, including under --strict.

    Only names that are certainly wrong are rejected. A `span_schema` naming a
    scheme that is not in this config is left alone rather than guessed at.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If a label cannot exist in the named span schema
    """
    schemes = config_data.get('annotation_schemes', [])
    if not isinstance(schemes, list):
        return

    by_name = {
        s['name']: s for s in schemes
        if isinstance(s, dict) and isinstance(s.get('name'), str)
    }

    def labels_of(scheme):
        """The label names a span scheme offers, or None if it does not say."""
        labels = scheme.get('labels')
        if not isinstance(labels, list):
            return None
        names = set()
        for label in labels:
            if isinstance(label, str):
                names.add(label)
            elif isinstance(label, dict) and isinstance(label.get('name'), str):
                names.add(label['name'])
        return names or None

    for scheme in schemes:
        if not isinstance(scheme, dict) or scheme.get('annotation_type') != 'event_annotation':
            continue

        span_schema_name = scheme.get('span_schema')
        if not span_schema_name:
            continue
        span_scheme = by_name.get(span_schema_name)
        if span_scheme is None:
            raise ConfigValidationError(
                f"event_annotation scheme '{scheme.get('name', '<unnamed>')}' names "
                f"span_schema: {span_schema_name}, but no annotation scheme in this "
                f"config is called that. Its triggers and arguments are matched "
                f"against that schema's labels, so nothing can be annotated. "
                f"Schemes available: {', '.join(sorted(by_name)) or '(none)'}."
            )

        available = labels_of(span_scheme)
        if available is None:
            continue  # the span scheme builds its labels some other way

        for event_type in scheme.get('event_types') or []:
            if not isinstance(event_type, dict):
                continue
            type_name = event_type.get('type', '<unnamed>')

            unknown = [
                label for label in (event_type.get('trigger_labels') or [])
                if isinstance(label, str) and label not in available
            ]
            if unknown:
                raise ConfigValidationError(
                    f"event_annotation scheme '{scheme.get('name', '<unnamed>')}', "
                    f"event type '{type_name}': trigger_labels names "
                    f"{unknown!r}, which the span schema '{span_schema_name}' does "
                    f"not offer. No span could ever be a trigger for this event "
                    f"type. Its labels are: {', '.join(sorted(available))}."
                )

            for argument in event_type.get('arguments') or []:
                if not isinstance(argument, dict):
                    continue
                if 'multiple' in argument and not isinstance(argument['multiple'], bool):
                    raise ConfigValidationError(
                        f"event_annotation scheme '{scheme.get('name', '<unnamed>')}', "
                        f"event type '{type_name}', argument "
                        f"'{argument.get('role', '<unnamed>')}': multiple must be true or false")
                unknown = [
                    label for label in (argument.get('entity_types') or [])
                    if isinstance(label, str) and label not in available
                ]
                if unknown:
                    raise ConfigValidationError(
                        f"event_annotation scheme '{scheme.get('name', '<unnamed>')}', "
                        f"event type '{type_name}', argument "
                        f"'{argument.get('role', '<unnamed>')}': entity_types names "
                        f"{unknown!r}, which the span schema '{span_schema_name}' "
                        f"does not offer, so no span could ever fill this role. "
                        f"Its labels are: {', '.join(sorted(available))}."
                    )


def _validate_span_link_layers(config_data: Dict[str, Any]) -> None:
    """``span_schemas`` on a span_link names more span schemes its links may
    join; each must be a span scheme in this config."""
    schemes = [s for s in (config_data.get('annotation_schemes') or []) if isinstance(s, dict)]
    span_names = {s.get('name') for s in schemes if s.get('annotation_type') == 'span'}
    for scheme in schemes:
        if scheme.get('annotation_type') != 'span_link' or 'span_schemas' not in scheme:
            continue
        extra = scheme.get('span_schemas')
        name = scheme.get('name', '<unnamed>')
        if not isinstance(extra, list) or not all(isinstance(n, str) for n in extra):
            raise ConfigValidationError(
                f"span_link scheme '{name}': span_schemas must be a list of span "
                f"scheme names")
        if not extra:
            raise ConfigValidationError(
                f"span_link scheme '{name}': span_schemas is empty. List the span "
                f"schemes these links may also join, or leave the key out.")
        types = {s.get('name'): s.get('annotation_type') for s in schemes}
        listing = ', '.join(sorted(n for n in span_names if n)) or '(none)'
        not_span = [n for n in extra if n in types and n not in span_names]
        if not_span:
            raise ConfigValidationError(
                f"span_link scheme '{name}': span_schemas names "
                + ", ".join(f"'{n}' (a {types[n]} scheme)" for n in not_span)
                + f"; links join spans, so each must be a span scheme. Span schemes: "
                f"{listing}.")
        unknown = [n for n in extra if n not in types]
        if unknown:
            raise ConfigValidationError(
                f"span_link scheme '{name}': span_schemas names {unknown!r}, which "
                f"are not schemes in this config. Span schemes: {listing}.")


def _validate_answer_locks_without_collab(config_data: Dict[str, Any]) -> None:
    """lock_after_answer locks one annotator's answer. A collaborative
    session writes a shared team answer through its own merge
    (potato/collab), which a lock does not cover, so the two are refused
    together."""
    collab = config_data.get('collab')
    if not (isinstance(collab, dict) and collab.get('enabled')):
        return
    locked = [s.get('name') for s in config_data.get('annotation_schemes') or []
              if isinstance(s, dict) and s.get('lock_after_answer') is True]
    if locked:
        raise ConfigValidationError(
            f"lock_after_answer (on {', '.join(map(str, locked))}) cannot be used with "
            f"collab.enabled: a collaborative session's shared answer is not locked")


def _validate_bws_scheme_has_config(config_data: Dict[str, Any]) -> None:
    """
    Require the dataset-level tuple generator whenever a `bws` scheme is present.

    Unlike `pairwise`, which reads its candidates off the item via `items_key`,
    `bws` gets its tuples from a top-level `bws_config` (or `ibws_config`) block.
    Without one the scheme still rendered: two questions and a full set of A/B/C/D
    buttons over an empty `div.bws-items-display`, so the annotator was asked to
    choose between blanks. Nothing said the config was incomplete -- validation
    passed, the server booted without a warning, and the scheme's own required
    fields are just name and description.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If a bws scheme has no tuple source
    """
    schemes = config_data.get('annotation_schemes', [])
    if not isinstance(schemes, list):
        return

    bws_schemes = [s for s in schemes
                   if isinstance(s, dict) and s.get('annotation_type') == 'bws']
    bws_names = [s.get('name', '<unnamed>') for s in bws_schemes]
    if not bws_names:
        return

    # A scheme with options_field reads its options off each item. It cannot
    # share the page with the tuple generator, which replaces the items.
    own = [s for s in bws_schemes if s.get('options_field')]
    if own:
        if 'bws_config' in config_data or 'ibws_config' in config_data:
            raise ConfigValidationError(
                f"annotation scheme '{own[0].get('name')}' reads its options from "
                f"options_field, but the config also has bws_config/ibws_config, "
                f"which replaces the items with generated tuples. Use one or the other.")
        if len(bws_schemes) > 1:
            raise ConfigValidationError(
                "a config with a bws scheme that sets options_field can have only "
                "that one bws scheme")
        return

    if 'bws_config' in config_data or 'ibws_config' in config_data:
        return

    raise ConfigValidationError(
        f"annotation scheme '{bws_names[0]}' has annotation_type: bws, but the "
        "config has no top-level 'bws_config' (or 'ibws_config') block. A bws "
        "scheme reads its tuples from that block, or from each item when it "
        "sets options_field; without either it renders its buttons over an "
        "empty item list. Add, for example:\n\n"
        "  bws_config:\n"
        "    tuple_size: 4\n"
        "    num_tuples: 100"
    )


def _validate_multi_document_event_has_template(config_data: Dict[str, Any]) -> None:
    """
    Require the top-level ``event_template`` block for multi_document_event.

    The scheme's own ``slots:`` list is not enough. The whole widget is driven
    by the Event Registry at ``/corpus/api/*``, and that blueprint is only
    registered when ``event_template.enabled`` (or ``corpus_map.enabled``) is
    true. Without it the page rendered "No events yet. Create one to begin.",
    "+ New event" did nothing forever, and the only symptom was three 404s in
    the browser console -- validation passed, the boot log said nothing, and
    the annotator was told nothing.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If a multi_document_event scheme has no registry
    """
    schemes = config_data.get('annotation_schemes', [])
    if not isinstance(schemes, list):
        return

    names = [
        s.get('name', '<unnamed>') for s in schemes
        if isinstance(s, dict) and s.get('annotation_type') == 'multi_document_event'
    ]
    if not names:
        return

    def _enabled(block_name):
        block = config_data.get(block_name)
        return isinstance(block, dict) and bool(block.get('enabled', False))

    if _enabled('event_template') or _enabled('corpus_map'):
        return

    raise ConfigValidationError(
        f"annotation scheme '{names[0]}' has annotation_type: "
        "multi_document_event, but the config has no top-level "
        "'event_template' block with 'enabled: true'. That block is what "
        "registers the cross-document event registry the widget talks to; "
        "without it every /corpus/api/* call 404s and '+ New event' does "
        "nothing. A scheme-level 'slots:' list does not replace it. Add:\n\n"
        "  event_template:\n"
        "    enabled: true\n"
        "    name: service_outage\n"
        "    allow_annotator_create: true\n"
        "    slots:\n"
        "      - name: location\n"
        "        description: Where it happened"
    )


def _validate_canvas_companion_schemes(config_data: Dict[str, Any]) -> None:
    """
    Require an ``image_annotation`` scheme beside the two that draw on it.

    ``region_caption`` and ``grounding_eval`` own the language half of their
    task -- the caption, the phrase-to-region binding -- and borrow the canvas
    from an ``image_annotation`` scheme in the same config. Alone they render
    fully and are unusable: region_caption shows "Draw a region on the image"
    over a list that can never fill, and grounding_eval offers "Not present in
    the image" as the only reachable answer for every expression, so the study
    stores a grounding set whose every verdict is absent.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If such a scheme has no canvas to draw on
    """
    schemes = config_data.get('annotation_schemes', [])
    if not isinstance(schemes, list):
        return

    needy = [
        s for s in schemes
        if isinstance(s, dict)
        and s.get('annotation_type') in ('region_caption', 'grounding_eval')
    ]
    if not needy:
        return

    if any(isinstance(s, dict) and s.get('annotation_type') == 'image_annotation'
           for s in schemes):
        return

    scheme = needy[0]
    kind = scheme.get('annotation_type')
    what = ('regions to caption' if kind == 'region_caption'
            else 'regions to bind expressions to')
    raise ConfigValidationError(
        f"annotation scheme '{scheme.get('name', '<unnamed>')}' has "
        f"annotation_type: {kind}, but the config declares no "
        "'image_annotation' scheme. This scheme does not draw its own canvas "
        f"-- it reads the {what} off an image_annotation scheme beside it, and "
        "an 'image' display field is not a canvas. Alone it renders and then "
        "collects nothing that could ever be drawn. Add, for example:\n\n"
        "  - annotation_type: image_annotation\n"
        "    name: regions\n"
        "    description: Draw the regions\n"
        "    tools: [bbox]\n"
        "    labels: [referent]"
    )


def _validate_bws_config(config_data: Dict[str, Any]) -> None:
    """
    Validate Best-Worst Scaling configuration.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the BWS config is invalid
    """
    bws = config_data['bws_config']
    if not isinstance(bws, dict):
        raise ConfigValidationError("bws_config must be a dictionary")

    if 'tuple_size' in bws:
        if not isinstance(bws['tuple_size'], int) or bws['tuple_size'] < 2:
            raise ConfigValidationError("bws_config.tuple_size must be an integer >= 2")

    if 'seed' in bws:
        if not isinstance(bws['seed'], int):
            raise ConfigValidationError("bws_config.seed must be an integer")

    if 'num_tuples' in bws and bws['num_tuples'] is not None:
        if not isinstance(bws['num_tuples'], int) or bws['num_tuples'] < 1:
            raise ConfigValidationError("bws_config.num_tuples must be a positive integer or null")

    if 'min_item_appearances' in bws and bws['min_item_appearances'] is not None:
        if not isinstance(bws['min_item_appearances'], int) or bws['min_item_appearances'] < 1:
            raise ConfigValidationError("bws_config.min_item_appearances must be a positive integer or null")

    # Validate scoring config if present
    scoring = bws.get('scoring', {})
    if scoring:
        if not isinstance(scoring, dict):
            raise ConfigValidationError("bws_config.scoring must be a dictionary")
        valid_methods = ['counting', 'bradley_terry', 'plackett_luce']
        method = scoring.get('method', 'counting')
        if method not in valid_methods:
            raise ConfigValidationError(f"bws_config.scoring.method must be one of: {valid_methods}")


def _validate_ibws_config(config_data: Dict[str, Any]) -> None:
    """
    Validate Iterative Best-Worst Scaling configuration.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the IBWS config is invalid
    """
    # Mutual exclusivity with bws_config
    if 'bws_config' in config_data:
        raise ConfigValidationError(
            "ibws_config and bws_config are mutually exclusive. "
            "Use ibws_config for iterative BWS or bws_config for standard BWS."
        )

    ibws = config_data['ibws_config']
    if not isinstance(ibws, dict):
        raise ConfigValidationError("ibws_config must be a dictionary")

    # Require at least one BWS annotation scheme
    schemes = config_data.get('annotation_schemes', [])
    has_bws_scheme = any(s.get('annotation_type') == 'bws' for s in schemes)
    if not has_bws_scheme:
        raise ConfigValidationError(
            "ibws_config requires at least one annotation scheme with annotation_type: bws"
        )

    # tuple_size
    if 'tuple_size' in ibws:
        if not isinstance(ibws['tuple_size'], int) or ibws['tuple_size'] < 2:
            raise ConfigValidationError("ibws_config.tuple_size must be an integer >= 2")

    # max_rounds
    if 'max_rounds' in ibws and ibws['max_rounds'] is not None:
        if not isinstance(ibws['max_rounds'], int) or ibws['max_rounds'] < 1:
            raise ConfigValidationError("ibws_config.max_rounds must be a positive integer or null")

    # seed
    if 'seed' in ibws:
        if not isinstance(ibws['seed'], int):
            raise ConfigValidationError("ibws_config.seed must be an integer")

    # scoring_method
    valid_methods = ['counting', 'bradley_terry', 'plackett_luce']
    if 'scoring_method' in ibws:
        if ibws['scoring_method'] not in valid_methods:
            raise ConfigValidationError(
                f"ibws_config.scoring_method must be one of: {valid_methods}"
            )

    # tuples_per_item_per_round
    if 'tuples_per_item_per_round' in ibws:
        val = ibws['tuples_per_item_per_round']
        if not isinstance(val, int) or val < 1:
            raise ConfigValidationError(
                "ibws_config.tuples_per_item_per_round must be a positive integer"
            )


def _validate_mace_config(config_data: Dict[str, Any]) -> None:
    """
    Validate MACE competence estimation configuration.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the MACE config is invalid
    """
    mace = config_data.get('mace', {})
    if not isinstance(mace, dict):
        raise ConfigValidationError("mace must be a dictionary")

    if not mace.get('enabled', False):
        return  # Not enabled, skip validation

    # Validate numeric parameters
    min_annots = mace.get('min_annotations_per_item', 3)
    if not isinstance(min_annots, int) or min_annots < 2:
        raise ConfigValidationError(
            "mace.min_annotations_per_item must be an integer >= 2"
        )

    trigger_n = mace.get('trigger_every_n', 10)
    if not isinstance(trigger_n, int) or trigger_n < 1:
        raise ConfigValidationError(
            "mace.trigger_every_n must be an integer >= 1"
        )

    num_restarts = mace.get('num_restarts', 10)
    if not isinstance(num_restarts, int) or num_restarts < 1:
        raise ConfigValidationError(
            "mace.num_restarts must be an integer >= 1"
        )

    # Warn if no categorical schemas are defined
    categorical_types = {'radio', 'likert', 'select', 'multiselect'}
    schemes = config_data.get('annotation_schemes', [])
    has_categorical = any(
        s.get('annotation_type', '') in categorical_types
        for s in schemes if isinstance(s, dict)
    )
    if not has_categorical:
        logger.warning(
            "MACE is enabled but no categorical annotation schemes "
            "(radio, likert, select, multiselect) are defined. "
            "MACE will have no data to process."
        )


def _validate_instrument_questions(inst_id: str, phase_name: str,
                                   language: Optional[str] = None) -> None:
    """Check that every question in a bundled instrument uses a registered type.

    The name check above only proves the instrument file exists. Its questions
    are resolved at boot, so an unregistered `annotation_type` inside one used
    to surface as a dropped phase at runtime with a clean `validate` run --
    the eight demographics instruments all shipped `textbox`, which is not a
    registered type (the free-text type is `text`).
    """
    try:
        from potato.survey_instruments import get_instrument_questions
        from potato.server_utils.schemas.registry import schema_registry
    except ImportError:
        return

    try:
        questions = get_instrument_questions(inst_id, language)
    except Exception:
        # Name validity is the caller's job; an unreadable file is reported
        # by the loader at boot.
        return

    supported = set(schema_registry.get_supported_types())
    for question in questions:
        if not isinstance(question, dict):
            continue
        ann_type = question.get("annotation_type")
        if ann_type is not None and ann_type not in supported:
            raise ConfigValidationError(
                f"Phase {phase_name}: instrument '{inst_id}' question "
                f"'{question.get('name', '?')}' has unsupported annotation_type "
                f"'{ann_type}'. Supported types: {', '.join(sorted(supported))}"
            )


def _validate_phase_instruments(phase: Dict[str, Any], phase_name: str) -> None:
    """
    Validate instrument references in a phase configuration.

    Args:
        phase: The phase configuration
        phase_name: Name of the phase for error messages

    Raises:
        ConfigValidationError: If instrument references are invalid
    """
    # Normalize `instrument` (a string) and `instruments` (a list) into one
    # list of ids so both go through the same name and question checks.
    inst_ids: List[str] = []

    if 'instrument' in phase:
        inst_id = phase['instrument']
        if not isinstance(inst_id, str):
            raise ConfigValidationError(
                f"Phase {phase_name}: 'instrument' must be a string"
            )
        inst_ids.append(inst_id)

    if 'instruments' in phase:
        inst_list = phase['instruments']
        if not isinstance(inst_list, list):
            raise ConfigValidationError(
                f"Phase {phase_name}: 'instruments' must be a list"
            )
        for inst_id in inst_list:
            if not isinstance(inst_id, str):
                raise ConfigValidationError(
                    f"Phase {phase_name}: All items in 'instruments' must be strings"
                )
            inst_ids.append(inst_id)

    if not inst_ids:
        return

    try:
        from potato.survey_instruments import get_registry
        registry = get_registry()
    except ImportError:
        # survey_instruments module not available - skip validation
        return

    language = phase.get('instrument_language')
    if language is not None and (not isinstance(language, str) or not language.strip()):
        raise ConfigValidationError(
            f"Phase {phase_name}: 'instrument_language' must be a language tag such as \"de\"")

    from potato.survey_instruments import resolve_language
    for inst_id in inst_ids:
        if inst_id not in registry['instruments']:
            available = sorted(registry['instruments'].keys())[:10]
            raise ConfigValidationError(
                f"Phase {phase_name}: Unknown instrument '{inst_id}'. "
                f"Available instruments: {available}..."
            )
        # No silent fallback to English: a study would show a mix of languages.
        try:
            resolve_language(inst_id, language)
        except ValueError as e:
            raise ConfigValidationError(f"Phase {phase_name}: {e}") from None
        _validate_instrument_questions(inst_id, phase_name, language)


def instrument_language_notes(config_data: Dict[str, Any]) -> List[str]:
    """Advice on the language of a config's survey instruments against its
    ``ui_language``: a translation the study could use but does not, and
    questions in one language on a page whose buttons are in another."""
    try:
        from potato.survey_instruments import (BASE_LANGUAGE, available_languages,
                                               config_instrument_uses, get_registry,
                                               resolve_language)
        from potato.server_utils.i18n import resolve_language_code
    except ImportError:
        return []
    raw = config_data.get('ui_language')
    if isinstance(raw, dict):
        raw = raw.get('_base')
    ui = (resolve_language_code(raw) if isinstance(raw, str) else None) or BASE_LANGUAGE
    registry = get_registry()['instruments']
    notes = []
    for inst_id, lang in config_instrument_uses(config_data):
        if inst_id not in registry:
            continue
        try:
            tag = resolve_language(inst_id, lang)
        except ValueError:
            continue
        primary = tag.split('-', 1)[0].lower()
        if tag == BASE_LANGUAGE and ui != BASE_LANGUAGE:
            match = [t for t in available_languages(inst_id) if t.split('-', 1)[0].lower() == ui]
            if match:
                notes.append(f"Survey instrument '{inst_id}' has a {match[0]} translation, and the "
                             f"page is in {ui}; set instrument_language: {match[0]} on its phase to use it.")
            else:
                notes.append(f"Survey instrument '{inst_id}' is shown in English on a page in {ui}; "
                             f"the library has no {ui} translation of it.")
        elif primary != ui:
            notes.append(f"Survey instrument '{inst_id}' is in {tag}, but the page (its buttons, and "
                         f"the text direction) is in {ui}; set ui_language: {primary} to match.")
    return notes


# YAML 1.1 spells booleans a lot of ways, and PyYAML applies all of them to a
# bare scalar in a list. `labels: [Yes, No]` -- the most ordinary label pair
# there is -- reaches Potato as `[True, False]`.
def _label_shape_error(value, path, index, key):
    """Why `value` cannot be a label, or None if it can.

    Mirrors what `identifier_utils.validate_schema_config` accepts: a string, or
    a dict carrying a `name`. That check runs in the schema generator, which is
    reached at BOOT and logs rather than raising, so a config with a bad label
    validated clean, started clean, and then rendered an error card where the
    question should have been. Checking the element type here is what lets
    `--strict` say so.
    """
    if isinstance(value, str):
        return None
    if isinstance(value, dict):
        if 'name' not in value:
            return (f"{path}.{key}[{index}] is a mapping without a 'name' key: "
                    f"{value!r}")
        if not isinstance(value['name'], str):
            return (f"{path}.{key}[{index}].name must be a string, got "
                    f"{type(value['name']).__name__}: {value['name']!r}")
        return None

    if isinstance(value, bool):
        # The overwhelmingly common cause, and the one whose error message is
        # useless without this sentence: the config says `Yes`, the traceback
        # says `True`, and nothing connects them.
        spellings = 'Yes/No, On/Off, Y/N or True/False'
        return (f"{path}.{key}[{index}] came through as the boolean "
                f"{value!r}. YAML reads {spellings} in any capitalisation as a "
                f"boolean, so a label written that way is not a string by the "
                f"time Potato sees it. Quote it: "
                f'{key}: ["Yes", "No"].')

    return (f"{path}.{key}[{index}] must be a string or a mapping with a "
            f"'name' key, got {type(value).__name__}: {value!r}")


def validate_label_list_elements(scheme, path):
    """Check every label-shaped list on a scheme for elements the generators reject.

    Type-agnostic on purpose. Seven call sites validated that `labels` was a
    list and none of them looked inside it, and each new annotation type added
    another. Anything with a `labels` or `options` key gets checked here once.
    """
    from potato.server_utils.schemas.span import parse_rgb_triple

    for key in ('labels', 'options'):
        values = scheme.get(key)
        if not isinstance(values, list):
            continue
        for index, value in enumerate(values):
            message = _label_shape_error(value, path, index, key)
            if message:
                raise ConfigValidationError(message)
            # An inline `color` that cannot be parsed is not fatal -- the label
            # falls back to the palette and the task still runs. But it is
            # silent, and the author asked for a specific colour, so say so and
            # let `--strict` refuse it.
            if not isinstance(value, dict):
                continue
            color = value.get('color')
            if color in (None, '') or parse_rgb_triple(color):
                continue
            logger.warning(
                "%s.%s[%d] ('%s') has color %r, which Potato cannot read, so "
                "the label will be drawn in an automatically assigned palette "
                "color instead. Write it as '#rrggbb', 'rgb(r, g, b)' or "
                "'(r, g, b)'. Named CSS colors are not read.",
                path, key, index, value.get('name', '?'), color)


def _validate_segment_schemes(segment_schemes, path):
    """Validate the sub-schemes an audio/video scheme asks per segment.

    They are rendered through the same registry as any top-level scheme, so
    they have to satisfy the same rules. Without this the failure surfaced as
    an error card inside the segment panel at annotation time -- the same
    generator-logs-at-boot problem that let `labels: [Yes, No]` through.

    Nested segment_schemes are rejected: a segment cannot contain segments, and
    the media types are the only ones that own a timeline.
    """
    nested_media = {'audio_annotation', 'video_annotation', 'tiered_annotation'}

    for index, sub_scheme in enumerate(segment_schemes):
        sub_path = f"{path}.segment_schemes[{index}]"

        if not isinstance(sub_scheme, dict):
            raise ConfigValidationError(f"{sub_path} must be a mapping")
        if 'annotation_type' not in sub_scheme:
            raise ConfigValidationError(f"{sub_path} missing 'annotation_type'")
        if sub_scheme['annotation_type'] in nested_media:
            raise ConfigValidationError(
                f"{sub_path}.annotation_type cannot be "
                f"'{sub_scheme['annotation_type']}': a segment question cannot "
                "itself own a timeline."
            )

        # `description` is optional here and defaults to the name, because a
        # per-segment question is already labelled by the panel it sits in.
        checked = dict(sub_scheme)
        checked.setdefault('description', checked.get('name', ''))
        validate_single_annotation_scheme(checked, sub_path)


def _validate_volume_annotation(scheme: Dict[str, Any], path: str) -> None:
    """The generator turns these into an error card on every page; report
    them where `potato validate` can (audit 95, V1)."""
    from potato.server_utils.schemas import volume_annotation as vol
    try:
        vol._labels(scheme.get("labels"))
        presets = vol._window_presets(scheme.get("window_presets"))
        vol._sequences(scheme.get("sequences"), scheme.get("source_field", "volume"))
        vol._engine(scheme.get("engine"))
        vol._overlays(scheme.get("overlays"))
        vol._compare(scheme.get("compare"))
        vol._grow_margin(scheme.get("grow_cut_margin"))
        vol._field(scheme.get("frame_field"), "frame_field")
        vol._flag(scheme, "link_zoom", True)
        vol._flag(scheme, "exclusive_labels", False)
    except ValueError as e:
        raise ConfigValidationError(f"{path}: {e}")
    for key, valid in (("tools", vol.VALID_TOOLS), ("views", vol.VALID_VIEWS)):
        value = scheme.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or not value:
            raise ConfigValidationError(f"{path}.{key} must be a non-empty list of: {', '.join(valid)}")
        bad = [v for v in value if v not in valid]
        if bad:
            raise ConfigValidationError(
                f"{path}.{key} has {', '.join(map(str, bad))}; valid: {', '.join(valid)}")
    if "brush_size" in scheme:
        size = scheme["brush_size"]
        if isinstance(size, bool) or not isinstance(size, (int, float)) or size <= 0:
            raise ConfigValidationError(f"{path}.brush_size must be a positive number of voxels")
    for key in ("display_tags", "allow_identifying_tags"):
        value = scheme.get(key)
        if value is not None and not (isinstance(value, list) and all(isinstance(t, str) for t in value)):
            raise ConfigValidationError(f"{path}.{key} must be a list of DICOM attribute names")
    for key in ("source_field", "prefill_rtstruct_field", "prefill_labelmap_field",
                "bids_subject_field", "bids_session_field", "label_lut"):
        value = scheme.get(key)
        if value is not None and not (isinstance(value, str) and value.strip()):
            raise ConfigValidationError(f"{path}.{key} must be a field name" if key != "label_lut"
                                        else f"{path}.{key} must be a path")
    if "nsd_tolerance_mm" in scheme:
        tol = scheme["nsd_tolerance_mm"]
        if isinstance(tol, bool) or not isinstance(tol, (int, float)) or tol <= 0:
            raise ConfigValidationError(f"{path}.nsd_tolerance_mm must be a positive number of "
                                        f"millimetres")
    model = scheme.get("prefill_model")
    if model is not None and not (isinstance(model, dict) and isinstance(model.get("server"), str)
                                  and isinstance(model.get("model"), str)):
        raise ConfigValidationError(f"{path}.prefill_model must be {{server, model}}: a server "
                                    f"named under monai_label.servers and one of its models")
    if scheme.get("bids_desc") not in (None, "rater", "user_id"):
        raise ConfigValidationError(f"{path}.bids_desc must be rater (rater1, rater2, ...) "
                                    f"or user_id")
    window = scheme.get("default_window")
    if window is not None:
        from potato.media.volumes import PERCENTILE_PRESETS, PRESETS
        known = {p["name"] for p in presets} | {name for group in PRESETS.values()
                                                 for name, _c, _w in group}
        known |= {"Auto"} | {name for name, _lo, _hi in PERCENTILE_PRESETS}
        if window not in known:
            raise ConfigValidationError(
                f"{path}.default_window '{window}' is not a window preset "
                f"({', '.join(sorted(known))})")


def _plugin_hint(type_name: Any) -> str:
    """For an unknown annotation type, point at an installed plugin.

    Plugin types exist only once the plugin is loaded, so a config that uses
    one without listing it got the built-in list and nothing about the
    plugin to add.
    """
    try:
        from potato import plugins
        installed = sorted(plugins.discover())
    except Exception:
        return ""
    if not installed:
        return ""
    if type_name in installed:
        return (f". '{type_name}' is the name of an installed plugin: add "
                f"`plugins: [{type_name}]` to the config to use its types")
    return (f". If '{type_name}' comes from a plugin, list it under `plugins:`; "
            f"installed plugins: {', '.join(installed)}")


#: The built-in option lists a `select` scheme can name with
#: `use_predefined_labels` (schemas/select.py, predefined_labels_dict).
PREDEFINED_SELECT_LABELS = ("country", "ethnicity", "religion")


def _validate_max_selections(scheme: Dict[str, Any], path: str,
                             n_labels: Optional[int]) -> None:
    """``max_selections`` on a multiselect or hierarchical_multiselect.

    The page refuses a tick past the cap and ``/updateinstance`` refuses a
    save past it, so a cap that is not a whole number of at least 1 would
    leave the scheme unanswerable. ``null`` means no cap.
    """
    cap = scheme.get('max_selections')
    if cap is None:
        return
    if isinstance(cap, bool) or not isinstance(cap, int):
        raise ConfigValidationError(
            f"{path}.max_selections must be a whole number of at least 1, not {cap!r}")
    if cap < 1:
        raise ConfigValidationError(
            f"{path}.max_selections is {cap}; it must be at least 1 (a cap of 0 "
            f"would refuse every selection). Leave it out for no cap")
    if n_labels and cap >= n_labels and not scheme.get('label_source') \
            and not scheme.get('dynamic_options'):
        logger.warning(
            "%s.max_selections is %s, but the scheme has %s labels, so the cap "
            "never applies", path, cap, n_labels)


def validate_single_annotation_scheme(scheme: Dict[str, Any], path: str) -> None:
    """
    Validate a single annotation scheme.

    Args:
        scheme: The annotation scheme to validate
        path: The path in the config for error reporting

    Raises:
        ConfigValidationError: If the scheme is invalid
    """
    if not isinstance(scheme, dict):
        raise ConfigValidationError(f"{path} must be a dictionary")

    required_fields = ['annotation_type', 'name', 'description']
    missing_fields = [field for field in required_fields if field not in scheme]
    if missing_fields:
        raise ConfigValidationError(f"{path} missing required fields: {', '.join(missing_fields)}")

    # Validate annotation_type against the schema registry (single source of truth)
    from potato.server_utils.schemas.registry import schema_registry
    valid_types = schema_registry.get_supported_types()
    if scheme['annotation_type'] not in valid_types:
        raise ConfigValidationError(
            f"{path}.annotation_type must be one of: {', '.join(sorted(valid_types))}"
            + _plugin_hint(scheme['annotation_type']))

    if scheme['annotation_type'] == 'volume_annotation':
        _validate_volume_annotation(scheme, path)

    if scheme['annotation_type'] == 'listening_test':
        _validate_listening_test(scheme, path)

    if scheme['annotation_type'] == 'interval_label':
        _validate_interval_label(scheme, path)

    if scheme['annotation_type'] == 'microscopy':
        _validate_microscopy(scheme, path)

    if scheme['annotation_type'] == 'viewer_selection':
        _validate_viewer_selection(scheme, path)

    if scheme['annotation_type'] == 'chemical_structure':
        _validate_chemical_structure(scheme, path)

    if scheme['annotation_type'] == 'peak_picking':
        _validate_peak_picking(scheme, path)

    if scheme['annotation_type'] == 'spectrogram_annotation':
        _validate_spectrogram_annotation(scheme, path)

    if scheme['annotation_type'] == 'geo_annotation':
        _validate_geo_annotation(scheme, path)

    if scheme['annotation_type'] == 'gene_model':
        _validate_gene_model(scheme, path)
    if scheme['annotation_type'] == 'math_input':
        _validate_math_input(scheme, path)
    if scheme['annotation_type'] == 'graph_annotation':
        _validate_graph_annotation(scheme, path)
    if scheme['annotation_type'] == 'phylo_tree':
        _validate_phylo_tree(scheme, path)
    if scheme['annotation_type'] == 'web_replay':
        _validate_web_replay(scheme, path)
    if scheme['annotation_type'] == 'sequence_alignment':
        _validate_sequence_alignment(scheme, path)
    if scheme['annotation_type'] == 'music_score':
        _validate_music_score(scheme, path)

    if scheme['annotation_type'] in ('free_list', 'triad_test'):
        _validate_cultural_domain_scheme(scheme, path)

    if scheme['annotation_type'] == 'affect_grid':
        _validate_affect_grid(scheme, path)

    if scheme['annotation_type'] == 'ego_network':
        _validate_ego_network(scheme, path)

    if scheme['annotation_type'] in ('price_list', 'bdm', 'belief_elicitation'):
        _validate_incentive_scheme(scheme, path)

    if scheme['annotation_type'] == 'interlinear_gloss':
        _validate_interlinear_gloss(scheme, path)

    if scheme['annotation_type'] in ('list_experiment', 'randomized_response'):
        _validate_survey_experiment(scheme, path)

    if 'label_source' in scheme:
        _validate_label_source(scheme, path)

    if 'lextale' in scheme:
        lt = scheme['lextale']
        if scheme['annotation_type'] != 'radio' or not isinstance(lt, dict):
            raise ConfigValidationError(
                f"{path}.lextale applies to a radio scheme: {{answer_field, word, nonword}}")
        if not (isinstance(lt.get('answer_field'), str) and lt['answer_field']):
            raise ConfigValidationError(
                f"{path}.lextale.answer_field must name the item field holding word / nonword")
        names = [l if isinstance(l, str) else (l or {}).get('name') for l in scheme.get('labels') or []]
        for key in ('word', 'nonword'):
            if str(lt.get(key, key)) not in names:
                raise ConfigValidationError(
                    f"{path}.lextale.{key} is '{lt.get(key, key)}', which is not one of the labels")

    if scheme['annotation_type'] == 'cloze':
        # The generator turns a bad cloze into an error card on the page; say
        # so here instead, where `potato validate` can report it.
        from potato.server_utils.schemas.cloze import BLANK, SCORING_MODES
        has_text, has_source = bool(scheme.get('text')), bool(scheme.get('source_field'))
        if has_text == has_source:
            raise ConfigValidationError(
                f"{path}: a cloze scheme needs exactly one of `text` (one passage) or "
                "`source_field` (a passage per item)")
        if has_text and not (isinstance(scheme['text'], str) and BLANK.search(scheme['text'])):
            raise ConfigValidationError(f"{path}.text must contain at least one [[blank]]")
        if scheme.get('answer_field') and not has_source:
            raise ConfigValidationError(f"{path}.answer_field only applies with source_field")
        if scheme.get('scoring', 'case_insensitive') not in SCORING_MODES:
            raise ConfigValidationError(
                f"{path}.scoring must be one of {', '.join(SCORING_MODES)}")
        if 'tolerance' in scheme:
            tol = scheme['tolerance']
            if isinstance(tol, bool) or not isinstance(tol, (int, float)) or tol < 0:
                raise ConfigValidationError(
                    f"{path}.tolerance must be a number >= 0 (an absolute difference)")
            if scheme.get('scoring') not in ('numeric', 'latex'):
                raise ConfigValidationError(
                    f"{path}.tolerance only applies with scoring: numeric or latex")

    if scheme['annotation_type'] == 'spatial_annotation':
        frames = scheme.get('accumulate_frames')
        if frames is not None and (isinstance(frames, bool) or not isinstance(frames, int)
                                   or not 0 <= frames <= 20):
            raise ConfigValidationError(
                f"{path}.accumulate_frames must be a whole number of earlier frames "
                f"from 0 to 20, got {frames!r}")
        pose_field = scheme.get('pose_field')
        if pose_field is not None and not (isinstance(pose_field, str) and pose_field.strip()):
            raise ConfigValidationError(f"{path}.pose_field must name an item field")

    # Per-object attributes on video tracks and point-cloud objects; the image
    # type checks its own below, beside its tools.
    if scheme['annotation_type'] in ('video_annotation', 'spatial_annotation') \
            and scheme.get('attributes') is not None:
        from potato.server_utils.schemas.object_attributes import (
            AttributeConfigError, normalize_attributes)
        label_names = [l if isinstance(l, str) else (l or {}).get('name')
                       for l in scheme.get('labels') or []]
        try:
            normalize_attributes(scheme['attributes'], [str(n) for n in label_names], path,
                                 keyframes=True)
        except AttributeConfigError as e:
            raise ConfigValidationError(str(e)) from e
        if scheme['annotation_type'] == 'video_annotation' \
                and scheme.get('mode', 'segment') not in ('tracking', 'combined'):
            raise ConfigValidationError(
                f"{path}.attributes: attributes belong to object tracks, so they need "
                f"mode 'tracking' or 'combined'")

    # Turn-level binding validation (per-turn annotation framework)
    if scheme.get('turn_level'):
        from potato.server_utils.turn_annotations import (
            TURN_LEVEL_SUPPORTED_TYPES, TURN_BINDING_KEYS,
        )
        if scheme['annotation_type'] not in TURN_LEVEL_SUPPORTED_TYPES:
            raise ConfigValidationError(
                f"{path}: turn_level is not supported for annotation_type "
                f"'{scheme['annotation_type']}'. Supported types: "
                f"{', '.join(sorted(TURN_LEVEL_SUPPORTED_TYPES))}"
            )
        binding = scheme.get('turn_binding')
        if binding is not None:
            if not isinstance(binding, dict):
                raise ConfigValidationError(f"{path}.turn_binding must be a dictionary")
            unknown = set(binding) - TURN_BINDING_KEYS
            if unknown:
                raise ConfigValidationError(
                    f"{path}.turn_binding has unknown keys: {sorted(unknown)}. "
                    f"Allowed: {sorted(TURN_BINDING_KEYS)}"
                )
            for list_key in ('speakers', 'agents', 'step_types', 'tools', 'runs'):
                if list_key in binding and not isinstance(binding[list_key], list):
                    raise ConfigValidationError(f"{path}.turn_binding.{list_key} must be a list")
            if 'turn_range' in binding:
                tr = binding['turn_range']
                if (not isinstance(tr, list) or len(tr) != 2
                        or not all(isinstance(v, int) for v in tr) or tr[0] > tr[1]):
                    raise ConfigValidationError(
                        f"{path}.turn_binding.turn_range must be [start, end] with start <= end"
                    )
            if binding.get('placement') not in (None, 'inline', 'drawer'):
                raise ConfigValidationError(
                    f"{path}.turn_binding.placement must be 'inline' or 'drawer'"
                )

    # Session-level scoring validation (D1)
    if scheme.get('session_level'):
        from potato.sessions.service import SESSION_LEVEL_SUPPORTED_TYPES
        if scheme['annotation_type'] not in SESSION_LEVEL_SUPPORTED_TYPES:
            raise ConfigValidationError(
                f"{path}: session_level is not supported for annotation_type "
                f"'{scheme['annotation_type']}'. Supported types: "
                f"{', '.join(sorted(SESSION_LEVEL_SUPPORTED_TYPES))}"
            )
        if scheme.get('turn_level'):
            raise ConfigValidationError(
                f"{path}: a scheme cannot be both turn_level and session_level"
            )

    # lock_after_answer: the answer becomes read-only once the annotator locks
    # it in (potato/server_utils/answer_lock.py).
    if 'lock_after_answer' in scheme:
        if not isinstance(scheme['lock_after_answer'], bool):
            raise ConfigValidationError(f"{path}.lock_after_answer must be true or false")
        if scheme['lock_after_answer'] and (scheme.get('session_level') or scheme.get('turn_level')):
            raise ConfigValidationError(
                f"{path}: lock_after_answer applies to an item's answer and cannot be "
                f"combined with session_level or turn_level")
        from potato.server_utils.answer_lock import UNLOCKABLE_TYPES
        if scheme['lock_after_answer'] and scheme.get('annotation_type') in UNLOCKABLE_TYPES:
            raise ConfigValidationError(
                f"{path}: lock_after_answer is not supported on {scheme.get('annotation_type')} "
                f"schemes, whose spans, links and events are saved by routes a lock does not cover")

    # Registry-driven required field check: validate fields that are unconditionally
    # required for this type. Types with alternative forms (e.g., likert accepts either
    # 'labels' OR 'min_label'+'max_label'+'size') have deeper validation in the
    # type-specific blocks below. This check catches missing fields for types that
    # don't have explicit type-specific validation blocks.
    annotation_type = scheme['annotation_type']
    _types_with_explicit_validation = {
        'radio', 'multiselect', 'select', 'likert', 'slider', 'span', 'multirate',
        'image_annotation', 'audio_annotation', 'video_annotation', 'tiered_annotation',
        'pairwise', 'bws', 'soft_label', 'confidence', 'constant_sum',
        'semantic_differential', 'ranking', 'range_slider', 'hierarchical_multiselect',
        'vas', 'rubric_eval', 'error_span', 'card_sort', 'conjoint',
    }
    if annotation_type not in _types_with_explicit_validation:
        schema_def = schema_registry.get(annotation_type)
        if schema_def and schema_def.required_fields:
            # 'name' and 'description' are already checked above
            extra_required = [f for f in schema_def.required_fields
                              if f not in ('name', 'description')]
            missing = [f for f in extra_required if f not in scheme]
            if missing:
                raise ConfigValidationError(
                    f"{path} (type '{annotation_type}') missing required field(s): "
                    f"{', '.join(missing)}"
                )

    # Label element types, for every type that has labels. The blocks below
    # check that `labels` is a non-empty list and stop there; the element type
    # is only checked in the generator, at boot, where it logs.
    validate_label_list_elements(scheme, path)

    # Type-specific validation (deep structural checks beyond registry required_fields)
    if annotation_type == 'select' and 'use_predefined_labels' in scheme:
        # A built-in list stands in for `labels` (schemas/select.py). Every
        # documented example of it has no `labels`, and was refused here.
        predefined = scheme['use_predefined_labels']
        if predefined not in PREDEFINED_SELECT_LABELS:
            raise ConfigValidationError(
                f"{path}.use_predefined_labels must be one of "
                f"{', '.join(PREDEFINED_SELECT_LABELS)}, not {predefined!r}")
        if scheme.get('labels'):
            # Configs written while `labels` was required carry both; the
            # built-in list is what the page shows.
            logger.warning(
                "%s sets use_predefined_labels: %s and labels; the page shows the "
                "built-in %s list and ignores labels.", path, predefined, predefined)

    elif annotation_type in ['radio', 'multiselect', 'select']:
        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing 'labels' field for {annotation_type} annotation type")
        if not isinstance(scheme['labels'], list):
            if annotation_type == 'select' and isinstance(scheme['labels'], str):
                # normalize_config_before_validation reads a select's label
                # file into a list (select_label_files.py).
                raise ConfigValidationError(
                    f"{path}.labels names the file {scheme['labels']!r}, but this scheme "
                    f"was not reached when label files were read (see "
                    f"select_label_files.config_schemes). Give the options as a list.")
            raise ConfigValidationError(f"{path}.labels must be a list")
        if not scheme['labels'] and not ('label_source' in scheme and annotation_type != 'select'):
            raise ConfigValidationError(f"{path}.labels cannot be empty")
        if annotation_type in ('radio', 'multiselect') and 'display_config' in scheme:
            display = scheme['display_config']
            if not isinstance(display, dict):
                raise ConfigValidationError(f"{path}.display_config must be a mapping")
            columns = display.get('num_columns', 1)
            if isinstance(columns, bool) or not isinstance(columns, int) or not 1 <= columns <= 12:
                raise ConfigValidationError(
                    f"{path}.display_config.num_columns must be a whole number from 1 to 12")
            if annotation_type == 'radio' and columns > 1 and scheme.get('horizontal'):
                raise ConfigValidationError(
                    f"{path}: horizontal puts the options in one wrapping row and "
                    f"display_config.num_columns in a grid; set one of them")
        if annotation_type == 'multiselect':
            _validate_max_selections(scheme, path, len(scheme['labels']))

    elif annotation_type == 'likert':
        # Likert can use labels (falls back to radio) or min_label/max_label/size
        if 'labels' not in scheme:
            required_likert_fields = ['min_label', 'max_label', 'size']
            missing_likert_fields = [field for field in required_likert_fields if field not in scheme]
            if missing_likert_fields:
                raise ConfigValidationError(f"{path} missing required fields for likert: {', '.join(missing_likert_fields)}")

            if not isinstance(scheme['size'], int) or scheme['size'] < 2:
                raise ConfigValidationError(f"{path}.size must be an integer >= 2")

    elif annotation_type == 'slider':
        # Slider can use labels (falls back to radio) or min_value/max_value
        if 'labels' not in scheme:
            required_slider_fields = ['min_value', 'max_value', 'starting_value']
            missing_slider_fields = [field for field in required_slider_fields if field not in scheme]
            if missing_slider_fields:
                raise ConfigValidationError(f"{path} missing required fields for slider: {', '.join(missing_slider_fields)}")

            if not isinstance(scheme['min_value'], (int, float)) or not isinstance(scheme['max_value'], (int, float)):
                raise ConfigValidationError(f"{path}.min_value and max_value must be numbers")
            if scheme['min_value'] >= scheme['max_value']:
                raise ConfigValidationError(f"{path}.min_value must be less than max_value")

            starting = scheme['starting_value']
            if isinstance(starting, (int, float)) and not (
                    scheme['min_value'] <= starting <= scheme['max_value']):
                # Not fatal: the generator clamps it and the widget works. This
                # is here so `validate` says it rather than leaving it to a
                # boot log nobody reads.
                logger.warning(
                    "%s.starting_value %s is outside %s..%s and will be "
                    "clamped. The browser clamps the control either way; the "
                    "tooltip used to show the unclamped number, so the "
                    "annotator was shown a default the slider cannot hold.",
                    path, starting, scheme['min_value'], scheme['max_value'])

    elif annotation_type == 'number':
        # `slider` and `range_slider` refuse an inverted range; `number` took
        # one and rendered `<input type="number" min="10" max="1">`, which
        # cannot be filled -- Chrome reports every value invalid and one such
        # field makes `form.checkValidity()` false for the WHOLE page, so a
        # scheme nobody can answer blocks every other scheme beside it.
        #
        # Both spellings are read, because the generator reads both and
        # checking only one would leave a way around this.
        low = scheme.get('min_value', scheme.get('min'))
        high = scheme.get('max_value', scheme.get('max'))
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            if low > high:
                raise ConfigValidationError(
                    f"{path} has a minimum above its maximum ({low} > {high}), "
                    f"so no value can be entered and the whole page fails "
                    f"validation")

    elif annotation_type == 'span':
        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing 'labels' field for span annotation type")
        if not isinstance(scheme['labels'], list):
            raise ConfigValidationError(f"{path}.labels must be a list")
        if not scheme['labels'] and 'label_source' not in scheme:
            raise ConfigValidationError(f"{path}.labels cannot be empty")
        # span_units: selections snap to words or to the item's own units.
        if 'span_units' in scheme:
            from potato.server_utils.span_units import config_problem
            problem = config_problem(scheme['span_units'])
            if problem:
                raise ConfigValidationError(f"{path}.span_units {problem}")
        # Per-span attributes (a claim's stance): the same block, and the same
        # checks, as per-object attributes on image shapes.
        if scheme.get('attributes') is not None:
            from potato.server_utils.schemas.object_attributes import (
                AttributeConfigError, normalize_attributes)
            label_names = [l if isinstance(l, str) else (l or {}).get('name')
                           for l in scheme.get('labels') or []]
            try:
                normalize_attributes(scheme['attributes'], [str(n) for n in label_names], path)
            except AttributeConfigError as e:
                raise ConfigValidationError(str(e)) from e

    elif annotation_type == 'multirate':
        # multirate requires 'labels' always, and either 'options' or 'options_from_data'
        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing required field for multirate: labels")

        has_options = 'options' in scheme
        has_options_from_data = 'options_from_data' in scheme

        if not has_options and not has_options_from_data:
            raise ConfigValidationError(f"{path} must have either 'options' or 'options_from_data' for multirate")

        if has_options:
            if not isinstance(scheme['options'], list):
                raise ConfigValidationError(f"{path}.options must be a list")
            if not scheme['options']:
                raise ConfigValidationError(f"{path}.options cannot be empty")

        if has_options_from_data:
            if not isinstance(scheme['options_from_data'], str) or not scheme['options_from_data'].strip():
                raise ConfigValidationError(f"{path}.options_from_data must be a non-empty string (instance data field name)")

        if not isinstance(scheme['labels'], list):
            raise ConfigValidationError(f"{path}.labels must be a list")
        if not scheme['labels']:
            raise ConfigValidationError(f"{path}.labels cannot be empty")

    elif annotation_type == 'image_annotation':
        # Image annotation requires tools and labels
        if 'tools' not in scheme:
            raise ConfigValidationError(f"{path} missing 'tools' field for image_annotation type")
        if not isinstance(scheme['tools'], list):
            raise ConfigValidationError(f"{path}.tools must be a list")
        if not scheme['tools']:
            raise ConfigValidationError(f"{path}.tools cannot be empty")

        # Validate tools.
        #
        # Imported, not restated. This list used to be a hand-maintained copy of
        # VALID_TOOLS, so adding a tool in one place and not the other either
        # rejected a valid config or accepted a tool with no implementation.
        from potato.server_utils.schemas.image_annotation import VALID_TOOLS
        valid_tools = list(VALID_TOOLS)
        invalid_tools = [t for t in scheme['tools'] if t not in valid_tools]
        if invalid_tools:
            raise ConfigValidationError(f"{path}.tools contains invalid values: {invalid_tools}. Valid tools are: {valid_tools}")

        if scheme.get('attributes') is not None:
            from potato.server_utils.schemas.object_attributes import (
                AttributeConfigError, normalize_attributes)
            label_names = [l if isinstance(l, str) else (l or {}).get('name')
                           for l in scheme.get('labels') or []]
            try:
                normalize_attributes(scheme['attributes'], [str(n) for n in label_names], path,
                                     shape_refs=True)
            except AttributeConfigError as e:
                raise ConfigValidationError(str(e)) from e

        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing 'labels' field for image_annotation type")
        if not isinstance(scheme['labels'], list):
            raise ConfigValidationError(f"{path}.labels must be a list")
        if not scheme['labels'] and 'label_source' not in scheme:
            raise ConfigValidationError(f"{path}.labels cannot be empty")

        # Validate optional numeric fields
        if 'min_annotations' in scheme:
            if not isinstance(scheme['min_annotations'], int) or scheme['min_annotations'] < 0:
                raise ConfigValidationError(f"{path}.min_annotations must be a non-negative integer")

        if 'max_annotations' in scheme and scheme['max_annotations'] is not None:
            if not isinstance(scheme['max_annotations'], int) or scheme['max_annotations'] < 1:
                raise ConfigValidationError(f"{path}.max_annotations must be a positive integer or null")

        if 'fill_mode' in scheme:
            valid_fill_modes = ['region', 'empty']
            if scheme['fill_mode'] not in valid_fill_modes:
                raise ConfigValidationError(
                    f"{path}.fill_mode must be one of {valid_fill_modes}, "
                    f"got '{scheme['fill_mode']}'")

        if 'viewer' in scheme:
            # Imported rather than duplicated: a second list here is how
            # `VALID_TOOLS` came to exist in two places (invariant 9).
            from potato.server_utils.schemas.image_annotation import VALID_VIEWERS
            if scheme['viewer'] not in VALID_VIEWERS:
                raise ConfigValidationError(
                    f"{path}.viewer must be one of {VALID_VIEWERS}, got "
                    f"'{scheme['viewer']}'. Use 'deepzoom' for images too "
                    f"large to send to a browser as one file.")

        if 'tiles' in scheme:
            tiles = scheme['tiles']
            if not isinstance(tiles, dict):
                raise ConfigValidationError(
                    f"{path}.tiles must be a mapping of tile options "
                    f"(tile_size, overlap, max_pixels, page, navigator)")
            for key in ('tile_size', 'overlap', 'max_pixels', 'page'):
                if key in tiles and (not isinstance(tiles[key], int)
                                     or isinstance(tiles[key], bool)
                                     or tiles[key] < 0):
                    raise ConfigValidationError(
                        f"{path}.tiles.{key} must be a non-negative integer")
            if tiles.get('tile_size') is not None and tiles['tile_size'] < 32:
                raise ConfigValidationError(
                    f"{path}.tiles.tile_size must be at least 32; smaller "
                    f"tiles cost more requests than they save bytes.")
            if scheme.get('viewer') != 'deepzoom':
                # Not an error — the options are harmless — but silently
                # ignored options are how a project concludes the feature does
                # not work.
                logger.warning(
                    "%s.tiles is set but viewer is not 'deepzoom', so the tile "
                    "options are ignored.", path)

        if 'carry_over' in scheme:
            valid_carry_over = [False, True, 'prompt', 'auto']
            if scheme['carry_over'] not in valid_carry_over:
                raise ConfigValidationError(
                    f"{path}.carry_over must be false, 'prompt', or 'auto'; "
                    f"got {scheme['carry_over']!r}")

        if 'keybinding_profile' in scheme:
            from potato.server_utils.schemas.image_annotation import KEYBINDING_PROFILES
            valid_profiles = sorted(KEYBINDING_PROFILES)
            if scheme['keybinding_profile'] not in valid_profiles:
                raise ConfigValidationError(
                    f"{path}.keybinding_profile must be one of {valid_profiles}, "
                    f"got '{scheme['keybinding_profile']}'. Use 'legacy' to keep the "
                    f"keys Potato used before v2.8.")

        if 'fill_tolerance' in scheme:
            tol = scheme['fill_tolerance']
            if not isinstance(tol, int) or isinstance(tol, bool) or not (0 <= tol <= 255):
                raise ConfigValidationError(
                    f"{path}.fill_tolerance must be an integer 0-255 "
                    f"(per-channel colour distance)")

    elif annotation_type == 'region_caption':
        for key in ('min_length', 'max_length'):
            if key in scheme and (not isinstance(scheme[key], int)
                                  or isinstance(scheme[key], bool)
                                  or scheme[key] < 0):
                raise ConfigValidationError(
                    f"{path}.{key} must be a non-negative integer")
        if (scheme.get('min_length') and scheme.get('max_length')
                and scheme['min_length'] > scheme['max_length']):
            raise ConfigValidationError(
                f"{path}.min_length is greater than {path}.max_length, so no "
                f"caption could ever be valid")
        distance = scheme.get('agreement_distance', 'token')
        if distance not in ('token', 'embedding'):
            raise ConfigValidationError(
                f"{path}.agreement_distance must be 'token' or 'embedding', "
                f"got '{distance}'. 'embedding' needs sentence-transformers "
                f"and falls back to 'token' with a stated warning if it is "
                f"not installed.")

    elif annotation_type == 'grounding_eval':
        # Imported rather than duplicated, so a new region type or expression
        # source is valid in exactly one place (invariant 9).
        from potato.server_utils.schemas.grounding_eval import (
            VALID_EXPRESSION_SOURCES, VALID_REGION_TYPES)

        if 'region_type' in scheme and scheme['region_type'] not in VALID_REGION_TYPES:
            raise ConfigValidationError(
                f"{path}.region_type must be one of {list(VALID_REGION_TYPES)}, "
                f"got '{scheme['region_type']}'. Use 'point' for Molmo-style "
                f"pointing evaluation.")

        source = scheme.get('expression_source', 'field')
        if source not in VALID_EXPRESSION_SOURCES:
            raise ConfigValidationError(
                f"{path}.expression_source must be one of "
                f"{list(VALID_EXPRESSION_SOURCES)}, got '{source}'. Use "
                f"'spans' to select phrases out of a caption.")

        if source == 'spans' and 'expressions_field' in scheme:
            # Not an error, but silently ignored options are how a project
            # concludes a feature does not work.
            logger.warning(
                "%s.expressions_field is set but expression_source is 'spans', "
                "so the phrases come from the caption and the field is ignored.",
                path)

    elif annotation_type == 'audio_annotation':
        # Validate mode
        valid_modes = ['label', 'questions', 'both']
        mode = scheme.get('mode', 'label')
        if mode not in valid_modes:
            raise ConfigValidationError(f"{path}.mode must be one of: {valid_modes}")

        # Validate labels for label/both modes
        if mode in ['label', 'both']:
            if 'labels' not in scheme:
                raise ConfigValidationError(f"{path} missing 'labels' field for audio_annotation mode '{mode}'")
            if not isinstance(scheme['labels'], list):
                raise ConfigValidationError(f"{path}.labels must be a list")
            if not scheme['labels']:
                raise ConfigValidationError(f"{path}.labels cannot be empty for mode '{mode}'")

        # Validate segment_schemes for questions/both modes
        if mode in ['questions', 'both']:
            if 'segment_schemes' not in scheme:
                raise ConfigValidationError(f"{path} missing 'segment_schemes' field for audio_annotation mode '{mode}'")
            if not isinstance(scheme['segment_schemes'], list):
                raise ConfigValidationError(f"{path}.segment_schemes must be a list")
            if not scheme['segment_schemes']:
                raise ConfigValidationError(f"{path}.segment_schemes cannot be empty for mode '{mode}'")
            _validate_segment_schemes(scheme['segment_schemes'], path)

        # Validate optional numeric fields
        if 'min_segments' in scheme:
            if not isinstance(scheme['min_segments'], int) or scheme['min_segments'] < 0:
                raise ConfigValidationError(f"{path}.min_segments must be a non-negative integer")

        if 'max_segments' in scheme and scheme['max_segments'] is not None:
            if not isinstance(scheme['max_segments'], int) or scheme['max_segments'] < 1:
                raise ConfigValidationError(f"{path}.max_segments must be a positive integer or null")

    elif annotation_type == 'video_annotation':
        # Validate mode
        valid_modes = ['segment', 'frame', 'keyframe', 'tracking', 'combined']
        mode = scheme.get('mode', 'segment')
        if mode not in valid_modes:
            raise ConfigValidationError(f"{path}.mode must be one of: {valid_modes}")

        # relations: predicates between two tracks (scene graphs).
        if scheme.get('relations') is not None:
            from potato.server_utils.schemas.track_relations import normalize_relations
            label_names = [l if isinstance(l, str) else (l or {}).get('name')
                           for l in scheme.get('labels') or []]
            try:
                normalize_relations(scheme['relations'], [str(n) for n in label_names], path)
            except ValueError as e:
                raise ConfigValidationError(str(e))
            if mode not in ('tracking', 'combined'):
                raise ConfigValidationError(
                    f"{path}.relations join object tracks, so they need mode tracking or combined")

        # Validate labels for segment/frame/keyframe/combined modes
        if mode in ['segment', 'frame', 'keyframe', 'combined']:
            if 'labels' not in scheme:
                raise ConfigValidationError(f"{path} missing 'labels' field for video_annotation mode '{mode}'")
            if not isinstance(scheme['labels'], list):
                raise ConfigValidationError(f"{path}.labels must be a list")
            if not scheme['labels']:
                raise ConfigValidationError(f"{path}.labels cannot be empty for mode '{mode}'")

        # Validate optional numeric fields
        if 'min_segments' in scheme:
            if not isinstance(scheme['min_segments'], int) or scheme['min_segments'] < 0:
                raise ConfigValidationError(f"{path}.min_segments must be a non-negative integer")

        if 'max_segments' in scheme and scheme['max_segments'] is not None:
            if not isinstance(scheme['max_segments'], int) or scheme['max_segments'] < 1:
                raise ConfigValidationError(f"{path}.max_segments must be a positive integer or null")

        if 'segment_schemes' in scheme:
            if not isinstance(scheme['segment_schemes'], list):
                raise ConfigValidationError(f"{path}.segment_schemes must be a list")
            _validate_segment_schemes(scheme['segment_schemes'], path)

        if 'timeline_height' in scheme:
            if not isinstance(scheme['timeline_height'], int) or scheme['timeline_height'] < 30:
                raise ConfigValidationError(f"{path}.timeline_height must be an integer >= 30")

        if 'video_fps' in scheme:
            if not isinstance(scheme['video_fps'], (int, float)) or scheme['video_fps'] <= 0:
                raise ConfigValidationError(f"{path}.video_fps must be a positive number")

        # Points on frames, point tracks, the speech lane and the description
        # fit check: the generator's own rules, so a config the page would
        # refuse does not pass validation.
        from potato.server_utils.schemas.video_annotation import point_and_fit_options
        try:
            point_and_fit_options(scheme)
        except ValueError as e:
            raise ConfigValidationError(str(e)) from e

    elif annotation_type == 'tiered_annotation':
        # Validate required fields
        if 'tiers' not in scheme:
            raise ConfigValidationError(f"{path} missing 'tiers' field for tiered_annotation")
        if not isinstance(scheme['tiers'], list):
            raise ConfigValidationError(f"{path}.tiers must be a list")
        if not scheme['tiers']:
            raise ConfigValidationError(f"{path}.tiers cannot be empty")

        if 'source_field' not in scheme:
            raise ConfigValidationError(f"{path} missing 'source_field' field for tiered_annotation")

        # Validate media_type
        media_type = scheme.get('media_type', 'audio')
        if media_type not in ['audio', 'video']:
            raise ConfigValidationError(f"{path}.media_type must be 'audio' or 'video'")

        # Validate tiers
        tier_names = set()
        valid_tier_types = ['independent', 'dependent']
        valid_constraint_types = ['time_subdivision', 'included_in', 'symbolic_association', 'symbolic_subdivision', 'none']

        for i, tier in enumerate(scheme['tiers']):
            tier_path = f"{path}.tiers[{i}]"

            if not isinstance(tier, dict):
                raise ConfigValidationError(f"{tier_path} must be a dictionary")

            if 'name' not in tier:
                raise ConfigValidationError(f"{tier_path} missing 'name' field")

            tier_name = tier['name']
            if tier_name in tier_names:
                raise ConfigValidationError(f"{tier_path} duplicate tier name: '{tier_name}'")
            tier_names.add(tier_name)

            # Validate tier_type
            tier_type = tier.get('tier_type', 'independent')
            if tier_type not in valid_tier_types:
                raise ConfigValidationError(f"{tier_path}.tier_type must be one of: {valid_tier_types}")

            # Validate dependent tier requirements
            if tier_type == 'dependent':
                if 'parent_tier' not in tier:
                    raise ConfigValidationError(f"{tier_path} dependent tier must have 'parent_tier'")

            # Validate constraint_type
            constraint_type = tier.get('constraint_type', 'none')
            if constraint_type not in valid_constraint_types:
                raise ConfigValidationError(f"{tier_path}.constraint_type must be one of: {valid_constraint_types}")

            if 'point' in tier and not isinstance(tier['point'], bool):
                raise ConfigValidationError(f"{tier_path}.point must be true or false")
            if tier.get('point') and tier_type == 'dependent':
                raise ConfigValidationError(
                    f"{tier_path} is a point tier, so it must be independent: a point has "
                    f"no duration to fit inside a parent annotation")

        # value_type / suggestions / suggestions_only, music_role, tap keys,
        # click: the generator's own checks.
        from potato.server_utils.schemas.tiered_annotation import _process_tiers, check_point_keys
        try:
            check_point_keys(_process_tiers([t for t in scheme['tiers'] if isinstance(t, dict)]))
        except ValueError as e:
            raise ConfigValidationError(f"{path}.tiers: {e}")

        # Validate parent_tier references (second pass)
        for i, tier in enumerate(scheme['tiers']):
            parent = tier.get('parent_tier')
            if parent and parent not in tier_names:
                raise ConfigValidationError(f"{path}.tiers[{i}] references unknown parent_tier: '{parent}'")
            if parent and parent == tier['name']:
                raise ConfigValidationError(f"{path}.tiers[{i}] cannot be its own parent")
            if parent and any(t.get('name') == parent and t.get('point')
                              for t in scheme['tiers']):
                raise ConfigValidationError(
                    f"{path}.tiers[{i}] cannot depend on point tier '{parent}': a point "
                    f"has no duration to subdivide")

        # Validate optional numeric fields
        if 'tier_height' in scheme:
            if not isinstance(scheme['tier_height'], int) or scheme['tier_height'] < 20:
                raise ConfigValidationError(f"{path}.tier_height must be an integer >= 20")

    elif annotation_type == 'pairwise':
        # Validate mode
        valid_modes = ['binary', 'scale', 'multi_dimension']
        mode = scheme.get('mode', 'binary')
        if mode not in valid_modes:
            raise ConfigValidationError(f"{path}.mode must be one of: {valid_modes}")

        # Validate labels if provided
        if 'labels' in scheme:
            if not isinstance(scheme['labels'], list):
                raise ConfigValidationError(f"{path}.labels must be a list")
            if len(scheme['labels']) < 2:
                raise ConfigValidationError(f"{path}.labels must have at least 2 items (for A and B)")

        # Validate scale configuration for scale mode
        if mode == 'scale':
            scale = scheme.get('scale', {})
            if not isinstance(scale, dict):
                raise ConfigValidationError(f"{path}.scale must be a dictionary")

            # Validate min/max values
            min_val = scale.get('min', -3)
            max_val = scale.get('max', 3)
            if not isinstance(min_val, (int, float)) or not isinstance(max_val, (int, float)):
                raise ConfigValidationError(f"{path}.scale.min and scale.max must be numbers")
            if min_val >= max_val:
                raise ConfigValidationError(f"{path}.scale.min must be less than scale.max")

            # Validate step
            step = scale.get('step', 1)
            if not isinstance(step, (int, float)) or step <= 0:
                raise ConfigValidationError(f"{path}.scale.step must be a positive number")

            # Validate scale labels if provided
            if 'labels' in scale:
                scale_labels = scale['labels']
                if not isinstance(scale_labels, dict):
                    raise ConfigValidationError(f"{path}.scale.labels must be a dictionary")

        # Validate multi_dimension mode
        if mode == 'multi_dimension':
            dimensions = scheme.get('dimensions', [])
            if not isinstance(dimensions, list) or not dimensions:
                raise ConfigValidationError(f"{path}.dimensions must be a non-empty list for multi_dimension mode")
            for i, dim in enumerate(dimensions):
                if not isinstance(dim, dict):
                    raise ConfigValidationError(f"{path}.dimensions[{i}] must be a dictionary")
                if 'name' not in dim:
                    raise ConfigValidationError(f"{path}.dimensions[{i}] must have a 'name' field")

    elif annotation_type == 'bws':
        # Validate tuple_size
        if 'tuple_size' in scheme:
            if (not isinstance(scheme['tuple_size'], int) or isinstance(scheme['tuple_size'], bool)
                    or scheme['tuple_size'] < 2):
                raise ConfigValidationError(f"{path}.tuple_size must be an integer >= 2")
        # options_field: best and worst of each item's own options.
        from potato.server_utils.bws_options import scheme_problem as _bws_problem
        _problem = _bws_problem(scheme)
        if _problem:
            raise ConfigValidationError(f"{path}: {_problem}")
        if scheme.get('options_field') and scheme.get('tuple_size', 4) > 26:
            raise ConfigValidationError(f"{path}.tuple_size can be at most 26 with options_field")

    elif annotation_type == 'soft_label':
        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing 'labels' field for soft_label annotation type")
        if not isinstance(scheme['labels'], list) or not scheme['labels']:
            raise ConfigValidationError(f"{path}.labels must be a non-empty list")
        if 'total' in scheme:
            if not isinstance(scheme['total'], int) or scheme['total'] < 1:
                raise ConfigValidationError(f"{path}.total must be a positive integer")

    elif annotation_type == 'confidence':
        if 'scale_type' in scheme:
            if scheme['scale_type'] not in ['likert', 'slider']:
                raise ConfigValidationError(f"{path}.scale_type must be 'likert' or 'slider'")
        if 'scale_points' in scheme:
            if not isinstance(scheme['scale_points'], int) or scheme['scale_points'] < 2:
                raise ConfigValidationError(f"{path}.scale_points must be an integer >= 2")

    elif annotation_type == 'constant_sum':
        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing 'labels' field for constant_sum annotation type")
        if not isinstance(scheme['labels'], list) or not scheme['labels']:
            raise ConfigValidationError(f"{path}.labels must be a non-empty list")
        if 'total_points' in scheme:
            if not isinstance(scheme['total_points'], int) or scheme['total_points'] < 1:
                raise ConfigValidationError(f"{path}.total_points must be a positive integer")

        # Both constraints are enforced at the widget, and they could
        # contradict each other. Four labels, 10 points, `min_per_item: 5`:
        # filling the declared minimum in every box -- the only thing each
        # input's `min="5"` allows -- gives "Allocated: 20 / 10, Remaining:
        # -10". There is no allocation that satisfies both, so the form cannot
        # be completed at all.
        total = scheme.get('total_points', 100)
        minimum = scheme.get('min_per_item', 0)
        if (isinstance(total, int) and isinstance(minimum, (int, float))
                and isinstance(scheme.get('labels'), list)):
            floor = minimum * len(scheme['labels'])
            if floor > total:
                raise ConfigValidationError(
                    f"{path} cannot be completed: min_per_item {minimum} "
                    f"across {len(scheme['labels'])} labels needs at least "
                    f"{floor} points, but total_points is {total}")

    elif annotation_type == 'semantic_differential':
        if 'pairs' not in scheme:
            raise ConfigValidationError(f"{path} missing 'pairs' field for semantic_differential annotation type")
        if not isinstance(scheme['pairs'], list) or not scheme['pairs']:
            raise ConfigValidationError(f"{path}.pairs must be a non-empty list")
        for i, pair in enumerate(scheme['pairs']):
            if not isinstance(pair, list) or len(pair) != 2:
                raise ConfigValidationError(f"{path}.pairs[{i}] must be a list of exactly two strings")

    elif annotation_type == 'ranking':
        if 'labels' not in scheme:
            raise ConfigValidationError(f"{path} missing 'labels' field for ranking annotation type")
        if not isinstance(scheme['labels'], list) or not scheme['labels']:
            raise ConfigValidationError(f"{path}.labels must be a non-empty list")
        from potato.server_utils.schemas.ranking import validate_ranking_scheme
        try:
            validate_ranking_scheme(scheme)
        except ValueError as e:
            raise ConfigValidationError(f"{path}: {e}") from e

    elif annotation_type == 'range_slider':
        if 'min_value' in scheme and 'max_value' in scheme:
            if not isinstance(scheme['min_value'], (int, float)) or not isinstance(scheme['max_value'], (int, float)):
                raise ConfigValidationError(f"{path}.min_value and max_value must be numbers")
            if scheme['min_value'] >= scheme['max_value']:
                raise ConfigValidationError(f"{path}.min_value must be less than max_value")

    elif annotation_type == 'hierarchical_multiselect':
        # Either an explicit taxonomy or a built-in preset (e.g. MAST) is required.
        # taxonomy_file is resolved into taxonomy by
        # normalize_config_before_validation; a caller that validates without
        # normalizing still has the file reference here.
        preset = scheme.get('taxonomy_preset')
        taxonomy_file = scheme.get('taxonomy_file')
        if 'taxonomy' not in scheme and not preset and not taxonomy_file:
            raise ConfigValidationError(
                f"{path} requires 'taxonomy', 'taxonomy_preset' or 'taxonomy_file' "
                f"for hierarchical_multiselect annotation type")
        if 'taxonomy' not in scheme and not preset:
            if not isinstance(taxonomy_file, str):
                raise ConfigValidationError(f"{path}.taxonomy_file must be a path")
        elif preset:
            from potato.server_utils.failure_taxonomy import TAXONOMY_PRESETS
            if str(preset).strip().lower() not in TAXONOMY_PRESETS:
                raise ConfigValidationError(
                    f"{path}.taxonomy_preset '{preset}' is not a known preset "
                    f"(available: {', '.join(sorted(TAXONOMY_PRESETS))})")
        elif not isinstance(scheme['taxonomy'], dict) or not scheme['taxonomy']:
            raise ConfigValidationError(f"{path}.taxonomy must be a non-empty dictionary")
        _validate_max_selections(scheme, path, None)

    elif annotation_type == 'vas':
        if 'min_value' in scheme and 'max_value' in scheme:
            if not isinstance(scheme['min_value'], (int, float)) or not isinstance(scheme['max_value'], (int, float)):
                raise ConfigValidationError(f"{path}.min_value and max_value must be numbers")
            if scheme['min_value'] >= scheme['max_value']:
                raise ConfigValidationError(f"{path}.min_value must be less than max_value")

    elif annotation_type == 'rubric_eval':
        if 'criteria' not in scheme:
            raise ConfigValidationError(f"{path} missing 'criteria' field for rubric_eval annotation type")
        if not isinstance(scheme['criteria'], list) or not scheme['criteria']:
            raise ConfigValidationError(f"{path}.criteria must be a non-empty list")
        for i, crit in enumerate(scheme['criteria']):
            if not isinstance(crit, dict) or 'name' not in crit:
                raise ConfigValidationError(f"{path}.criteria[{i}] must be a dict with 'name'")
        if 'scale_points' in scheme:
            if not isinstance(scheme['scale_points'], int) or scheme['scale_points'] < 2:
                raise ConfigValidationError(f"{path}.scale_points must be an integer >= 2")

    elif annotation_type == 'cursor_reveal':
        from potato.server_utils.schemas.cursor_reveal import settings_problem as _cr_problem
        problem = _cr_problem(scheme)
        if problem:
            raise ConfigValidationError(f"{path}: {problem}")

    elif annotation_type == 'retrieval_relevance':
        from potato.server_utils.schemas.retrieval_relevance import settings_problem as _rr_problem
        problem = _rr_problem(scheme)
        if problem:
            raise ConfigValidationError(f"{path}: {problem}")

    elif annotation_type == 'tap_along':
        from potato.server_utils.schemas.tap_along import settings_problem as _tap_problem
        problem = _tap_problem(scheme)
        if problem:
            raise ConfigValidationError(f"{path}: {problem}")

    elif annotation_type == 'click_reveal':
        from potato.server_utils.schemas.click_reveal import settings_problem
        problem = settings_problem(scheme)
        if problem:
            raise ConfigValidationError(f"{path}: {problem}")

    elif annotation_type == 'record_audio':
        for key in ('max_seconds', 'min_seconds'):
            value = scheme.get(key)
            if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool)
                                      or value < 0 or (key == 'max_seconds' and value == 0)):
                raise ConfigValidationError(f"{path}.{key} must be a positive number of seconds")
        if scheme.get('max_seconds') is not None and scheme['max_seconds'] > 600:
            raise ConfigValidationError(f"{path}.max_seconds can be at most 600")
        if (scheme.get('min_seconds') or 0) >= (scheme.get('max_seconds') or 60):
            raise ConfigValidationError(f"{path}.min_seconds must be less than max_seconds")
        if 'allow_rerecord' in scheme and not isinstance(scheme['allow_rerecord'], bool):
            raise ConfigValidationError(f"{path}.allow_rerecord must be true or false")

    elif annotation_type == 'error_span':
        # error_types is optional: without it the annotator marks severity
        # alone (Contrastive ESA).
        error_types = scheme.get('error_types')
        if error_types is None:
            error_types = []
        if not isinstance(error_types, list):
            raise ConfigValidationError(f"{path}.error_types must be a list")
        type_names = set()
        for i, et in enumerate(error_types):
            if not isinstance(et, dict) or 'name' not in et:
                raise ConfigValidationError(f"{path}.error_types[{i}] must be a dict with 'name'")
            name = str(et['name'])
            if '::' in name or not name.strip():
                raise ConfigValidationError(
                    f"{path}.error_types[{i}].name must be non-empty and cannot contain '::'")
            if name in type_names:
                raise ConfigValidationError(f"{path}.error_types names '{name}' twice")
            type_names.add(name)
            subtypes = et.get('subtypes')
            if subtypes is not None and (not isinstance(subtypes, list) or not all(
                    isinstance(st, str) and st.strip() and '::' not in st for st in subtypes)):
                raise ConfigValidationError(
                    f"{path}.error_types[{i}].subtypes must be a list of names without '::'")
        severities = scheme.get('severities')
        if severities is not None:
            if not isinstance(severities, list) or not severities:
                raise ConfigValidationError(f"{path}.severities must be a non-empty list")
            for i, sev in enumerate(severities):
                weight = sev.get('weight') if isinstance(sev, dict) else None
                if (not isinstance(sev, dict) or not str(sev.get('name') or '').strip()
                        or isinstance(weight, bool) or not isinstance(weight, (int, float))):
                    raise ConfigValidationError(
                        f"{path}.severities[{i}] must be {{name, weight}} with a numeric weight")

    elif annotation_type == 'trajectory_eval':
        # The generator would turn a bad value into an error card on the page,
        # which `potato validate` cannot see; refuse it here instead.
        if scheme.get('step_notes') is not None:
            from potato.server_utils.schemas.trajectory_eval import step_notes_mode
            try:
                step_notes_mode(scheme)
            except ValueError as exc:
                raise ConfigValidationError(f"{path}.step_notes: {exc}")

    elif annotation_type == 'card_sort':
        mode = scheme.get('mode', 'closed')
        if mode not in ['open', 'closed']:
            raise ConfigValidationError(f"{path}.mode must be 'open' or 'closed'")
        if mode == 'closed':
            if 'groups' not in scheme:
                raise ConfigValidationError(f"{path} missing 'groups' field for card_sort in closed mode")
            if not isinstance(scheme['groups'], list) or not scheme['groups']:
                raise ConfigValidationError(f"{path}.groups must be a non-empty list for closed mode")

    elif annotation_type == 'conjoint':
        if 'attributes' not in scheme and 'profiles_field' not in scheme:
            raise ConfigValidationError(f"{path} requires 'attributes' or 'profiles_field' for conjoint annotation type")
        if 'attributes' in scheme:
            if not isinstance(scheme['attributes'], list) or not scheme['attributes']:
                raise ConfigValidationError(f"{path}.attributes must be a non-empty list")
            for i, attr in enumerate(scheme['attributes']):
                if not isinstance(attr, dict) or 'name' not in attr:
                    raise ConfigValidationError(f"{path}.attributes[{i}] must be a dict with 'name'")
        if 'profiles_per_set' in scheme:
            if not isinstance(scheme['profiles_per_set'], int) or scheme['profiles_per_set'] < 2:
                raise ConfigValidationError(f"{path}.profiles_per_set must be an integer >= 2")

    # Validate display_logic if present
    if 'display_logic' in scheme:
        validate_display_logic_structure(scheme['display_logic'], path)


def _validate_survey_experiment(scheme: Dict[str, Any], path: str) -> None:
    if scheme['annotation_type'] == 'list_experiment':
        items = scheme.get('items')
        if not isinstance(items, list) or len(items) < 2 or not all(
                isinstance(i, str) and i.strip() for i in items):
            raise ConfigValidationError(f"{path}.items must list at least two statements")
        if not (isinstance(scheme.get('sensitive_item'), str) and scheme['sensitive_item'].strip()):
            raise ConfigValidationError(f"{path}.sensitive_item must be the sensitive statement")
        t = scheme.get('treatment')
        if not (isinstance(t, dict) and t.get('factor') and t.get('level') is not None):
            raise ConfigValidationError(
                f"{path}.treatment must be {{factor: <conditions factor>, level: <level>}}: "
                "who sees the sensitive statement")
        pos = scheme.get('sensitive_position')
        if pos is not None and (isinstance(pos, bool) or not isinstance(pos, int)
                                or not 0 <= pos <= len(items)):
            raise ConfigValidationError(
                f"{path}.sensitive_position must be 0 to {len(items)} (default: last)")
        return
    method = scheme.get('method', 'forced_response')
    if method not in ('forced_response', 'crosswise'):
        raise ConfigValidationError(f"{path}.method must be forced_response or crosswise")
    if method == 'crosswise':
        p = scheme.get('nonsensitive_prevalence')
        if (isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 < p < 1
                or abs(p - 0.5) < 0.05):
            raise ConfigValidationError(
                f"{path}.nonsensitive_prevalence must be the known probability that the "
                "non-sensitive statement is true, between 0 and 1 and not close to 0.5 "
                "(at 0.5 the design cannot estimate anything)")
        if not (isinstance(scheme.get('nonsensitive_statement'), str)
                and scheme['nonsensitive_statement'].strip()):
            raise ConfigValidationError(f"{path}.nonsensitive_statement is required for crosswise")
        return
    given = [k for k in ('p_truth', 'p_yes', 'p_no') if k in scheme]
    if given:
        if len(given) != 3 or any(isinstance(scheme[k], bool) or not isinstance(scheme[k], (int, float))
                                  or not 0 <= scheme[k] <= 1 for k in given):
            raise ConfigValidationError(f"{path}: give all of p_truth, p_yes, p_no, each 0 to 1")
        if abs(sum(scheme[k] for k in given) - 1) > 1e-6:
            raise ConfigValidationError(f"{path}: p_truth + p_yes + p_no must be 1")
        if scheme['p_truth'] <= 0:
            raise ConfigValidationError(f"{path}.p_truth must be above 0")
        if not scheme.get('randomizer'):
            raise ConfigValidationError(
                f"{path}: with your own probabilities, describe the randomizer in `randomizer` "
                "(the default text states the default probabilities)")


def _validate_listening_test(scheme: Dict[str, Any], path: str) -> None:
    from potato.listening.plan import METHODS, SCALES
    method = scheme.get("method", "mushra")
    if method not in METHODS:
        raise ConfigValidationError(
            f"{path}.method must be one of {', '.join(METHODS)}, got {method!r}")
    for key in ("stimuli_field", "reference_field", "condition_field"):
        if key in scheme and not (isinstance(scheme[key], str) and scheme[key]):
            raise ConfigValidationError(f"{path}.{key} must be the name of an item field")
    anchors = scheme.get("anchors")
    if anchors is not None:
        if method != "mushra":
            raise ConfigValidationError(f"{path}.anchors applies to method: mushra only")
        if (not isinstance(anchors, list) or not anchors
                or not all(isinstance(a, int) and not isinstance(a, bool) and 500 <= a <= 20000
                           for a in anchors)):
            raise ConfigValidationError(
                f"{path}.anchors must be a list of low-pass cut-offs in Hz (500 to 20000), "
                "such as [3500, 7000]")
    for key in ("hidden_reference", "loop", "require_full_playback", "require_all_played",
                "require_one_at_100", "allow_replay"):
        if key in scheme and not isinstance(scheme[key], bool):
            raise ConfigValidationError(f"{path}.{key} must be true or false")
    labels = scheme.get("scale_labels")
    if labels is not None:
        expected = len(SCALES.get(method, []))
        if method in ("mushra", "bs1116", "p835", "abx") or expected == 0:
            raise ConfigValidationError(f"{path}.scale_labels applies to acr, dcr and ccr only")
        if (not isinstance(labels, list) or len(labels) != expected
                or not all(isinstance(l, str) and l.strip() for l in labels)):
            raise ConfigValidationError(
                f"{path}.scale_labels must be {expected} labels, best first, for method {method}")


def _validate_interlinear_gloss(scheme: Dict[str, Any], path: str) -> None:
    from potato.igt import resolve_abbreviations
    from potato.server_utils.unicode_names import is_config_name
    for key in ("source_field", "morphemes_field", "gloss_field", "translation_field",
                "language", "metalanguage"):
        if key in scheme and not (isinstance(scheme[key], str) and scheme[key].strip()):
            raise ConfigValidationError(f"{path}.{key} must be a non-empty string")
    tiers = scheme.get("tiers")
    if tiers is not None:
        if (not isinstance(tiers, list)
                or not all(is_config_name(t, first="_", max_len=200) for t in tiers)):
            raise ConfigValidationError(
                f"{path}.tiers must be a list of tier names such as [pos, notes]")
        reserved = sorted({"word", "morphemes", "gloss"} & set(tiers))
        if reserved:
            raise ConfigValidationError(
                f"{path}.tiers may not use {', '.join(reserved)}: those lines are always shown")
        if len(set(tiers)) != len(tiers):
            raise ConfigValidationError(f"{path}.tiers names a tier twice")
    if "show_translation" in scheme and not isinstance(scheme["show_translation"], bool):
        raise ConfigValidationError(f"{path}.show_translation must be true or false")
    if "abbreviations" in scheme:
        spec = scheme["abbreviations"]
        if isinstance(spec, str) and spec.strip().lower() != "leipzig":
            raise ConfigValidationError(
                f"{path}.abbreviations must be 'leipzig', a list of labels or a mapping of "
                f"label to meaning, got {spec!r}")
        try:
            resolve_abbreviations(spec)
        except ValueError as exc:
            raise ConfigValidationError(f"{path}.{exc}") from None


def _validate_incentive_scheme(scheme: Dict[str, Any], path: str) -> None:
    from potato.server_utils.schemas.incentive_schemes import validate_incentive_scheme
    try:
        validate_incentive_scheme(scheme)
    except ValueError as e:
        raise ConfigValidationError(f"{path} ({scheme['annotation_type']}): {e}")


def _validate_ego_network(scheme: Dict[str, Any], path: str) -> None:
    """The page builds from the same normalization, so what passes here renders."""
    from potato.server_utils.schemas.ego_network import EgoNetworkConfigError, normalize_scheme
    try:
        normalize_scheme(scheme)
    except EgoNetworkConfigError as e:
        raise ConfigValidationError(f"{path} (ego_network): {e}")


def _validate_cultural_domain_scheme(scheme: Dict[str, Any], path: str) -> None:
    """free_list and triad_test: the checks live beside each generator."""
    if scheme['annotation_type'] == 'free_list':
        from potato.server_utils.schemas.free_list import validate_scheme
    else:
        from potato.server_utils.schemas.triad_test import validate_scheme
    try:
        validate_scheme(scheme)
    except ValueError as e:
        raise ConfigValidationError(f"{path} ({scheme['annotation_type']}): {e}")


def _validate_affect_grid(scheme: Dict[str, Any], path: str) -> None:
    """affect_grid on its own: axes, shape, labels, steps and `continuous`.
    That continuous.display_field names an audio or video field is checked
    with the whole config, in _validate_viewer_displays."""
    from potato.server_utils.schemas.affect_grid import validate_scheme
    try:
        validate_scheme(scheme)
    except ValueError as e:
        raise ConfigValidationError(f"{path} (affect_grid): {e}")


_HEX_COLOUR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")


def _check_label_colour(entry: Dict[str, Any], path: str) -> None:
    """A label's colour goes into a style attribute: a hex colour only."""
    colour = entry.get('color')
    if colour is not None and not (isinstance(colour, str) and _HEX_COLOUR.fullmatch(colour)):
        raise ConfigValidationError(f"{path}.color must be a hex colour such as \"#4e79a7\", not {colour!r}")


def _validate_music_score(scheme: Dict[str, Any], path: str) -> None:
    """Music scores: labels and options. Whether Verovio is installed is
    checked with the whole config, in _validate_viewer_displays."""
    from potato.server_utils.schemas.music_score import validate_scheme
    errors = validate_scheme(scheme, path)
    for i, entry in enumerate(scheme.get('labels') or []):
        if isinstance(entry, dict):
            extra = set(entry) - {'name', 'color'}
            if extra:
                errors.append(f"{path}.labels[{i}] has unknown key(s) {sorted(extra)}; "
                              f"a label takes name and color")
            elif isinstance(entry.get('color'), str):
                try:
                    _check_label_colour(entry, f"{path}.labels[{i}]")
                except ConfigValidationError as e:
                    errors.append(str(e))
    if errors:
        raise ConfigValidationError("; ".join(errors))


def _validate_sequence_alignment(scheme: Dict[str, Any], path: str) -> None:
    """Alignments: region labels, colour scheme and sizes."""
    from potato.server_utils.schemas.sequence_alignment import COLOR_SCHEMES
    labels = scheme.get('region_labels')
    if not isinstance(labels, list) or not labels:
        raise ConfigValidationError(f"{path}.region_labels must be a non-empty list of labels")
    names = []
    for i, entry in enumerate(labels):
        name = entry.get('name') if isinstance(entry, dict) else entry
        if not isinstance(name, str) or not name.strip():
            raise ConfigValidationError(
                f"{path}.region_labels[{i}] must be a label name, or {{name: ..., color: ...}}")
        if isinstance(entry, dict):
            if set(entry) - {'name', 'color'}:
                raise ConfigValidationError(
                    f"{path}.region_labels[{i}] has unknown key(s) {sorted(set(entry) - {'name', 'color'})}; "
                    f"a label takes name and color")
            _check_label_colour(entry, f"{path}.region_labels[{i}]")
        names.append(name.strip())
    if len(set(names)) != len(names):
        raise ConfigValidationError(f"{path}.region_labels names a label twice")
    colour = scheme.get('color_scheme', 'clustal2')
    if colour not in COLOR_SCHEMES:
        raise ConfigValidationError(f"{path}.color_scheme must be one of {list(COLOR_SCHEMES)}, not {colour!r}")
    if 'alignment_field' in scheme and (not isinstance(scheme['alignment_field'], str)
                                        or not scheme['alignment_field'].strip()):
        raise ConfigValidationError(f"{path}.alignment_field must be a field name")
    for key, lo, hi in (('tile_height', 10, 60), ('label_width', 0, 600)):
        v = scheme.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi):
            raise ConfigValidationError(f"{path}.{key} must be a number of pixels from {lo} to {hi}")


def _validate_web_replay(scheme: Dict[str, Any], path: str) -> None:
    """Web session replay: segment labels, where the recording is, and
    whether the replay may fetch the recorded site's resources."""
    labels = scheme.get('segment_labels')
    if not isinstance(labels, list) or not labels:
        raise ConfigValidationError(f"{path}.segment_labels must be a non-empty list of labels")
    names = []
    for i, entry in enumerate(labels):
        name = entry.get('name') if isinstance(entry, dict) else entry
        if not isinstance(name, str) or not name.strip():
            raise ConfigValidationError(
                f"{path}.segment_labels[{i}] must be a label name, or {{name: ..., color: ...}}")
        if isinstance(entry, dict):
            if set(entry) - {'name', 'color'}:
                raise ConfigValidationError(
                    f"{path}.segment_labels[{i}] has unknown key(s) {sorted(set(entry) - {'name', 'color'})}; "
                    f"a label takes name and color")
            _check_label_colour(entry, f"{path}.segment_labels[{i}]")
        names.append(name.strip())
    if len(set(names)) != len(names):
        raise ConfigValidationError(f"{path}.segment_labels names a label twice")
    if 'external_resources' in scheme and not isinstance(scheme['external_resources'], bool):
        raise ConfigValidationError(f"{path}.external_resources must be true or false")
    if 'events_field' in scheme and (not isinstance(scheme['events_field'], str)
                                     or not scheme['events_field'].strip()):
        raise ConfigValidationError(f"{path}.events_field must be a field name")
    height = scheme.get('height')
    if height is not None and (isinstance(height, bool) or not isinstance(height, int)
                               or not 200 <= height <= 2000):
        raise ConfigValidationError(f"{path}.height must be a number of pixels from 200 to 2000")


def _validate_phylo_tree(scheme: Dict[str, Any], path: str) -> None:
    """Phylogenetic trees: the branch labels, which end up inside Newick."""
    from potato.server_utils.schemas.phylo_tree import NEWICK_RESERVED, TREE_LAYOUTS
    labels = scheme.get('branch_labels')
    if not isinstance(labels, list) or not labels:
        raise ConfigValidationError(f"{path}.branch_labels must be a non-empty list of labels")
    names = []
    for i, entry in enumerate(labels):
        name = entry.get('name') if isinstance(entry, dict) else entry
        if not isinstance(name, str) or not name.strip():
            raise ConfigValidationError(
                f"{path}.branch_labels[{i}] must be a label name, or {{name: ..., color: ...}}")
        if isinstance(entry, dict) and set(entry) - {'name', 'color'}:
            raise ConfigValidationError(
                f"{path}.branch_labels[{i}] has unknown key(s) {sorted(set(entry) - {'name', 'color'})}; "
                f"a label takes name and color")
        if isinstance(entry, dict):
            _check_label_colour(entry, f"{path}.branch_labels[{i}]")
        bad = sorted(set(name) & NEWICK_RESERVED)
        if bad or any(c.isspace() for c in name):
            raise ConfigValidationError(
                f"{path}.branch_labels[{i}] '{name}': a label is written into the tagged Newick, "
                f"so it cannot contain spaces or any of {''.join(sorted(NEWICK_RESERVED))}")
        names.append(name)
    if len(set(names)) != len(names):
        raise ConfigValidationError(f"{path}.branch_labels names a label twice")
    layout = scheme.get('tree_layout', 'linear')
    if layout not in TREE_LAYOUTS:
        raise ConfigValidationError(f"{path}.tree_layout must be one of {list(TREE_LAYOUTS)}, not {layout!r}")
    for key in ('align_tips', 'show_branch_lengths'):
        if key in scheme and not isinstance(scheme[key], bool):
            raise ConfigValidationError(f"{path}.{key} must be true or false")
    if 'tree_field' in scheme and (not isinstance(scheme['tree_field'], str)
                                   or not scheme['tree_field'].strip()):
        raise ConfigValidationError(f"{path}.tree_field must be a field name")
    height = scheme.get('height')
    if height is not None and (isinstance(height, bool) or not isinstance(height, int)
                               or not 150 <= height <= 3000):
        raise ConfigValidationError(f"{path}.height must be a number of pixels from 150 to 3000")


def _validate_graph_annotation(scheme: Dict[str, Any], path: str) -> None:
    """Graph annotation: the label sets, the layout and where the graph is."""
    from potato.server_utils.schemas.graph_annotation import LAYOUTS
    for key in ('node_labels', 'edge_labels'):
        labels = scheme.get(key)
        if labels is None:
            continue
        if not isinstance(labels, list) or not labels:
            raise ConfigValidationError(f"{path}.{key} must be a non-empty list of labels")
        names = []
        for i, entry in enumerate(labels):
            name = entry.get('name') if isinstance(entry, dict) else entry
            if not isinstance(name, str) or not name.strip():
                raise ConfigValidationError(
                    f"{path}.{key}[{i}] must be a label name, or {{name: ..., color: ...}}")
            if isinstance(entry, dict):
                unknown = set(entry) - {'name', 'color'}
                if unknown:
                    raise ConfigValidationError(
                        f"{path}.{key}[{i}] has unknown key(s) {sorted(unknown)}; a label takes "
                        f"name and color")
                _check_label_colour(entry, f"{path}.{key}[{i}]")
            names.append(name.strip())
        if len(set(names)) != len(names):
            raise ConfigValidationError(f"{path}.{key} names a label twice")
    if not (scheme.get('node_labels') or scheme.get('edge_labels') or scheme.get('allow_add_edges')):
        raise ConfigValidationError(
            f"{path}: give node_labels, edge_labels or allow_add_edges: true; otherwise there is "
            f"nothing to annotate")
    from potato.graphs.formats import FORMATS
    gfmt = scheme.get('graph_format', 'auto')
    if gfmt != 'auto' and gfmt not in FORMATS:
        raise ConfigValidationError(
            f"{path}.graph_format must be 'auto' or one of {list(FORMATS)}, not {gfmt!r}")
    layout = scheme.get('graph_layout', 'cose')
    if layout not in LAYOUTS:
        raise ConfigValidationError(
            f"{path}.graph_layout must be one of {list(LAYOUTS)}, not {layout!r}")
    for key in ('allow_add_edges', 'directed'):
        if key in scheme and not isinstance(scheme[key], bool):
            raise ConfigValidationError(f"{path}.{key} must be true or false")
    for key in ('graph_field', 'node_caption_field'):
        if key in scheme and (not isinstance(scheme[key], str) or not scheme[key].strip()):
            raise ConfigValidationError(f"{path}.{key} must be a field name")
    height = scheme.get('height')
    if height is not None and (isinstance(height, bool) or not isinstance(height, int)
                               or not 150 <= height <= 2000):
        raise ConfigValidationError(f"{path}.height must be a number of pixels from 150 to 2000")


def _reject_shown_answer_fields(config_data: Dict[str, Any], schemes: List[Any]) -> None:
    """A math_input answer_field is taken out of every item the page receives.
    Naming the item's text, its id, or a displayed field would hide that from
    the annotator instead of the key."""
    props = config_data.get('item_properties') or {}
    shown = {str(props[k]): f"item_properties.{k}" for k in ('text_key', 'id_key') if props.get(k)}
    display = config_data.get('instance_display')
    for f in (display.get('fields') or []) if isinstance(display, dict) else []:
        if isinstance(f, dict) and f.get('key'):
            shown.setdefault(str(f['key']), "an instance_display field")
    for i, scheme in enumerate(schemes):
        if not (isinstance(scheme, dict) and scheme.get('annotation_type') == 'math_input'):
            continue
        field = scheme.get('answer_field')
        if isinstance(field, str) and field in shown:
            raise ConfigValidationError(
                f"annotation_schemes[{i}].answer_field '{field}' is {shown[field]}. The answer "
                f"field is removed from what the page receives, so annotators would not see it; "
                f"put the key in a field of its own")


def _validate_math_input(scheme: Dict[str, Any], path: str) -> None:
    """Typed math answers: the key, how it is compared, and the keyboard."""
    from potato.server_utils.schemas.math_input import KEYBOARD_MODES, SCORING_MODES
    scoring = scheme.get('scoring', 'latex')
    if scoring not in SCORING_MODES:
        raise ConfigValidationError(
            f"{path}.scoring must be one of {list(SCORING_MODES)}, not {scoring!r}")
    tol = scheme.get('tolerance')
    if tol is not None and (isinstance(tol, bool) or not isinstance(tol, (int, float))
                            or not math.isfinite(tol) or tol < 0):
        raise ConfigValidationError(f"{path}.tolerance must be a finite number of 0 or more")
    keyboard = scheme.get('virtual_keyboard', 'auto')
    if keyboard not in KEYBOARD_MODES:
        raise ConfigValidationError(
            f"{path}.virtual_keyboard must be one of {list(KEYBOARD_MODES)}, not {keyboard!r}")
    if 'answer_field' in scheme and (not isinstance(scheme['answer_field'], str)
                                     or not scheme['answer_field'].strip()):
        raise ConfigValidationError(f"{path}.answer_field must be an item field name")
    answer = scheme.get('answer')
    if answer is not None and not (isinstance(answer, (str, int, float)) and not isinstance(answer, bool)
                                   or (isinstance(answer, list) and answer
                                       and all(isinstance(a, (str, int, float)) and not isinstance(a, bool)
                                               for a in answer))):
        raise ConfigValidationError(
            f"{path}.answer must be an accepted answer (text or a number), or a list of them")
    if answer is not None:
        from potato.server_utils.schemas.cloze import parse_number
        answers = answer if isinstance(answer, list) else [answer]
        if any(not str(a).strip() for a in answers):
            raise ConfigValidationError(f"{path}.answer has an empty answer")
        if scoring == 'numeric' and all(parse_number(str(a)) is None for a in answers):
            raise ConfigValidationError(
                f"{path}.answer: scoring: numeric needs an answer with a value "
                f"(3, 0.5, \\frac{{1}}{{2}}); none of {answers!r} has one")
    if 'placeholder' in scheme and not isinstance(scheme['placeholder'], str):
        raise ConfigValidationError(f"{path}.placeholder must be text")


def _validate_gene_model(scheme: Dict[str, Any], path: str) -> None:
    """Gene model curation: where the candidates, the locus and the
    reference come from. The files are read when an item is opened."""
    ref = scheme.get('reference')
    if ref is not None:
        if isinstance(ref, dict):
            unknown = set(ref) - {'fasta', 'index'}
            if unknown:
                raise ConfigValidationError(
                    f"{path}.reference has unknown key(s) {sorted(unknown)}; it takes "
                    f"fasta and index")
            if not isinstance(ref.get('fasta'), str) or not ref['fasta'].strip():
                raise ConfigValidationError(
                    f"{path}.reference.fasta must name the genome's FASTA file (its .fai "
                    f"index next to it)")
            if 'index' in ref and (not isinstance(ref['index'], str) or not ref['index']):
                raise ConfigValidationError(f"{path}.reference.index must be a file path")
        elif not isinstance(ref, str) or not ref.strip():
            raise ConfigValidationError(
                f"{path}.reference must be a FASTA path or {{fasta: ..., index: ...}}")
    files = scheme.get('candidate_files')
    if files is not None:
        if (not isinstance(files, dict) or not files
                or not all(isinstance(k, str) and k and isinstance(v, str) and v.strip()
                           for k, v in files.items())):
            raise ConfigValidationError(
                f"{path}.candidate_files must map each source's name to a GFF3 or GTF "
                f"file, e.g. {{braker: annotations/braker.gff3}}")
    junctions = scheme.get('junction_files')
    if junctions is not None:
        if (not isinstance(junctions, dict) or not junctions
                or not all(isinstance(k, str) and k and isinstance(v, str) and v.strip()
                           for k, v in junctions.items())):
            raise ConfigValidationError(
                f"{path}.junction_files must map a name to a BED or STAR SJ.out.tab file, "
                f"e.g. {{rnaseq: evidence/junctions.bed}}")
    for key in ('candidates_field', 'locus_field', 'sync_viewer', 'junctions_field'):
        if key in scheme and (not isinstance(scheme[key], str) or not scheme[key].strip()):
            raise ConfigValidationError(f"{path}.{key} must be a field name")
    for key in ('allow_no_gene', 'snap'):
        if key in scheme and not isinstance(scheme[key], bool):
            raise ConfigValidationError(f"{path}.{key} must be true or false")
    if 'height' in scheme and (not isinstance(scheme['height'], int)
                               or isinstance(scheme['height'], bool) or scheme['height'] < 0):
        raise ConfigValidationError(f"{path}.height must be a whole number of pixels")


def _validate_geo_annotation(scheme: Dict[str, Any], path: str) -> None:
    """Maps: labels, task, tools, and a basemap the project supplies or
    configures (no external tiles unless `basemap.tiles` names them)."""
    from potato.geo.scheme import validate_geo_scheme
    try:
        for warning in validate_geo_scheme(scheme, path):
            logger.warning(warning)
    except ValueError as e:
        raise ConfigValidationError(str(e))


def _validate_spectrogram_annotation(scheme: Dict[str, Any], path: str) -> None:
    from potato.server_utils.schemas.spectrogram_annotation import COLORMAPS, FFT_SIZES
    labels = scheme.get("labels")
    if not isinstance(labels, list) or not labels:
        raise ConfigValidationError(f"{path}.labels must be a non-empty list of label names")
    names = [l.get("name") if isinstance(l, dict) else l for l in labels]
    if not all(isinstance(n, str) and n.strip() for n in names):
        raise ConfigValidationError(
            f"{path}.labels: every label needs a name (quote names YAML would read as "
            "true/false or a number)")
    if len(set(names)) != len(names):
        raise ConfigValidationError(f"{path}.labels has a duplicate name")

    def number(key):
        value = scheme.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ConfigValidationError(f"{path}.{key} must be a number of hertz, 0 or more")
        return float(value)

    low, high = number("min_freq"), number("max_freq")
    if low is not None and high is not None and high <= low:
        raise ConfigValidationError(f"{path}.max_freq must be above min_freq")
    if "fft_size" in scheme and scheme["fft_size"] not in FFT_SIZES:
        raise ConfigValidationError(
            f"{path}.fft_size must be one of {', '.join(map(str, FFT_SIZES))}")
    if "colormap" in scheme and scheme["colormap"] not in COLORMAPS:
        raise ConfigValidationError(f"{path}.colormap must be one of {', '.join(COLORMAPS)}")
    for key in ("height", "min_boxes", "max_boxes"):
        value = scheme.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ConfigValidationError(f"{path}.{key} must be a whole number, 0 or more")
    if (scheme.get("min_boxes") is not None and scheme.get("max_boxes") is not None
            and scheme["max_boxes"] < scheme["min_boxes"]):
        raise ConfigValidationError(f"{path}.max_boxes must be at least min_boxes")
    if "source_field" in scheme and not (isinstance(scheme["source_field"], str)
                                         and scheme["source_field"]):
        raise ConfigValidationError(f"{path}.source_field must be the name of an item field")


def _validate_viewer_selection(scheme: Dict[str, Any], path: str) -> None:
    """viewer_selection on its own (labels, counts, viewer_field present).
    Whether viewer_field names a viewer display is checked with the whole
    config, in _validate_viewer_displays."""
    from potato.server_utils.schemas.viewer_selection import validate_scheme
    errors = validate_scheme(scheme, path)
    if errors:
        raise ConfigValidationError("; ".join(errors))


def _validate_viewer_displays(config_data: Dict[str, Any]) -> None:
    """Viewer displays (protein_structure, genome_locus): options, the browser
    bundles they need (naming `potato vendor fetch <name>`), and the display
    field each viewer_selection scheme binds to. Also the Verovio bundle a
    music_score scheme needs."""
    from potato.server_utils.displays.viewer_display import validate_viewer_config
    errors = validate_viewer_config(config_data)
    # music_score engraves with Verovio, a fetched bundle too. Checked here,
    # with the whole config, so that validating one scheme on its own does not
    # depend on what this machine has fetched.
    from potato.server_utils.schemas.music_score import missing_bundle_error, music_schemes
    for scheme in music_schemes(config_data):
        problem = missing_bundle_error(f"annotation_schemes[{scheme.get('name')}]")
        if problem:
            errors.append(problem)
            break
    if errors:
        raise ConfigValidationError("; ".join(errors))


def _validate_microscopy(scheme: Dict[str, Any], path: str) -> None:
    from potato.server_utils.schemas.microscopy import validate_scheme
    problems = validate_scheme(scheme)
    if problems:
        raise ConfigValidationError(f"{path}." + f"; {path}.".join(problems))


def _validate_peak_picking(scheme: Dict[str, Any], path: str) -> None:
    """peak_picking on its own (fields, counts, viewer_field present). That
    viewer_field names a spectrum display is checked with the whole config,
    in _validate_viewer_displays."""
    from potato.server_utils.schemas.peak_picking import validate_scheme
    errors = validate_scheme(scheme, path)
    if errors:
        raise ConfigValidationError("; ".join(errors))


def _validate_label_source(scheme: Dict[str, Any], path: str) -> None:
    """Ontology-backed labels (`label_source`) on radio, multiselect, span or
    image_annotation. The file and its `root` are checked in
    _validate_label_source_files, which knows the task directory."""
    from potato.ontology.source import LabelSourceError, check_label_source
    try:
        check_label_source(scheme, path)
    except LabelSourceError as e:
        raise ConfigValidationError(str(e)) from None
    # Picker-only schemes may leave `labels` out; every generator reads it.
    scheme.setdefault('labels', [])


def _validate_label_source_files(config_data: Dict[str, Any], base_dir: str) -> None:
    """Each `label_source.file` exists inside task_dir, parses as OBO, and
    contains `root` when one is set."""
    from potato.ontology.source import (LabelSourceError, check_label_source_file,
                                        iter_label_source_schemes)
    for path, scheme in iter_label_source_schemes(config_data):
        ls = scheme.get('label_source')
        if not isinstance(ls, dict) or ls.get('service') != 'file' or not ls.get('file'):
            continue
        try:
            resolved = validate_path_security(ls['file'], base_dir)
        except ConfigSecurityError as e:
            raise ConfigSecurityError(f"{path}.label_source.file: {e}") from None
        try:
            check_label_source_file(scheme, path, resolved)
        except LabelSourceError as e:
            raise ConfigValidationError(str(e)) from None


def _validate_chemical_structure(scheme: Dict[str, Any], path: str) -> None:
    """chemical_structure options, and RDKit.js when the scheme asks for it.

    ``rdkit: true`` without the bundle is an error naming the fetch command;
    ``rdkit: auto`` (the default) without it is a warning, because the scheme
    works with OpenChemLib alone (no InChIKey in the browser)."""
    from potato.server_utils.schemas.chemical_structure import validate_scheme
    errors = validate_scheme(scheme, path)
    if errors:
        raise ConfigValidationError("; ".join(errors))
    mode = scheme.get("rdkit", "auto")
    if mode is False:
        return
    from potato import chemistry, vendoring
    if chemistry.rdkit_bundle_installed():
        return
    hint = vendoring.fetch_hint([chemistry.RDKIT_BUNDLE])
    if mode is True:
        raise ConfigValidationError(
            f"{path}.rdkit is true, but the RDKit.js browser library is not installed. "
            f"Install it with `{hint}`, or set rdkit: auto to run with OpenChemLib only.")
    logger.warning(
        f"{path}: RDKit.js is not installed, so the browser does not compute RDKit "
        f"SMILES, InChI or InChIKey or check structures with RDKit (OpenChemLib "
        f"still draws, validates valences and writes the molfile and SMILES). "
        f"Install it with `{hint}`, or set rdkit: false to silence this.")


def _validate_interval_label(scheme: Dict[str, Any], path: str) -> None:
    """interval_label on its own (labels, mode, keys, pre-annotation options)."""
    from potato.server_utils.schemas.interval_label import validate_scheme
    errors = validate_scheme(scheme, path)
    if errors:
        raise ConfigValidationError("; ".join(errors))


def validate_display_logic_structure(display_logic: Dict[str, Any], path: str) -> None:
    """
    Validate the structure of a display_logic configuration block.

    This validates the syntax and structure of a single display_logic block.
    Cross-schema validation (checking referenced schemas exist) is done separately
    in validate_display_logic_references().

    Args:
        display_logic: The display_logic configuration
        path: Path in the config for error reporting

    Raises:
        ConfigValidationError: If the display_logic is invalid
    """
    from potato.server_utils.display_logic import (
        SUPPORTED_OPERATORS, iter_leaf_conditions, structure_errors)

    if not isinstance(display_logic, dict):
        raise ConfigValidationError(f"{path}.display_logic must be a dictionary")

    # Must have show_when
    if 'show_when' not in display_logic:
        raise ConfigValidationError(f"{path}.display_logic must have 'show_when' field")

    show_when = display_logic['show_when']
    if not isinstance(show_when, list):
        raise ConfigValidationError(f"{path}.display_logic.show_when must be a list of conditions")

    if len(show_when) == 0:
        raise ConfigValidationError(f"{path}.display_logic.show_when must have at least one condition")

    shape = structure_errors(show_when, f"{path}.display_logic.show_when")
    if shape:
        raise ConfigValidationError(shape[0])

    # Validate each condition, inside groups too
    for cond_path, condition in iter_leaf_conditions(show_when, f"{path}.display_logic.show_when"):

        # Required fields
        if 'schema' not in condition:
            raise ConfigValidationError(f"{cond_path} missing required 'schema' field")

        if 'operator' not in condition:
            raise ConfigValidationError(f"{cond_path} missing required 'operator' field")

        operator = condition['operator']
        if operator not in SUPPORTED_OPERATORS:
            raise ConfigValidationError(
                f"{cond_path}.operator '{operator}' is not supported. "
                f"Valid operators: {list(SUPPORTED_OPERATORS.keys())}"
            )

        # Validate operator-specific value requirements
        value = condition.get('value')

        # Operators that don't need a value
        if operator in ('empty', 'not_empty'):
            pass  # No value required
        # Range operators need [min, max]
        elif operator in ('in_range', 'not_in_range', 'length_in_range'):
            if not isinstance(value, (list, tuple)):
                raise ConfigValidationError(
                    f"{cond_path}: operator '{operator}' requires a range value as [min, max]"
                )
            if len(value) != 2:
                raise ConfigValidationError(
                    f"{cond_path}: range value must have exactly 2 elements [min, max]"
                )
            # The rule's own runtime test (display_logic._is_number): a quoted
            # number passes float() here and fails when the rule is built.
            from potato.server_utils.display_logic import _is_number
            if not all(_is_number(v) for v in value):
                raise ConfigValidationError(f"{cond_path}: range values must be numeric (numbers, unquoted)")
            if value[0] > value[1]:
                raise ConfigValidationError(
                    f"{cond_path}: range min ({value[0]}) is greater than max ({value[1]})"
                )
        # Numeric operators need numeric values
        elif operator in ('gt', 'gte', 'lt', 'lte', 'length_gt', 'length_lt',
                          'count_gt', 'count_lt', 'count_equals'):
            if value is None:
                raise ConfigValidationError(f"{cond_path}: operator '{operator}' requires a value")
            from potato.server_utils.display_logic import _is_number
            if not _is_number(value):
                raise ConfigValidationError(
                    f"{cond_path}: operator '{operator}' requires a numeric value (a number, "
                    f"unquoted, not true/false), got {value!r}"
                )
        # Regex operator needs a valid pattern
        elif operator == 'matches':
            if value is None:
                raise ConfigValidationError(f"{cond_path}: operator 'matches' requires a regex pattern")
            if not isinstance(value, str):
                raise ConfigValidationError(
                    f"{cond_path}: operator 'matches' requires the pattern as a string, got {value!r}")
            try:
                import re
                re.compile(value)
            except re.error as e:
                raise ConfigValidationError(f"{cond_path}: invalid regex pattern '{value}': {e}")
        # Other operators just need a non-None value
        elif value is None:
            raise ConfigValidationError(f"{cond_path}: operator '{operator}' requires a value")

    # Validate logic field if present
    logic = display_logic.get('logic', 'all')
    if logic not in ('all', 'any'):
        raise ConfigValidationError(
            f"{path}.display_logic.logic must be 'all' or 'any', got '{logic}'"
        )


def validate_display_logic_references(annotation_schemes: List[Dict[str, Any]]) -> None:
    """
    Validate that all display_logic references point to existing schemas
    and check for circular dependencies.

    This is called after all annotation schemes have been validated individually.

    Args:
        annotation_schemes: List of annotation scheme configurations

    Raises:
        ConfigValidationError: If there are invalid references or circular dependencies
    """
    from potato.server_utils.display_logic import validate_display_logic_config

    # Use the DisplayLogicValidator for comprehensive validation
    is_valid, errors = validate_display_logic_config(annotation_schemes)

    if not is_valid:
        # Format errors nicely
        error_msg = "Display logic validation errors:\n" + "\n".join(f"  - {e}" for e in errors)
        raise ConfigValidationError(error_msg)


def validate_server_config(config_data: Dict[str, Any]) -> None:
    """
    Validate server configuration section.

    The server section allows specifying server settings in the YAML config
    instead of via command-line flags. CLI flags take precedence over config values.

    Supported options:
    - port: Port number to run on (1-65535)
    - host: Host address to bind to (default: localhost)
    - debug: Enable Flask debug mode (default: false)

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the server configuration is invalid
    """
    if "server" not in config_data:
        return  # server section is optional

    server_config = config_data["server"]

    if not isinstance(server_config, dict):
        raise ConfigValidationError("server configuration must be a dictionary")

    # Validate port
    if "port" in server_config:
        port = server_config["port"]
        if not isinstance(port, int):
            raise ConfigValidationError("server.port must be an integer")
        if port < 1 or port > 65535:
            raise ConfigValidationError("server.port must be between 1 and 65535")

    # Validate host
    if "host" in server_config:
        host = server_config["host"]
        if not isinstance(host, str):
            raise ConfigValidationError("server.host must be a string")
        if not host.strip():
            raise ConfigValidationError("server.host cannot be empty")

    # Validate debug
    if "debug" in server_config:
        if not isinstance(server_config["debug"], bool):
            raise ConfigValidationError("server.debug must be a boolean")


_SAML_KEYS = {
    "display_name", "idp_metadata_url", "idp_metadata_file", "idp_entity_id",
    "idp", "sp_base_url", "sp_entity_id", "sp_cert_file", "sp_key_file",
    "name_id_format", "user_identity_attribute", "required_attribute",
    "claim_attributes", "want_assertions_encrypted", "single_logout",
}

_SAML_IDP_KEYS = {"entity_id", "sso_url", "x509cert", "slo_url"}


def _validate_saml_config(auth_config: Dict[str, Any]) -> None:
    """authentication.method: saml -- the library, and where the IdP is."""
    import importlib.util
    if importlib.util.find_spec("onelogin") is None:
        raise ConfigValidationError(
            "authentication.method is 'saml', which requires python3-saml. Install it "
            "with: pip install 'potato-annotation[saml]' (it needs libxmlsec1 on the "
            "system: brew install libxmlsec1, or apt-get install libxmlsec1-dev)")
    saml = auth_config.get("saml")
    if not isinstance(saml, dict):
        raise ConfigValidationError(
            "authentication.method is 'saml', which needs an authentication.saml "
            "section naming the identity provider")
    unknown = set(saml) - _SAML_KEYS
    if unknown:
        raise ConfigValidationError(
            f"authentication.saml has unknown keys: {', '.join(sorted(unknown))}")
    sources = [k for k in ("idp_metadata_url", "idp_metadata_file", "idp") if saml.get(k)]
    if len(sources) != 1:
        raise ConfigValidationError(
            "authentication.saml needs exactly one of idp_metadata_url, "
            "idp_metadata_file or idp {entity_id, sso_url, x509cert}")
    if saml.get("idp"):
        idp = saml["idp"]
        missing = [k for k in ("entity_id", "sso_url", "x509cert")
                   if not (isinstance(idp, dict) and idp.get(k))]
        if missing:
            raise ConfigValidationError(
                f"authentication.saml.idp is missing: {', '.join(missing)}")
        # A misspelt slo_url would otherwise turn single logout off unseen.
        unknown_idp = set(idp) - _SAML_IDP_KEYS
        if unknown_idp:
            raise ConfigValidationError(
                f"authentication.saml.idp has unknown keys: {', '.join(sorted(unknown_idp))} "
                f"(it takes {', '.join(sorted(_SAML_IDP_KEYS))})")
    if "single_logout" in saml and not isinstance(saml["single_logout"], bool):
        # "false" or 0 would otherwise leave single logout on.
        raise ConfigValidationError(
            f"authentication.saml.single_logout must be true or false, "
            f"got {saml['single_logout']!r}")
    url = saml.get("idp_metadata_url")
    if url and not str(url).startswith("https://"):
        raise ConfigValidationError(
            "authentication.saml.idp_metadata_url must be https: the metadata carries "
            "the certificate every response is checked against")
    if bool(saml.get("sp_cert_file")) != bool(saml.get("sp_key_file")):
        raise ConfigValidationError(
            "authentication.saml: sp_cert_file and sp_key_file go together")
    if saml.get("want_assertions_encrypted") and not saml.get("sp_key_file"):
        raise ConfigValidationError(
            "authentication.saml.want_assertions_encrypted needs sp_cert_file and "
            "sp_key_file: the IdP encrypts to that certificate")
    if not saml.get("user_identity_attribute"):
        logger.warning(
            "authentication.saml.user_identity_attribute is not set, so the NameID "
            "identifies each user. Many IdPs (Shibboleth by default) send a transient "
            "NameID that changes on every sign-in, and Potato refuses those; set it "
            "to a stable attribute such as eduPersonPrincipalName "
            "(urn:oid:1.3.6.1.4.1.5923.1.1.1.6).")
    rule = saml.get("required_attribute")
    if rule is not None and not (isinstance(rule, dict) and rule.get("name")
                                 and isinstance(rule.get("values"), list) and rule["values"]):
        raise ConfigValidationError(
            "authentication.saml.required_attribute needs a name and a list of values")


def validate_authentication_config(config_data: Dict[str, Any]) -> None:
    """
    Validate authentication configuration section.

    Validates OAuth/OIDC provider settings, required fields, and
    warns about common misconfigurations.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the authentication configuration is invalid
    """
    if "authentication" not in config_data:
        return  # authentication section is optional

    auth_config = config_data["authentication"]

    if not isinstance(auth_config, dict):
        raise ConfigValidationError("authentication configuration must be a dictionary")

    # `type` is a long-standing typo for `method` in our own docs and in the
    # Spaces example config. It is not in the key allowlist, so it produced a
    # generic "unrecognized key" warning and the auth method silently fell back
    # to in_memory — on a public host, the worst possible failure mode.
    if "type" in auth_config and "method" not in auth_config:
        logger.warning(
            "authentication.type is not a recognized key; the setting is "
            "authentication.method. Using '%s' as the method. Update your config — "
            "this alias will be removed.",
            auth_config["type"],
        )
        auth_config["method"] = auth_config.pop("type")

    method = auth_config.get("method", "in_memory")
    valid_methods = ["in_memory", "database", "clerk", "oauth", "saml"]
    if method not in valid_methods:
        raise ConfigValidationError(
            f"authentication.method must be one of: {', '.join(valid_methods)}. "
            f"Got: '{method}'"
        )

    if method == "saml":
        _validate_saml_config(auth_config)

    # OAuth-specific validation
    if method == "oauth":
        # Without this, validate passed and `potato start` died with a raw
        # ModuleNotFoundError from oauth_backend.py.
        import importlib.util
        if importlib.util.find_spec("authlib") is None:
            raise ConfigValidationError(
                "authentication.method is 'oauth', which requires Authlib. "
                "Install it with: pip install 'potato-annotation[auth]'")
        # providers is required
        providers = auth_config.get("providers")
        if not providers or not isinstance(providers, dict):
            raise ConfigValidationError(
                "authentication.providers is required when method is 'oauth' "
                "and must be a dictionary with at least one provider"
            )

        if len(providers) == 0:
            raise ConfigValidationError(
                "authentication.providers must contain at least one provider"
            )

        # Validate each provider
        for name, pconfig in providers.items():
            if not isinstance(pconfig, dict):
                raise ConfigValidationError(
                    f"authentication.providers.{name} must be a dictionary"
                )

            # client_id and client_secret are required. A Hugging Face Space
            # with `hf_oauth: true` supplies both in its environment.
            for key, env_name in (("client_id", "OAUTH_CLIENT_ID"),
                                  ("client_secret", "OAUTH_CLIENT_SECRET")):
                if key in pconfig:
                    continue
                if name == "huggingface" and server_env(env_name):
                    continue
                hint = (f" (or run in a Hugging Face Space with hf_oauth: true, "
                        f"which sets {env_name})") if name == "huggingface" else ""
                raise ConfigValidationError(
                    f"authentication.providers.{name}.{key} is required{hint}"
                )

            # Generic OIDC requires discovery_url
            if name not in ("google", "github", "huggingface") \
                    and "discovery_url" not in pconfig:
                raise ConfigValidationError(
                    f"authentication.providers.{name} requires 'discovery_url' "
                    f"for OIDC providers (only 'google', 'github' and 'huggingface' "
                    f"have built-in URLs)"
                )

            # Validate optional fields
            if "allowed_domain" in pconfig:
                domain = pconfig["allowed_domain"]
                if not isinstance(domain, str) or not domain.strip():
                    raise ConfigValidationError(
                        f"authentication.providers.{name}.allowed_domain must be a non-empty string"
                    )

            if "allowed_org" in pconfig:
                org = pconfig["allowed_org"]
                if not isinstance(org, str) or not org.strip():
                    raise ConfigValidationError(
                        f"authentication.providers.{name}.allowed_org must be a non-empty string"
                    )

            if "scopes" in pconfig:
                scopes = pconfig["scopes"]
                if not isinstance(scopes, list):
                    raise ConfigValidationError(
                        f"authentication.providers.{name}.scopes must be a list"
                    )

        # Validate user_identity_field
        identity_field = auth_config.get("user_identity_field", "email")
        valid_fields = ["email", "username", "sub", "name"]
        if identity_field not in valid_fields:
            raise ConfigValidationError(
                f"authentication.user_identity_field must be one of: "
                f"{', '.join(valid_fields)}. Got: '{identity_field}'"
            )

        # Warn if secret_key is not set (OAuth needs stable sessions)
        if "secret_key" not in config_data:
            if not server_env("POTATO_SECRET_KEY"):
                logger.warning(
                    "OAuth is configured but no 'secret_key' is set in config "
                    "and POTATO_SECRET_KEY environment variable is not set. "
                    "Sessions will be lost on server restart. "
                    "Set 'secret_key' in config or POTATO_SECRET_KEY env var."
                )

    # Database-specific validation
    if method == "database":
        db_url = auth_config.get("database_url")
        if db_url:
            if not (db_url.startswith("sqlite:///") or db_url.startswith("postgresql://")):
                raise ConfigValidationError(
                    "authentication.database_url must start with 'sqlite:///' or 'postgresql://'. "
                    f"Got: '{db_url}'"
                )

        # Mutual exclusivity: database backend and user_config_path
        if "user_config_path" in auth_config:
            raise ConfigValidationError(
                "authentication.user_config_path cannot be used with method 'database'. "
                "The database backend handles its own user persistence."
            )


def warn_unreachable_quota_keys(config_data: Dict[str, Any]) -> None:
    """Warn when a quota key in the config will never be read.

    `_resolve_user_quota` tries `per_annotator_quota.by_user`, then
    `by_user_role`, then `default`, and only falls through to
    `max_annotations_per_user` if none of those answered. Setting
    `default` therefore makes the global unreachable for every
    annotator, and an author who sets both reasonably reads the global
    as a ceiling the quota refines. It is not: it is dead config, and
    nothing in the collected data shows which number was in force.

    The two keys DO compose when `default` is absent, so this warns on
    `default` specifically rather than on the block.
    """
    quota = config_data.get("per_annotator_quota")
    if not isinstance(quota, dict):
        return

    if (quota.get("default") is not None
            and config_data.get("max_annotations_per_user") is not None):
        logger.warning(
            "max_annotations_per_user (%s) will never be read: "
            "per_annotator_quota.default (%s) answers first for every "
            "annotator, and the global is only a fallback for when no "
            "quota rule matches. Remove per_annotator_quota.default to "
            "make the global the study-wide ceiling, or remove "
            "max_annotations_per_user to stop it looking like one.",
            config_data["max_annotations_per_user"], quota["default"],
        )

    # A role declared in user_roles that no by_user_role entry names.
    # Falling through to the default is the right behaviour and a
    # perfectly good config, so this warns only on a NEAR miss --
    # `by_user_role: {exprt: 7}` against `user_roles: {alice: expert}`,
    # where every expert silently gets the default. Warning on every
    # unnamed role would refuse correct configs under `--strict`, which
    # treats warnings as errors.
    by_role = quota.get("by_user_role")
    roles = config_data.get("user_roles")
    if isinstance(by_role, dict) and by_role and isinstance(roles, dict):
        import difflib

        declared = {str(r) for r in roles.values()}
        for role in sorted(declared - set(by_role)):
            near = difflib.get_close_matches(role, list(by_role), n=1,
                                             cutoff=0.8)
            if near:
                logger.warning(
                    "user_roles declares the role %r, but "
                    "per_annotator_quota.by_user_role names %r instead. "
                    "Nothing matches, so every annotator with role %r "
                    "falls through to the default quota. If those are "
                    "meant to be the same role, one of them is "
                    "misspelled.",
                    role, near[0], role,
                )


def warn_unenforced_coverage_floor(config_data: Dict[str, Any]) -> None:
    """Warn that `num_annotators_per_item.min` is not enforced.

    It sets `ItemStateManager.min_annotations_per_item`, which is
    assigned and never read. No assignment or retirement decision
    consults it, so nothing holds an item open until that many
    annotators have seen it.

    The name is the problem: inside a mapping that also carries
    `default`, `min` reads as the floor to that ceiling, so an author
    writing `{min: 3, default: 5}` believes they have bracketed coverage
    between two numbers. They get the ceiling, and nothing in the
    collected data shows otherwise -- the study simply ends with some
    items at one annotator.

    The flat spelling `min_annotators_per_instance` is handled in
    `validate_optional_field_types` instead: it names no other setting,
    so it is now read as a deprecated alias for the cap rather than
    warned about and discarded. `min` cannot take that route, because a
    key inside `num_annotators_per_item` cannot be an alias for the
    mapping it lives in.
    """
    nap = config_data.get("num_annotators_per_item")
    if not (isinstance(nap, dict) and nap.get("min") is not None):
        return

    logger.warning(
        "num_annotators_per_item.min is not enforced. Potato reads it, "
        "stores it, and never consults it when deciding what to assign or "
        "when an item is finished, so it does not hold items open until "
        "that many annotators have seen them. num_annotators_per_item's "
        "`default` is the cap that IS enforced; set it to the coverage you "
        "need and let items retire when they reach it."
    )


def warn_category_assignment_cannot_qualify(config_data: Dict[str, Any]) -> None:
    """Warn when `category_based` assignment has no way to qualify anyone.

    The static path serves an annotator only the categories they are
    qualified for, and the one thing that grants a qualification is
    passing a **training phase** whose questions carry categories
    (`calculate_and_set_qualifications`, called from the training
    handler). With no training block, `qualified_categories` stays empty
    for every annotator forever, so a categorized item is never a
    candidate for anybody and only the fallback serves anything.

    The default fallback is what hides it: `uncategorized` hands out
    exactly the items with no category, so on a mixed corpus the feature
    looks alive and on a fully categorized one every annotator is served
    nothing. `category_assignment.dynamic.enabled` takes a different
    path and is unaffected.
    """
    strategy = str(config_data.get("assignment_strategy") or "").lower()
    if strategy not in ("category_based", "category-based"):
        return

    cat = config_data.get("category_assignment")
    cat = cat if isinstance(cat, dict) else {}
    dynamic = cat.get("dynamic")
    if isinstance(dynamic, dict) and dynamic.get("enabled"):
        return

    if isinstance(config_data.get("training"), dict):
        return

    fallback = cat.get("fallback", "uncategorized")
    consequence = {
        "uncategorized": "only items with no category will ever be served",
        "random": "every annotator is served items from every category, "
                  "which is what the strategy exists to avoid",
        "none": "no annotator will be served anything at all",
    }.get(str(fallback), "only the %r fallback will serve anything" % fallback)

    logger.warning(
        "assignment_strategy is category_based but this study has no "
        "training phase and category_assignment.dynamic.enabled is not "
        "set. Qualifications are granted only by passing training on "
        "categorized questions, so no annotator will ever qualify for a "
        "category and %s (fallback: %r). Add a `training` block whose "
        "questions carry categories, or set "
        "category_assignment.dynamic.enabled: true.",
        consequence, fallback,
    )


def warn_batch_groups_need_the_batch_strategy(config_data: Dict[str, Any]) -> None:
    """Warn when `batch_assignment.groups` carry item lists that nothing
    will read.

    The groups are loaded whatever the strategy, and their `schemes`
    binding is honoured whatever the strategy -- but the item lists are
    only consulted by `_assign_batch`, which runs under
    `assignment_strategy: batch`. The default is `fixed_order`, so a
    config that omits the strategy gets cohorts visibly answering
    different questions (which reads as proof the config took effect)
    while every annotator is served every item. Nothing in the collected
    data shows the split did not happen.

    A group that only binds schemes and lists no items is a legitimate
    config under any strategy, and does not warn.
    """
    batch = config_data.get("batch_assignment")
    if not isinstance(batch, dict):
        return
    groups = batch.get("groups")
    if not isinstance(groups, list):
        return

    raw_strategy = config_data.get("assignment_strategy")
    # The mapping form (`assignment_strategy: {name: batch}`) is valid too; the
    # warning used to fire on it and fail `validate --strict`.
    if isinstance(raw_strategy, dict):
        raw_strategy = raw_strategy.get("name")
    strategy = str(raw_strategy or "").lower()
    if strategy == "batch":
        return

    with_items = [g.get("name", i) for i, g in enumerate(groups)
                  if isinstance(g, dict) and g.get("instances")]
    if not with_items:
        return

    logger.warning(
        "batch_assignment group(s) %s list instances, but "
        "assignment_strategy is %s. Group item lists are only read under "
        "`assignment_strategy: batch`, so every annotator will be served "
        "every item -- any `schemes` binding on the groups still applies, "
        "which is why the config looks like it took effect. Add "
        "`assignment_strategy: batch` to honour the item lists.",
        ", ".join(repr(n) for n in with_items),
        repr(config_data.get("assignment_strategy")) if strategy
        else "unset (defaults to fixed_order)",
    )


def validate_phase_order(config_data: Dict[str, Any]) -> None:
    """Warn about names in `phases.order` that no phase defines.

    The server drops these from the order at load time, but a name that
    survives validation silently is almost always a typo or a phase block the
    author forgot to write, and the study runs without the step they asked
    for. `--strict` turns the warning into a refusal.
    """
    phases = config_data.get("phases")
    if not isinstance(phases, dict):
        return

    order = phases.get("order")
    if not isinstance(order, list):
        return

    for phase_name in order:
        if not isinstance(phase_name, str):
            logger.warning(
                "phases.order entry %r is not a phase name; it will be ignored.",
                phase_name,
            )
            continue
        # 'annotation' is sequenced through the order but has no phase block:
        # the main annotation flow owns it, not the phase loader.
        if phase_name == "annotation":
            continue
        if not isinstance(phases.get(phase_name), dict):
            logger.warning(
                "Phase '%s' is listed in phases.order but no 'phases.%s' block "
                "defines it. It will be dropped from the phase order.",
                phase_name, phase_name,
            )

    # More than one annotation phase. The names in `phases.order` are the
    # author's, so nothing stops two of them declaring `type: annotation`, and
    # the config validates -- but the annotation flow owns the item queue and
    # finishes the study when the queue is empty. The second phase is never
    # served: the annotator reaches "Complete" after the first pass, and
    # nothing anywhere says the phase they configured did not run.
    #
    # Warned rather than refused, because the study still works as a
    # single-pass one, and an author who wanted two passes over the same items
    # needs to know that is not what they have.
    annotation_phases = [
        name for name in order
        if isinstance(name, str)
        and (name == "annotation"
             or (isinstance(phases.get(name), dict)
                 and phases[name].get("type") == "annotation"))
    ]
    if len(annotation_phases) > 1:
        logger.warning(
            "phases.order declares %d annotation phases (%s), and only the "
            "first is ever served: the annotation flow owns the item queue "
            "and ends the study when it is empty. Use one annotation phase; "
            "for a second pass over the same items, see adjudication or a "
            "second annotator.",
            len(annotation_phases), ", ".join(annotation_phases),
        )


def _phase_flow_rule_errors(spec: Any, where: str, factors: Dict[str, Any]) -> None:
    """Refuse a malformed `show_when` list (the display_logic grammar)."""
    from potato.server_utils.display_logic import (
        DisplayLogicRule, iter_leaf_conditions, structure_errors)
    from potato.server_utils.phase_flow import (
        CONDITION_PREFIX, PARTICIPANT_FIELDS, PARTICIPANT_PREFIX)
    show_when = spec.get("show_when") if isinstance(spec, dict) else None
    if not isinstance(show_when, list) or not show_when:
        raise ConfigValidationError(
            f"{where}.show_when must be a non-empty list of conditions "
            "(schema, operator, value), the same form display_logic uses")
    shape = structure_errors(show_when, f"{where}.show_when")
    if shape:
        raise ConfigValidationError(shape[0])
    for cond_path, cond in iter_leaf_conditions(show_when, f"{where}.show_when"):
        if not cond.get("schema") or not cond.get("operator"):
            raise ConfigValidationError(
                f"{cond_path} needs 'schema' and 'operator'")
        schema = str(cond["schema"])
        if schema.startswith(PARTICIPANT_PREFIX):
            fact = schema[len(PARTICIPANT_PREFIX):]
            if fact not in PARTICIPANT_FIELDS:
                raise ConfigValidationError(
                    f"{cond_path} refers to '{schema}'; the participant facts "
                    f"a rule can test are "
                    f"{', '.join(PARTICIPANT_PREFIX + f for f in PARTICIPANT_FIELDS)}")
            allowed = PARTICIPANT_FIELDS[fact]
            values = cond.get("value")
            values = values if isinstance(values, list) else [values]
            bad = [v for v in values if v is not None and str(v) not in allowed]
            if bad:
                raise ConfigValidationError(
                    f"{cond_path}: {schema} is one of {', '.join(allowed)}, "
                    f"not {', '.join(map(repr, bad))}")
            continue
        if schema.startswith(CONDITION_PREFIX):
            factor = schema[len(CONDITION_PREFIX):]
            if factor not in factors:
                declared = ", ".join(sorted(factors)) or "none declared"
                raise ConfigValidationError(
                    f"{cond_path} refers to '{schema}', but "
                    f"conditions.factors has no factor '{factor}' ({declared})")
            from potato.server_utils.experiment_conditions import check_condition_value
            check_condition_value(cond_path, cond, factors)
    try:
        DisplayLogicRule.from_dict({"show_when": show_when,
                                    "logic": spec.get("logic", "all")})
    except (ValueError, KeyError, TypeError) as e:
        raise ConfigValidationError(f"{where}: {e}")


def validate_phase_flow_config(config_data: Dict[str, Any]) -> None:
    """Check page-level `show_when`, `exit_when` and `phases.counterbalance`.

    The rules are checked for shape here. Whether the questions they name
    exist is checked at boot, once the phase files are loaded (see
    `validate_phase_flow_references`).
    """
    from potato.server_utils.phase_flow import (
        COUNTERBALANCE_METHODS, phases_dict)
    phases = config_data.get("phases")
    if not phases:
        return
    factors = ((config_data.get("conditions") or {}).get("factors") or {}) \
        if isinstance(config_data.get("conditions"), dict) else {}
    if not isinstance(factors, dict):
        factors = {}
    entries = phases_dict(config_data)

    from potato.phase import UserPhase
    from potato.runtimes.registry import runtime_kinds
    known_types = ({m.value for m in UserPhase} - {"login", "done"}) | set(runtime_kinds())
    for name, entry in entries.items():
        where = f"phases.{name}"
        ptype = str(entry.get("type") or name).lower()
        if "type" in entry and ptype not in known_types:
            import difflib
            near = difflib.get_close_matches(ptype, sorted(known_types), n=1)
            raise ConfigValidationError(
                f"{where}.type is '{entry['type']}', which is not a phase type"
                + (f" (did you mean '{near[0]}'?)" if near else "")
                + f". Phase types: {', '.join(sorted(known_types))}")
        if "show_when" in entry:
            if ptype == "annotation" or name == "annotation":
                raise ConfigValidationError(
                    f"{where}.show_when: the annotation phase cannot be skipped "
                    "with show_when. Gate the pages around it instead.")
            _phase_flow_rule_errors(entry, where, factors)
            if entry.get("logic", "all") not in ("all", "any"):
                raise ConfigValidationError(f"{where}.logic must be 'all' or 'any'")
        if "exit_when" in entry:
            spec = entry["exit_when"]
            if not isinstance(spec, dict):
                raise ConfigValidationError(
                    f"{where}.exit_when must be a mapping with 'show_when' and "
                    "an optional 'message'")
            if ptype in ("annotation", "training"):
                raise ConfigValidationError(
                    f"{where}.exit_when is only supported on consent, prestudy, "
                    "instructions and poststudy pages")
            _phase_flow_rule_errors(spec, f"{where}.exit_when", factors)
            if "message" in spec and not isinstance(spec["message"], str):
                raise ConfigValidationError(f"{where}.exit_when.message must be a string")
            unknown = set(spec) - {"show_when", "logic", "message"}
            if unknown:
                raise ConfigValidationError(
                    f"{where}.exit_when has unknown key(s): {', '.join(sorted(unknown))}")

        if "randomize_questions" in entry:
            spec = entry["randomize_questions"]
            if isinstance(spec, dict):
                unknown = set(spec) - {"pin_first", "pin_last"}
                if unknown:
                    raise ConfigValidationError(
                        f"{where}.randomize_questions has unknown key(s): "
                        f"{', '.join(sorted(unknown))}")
                for key in ("pin_first", "pin_last"):
                    if key in spec and not (isinstance(spec[key], list) and
                                            all(isinstance(x, str) for x in spec[key])):
                        raise ConfigValidationError(
                            f"{where}.randomize_questions.{key} must be a list of question names")
            elif not isinstance(spec, bool):
                raise ConfigValidationError(
                    f"{where}.randomize_questions must be true/false or "
                    "{pin_first: [...], pin_last: [...]}")
            if spec and ptype in ("annotation", "training"):
                raise ConfigValidationError(
                    f"{where}.randomize_questions applies to survey pages only")

    groups = phases.get("counterbalance") if isinstance(phases, dict) else None
    if groups is None:
        return
    if not isinstance(groups, list):
        raise ConfigValidationError(
            "phases.counterbalance must be a list of {pages: [...], method: ...}")
    order = phases.get("order") if isinstance(phases.get("order"), list) else list(entries)
    seen_pages = set()
    for i, group in enumerate(groups):
        where = f"phases.counterbalance[{i}]"
        if not isinstance(group, dict):
            raise ConfigValidationError(f"{where} must be a mapping")
        pages = group.get("pages")
        if not isinstance(pages, list) or len(pages) < 2:
            raise ConfigValidationError(f"{where}.pages must list at least two phase pages")
        method = group.get("method", "random")
        if method not in COUNTERBALANCE_METHODS:
            raise ConfigValidationError(
                f"{where}.method must be one of {', '.join(COUNTERBALANCE_METHODS)}, "
                f"not '{method}'")
        unknown = set(group) - {"pages", "method"}
        if unknown:
            raise ConfigValidationError(
                f"{where} has unknown key(s): {', '.join(sorted(unknown))}")
        types = set()
        for page in pages:
            if page not in entries:
                raise ConfigValidationError(f"{where}.pages names '{page}', which no phase defines")
            if page not in order:
                raise ConfigValidationError(f"{where}.pages names '{page}', which is not in phases.order")
            if page in seen_pages:
                raise ConfigValidationError(f"{where}.pages: '{page}' is already in another group")
            seen_pages.add(page)
            types.add(str(entries[page].get("type") or page).lower())
        if len(types) > 1:
            raise ConfigValidationError(
                f"{where}.pages mixes phase types ({', '.join(sorted(types))}). Pages "
                "of different types never sit next to each other in the study, so only "
                "pages of one type can be counterbalanced against each other.")
        if types & {"annotation", "training"}:
            raise ConfigValidationError(
                f"{where}: annotation and training pages cannot be counterbalanced")


def phase_page_schemes(config_data: Dict[str, Any],
                       config_file_dir: Optional[str] = None) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """``{page: [question schemes]}`` read the way the server reads them, or
    None when a file cannot be found here (the server, which looks in more
    places, reports that)."""
    from potato.server_utils.phase_files import load_phase_schemes, resolve_phase_file
    from potato.server_utils.phase_flow import phases_dict
    pages: Dict[str, List[Dict[str, Any]]] = {}
    for name, entry in phases_dict(config_data).items():
        kind = str(entry.get("type") or name).lower()
        if entry.get("_kind"):
            from potato.runtimes.registry import get_adapter
            adapter = get_adapter(entry["_kind"])
            if adapter is not None:
                pages[name] = adapter.answer_schemes(name, entry)
            continue
        if kind in ("training", "annotation"):
            continue
        schemes: List[Dict[str, Any]] = []
        if isinstance(entry.get("annotation_schemes"), list):
            schemes.extend(s for s in entry["annotation_schemes"] if isinstance(s, dict))
        ids = [entry["instrument"]] if entry.get("instrument") else list(entry.get("instruments") or [])
        if ids:
            try:
                from potato.survey_instruments import instrument_page_schemes
                for inst in ids:
                    schemes.extend(instrument_page_schemes(inst, entry.get("instrument_language")))
            except Exception:
                return None
        filename = entry.get("file")
        if isinstance(filename, str) and filename.lower().endswith((".json", ".jsonl", ".yaml", ".yml")):
            path = resolve_phase_file(filename, config_file_dir)
            if path is None:
                return None
            try:
                schemes.extend(s for s in load_phase_schemes(path) if isinstance(s, dict))
            except Exception:
                return None
        pages[name] = schemes
    return pages


def validate_phase_flow_files(config_data: Dict[str, Any],
                              config_file_dir: Optional[str] = None) -> None:
    from potato.server_utils.phase_flow import has_flow_rules, phases_dict
    needs = has_flow_rules(config_data) or any(
        e.get("expose_answers") for e in phases_dict(config_data).values())
    if not needs:
        return
    pages = phase_page_schemes(config_data, config_file_dir)
    if pages is None:
        return
    validate_phase_flow_references(config_data, pages)
    from potato.server_utils.experiment_conditions import validate_condition_references
    validate_condition_references(config_data, [s for v in pages.values() for s in v])


def validate_phase_flow_references(config_data: Dict[str, Any],
                                   page_schemes: Dict[str, List[Dict[str, Any]]]) -> None:
    """At boot, once phase files are loaded: every question a page rule
    names must be asked somewhere, and before the page that tests it.

    A `show_when` that tests a question asked on that page or later can only
    ever see it unanswered, so the page is always skipped; that is refused.
    """
    from potato.server_utils.phase_flow import (
        CONDITION_PREFIX, PARTICIPANT_PREFIX, phases_dict)
    entries = phases_dict(config_data)
    # A runtime page answers questions of its own (a headphone check's
    # `<page>_passed`), which page rules may test like survey answers.
    page_schemes = dict(page_schemes)
    from potato.runtimes.registry import get_adapter
    for name, entry in entries.items():
        adapter = get_adapter(entry.get("_kind")) if isinstance(entry, dict) else None
        if adapter is not None and name not in page_schemes:
            page_schemes[name] = adapter.answer_schemes(name, entry)
    phases = config_data.get("phases")
    order = (phases.get("order") if isinstance(phases, dict) and
             isinstance(phases.get("order"), list) else list(entries))
    position = {}
    for idx, name in enumerate(order):
        for scheme in page_schemes.get(name, []):
            if isinstance(scheme, dict) and scheme.get("name"):
                position.setdefault(scheme["name"], idx)
    for name, entry in entries.items():
        if entry.get("expose_answers"):
            page_idx = order.index(name) if name in order else len(order)
            for q in entry["expose_answers"]:
                if q not in position:
                    raise ConfigValidationError(
                        f"phases.{name}.expose_answers names '{q}', which no phase page asks")
                if position[q] >= page_idx:
                    raise ConfigValidationError(
                        f"phases.{name}.expose_answers names '{q}', which is asked on a "
                        "later page; the timeline would always receive it empty")
        spec = entry.get("randomize_questions")
        if isinstance(spec, dict):
            asked = {s.get("name") for s in page_schemes.get(name, []) if isinstance(s, dict)}
            for key in ("pin_first", "pin_last"):
                for q in spec.get(key) or []:
                    if q not in asked:
                        raise ConfigValidationError(
                            f"phases.{name}.randomize_questions.{key} names '{q}', "
                            "which is not a question on that page")
        if name not in order:
            continue
        page_idx = order.index(name)
        for key, spec, strict in (("show_when", entry, True),
                                  ("exit_when", entry.get("exit_when"), False)):
            if key not in entry or not isinstance(spec, dict):
                continue
            from potato.server_utils.display_logic import iter_leaf_conditions
            for _cond_path, cond in iter_leaf_conditions(spec.get("show_when") or []):
                schema = str(cond.get("schema", ""))
                if schema.startswith((CONDITION_PREFIX, PARTICIPANT_PREFIX)):
                    continue
                if schema not in position:
                    raise ConfigValidationError(
                        f"phases.{name}.{key} refers to question '{schema}', which "
                        "no phase page asks. Page rules read survey answers and "
                        "conditions; per-item annotations are not visible to them")
                asked = position[schema]
                if (strict and asked >= page_idx) or (not strict and asked > page_idx):
                    where = "on this page or later" if strict else "after this page"
                    raise ConfigValidationError(
                        f"phases.{name}.{key} tests '{schema}', which is asked {where}; "
                        "it can only ever be unanswered when the rule is checked")


def validate_quality_control_config(config_data: Dict[str, Any]) -> None:
    """
    Validate quality control configuration (attention checks, gold standards, pre-annotation).

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the configuration is invalid
    """
    # Validate attention checks config
    if "attention_checks" in config_data:
        attn_config = config_data["attention_checks"]
        if not isinstance(attn_config, dict):
            raise ConfigValidationError("attention_checks must be a dictionary")

        if attn_config.get("enabled", False):
            # Validate items_file is specified
            if "items_file" not in attn_config:
                raise ConfigValidationError("attention_checks.items_file is required when enabled")
            if not isinstance(attn_config["items_file"], str):
                raise ConfigValidationError("attention_checks.items_file must be a string path")

            # Validate frequency or probability (one should be set)
            has_frequency = "frequency" in attn_config
            has_probability = "probability" in attn_config

            if has_frequency and has_probability:
                raise ConfigValidationError("attention_checks: specify either 'frequency' or 'probability', not both")

            if has_frequency:
                freq = attn_config["frequency"]
                if not isinstance(freq, int) or freq < 1:
                    raise ConfigValidationError("attention_checks.frequency must be a positive integer")

            if has_probability:
                prob = attn_config["probability"]
                if not isinstance(prob, (int, float)) or prob < 0 or prob > 1:
                    raise ConfigValidationError("attention_checks.probability must be a number between 0 and 1")

            # Validate min_response_time
            if "min_response_time" in attn_config:
                min_time = attn_config["min_response_time"]
                if not isinstance(min_time, (int, float)) or min_time < 0:
                    raise ConfigValidationError("attention_checks.min_response_time must be a non-negative number")

            # Validate failure_handling
            if "failure_handling" in attn_config:
                failure_config = attn_config["failure_handling"]
                if not isinstance(failure_config, dict):
                    raise ConfigValidationError("attention_checks.failure_handling must be a dictionary")

                # The block is small and fixed, and nothing outside this list is
                # read. An invented key -- `action: warn` is the natural guess,
                # and it is not in the docs -- was accepted in silence, left the
                # thresholds at their defaults, and the author concluded the
                # feature did nothing.
                unknown = sorted(set(failure_config) - ATTENTION_FAILURE_HANDLING_KEYS)
                if unknown:
                    logger.warning(
                        "attention_checks.failure_handling: %s not recognized and "
                        "will be ignored. It accepts %s.",
                        ", ".join(repr(k) for k in unknown),
                        ", ".join(sorted(ATTENTION_FAILURE_HANDLING_KEYS)),
                    )

                if "warn_threshold" in failure_config:
                    warn = failure_config["warn_threshold"]
                    if not isinstance(warn, int) or warn < 1:
                        raise ConfigValidationError("attention_checks.failure_handling.warn_threshold must be a positive integer")

                if "block_threshold" in failure_config:
                    block = failure_config["block_threshold"]
                    if not isinstance(block, int) or block < 1:
                        raise ConfigValidationError("attention_checks.failure_handling.block_threshold must be a positive integer")

                    # Ensure block > warn
                    warn = failure_config.get("warn_threshold", 2)
                    if block <= warn:
                        raise ConfigValidationError("attention_checks.failure_handling.block_threshold must be greater than warn_threshold")

    # Validate gold standards config
    if "gold_standards" in config_data:
        gold_config = config_data["gold_standards"]
        if not isinstance(gold_config, dict):
            raise ConfigValidationError("gold_standards must be a dictionary")

        if gold_config.get("enabled", False):
            # Validate items_file is specified
            if "items_file" not in gold_config:
                raise ConfigValidationError("gold_standards.items_file is required when enabled")
            if not isinstance(gold_config["items_file"], str):
                raise ConfigValidationError("gold_standards.items_file must be a string path")

            # Validate mode
            if "mode" in gold_config:
                valid_modes = ["training", "mixed", "separate"]
                if gold_config["mode"] not in valid_modes:
                    raise ConfigValidationError(f"gold_standards.mode must be one of: {', '.join(valid_modes)}")
                # Accepted, loaded, logged like a working config, and serving
                # nothing: no code path delivers gold items during the training
                # phase. Warn here so `validate --strict` catches it before a
                # study runs to completion measuring no accuracy at all.
                if gold_config["mode"] == "training":
                    logger.warning(
                        "gold_standards.mode is 'training', which serves no "
                        "gold items: nothing delivers them during the training "
                        "phase. Use mode: mixed to inject them into the "
                        "annotation stream, or put practice questions in the "
                        "training phase's own config to grade during training.")

            # Validate frequency
            if "frequency" in gold_config:
                freq = gold_config["frequency"]
                if not isinstance(freq, int) or freq < 1:
                    raise ConfigValidationError("gold_standards.frequency must be a positive integer")

            # Validate accuracy config
            if "accuracy" in gold_config:
                accuracy_config = gold_config["accuracy"]
                if not isinstance(accuracy_config, dict):
                    raise ConfigValidationError("gold_standards.accuracy must be a dictionary")

                if "min_threshold" in accuracy_config:
                    threshold = accuracy_config["min_threshold"]
                    if not isinstance(threshold, (int, float)) or threshold < 0 or threshold > 1:
                        raise ConfigValidationError("gold_standards.accuracy.min_threshold must be between 0 and 1")

                if "evaluation_count" in accuracy_config:
                    count = accuracy_config["evaluation_count"]
                    if not isinstance(count, int) or count < 1:
                        raise ConfigValidationError("gold_standards.accuracy.evaluation_count must be a positive integer")

                if "on_below_threshold" in accuracy_config:
                    action = accuracy_config["on_below_threshold"]
                    if action not in ("flag", "block"):
                        raise ConfigValidationError(
                            "gold_standards.accuracy.on_below_threshold must be "
                            f"'flag' or 'block', not {action!r}")

                if "block_message" in accuracy_config and not (
                        isinstance(accuracy_config["block_message"], str)
                        and accuracy_config["block_message"].strip()):
                    raise ConfigValidationError(
                        "gold_standards.accuracy.block_message must be a non-empty "
                        "string: it is all a blocked annotator is told")

            # Validate auto_promote config
            if "auto_promote" in gold_config:
                auto_promote = gold_config["auto_promote"]
                if not isinstance(auto_promote, dict):
                    raise ConfigValidationError("gold_standards.auto_promote must be a dictionary")

                if "min_annotators" in auto_promote:
                    min_ann = auto_promote["min_annotators"]
                    if not isinstance(min_ann, int) or min_ann < 2:
                        raise ConfigValidationError("gold_standards.auto_promote.min_annotators must be an integer >= 2")

                if "agreement_threshold" in auto_promote:
                    threshold = auto_promote["agreement_threshold"]
                    if not isinstance(threshold, (int, float)) or threshold < 0.5 or threshold > 1.0:
                        raise ConfigValidationError("gold_standards.auto_promote.agreement_threshold must be between 0.5 and 1.0")

    # Validate pre-annotation config
    if "pre_annotation" in config_data:
        pre_config = config_data["pre_annotation"]
        if not isinstance(pre_config, dict):
            raise ConfigValidationError("pre_annotation must be a dictionary")

        if pre_config.get("enabled", False):
            # Validate field name
            if "field" in pre_config:
                if not isinstance(pre_config["field"], str) or not pre_config["field"].strip():
                    raise ConfigValidationError("pre_annotation.field must be a non-empty string")

            # Validate highlight_low_confidence threshold
            # A number turns the highlight on; null or false leaves it off.
            # `true` names no threshold (and as a number it is 1, which would
            # mark every answer), so it is refused.
            if pre_config.get("highlight_low_confidence") not in (None, False):
                threshold = pre_config["highlight_low_confidence"]
                if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) \
                        or threshold < 0 or threshold > 1:
                    raise ConfigValidationError(
                        "pre_annotation.highlight_low_confidence must be between 0 and 1: "
                        "the confidence below which a pre-filled answer is highlighted, "
                        f"as a number; got {threshold!r}")

            for key in ("allow_modification", "show_confidence"):
                if key in pre_config and not isinstance(pre_config[key], bool):
                    raise ConfigValidationError(
                        f"pre_annotation.{key} must be true or false; got {pre_config[key]!r}")

    # Validate agreement metrics config
    if "agreement_metrics" in config_data:
        agreement_config = config_data["agreement_metrics"]
        if not isinstance(agreement_config, dict):
            raise ConfigValidationError("agreement_metrics must be a dictionary")

        if "min_overlap" in agreement_config:
            overlap = agreement_config["min_overlap"]
            if not isinstance(overlap, int) or overlap < 2:
                raise ConfigValidationError("agreement_metrics.min_overlap must be an integer >= 2")

        if "refresh_interval" in agreement_config:
            interval = agreement_config["refresh_interval"]
            if isinstance(interval, bool) or not isinstance(interval, int) or interval < 10:
                raise ConfigValidationError("agreement_metrics.refresh_interval must be an integer >= 10 seconds")

        if "enabled" in agreement_config and not isinstance(agreement_config["enabled"], bool):
            raise ConfigValidationError("agreement_metrics.enabled must be true or false")


#: How to run a study that is all survey or all jsPsych, until Potato runs one
#: without an annotation phase.
_NO_ANNOTATION_WORKAROUND = (
    "For a study with nothing to annotate (all survey pages, or a jsPsych "
    "task), add one item to the data file and a radio scheme with a single "
    "label such as Finish, and list annotation last in phases.order. Not "
    "pure_display: it saves nothing, so the item never completes and Next "
    "returns the same page.")


def validate_annotation_phase_present(config_data: Dict[str, Any]) -> None:
    """Refuse a study with no annotation phase, which Potato cannot run yet.

    With no annotation schemes the server crashed at startup (KeyError in
    front_end). Leaving `annotation` out of `phases.order` did not skip it:
    the phase was appended after the poststudy pages, so participants met the
    annotation page after the debrief.
    """
    if not _collect_all_annotation_schemes(config_data):
        raise ConfigValidationError(
            "annotation_schemes is empty or missing; Potato needs at least one "
            "annotation scheme. " + _NO_ANNOTATION_WORKAROUND)
    phases = config_data.get("phases")
    order = phases.get("order") if isinstance(phases, dict) else None
    if not isinstance(order, list) or not order:
        return

    def is_annotation(name):
        entry = phases.get(name) if isinstance(name, str) else None
        return name == "annotation" or (
            isinstance(entry, dict) and str(entry.get("type", "")).lower() == "annotation")

    if not any(is_annotation(name) for name in order):
        raise ConfigValidationError(
            "phases.order has no annotation phase. Potato does not skip it: it "
            "would run after the last page listed, after any debrief. Put "
            "annotation where it belongs in phases.order. " + _NO_ANNOTATION_WORKAROUND)


def validate_instance_reclaim_config(config_data: Dict[str, Any]) -> None:
    """Validate abandoned assignment reclaim configuration."""
    minutes = config_data.get("assignment_hold_minutes")
    if minutes is not None and (isinstance(minutes, bool)
                                or not isinstance(minutes, (int, float)) or minutes <= 0):
        raise ConfigValidationError(
            "assignment_hold_minutes must be a positive number of minutes")
    if "instance_reclaim" not in config_data:
        return

    reclaim_config = config_data["instance_reclaim"]
    if not isinstance(reclaim_config, dict):
        raise ConfigValidationError("instance_reclaim must be a dictionary")

    def validate_bool(section: Dict[str, Any], path: str) -> None:
        if "preserve_completed_annotations" in section and not isinstance(section["preserve_completed_annotations"], bool):
            raise ConfigValidationError(f"{path}.preserve_completed_annotations must be a boolean")

    def validate_section(section_name: str) -> None:
        if section_name not in reclaim_config:
            return
        section = reclaim_config[section_name]
        if not isinstance(section, dict):
            raise ConfigValidationError(f"instance_reclaim.{section_name} must be a dictionary")
        validate_bool(section, f"instance_reclaim.{section_name}")

    if "enabled" in reclaim_config and not isinstance(reclaim_config["enabled"], bool):
        raise ConfigValidationError("instance_reclaim.enabled must be a boolean")

    if "timeout_hours" in reclaim_config:
        timeout = reclaim_config["timeout_hours"]
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ConfigValidationError("instance_reclaim.timeout_hours must be a positive number")

    validate_bool(reclaim_config, "instance_reclaim")

    for section_name in ("stale", "manual", "quality_control", "prolific"):
        validate_section(section_name)

    prolific = reclaim_config.get("prolific")
    if isinstance(prolific, dict) and "status_policies" in prolific:
        status_policies = prolific["status_policies"]
        if not isinstance(status_policies, dict):
            raise ConfigValidationError("instance_reclaim.prolific.status_policies must be a dictionary")

        valid_statuses = {"RETURNED", "TIMED-OUT", "REJECTED"}
        for status, section in status_policies.items():
            if status not in valid_statuses:
                raise ConfigValidationError(
                    "instance_reclaim.prolific.status_policies keys must be one of: RETURNED, TIMED-OUT, REJECTED"
                )
            if not isinstance(section, dict):
                raise ConfigValidationError(
                    f"instance_reclaim.prolific.status_policies.{status} must be a dictionary"
                )
            validate_bool(section, f"instance_reclaim.prolific.status_policies.{status}")


def validate_data_directory_config(config_data: Dict[str, Any]) -> None:
    """
    Validate data_directory configuration.

    This function validates the directory watching configuration options:
    - data_directory: Path to the directory containing data files
    - watch_data_directory: Whether to watch for changes (default: False)
    - watch_poll_interval: Seconds between scans (default: 5.0)

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the configuration is invalid
    """
    if "data_directory" not in config_data:
        return  # data_directory is optional

    data_directory = config_data["data_directory"]

    # Validate data_directory is a string
    if not isinstance(data_directory, str):
        raise ConfigValidationError("data_directory must be a string path")

    if not data_directory.strip():
        raise ConfigValidationError("data_directory cannot be empty")

    # A directory holding nothing this loader reads is the one failure that
    # looks exactly like success: the server boots clean, `validate` passes,
    # and the first annotator gets an empty study. Warn rather than raise --
    # a watched directory is legitimately empty at boot, and the poller will
    # fill it -- but say so, so `--strict` can refuse a study that would open
    # with nothing in it.
    resolved_directory = os.path.join(
        config_data.get("task_dir") or ".", data_directory)
    from potato.data_sources.credentials import outside_sealed_root
    if not outside_sealed_root(resolved_directory) and os.path.isdir(resolved_directory):
        from potato.directory_watcher import DirectoryWatcher
        extensions = DirectoryWatcher.SUPPORTED_EXTENSIONS
        entries = [name for name in sorted(os.listdir(resolved_directory))
                   if os.path.isfile(os.path.join(resolved_directory, name))
                   and not name.startswith(".")]
        readable = [name for name in entries
                    if name.lower().endswith(extensions)]
        if not readable:
            supported = ", ".join(extensions)
            if entries:
                shown = ", ".join(entries[:5])
                if len(entries) > 5:
                    shown += f", and {len(entries) - 5} more"
                logger.warning(
                    "data_directory '%s' holds %d file(s), none with an "
                    "extension this loader reads (%s): %s. The study will "
                    "open with no items.",
                    data_directory, len(entries), supported, shown)
            elif not config_data.get("watch_data_directory"):
                logger.warning(
                    "data_directory '%s' is empty and watch_data_directory is "
                    "not set, so nothing will ever be loaded from it. The "
                    "study will open with no items.", data_directory)

    # Validate watch_data_directory if present
    if "watch_data_directory" in config_data:
        watch_enabled = config_data["watch_data_directory"]
        if not isinstance(watch_enabled, bool):
            raise ConfigValidationError("watch_data_directory must be a boolean (true/false)")

    # Validate watch_poll_interval if present
    if "watch_poll_interval" in config_data:
        interval = config_data["watch_poll_interval"]
        if not isinstance(interval, (int, float)):
            raise ConfigValidationError("watch_poll_interval must be a number")
        if interval < 1.0:
            raise ConfigValidationError("watch_poll_interval must be at least 1.0 seconds")
        if interval > 3600:
            raise ConfigValidationError("watch_poll_interval cannot exceed 3600 seconds (1 hour)")


def validate_data_sources_config(config_data: Dict[str, Any]) -> None:
    """
    Validate data_sources configuration for extended data loading.

    This function validates the configuration for loading data from
    various sources including URLs, cloud storage, and databases.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the configuration is invalid
    """
    data_sources = config_data.get("data_sources")
    if not data_sources:
        return  # Empty or missing is fine - data_files can be used instead

    if not isinstance(data_sources, list):
        raise ConfigValidationError("data_sources must be a list")

    # One list of source types: the enum the loader builds sources from.
    # This list and config_schema's were hand-kept copies of it.
    from potato.data_sources.base import LIVE_SOURCE_TYPES, SourceType
    valid_types = [t.value for t in SourceType]

    for i, source in enumerate(data_sources):
        if not isinstance(source, dict):
            raise ConfigValidationError(
                f"data_sources[{i}] must be a dictionary"
            )

        source_type = source.get("type")
        if not source_type:
            raise ConfigValidationError(
                f"data_sources[{i}] is missing required 'type' field"
            )

        if source_type not in valid_types:
            raise ConfigValidationError(
                f"data_sources[{i}] has invalid type '{source_type}'. "
                f"Valid types: {', '.join(valid_types)}"
            )

        # Live ingestion is cursor-based polling: database tables, and object
        # stores polled for new objects under a prefix. Silently ignoring the
        # block on other types would leave an admin believing polling was on
        # when it was not.
        if "live_ingestion" in source and source_type not in LIVE_SOURCE_TYPES:
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}) does not support "
                f"'live_ingestion' (only {', '.join(LIVE_SOURCE_TYPES)})"
            )
        live_block = source.get("live_ingestion")
        if live_block is not None and not isinstance(live_block, dict):
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}).live_ingestion must be a dictionary")
        if (source_type in ("s3", "gcs", "azure_blob") and isinstance(live_block, dict)
                and live_block.get("enabled") and not source.get("prefix")):
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}) live_ingestion needs 'prefix': "
                f"new rows arrive as new objects under it")
        live_dict = live_block if isinstance(live_block, dict) else {}
        listing = live_dict.get("listing", "full")
        from potato.data_sources.live_ingestion import LiveIngestionConfig
        if listing not in LiveIngestionConfig.LISTING_MODES:
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}) live_ingestion.listing must be one "
                f"of {', '.join(LiveIngestionConfig.LISTING_MODES)} (got {listing!r})")
        if listing == "after_last_key" and float(live_dict.get("overlap_seconds") or 0) > 0:
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}) live_ingestion: overlap_seconds "
                f"does not apply with listing: after_last_key -- rows are taken in key "
                f"order, not by time, so re-reading a time window would list and "
                f"download the whole prefix on every poll. Remove overlap_seconds")
        initial = live_dict.get("initial_cursor")
        if (listing == "after_last_key" and initial is not None
                and not str(initial).startswith(source.get("prefix") or "")):
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}) live_ingestion.initial_cursor "
                f"{initial!r} is a key, and must be the full key including the prefix "
                f"{source.get('prefix')!r}; one without it sorts before every key and "
                f"would read the whole prefix")
        if listing != "full" and source_type not in ("s3", "gcs"):
            raise ConfigValidationError(
                f"data_sources[{i}] (type={source_type}) live_ingestion.listing: "
                f"{listing!r} works with s3 and gcs only"
                + ("; Azure's listing cannot start after a key, so give each day or "
                   "batch its own prefix instead" if source_type == "azure_blob" else ""))

        # Type-specific validation
        _validate_data_source_by_type(source, source_type, i)

    # Validate partial_loading configuration if present
    _validate_partial_loading_config(config_data)

    # Validate data_cache configuration if present
    _validate_data_cache_config(config_data)


def _validate_data_source_by_type(source: Dict, source_type: str, index: int) -> None:
    """Validate source-specific configuration."""
    prefix = f"data_sources[{index}]"

    if source_type == "file":
        if not source.get("path"):
            raise ConfigValidationError(f"{prefix} (type=file) requires 'path'")

    elif source_type == "url":
        url = source.get("url")
        if not url:
            raise ConfigValidationError(f"{prefix} (type=url) requires 'url'")
        if not isinstance(url, str):
            raise ConfigValidationError(f"{prefix}.url must be a string")
        # Basic URL format check
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ConfigValidationError(
                f"{prefix}.url must start with http:// or https://"
            )

    elif source_type == "google_drive":
        if not source.get("url") and not source.get("file_id"):
            raise ConfigValidationError(
                f"{prefix} (type=google_drive) requires 'url' or 'file_id'"
            )

    elif source_type == "dropbox":
        if not source.get("url") and not source.get("path"):
            raise ConfigValidationError(
                f"{prefix} (type=dropbox) requires 'url' or 'path'"
            )
        # If path is provided, access_token is required
        if source.get("path") and not source.get("access_token"):
            raise ConfigValidationError(
                f"{prefix} (type=dropbox) requires 'access_token' when using 'path'"
            )

    elif source_type in ("s3", "gcs", "azure_blob"):
        bucket_key = "container" if source_type == "azure_blob" else "bucket"
        if not source.get(bucket_key):
            raise ConfigValidationError(f"{prefix} (type={source_type}) requires '{bucket_key}'")
        if not source.get("key") and not source.get("prefix"):
            raise ConfigValidationError(
                f"{prefix} (type={source_type}) requires 'key' (one object) or 'prefix' "
                f"(every data file under it)")
        if source.get("key") and source.get("prefix"):
            raise ConfigValidationError(
                f"{prefix} (type={source_type}) takes 'key' or 'prefix', not both")
        if (source_type == "azure_blob" and not source.get("connection_string")
                and not source.get("account_url")):
            raise ConfigValidationError(
                f"{prefix} (type=azure_blob) requires 'connection_string' or 'account_url'")

    elif source_type == "huggingface":
        if not source.get("dataset"):
            raise ConfigValidationError(
                f"{prefix} (type=huggingface) requires 'dataset'"
            )

    elif source_type == "google_sheets":
        if not source.get("spreadsheet_id"):
            raise ConfigValidationError(
                f"{prefix} (type=google_sheets) requires 'spreadsheet_id'"
            )
        if not source.get("credentials_file"):
            raise ConfigValidationError(
                f"{prefix} (type=google_sheets) requires 'credentials_file'"
            )

    elif source_type == "database":
        # Must have connection_string OR dialect+database
        if not source.get("connection_string"):
            if not source.get("dialect"):
                raise ConfigValidationError(
                    f"{prefix} (type=database) requires 'connection_string' or 'dialect'"
                )
            if not source.get("database") and source.get("dialect") != "sqlite":
                raise ConfigValidationError(
                    f"{prefix} (type=database) requires 'database' when not using sqlite"
                )
        # Must have query OR table
        if not source.get("query") and not source.get("table"):
            raise ConfigValidationError(
                f"{prefix} (type=database) requires 'query' or 'table'"
            )

        _validate_live_ingestion_config(source, index)


def _validate_live_ingestion_config(source: Dict, index: int) -> None:
    """
    Validate a database source's ``live_ingestion`` block.

    Runs at config load so a bad block fails fast with a pointed message.
    Without this, ``DataSourceManager._init_sources()`` catches the error per
    source and continues, so a misconfigured live source disappears behind a
    single log line and polling silently never happens.

    Raises:
        ConfigValidationError: If the live_ingestion block is invalid
    """
    if "live_ingestion" not in source:
        return

    prefix = f"data_sources[{index}].live_ingestion"
    block = source["live_ingestion"]

    if not isinstance(block, dict):
        raise ConfigValidationError(f"{prefix} must be a dictionary")

    for flag in ("enabled", "replay_on_start"):
        if flag in block and not isinstance(block[flag], bool):
            raise ConfigValidationError(f"{prefix}.{flag} must be a boolean (true/false)")

    if not block.get("enabled"):
        return

    # One source of truth for the key set, shared with the dataclass, so the
    # two cannot drift apart.
    from potato.data_sources.live_ingestion import LiveIngestionConfig

    unknown = sorted(set(block) - LiveIngestionConfig.VALID_KEYS)
    if unknown:
        raise ConfigValidationError(
            f"{prefix} has unrecognized key '{unknown[0]}'. "
            f"Valid keys: {', '.join(sorted(LiveIngestionConfig.VALID_KEYS))}"
        )

    for key in ("poll_interval_seconds", "overlap_seconds", "safety_lag_seconds",
                "backoff_initial_seconds", "backoff_max_seconds"):
        if key in block and not isinstance(block[key], (int, float)):
            raise ConfigValidationError(f"{prefix}.{key} must be a number")

    for key in ("batch_size", "max_consecutive_failures", "stop_after_items"):
        if key in block and not isinstance(block[key], int):
            raise ConfigValidationError(f"{prefix}.{key} must be an integer")

    try:
        config = LiveIngestionConfig.from_dict(block)
    except (TypeError, ValueError) as e:
        raise ConfigValidationError(f"{prefix} is invalid: {e}") from e

    errors = config.validate()
    if errors:
        raise ConfigValidationError(f"{prefix}.{errors[0]}")

    query = source.get("query") or ""
    if ":cursor" in query:
        # 'col > :cursor' with a NULL bind matches zero rows, forever and
        # silently. Refuse to start rather than look like an empty table.
        if block.get("initial_cursor") is None:
            raise ConfigValidationError(
                f"data_sources[{index}] (type=database) query contains ':cursor', "
                f"so {prefix}.initial_cursor is required -- a NULL cursor makes "
                f"'created_at > :cursor' match zero rows forever"
            )
    elif not config.cursor_column:
        raise ConfigValidationError(
            f"{prefix} requires 'cursor_column' (or a query containing a "
            f"':cursor' placeholder)"
        )

    identifier_re = re.compile(r'\A[\w][\w.$]*\Z', re.ASCII)
    for key in ("cursor_column", "tiebreaker_column"):
        value = block.get(key)
        if value and not identifier_re.match(str(value)):
            raise ConfigValidationError(
                f"{prefix}.{key} '{value}' is not a valid SQL identifier "
                f"(letters, digits, underscores and dots only)"
            )


def _validate_partial_loading_config(config_data: Dict[str, Any]) -> None:
    """Validate partial_loading configuration."""
    partial = config_data.get("partial_loading")
    if not partial:
        return

    if not isinstance(partial, dict):
        raise ConfigValidationError("partial_loading must be a dictionary")

    # Validate enabled
    if "enabled" in partial and not isinstance(partial["enabled"], bool):
        raise ConfigValidationError("partial_loading.enabled must be a boolean")

    # Validate initial_count
    if "initial_count" in partial:
        count = partial["initial_count"]
        if not isinstance(count, int) or count < 1:
            raise ConfigValidationError(
                "partial_loading.initial_count must be a positive integer"
            )

    # Validate batch_size
    if "batch_size" in partial:
        size = partial["batch_size"]
        if not isinstance(size, int) or size < 1:
            raise ConfigValidationError(
                "partial_loading.batch_size must be a positive integer"
            )

    # Validate auto_load_threshold
    if "auto_load_threshold" in partial:
        threshold = partial["auto_load_threshold"]
        if not isinstance(threshold, (int, float)) or not (0 <= threshold <= 1):
            raise ConfigValidationError(
                "partial_loading.auto_load_threshold must be between 0.0 and 1.0"
            )


def _validate_data_cache_config(config_data: Dict[str, Any]) -> None:
    """Validate data_cache configuration."""
    cache = config_data.get("data_cache")
    if not cache:
        return

    if not isinstance(cache, dict):
        raise ConfigValidationError("data_cache must be a dictionary")

    # Validate ttl_seconds
    if "ttl_seconds" in cache:
        ttl = cache["ttl_seconds"]
        if not isinstance(ttl, int) or ttl < 0:
            raise ConfigValidationError(
                "data_cache.ttl_seconds must be a non-negative integer"
            )

    # Validate max_size_mb
    if "max_size_mb" in cache:
        size = cache["max_size_mb"]
        if not isinstance(size, int) or size < 1:
            raise ConfigValidationError(
                "data_cache.max_size_mb must be a positive integer"
            )


def validate_database_config(db_config: Dict[str, Any]) -> None:
    """
    Validate database configuration.

    Args:
        db_config: The database configuration

    Raises:
        ConfigValidationError: If the database configuration is invalid
    """
    if not isinstance(db_config, dict):
        raise ConfigValidationError("database configuration must be a dictionary")

    required_fields = ['type', 'host', 'database', 'username']
    missing_fields = [field for field in required_fields if field not in db_config]
    if missing_fields:
        raise ConfigValidationError(f"Missing required database fields: {', '.join(missing_fields)}")

    valid_types = ['mysql', 'file']
    if db_config['type'] not in valid_types:
        raise ConfigValidationError(f"Unsupported database type: {db_config['type']}. Must be one of: {', '.join(valid_types)}")

    # Validate MySQL-specific fields
    if db_config['type'] == 'mysql':
        if 'password' not in db_config:
            raise ConfigValidationError("MySQL database requires password")
        import importlib.util
        if importlib.util.find_spec("mysql") is None or \
                importlib.util.find_spec("mysql.connector") is None:
            raise ConfigValidationError(
                "database.type is 'mysql', but the MySQL driver "
                "(mysql-connector-python) is not installed. Install it with: "
                "pip install 'potato-annotation[mysql]'")

        # Validate port if specified
        if 'port' in db_config:
            try:
                port = int(db_config['port'])
                if port < 1 or port > 65535:
                    raise ConfigValidationError("Database port must be between 1 and 65535")
            except (ValueError, TypeError):
                raise ConfigValidationError("Database port must be a valid integer")


def validate_file_paths(config_data: Dict[str, Any], project_dir: str, config_file_dir: str = None) -> None:
    """
    Validate that all file paths in the configuration are secure and exist.

    Args:
        config_data: The configuration data
        project_dir: The project directory
        config_file_dir: The directory containing the config file (for relative path resolution)

    Raises:
        ConfigSecurityError: If any file paths are not secure
        ConfigValidationError: If required files don't exist
    """
    # Get the task_dir from config
    task_dir = config_data.get('task_dir')
    if not task_dir:
        raise ConfigValidationError("task_dir is required in configuration")

    # Validate task_dir exists and is secure
    try:
        validated_task_dir = validate_path_security(task_dir, project_dir)
        # Don't require task_dir to exist - it's often an output directory that will be created
        # Only validate that it's a valid path
    except ConfigSecurityError as e:
        raise ConfigSecurityError(f"task_dir: {str(e)}")

    # Use task_dir as the base for resolving relative paths in the config
    base_dir = validated_task_dir

    # Validate data files
    # A sealed validation (a config sent over /mcp) is checked in an empty
    # scratch directory, so no data path in it exists there. Saying "not
    # found" for each one failed every ordinary config; the path rules still
    # apply, and the note on the report says data files were not looked for.
    from potato.data_sources.credentials import environment_sealed
    sealed = environment_sealed()

    data_files = config_data.get('data_files', [])
    for i, data_file in enumerate(data_files):
        # Skip validation for special values
        if data_file in [None, "null", "default"]:
            continue

        # Handle dict entries with path + optional encoding
        if isinstance(data_file, dict):
            file_path = data_file.get("path")
            if not file_path:
                raise ConfigValidationError(f"Data file {i}: dict entry missing 'path' field")
            # Validate encoding if specified
            encoding = data_file.get("encoding")
            if encoding is not None:
                if not isinstance(encoding, str):
                    raise ConfigValidationError(
                        f"Data file {i}: 'encoding' must be a string, got {type(encoding).__name__}"
                    )
                try:
                    codecs.lookup(encoding)
                except LookupError:
                    raise ConfigValidationError(
                        f"Data file {i}: unknown encoding '{encoding}'"
                    )
        else:
            file_path = data_file

        try:
            validated_path = validate_path_security(file_path, base_dir, project_dir)
            if not sealed and not os.path.exists(validated_path):
                raise ConfigValidationError(f"Data file not found: {file_path} (resolved to: {validated_path})")
        except ConfigSecurityError as e:
            raise ConfigSecurityError(f"Data file {i}: {str(e)}")

    # Validate batch assignment instance files
    batch_config = config_data.get('batch_assignment')
    if isinstance(batch_config, dict):
        for i, group in enumerate(batch_config.get('groups') or []):
            if not isinstance(group, dict):
                continue
            file_entries = [
                group.get('instances_file', group.get('items_file', group.get('instance_ids_file'))),
                group.get('data_file', group.get('input_data_file', group.get('input_file'))),
            ]
            for file_entry in file_entries:
                if not file_entry:
                    continue
                if isinstance(file_entry, dict):
                    file_path = file_entry.get("path")
                else:
                    file_path = file_entry

                try:
                    validated_path = validate_path_security(file_path, base_dir, project_dir)
                    if not sealed and not os.path.exists(validated_path):
                        raise ConfigValidationError(
                            f"batch_assignment.groups[{i}] file not found: "
                            f"{file_path} (resolved to: {validated_path})"
                        )
                except ConfigSecurityError as e:
                    raise ConfigSecurityError(
                        f"batch_assignment.groups[{i}] file: {str(e)}"
                    )

    # Validate data_directory if configured
    if 'data_directory' in config_data:
        data_directory = config_data['data_directory']
        # Skip validation for special values
        if data_directory not in [None, "null", "default"]:
            try:
                validated_dir = validate_path_security(data_directory, base_dir, project_dir)
                if sealed:
                    pass
                elif not os.path.exists(validated_dir):
                    raise ConfigValidationError(f"data_directory not found: {data_directory} (resolved to: {validated_dir})")
                elif not os.path.isdir(validated_dir):
                    raise ConfigValidationError(f"data_directory is not a directory: {data_directory} (resolved to: {validated_dir})")
            except ConfigSecurityError as e:
                raise ConfigSecurityError(f"data_directory: {str(e)}")

    # Ontology files behind `label_source` (ontology-backed labels)
    _validate_label_source_files(config_data, base_dir)

    # Validate output_annotation_dir
    if 'output_annotation_dir' in config_data:
        output_dir = config_data['output_annotation_dir']
        # Skip validation for special values
        if output_dir not in [None, "null", "default"]:
            try:
                validate_path_security(output_dir, project_dir)
            except ConfigSecurityError as e:
                raise ConfigSecurityError(f"output_annotation_dir: {str(e)}")

    # Validate site_dir
    if 'site_dir' in config_data:
        site_dir = config_data['site_dir']
        # Skip validation for special values
        if site_dir not in [None, "null", "default"]:
            try:
                validate_path_security(site_dir, base_dir, project_dir)
            except ConfigSecurityError as e:
                raise ConfigSecurityError(f"site_dir: {str(e)}")

    # Validate custom_ds
    if 'custom_ds' in config_data:
        custom_ds = config_data['custom_ds']
        # Skip validation for special values
        if custom_ds not in [None, "null", "default"]:
            try:
                validate_path_security(custom_ds, base_dir, project_dir)
            except ConfigSecurityError as e:
                raise ConfigSecurityError(f"custom_ds: {str(e)}")

    # Validate base_css
    if 'base_css' in config_data:
        base_css = config_data['base_css']
        if base_css not in [None, "null", "default"]:
            try:
                validated_css = validate_path_security(base_css, base_dir, project_dir)
                if not os.path.exists(validated_css):
                    # Try resolving relative to config file directory
                    if config_file_dir:
                        alt_path = os.path.join(config_file_dir, base_css)
                        if not os.path.exists(alt_path):
                            raise ConfigValidationError(
                                f"base_css file not found: {base_css} (resolved to: {validated_css})"
                            )
                    else:
                        raise ConfigValidationError(
                            f"base_css file not found: {base_css} (resolved to: {validated_css})"
                        )
            except ConfigSecurityError as e:
                raise ConfigSecurityError(f"base_css: {str(e)}")

    # Validate header_logo
    if 'header_logo' in config_data:
        header_logo = config_data['header_logo']
        if header_logo not in [None, "null", "default"]:
            # Allow URLs to pass through without file validation
            if not str(header_logo).startswith(("http://", "https://")):
                try:
                    validated_logo = validate_path_security(header_logo, base_dir, project_dir)
                    if not os.path.exists(validated_logo):
                        # Try resolving relative to config file directory
                        if config_file_dir:
                            alt_path = os.path.join(config_file_dir, header_logo)
                            if not os.path.exists(alt_path):
                                raise ConfigValidationError(
                                    f"header_logo file not found: {header_logo} (resolved to: {validated_logo})"
                                )
                        else:
                            raise ConfigValidationError(
                                f"header_logo file not found: {header_logo} (resolved to: {validated_logo})"
                            )
                except ConfigSecurityError as e:
                    raise ConfigSecurityError(f"header_logo: {str(e)}")

    # A labeling-engine source's prompt file, a path or {scheme: path}. The
    # source's version is computed from the file's text, so a missing one
    # would only surface on the first labeling pass.
    engine = config_data.get("labeling_engine")
    if isinstance(engine, dict) and engine.get("enabled") \
            and isinstance(engine.get("sources"), list):
        for index, source in enumerate(engine["sources"]):
            if not isinstance(source, dict):
                continue
            value = source.get("prompt_file")
            paths = (list(value.values()) if isinstance(value, dict)
                     else [value] if isinstance(value, str) else [])
            where = f"labeling_engine.sources[{index}].prompt_file"
            for path in paths:
                if not isinstance(path, str) or not path.strip():
                    continue
                try:
                    resolved = validate_path_security(path, base_dir, project_dir)
                except ConfigSecurityError as e:
                    raise ConfigSecurityError(f"{where}: {e}")
                if not sealed and not os.path.exists(resolved):
                    raise ConfigValidationError(
                        f"{where} not found: {path} (resolved to: {resolved})")

    # People's codes loaded at boot: a path or a list of paths.
    human_files = config_data.get("human_annotations_file")
    if isinstance(human_files, str):
        human_files = [human_files]
    if human_files is not None and not (
            isinstance(human_files, list)
            and all(isinstance(f, str) and f.strip() for f in human_files)):
        raise ConfigValidationError(
            "human_annotations_file must be a path or a list of paths, got "
            f"{config_data.get('human_annotations_file')!r}")
    for path in human_files or []:
        try:
            resolved = validate_path_security(path, base_dir, project_dir)
        except ConfigSecurityError as e:
            raise ConfigSecurityError(f"human_annotations_file: {e}")
        if not sealed and not os.path.exists(resolved):
            raise ConfigValidationError(
                f"human_annotations_file not found: {path} (resolved to: {resolved})")

    # A machine annotator's answers loaded from a file at boot. Checked like a
    # data file: inside the project, and present, or the rater would start the
    # study with no answers and nothing would say why.
    machines = config_data.get("machine_annotators")
    if isinstance(machines, dict) and machines.get("enabled") \
            and isinstance(machines.get("annotators"), list):
        for index, entry in enumerate(machines["annotators"]):
            if not isinstance(entry, dict):
                continue
            path = entry.get("predictions_file")
            if not isinstance(path, str) or not path.strip():
                continue
            where = f"machine_annotators.annotators[{index}].predictions_file"
            try:
                resolved = validate_path_security(path, base_dir, project_dir)
            except ConfigSecurityError as e:
                raise ConfigSecurityError(f"{where}: {e}")
            if not sealed and not os.path.exists(resolved):
                raise ConfigValidationError(
                    f"{where} not found: {path} (resolved to: {resolved})")


def warn_about_unreadable_optional_files(config_data: Dict[str, Any],
                                         project_dir: str) -> List[str]:
    """Describe optional files a config names that the server will not find.

    These are the paths the server shrugs off: a missing
    ``keyword_highlights_file`` costs the study its highlights and logs one
    line at boot. `potato validate` said "OK -- no issues found" for all of
    them, so the one tool whose job is to catch this before launch was the one
    that did not.

    Warnings rather than errors, because the server really does start. Under
    ``--strict`` they fail, which is what CI wants.

    Also names ``header_file`` and ``base_html_template``, which are read by
    nothing at all: the header and base template paths were made
    non-configurable and the keys were left behind, so they are inert whether
    the file exists or not. A custom base template therefore cannot change
    what a page loads -- issue #177 tried it to keep trackers off the consent
    page. ``customjs`` and ``customjs_hostname`` are named for the same
    reason: only the v1 templates printed the script tag they built.
    """
    messages: List[str] = []
    if not isinstance(config_data, dict):
        return messages

    task_dir = config_data.get('task_dir') or '.'
    try:
        base_dir = validate_path_security(task_dir, project_dir)
    except ConfigSecurityError:
        return messages

    if config_data.get('header_file'):
        messages.append(
            "'header_file' is read by nothing: the header template path is no "
            "longer configurable. Delete the key -- the file it names is "
            "never opened, present or not."
        )
    if config_data.get('base_html_template'):
        messages.append(
            "'base_html_template' is read by nothing: every page renders "
            "through the built-in base_template_v2.html. Delete the key -- the "
            "template it names is never opened, present or not."
        )
    for key in ('customjs', 'customjs_hostname'):
        if config_data.get(key):
            messages.append(
                f"'{key}' is read by nothing: the script it loaded is no "
                "longer part of Potato and no page renders it. Delete the key."
            )

    for key in ('keyword_highlights_file', 'annotation_codebook_url'):
        value = config_data.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        if value.startswith(("http://", "https://")):
            continue
        if key == 'annotation_codebook_url' and value.startswith('/'):
            # A link the page serves, not a path on disk: /media/<file> is
            # <media_directory>/<file>; any other site path cannot be checked.
            if not value.startswith('/media/'):
                continue
            from urllib.parse import unquote, urlsplit
            relative = unquote(urlsplit(value).path)[len('/media/'):]
            media_dir = config_data.get('media_directory') or 'media'
            if os.path.isabs(media_dir):
                # Served from there as configured; no project path to check against.
                if not os.path.exists(os.path.join(media_dir, relative)):
                    messages.append(
                        f"{key} names {value!r}, which is not in {media_dir}. The "
                        f"server starts anyway and the link is broken.")
                continue
            value = os.path.join(media_dir, relative)
        try:
            resolved = validate_path_security(value, base_dir, project_dir)
        except ConfigSecurityError as e:
            messages.append(f"{key}: {e}")
            continue
        if not os.path.exists(resolved):
            messages.append(
                f"{key} names {value!r}, which does not exist (looked in "
                f"{resolved}). The server starts anyway and the feature is "
                f"silently off."
            )

    # A map's outline file: missing, the page shows an error box in place of
    # the map, and nothing else says so.
    for scheme in config_data.get('annotation_schemes') or []:
        if not (isinstance(scheme, dict) and scheme.get('annotation_type') == 'geo_annotation'):
            continue
        outline = (scheme.get('basemap') or {}).get('geojson') \
            if isinstance(scheme.get('basemap'), dict) else None
        if not isinstance(outline, str) or outline.startswith(("http://", "https://", "/media/")):
            continue
        try:
            resolved = validate_path_security(outline, base_dir, project_dir)
        except ConfigSecurityError as e:
            messages.append(f"{scheme.get('name')}.basemap.geojson: {e}")
            continue
        if not os.path.exists(resolved):
            messages.append(
                f"geo_annotation '{scheme.get('name')}': basemap.geojson names {outline!r}, "
                f"which does not exist (looked in {resolved}); the page will show an error "
                f"in place of the map.")

    return messages


def validate_training_config(config_data: Dict[str, Any], project_dir: str, config_file_dir: str = None) -> None:
    """
    Validate training configuration.

    Args:
        config_data: The configuration data
        project_dir: The project directory
        config_file_dir: The directory containing the config file

    Raises:
        ConfigValidationError: If training configuration is invalid
        ConfigSecurityError: If training data file path is not secure
    """
    if 'training' not in config_data:
        return  # Training is optional

    training_config = config_data['training']
    if not isinstance(training_config, dict):
        raise ConfigValidationError("training configuration must be a dictionary")

    # Validate enabled flag
    if 'enabled' in training_config:
        if not isinstance(training_config['enabled'], bool):
            raise ConfigValidationError("training.enabled must be a boolean")

    # If training is disabled or not specified, skip further validation
    if not training_config.get('enabled', False):
        return

    # Validate training data file
    if 'data_file' not in training_config:
        raise ConfigValidationError("training.data_file is required when training is enabled")

    data_file = training_config['data_file']
    if not isinstance(data_file, str):
        raise ConfigValidationError("training.data_file must be a string")

    # Validate training data file path security and existence
    try:
        base_dir = config_file_dir if config_file_dir else project_dir
        validated_path = validate_path_security(data_file, base_dir, project_dir)
        if not os.path.exists(validated_path):
            raise ConfigValidationError(f"Training data file not found: {data_file} (resolved to: {validated_path})")
    except ConfigSecurityError as e:
        raise ConfigSecurityError(f"training.data_file: {str(e)}")

    # Validate annotation schemes
    if 'annotation_schemes' in training_config:
        schemes = training_config['annotation_schemes']
        if not isinstance(schemes, list):
            raise ConfigValidationError("training.annotation_schemes must be a list")
        if not schemes:
            raise ConfigValidationError("training.annotation_schemes cannot be empty")

        for i, scheme in enumerate(schemes):
            if isinstance(scheme, str):
                # String reference to existing scheme - validate it's a valid string
                if not scheme.strip():
                    raise ConfigValidationError(f"training.annotation_schemes[{i}] cannot be empty")
            elif isinstance(scheme, dict):
                # Full scheme dictionary - validate it
                validate_single_annotation_scheme(scheme, f"training.annotation_schemes[{i}]")
            else:
                raise ConfigValidationError(f"training.annotation_schemes[{i}] must be a string or dictionary")

    # Validate passing criteria
    if 'passing_criteria' in training_config:
        criteria = training_config['passing_criteria']
        if not isinstance(criteria, dict):
            raise ConfigValidationError("training.passing_criteria must be a dictionary")

        # Validate min_correct
        if 'min_correct' in criteria:
            min_correct = criteria['min_correct']
            if not isinstance(min_correct, int) or min_correct < 1:
                raise ConfigValidationError("training.passing_criteria.min_correct must be a positive integer")
            # Above the number of questions, nobody can pass. A file that does
            # not parse is reported when the training data loads.
            try:
                with open(validated_path, encoding='utf-8') as f:
                    n_questions = len(json.load(f).get('training_instances') or [])
            except (OSError, ValueError, AttributeError, TypeError):
                n_questions = None
            if n_questions and min_correct > n_questions:
                raise ConfigValidationError(
                    f"training.passing_criteria.min_correct is {min_correct}, but the "
                    f"training data has {n_questions} question(s), so no annotator can pass")

        # Validate max_attempts
        if 'max_attempts' in criteria:
            max_attempts = criteria['max_attempts']
            if not isinstance(max_attempts, int) or max_attempts < 1:
                raise ConfigValidationError("training.passing_criteria.max_attempts must be a positive integer")

        # Unchecked, a string here raised on every training page load
        # (should_fail_due_to_mistakes compares it with a number).
        for key in ('max_mistakes', 'max_mistakes_per_question'):
            if key in criteria:
                value = criteria[key]
                if isinstance(value, bool) or not isinstance(value, int) or value < -1:
                    raise ConfigValidationError(
                        f"training.passing_criteria.{key} must be a whole number: "
                        f"-1 or 0 for no limit, or 1 or more")

        # Validate require_all_correct
        if 'require_all_correct' in criteria:
            if not isinstance(criteria['require_all_correct'], bool):
                raise ConfigValidationError("training.passing_criteria.require_all_correct must be a boolean")

        if 'count_retries' in criteria:
            if not isinstance(criteria['count_retries'], bool):
                raise ConfigValidationError("training.passing_criteria.count_retries must be a boolean")

    # The gold answers boot resolves when it loads the training file
    # (load_training_data): a span given as words the question does not
    # contain, an answer a scheme cannot take. Only boot checked them, so
    # `potato validate` passed a config that `potato start` refused. Same
    # text key and message as boot; a file that does not parse is reported
    # when the training data loads.
    try:
        with open(validated_path, encoding='utf-8') as f:
            instances = json.load(f).get('training_instances') or []
    except (OSError, ValueError, AttributeError, TypeError):
        instances = []
    text_key = (config_data.get('item_properties') or {}).get('text_key', 'text')
    for instance in instances if isinstance(instances, list) else []:
        if not isinstance(instance, dict) or not isinstance(instance.get('correct_answers'), dict):
            continue
        question_text = instance.get(text_key) or instance.get('text', '')
        for scheme_name, answer in instance['correct_answers'].items():
            _, problem = training_gold(config_data.get('annotation_schemes'),
                                       scheme_name, answer, question_text)
            if problem:
                raise ConfigValidationError(
                    f"Training instance {instance.get('id')}: {problem}")

    # Validate feedback settings
    if 'feedback' in training_config:
        feedback = training_config['feedback']
        if not isinstance(feedback, dict):
            raise ConfigValidationError("training.feedback must be a dictionary")

        # Validate show_explanations
        if 'show_explanations' in feedback:
            if not isinstance(feedback['show_explanations'], bool):
                raise ConfigValidationError("training.feedback.show_explanations must be a boolean")

        # Validate allow_retry
        if 'allow_retry' in feedback:
            if not isinstance(feedback['allow_retry'], bool):
                raise ConfigValidationError("training.feedback.allow_retry must be a boolean")

    # The training block's own keys are checked against the allowlist, but
    # nothing looked inside these two, so a misspelt `min_corect` was ignored
    # without a word.
    for block, allowed in (
            ('passing_criteria', {'min_correct', 'require_all_correct', 'max_mistakes',
                                  'max_mistakes_per_question', 'max_attempts',
                                  'count_retries'}),
            ('feedback', {'show_explanations', 'allow_retry'})):
        section = training_config.get(block)
        if isinstance(section, dict):
            for key in sorted(set(section) - allowed):
                logger.warning("Unknown key training.%s.%s is ignored (known: %s)",
                               block, key, ", ".join(sorted(allowed)))

    # Validate failure action
    if 'failure_action' in training_config:
        failure_action = training_config['failure_action']
        valid_actions = ['move_to_done', 'repeat_training']
        if failure_action not in valid_actions:
            raise ConfigValidationError(f"training.failure_action must be one of: {', '.join(valid_actions)}")


def validate_training_data_file(data_file_path: str, annotation_schemes: List[Dict[str, Any]]) -> None:
    """
    Validate training data file format and consistency.

    Args:
        data_file_path: Path to the training data file
        annotation_schemes: List of annotation schemes to validate against

    Raises:
        ConfigValidationError: If training data is invalid
    """
    try:
        with open(data_file_path, 'r', encoding='utf-8') as f:
            training_data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigValidationError(f"Training data file is not valid JSON: {str(e)}")
    except FileNotFoundError:
        raise ConfigValidationError(f"Training data file not found: {data_file_path}")

    if not isinstance(training_data, dict):
        raise ConfigValidationError("Training data must be a JSON object")

    if 'training_instances' not in training_data:
        raise ConfigValidationError("Training data must contain 'training_instances' field")

    training_instances = training_data['training_instances']
    if not isinstance(training_instances, list):
        raise ConfigValidationError("training_instances must be a list")

    if not training_instances:
        raise ConfigValidationError("training_instances cannot be empty")

    # Create a mapping of scheme names for validation
    scheme_names = {scheme['name'] for scheme in annotation_schemes}

    for i, instance in enumerate(training_instances):
        if not isinstance(instance, dict):
            raise ConfigValidationError(f"Training instance {i} must be a dictionary")

        # Validate required fields
        required_fields = ['id', 'text', 'correct_answers']
        missing_fields = [field for field in required_fields if field not in instance]
        if missing_fields:
            raise ConfigValidationError(f"Training instance {i} missing required fields: {', '.join(missing_fields)}")

        # Validate id
        if not isinstance(instance['id'], str):
            raise ConfigValidationError(f"Training instance {i}.id must be a string")

        # Validate text
        if not isinstance(instance['text'], str):
            raise ConfigValidationError(f"Training instance {i}.text must be a string")

        # Validate correct_answers
        correct_answers = instance['correct_answers']
        if not isinstance(correct_answers, dict):
            raise ConfigValidationError(f"Training instance {i}.correct_answers must be a dictionary")

        # Validate that all correct_answers correspond to annotation schemes
        for scheme_name, answer in correct_answers.items():
            if scheme_name not in scheme_names:
                raise ConfigValidationError(f"Training instance {i}.correct_answers contains unknown scheme: {scheme_name}")
            _, problem = training_gold(annotation_schemes, scheme_name, answer,
                                       instance.get('text'))
            if problem:
                raise ConfigValidationError(f"Training instance {i}.correct_answers: {problem}")

        # Validate explanation if present
        if 'explanation' in instance:
            if not isinstance(instance['explanation'], str):
                raise ConfigValidationError(f"Training instance {i}.explanation must be a string")


def training_gold(annotation_schemes, scheme_name, answer, text):
    """A training question's gold answer for one scheme, checked and in the
    form grading reads: ``(answer, None)``, or ``(None, problem)`` when no
    trainee could ever be graded right.

    A span scheme's spans may be given as offsets or as the words they cover,
    and come back as offsets. A link, coreference or event scheme can only be
    answered ``{"nothing_here": true}``: training does not read those marks.
    """
    problem = _nothing_gold_problem(annotation_schemes, scheme_name, answer)
    if problem:
        return None, problem
    from potato.server_utils.training_grading import (
        SPAN_TYPES, UNGRADED_MARK_TYPES, is_nothing_answer, span_gold)
    if is_nothing_answer(answer):
        return answer, None
    scheme = next((s for s in annotation_schemes or []
                   if isinstance(s, dict) and s.get("name") == scheme_name), None)
    kind = (scheme or {}).get("annotation_type")
    if kind in UNGRADED_MARK_TYPES:
        return None, (f"'{scheme_name}' is a {kind} scheme; training grades its "
                      f"answer only as {{nothing_here: true}}")
    if kind in SPAN_TYPES:
        spans, why = span_gold(answer, scheme, text or "")
        if why:
            return None, f"'{scheme_name}': {why}"
        return spans, None
    return answer, None


def _nothing_gold_problem(annotation_schemes, scheme_name, answer):
    """Why a gold answer of ``{"nothing_here": true}`` cannot be given, or None.

    Only a scheme that shows the "Nothing to mark here" checkbox can be
    answered that way (schemas/nothing_option.py); elsewhere no trainee could
    ever get the question right.
    """
    from potato.server_utils.training_grading import is_nothing_answer
    if not is_nothing_answer(answer):
        return None
    from potato.server_utils.schemas.nothing_option import offers_nothing_option
    scheme = next((s for s in annotation_schemes or []
                   if isinstance(s, dict) and s.get("name") == scheme_name), None)
    if scheme is not None and offers_nothing_option(scheme):
        return None
    return (f"'{scheme_name}' is answered {{nothing_here: true}}, but it shows no "
            f"\"Nothing to mark here\" checkbox. Only a required marking scheme "
            f"without nothing_option: false shows one.")


def validate_batch_assignment_config(config_data: Dict[str, Any]) -> None:
    """
    Validate batch assignment configuration.

    ``batch_assignment`` supports explicit annotator cohorts for repeat-round
    studies. Each group defines annotators allowed to receive a fixed item set,
    either inline or through a separate supported data file. Items may also
    carry annotator lists via ``annotator_key``; that field is validated at
    assignment time because data files load later.
    """
    if 'batch_assignment' not in config_data:
        return

    batch_config = config_data['batch_assignment']
    if not isinstance(batch_config, dict):
        raise ConfigValidationError("batch_assignment must be a dictionary")

    annotator_key = batch_config.get('annotator_key')
    if annotator_key is not None and (
        not isinstance(annotator_key, str) or not annotator_key.strip()
    ):
        raise ConfigValidationError("batch_assignment.annotator_key must be a non-empty string")

    auto_assign_annotators = batch_config.get('auto_assign_annotators', False)
    if not isinstance(auto_assign_annotators, bool):
        raise ConfigValidationError("batch_assignment.auto_assign_annotators must be a boolean")

    groups = batch_config.get('groups', [])
    if groups is None:
        return
    if not isinstance(groups, list):
        raise ConfigValidationError("batch_assignment.groups must be a list")

    for idx, group in enumerate(groups):
        if not isinstance(group, dict):
            raise ConfigValidationError(f"batch_assignment.groups[{idx}] must be a dictionary")

        users = group.get('annotators', group.get('users'))
        instances = group.get('instances', group.get('items', group.get('instance_ids')))
        file_entry = group.get(
            'instances_file',
            group.get('items_file', group.get('instance_ids_file')),
        )
        data_file_entry = group.get(
            'data_file',
            group.get('input_data_file', group.get('input_file')),
        )

        if users is None and auto_assign_annotators:
            users = []

        if not isinstance(users, list) or (not users and not auto_assign_annotators):
            raise ConfigValidationError(
                f"batch_assignment.groups[{idx}] must define non-empty annotators/users list"
            )
        if not all(isinstance(user, str) and user.strip() for user in users):
            raise ConfigValidationError(
                f"batch_assignment.groups[{idx}].annotators/users must contain non-empty strings"
            )

        has_instances = instances is not None
        has_file = file_entry is not None or data_file_entry is not None

        if not has_instances and not has_file:
            raise ConfigValidationError(
                f"batch_assignment.groups[{idx}] must define either "
                "instances/items/instance_ids, instances_file/items_file/"
                "instance_ids_file, or data_file/input_data_file/input_file"
            )

        if has_instances and (not isinstance(instances, list) or not instances):
            raise ConfigValidationError(
                f"batch_assignment.groups[{idx}] must define non-empty instances/items/instance_ids list"
            )
        if has_instances and not all(isinstance(instance, str) and instance.strip() for instance in instances):
            raise ConfigValidationError(
                f"batch_assignment.groups[{idx}].instances/items/instance_ids must contain non-empty strings"
            )

        for checked_file_entry in (file_entry, data_file_entry):
            if checked_file_entry is None:
                continue
            if isinstance(checked_file_entry, str):
                if not checked_file_entry.strip():
                    raise ConfigValidationError(
                        f"batch_assignment.groups[{idx}] file path must be non-empty"
                    )
            elif isinstance(checked_file_entry, dict):
                path = checked_file_entry.get('path')
                if not isinstance(path, str) or not path.strip():
                    raise ConfigValidationError(
                        f"batch_assignment.groups[{idx}] file entry must define a non-empty path"
                    )
                encoding = checked_file_entry.get('encoding')
                if encoding is not None and not isinstance(encoding, str):
                    raise ConfigValidationError(
                        f"batch_assignment.groups[{idx}] file encoding must be a string"
                    )
            else:
                raise ConfigValidationError(
                    f"batch_assignment.groups[{idx}] file entry must be a path string or mapping"
                )

        for key in ('max_annotators', 'annotator_count', 'slots'):
            if key not in group:
                continue
            value = group[key]
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ConfigValidationError(
                    f"batch_assignment.groups[{idx}].{key} must be a positive integer"
                )


def _batch_assignment_has_group_data_files(config_data: Dict[str, Any]) -> bool:
    batch_config = config_data.get('batch_assignment')
    if not isinstance(batch_config, dict):
        return False
    for group in batch_config.get('groups') or []:
        if not isinstance(group, dict):
            continue
        if group.get('data_file') or group.get('input_data_file') or group.get('input_file'):
            return True
    return False


DATA_SOURCE_REQUIRED_MESSAGE = (
    "At least one data source must be configured: "
    "'data_files', 'data_directory', 'data_sources', or "
    "'batch_assignment.groups[].data_file'"
)


def config_has_data_source(config_data: Dict[str, Any]) -> bool:
    """Whether the config names at least one way to get items.

    There are four mutually-acceptable sources, and tools that answer this
    question by hand keep learning about them one at a time: the preview CLI
    still asked only about ``data_files``/``data_directory`` when v2.8.0 shipped
    live database ingestion, so it reported a hard ERROR on a ``data_sources``
    config the server loads without complaint. Both callers go through here now,
    so a fifth source is one edit rather than two.
    """
    if not isinstance(config_data, dict):
        return False
    data_files = config_data.get('data_files')
    if isinstance(data_files, list) and data_files:
        return True
    if config_data.get('data_directory'):
        return True
    if config_data.get('data_sources'):
        return True
    return _batch_assignment_has_group_data_files(config_data)


def validate_rbac_config(config_data: Dict[str, Any]) -> None:
    """Validate the optional ``rbac`` block.

    Rules:
      * ``rbac`` is a mapping.
      * ``roles`` maps role names to lists of known permission strings.
      * ``user_role_assignments`` / ``sso_role_mapping`` map strings to role
        names that resolve (built-in defaults or a role declared in ``roles``).
    """
    rbac = config_data.get('rbac')
    if rbac is None:
        return
    if not isinstance(rbac, dict):
        raise ConfigValidationError("rbac must be a dictionary")

    from potato.server_utils.rbac import Permission, DEFAULT_ROLE_PERMISSIONS

    known_roles = set(DEFAULT_ROLE_PERMISSIONS.keys())
    roles = rbac.get('roles')
    if roles is not None:
        if not isinstance(roles, dict):
            raise ConfigValidationError("rbac.roles must be a mapping of role -> permissions")
        for role, perms in roles.items():
            if not isinstance(perms, (list, tuple)):
                raise ConfigValidationError(
                    f"rbac.roles['{role}'] must be a list of permissions"
                )
            for perm in perms:
                if perm not in Permission.ALL:
                    raise ConfigValidationError(
                        f"rbac.roles['{role}'] has unknown permission '{perm}'. "
                        f"Valid permissions: {sorted(Permission.ALL)}"
                    )
            known_roles.add(role)

    for field in ('user_role_assignments', 'sso_role_mapping'):
        mapping = rbac.get(field)
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            raise ConfigValidationError(f"rbac.{field} must be a mapping")
        for key, role in mapping.items():
            if not isinstance(role, str) or role not in known_roles:
                raise ConfigValidationError(
                    f"rbac.{field}['{key}'] references unknown role '{role}'. "
                    f"Declare it under rbac.roles or use a built-in role "
                    f"({sorted(DEFAULT_ROLE_PERMISSIONS)})."
                )

    enabled = rbac.get('enabled', True)
    if not isinstance(enabled, bool):
        raise ConfigValidationError("rbac.enabled must be a boolean")


def validate_cohort_schemes_config(config_data: Dict[str, Any]) -> None:
    """Validate ``scheme_sets`` and per-group ``schemes`` bindings.

    A ``schemes`` binding (top-level scheme_set or batch group) may be:
      * a string naming a ``scheme_sets`` entry or a global scheme's ``name``;
      * a list whose items are global scheme names or inline scheme dicts.
    Named references must resolve against ``scheme_sets`` or the global
    ``annotation_schemes``.
    """
    scheme_sets = config_data.get('scheme_sets')
    global_schemes = config_data.get('annotation_schemes') or []
    global_scheme_names = {
        s.get('name') for s in global_schemes if isinstance(s, dict) and s.get('name')
    }
    scheme_set_names = set()

    if scheme_sets is not None:
        if not isinstance(scheme_sets, dict):
            raise ConfigValidationError("scheme_sets must be a mapping of name -> scheme list")
        scheme_set_names = set(scheme_sets.keys())
        for name, members in scheme_sets.items():
            _validate_scheme_binding(
                members, f"scheme_sets['{name}']",
                global_scheme_names, scheme_set_names=set(),
            )

    batch_config = config_data.get('batch_assignment')
    if isinstance(batch_config, dict):
        for idx, group in enumerate(batch_config.get('groups') or []):
            if not isinstance(group, dict) or 'schemes' not in group:
                continue
            _validate_scheme_binding(
                group['schemes'], f"batch_assignment.groups[{idx}].schemes",
                global_scheme_names, scheme_set_names,
            )


def _validate_scheme_binding(binding, path, global_scheme_names, scheme_set_names):
    """Validate a single ``schemes`` binding value (str, or list of str/dicts)."""
    if isinstance(binding, str):
        if binding not in scheme_set_names and binding not in global_scheme_names:
            raise ConfigValidationError(
                f"{path} references unknown scheme set / scheme name '{binding}'"
            )
        return
    if not isinstance(binding, list) or not binding:
        raise ConfigValidationError(
            f"{path} must be a non-empty scheme-set name or list of schemes"
        )
    for member in binding:
        if isinstance(member, str):
            if member not in global_scheme_names:
                raise ConfigValidationError(
                    f"{path} references unknown scheme name '{member}' "
                    f"(not found in annotation_schemes)"
                )
        elif isinstance(member, dict):
            validate_single_annotation_scheme(member, path)
        else:
            raise ConfigValidationError(
                f"{path} entries must be scheme names or inline scheme mappings"
            )


def validate_category_assignment_config(config_data: Dict[str, Any]) -> None:
    """
    Validate category assignment configuration.

    This function validates the category_assignment configuration section which
    controls how users are assigned to annotation categories based on their
    training/prestudy performance.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If category assignment configuration is invalid
    """
    if 'category_assignment' not in config_data:
        return  # Category assignment is optional

    cat_config = config_data['category_assignment']
    if not isinstance(cat_config, dict):
        raise ConfigValidationError("category_assignment must be a dictionary")

    # Validate enabled flag
    if 'enabled' in cat_config:
        if not isinstance(cat_config['enabled'], bool):
            raise ConfigValidationError("category_assignment.enabled must be a boolean")

    # If not enabled, skip further validation
    if not cat_config.get('enabled', True):
        return

    # Validate category_key (optional, can also be in item_properties)
    if 'category_key' in cat_config:
        if not isinstance(cat_config['category_key'], str) or not cat_config['category_key'].strip():
            raise ConfigValidationError("category_assignment.category_key must be a non-empty string")

    # Validate dynamic expertise block. Every reader does
    # `dynamic.get('enabled')`, so the natural shorthand
    # `dynamic: true` used to reach them and raise AttributeError while
    # building the item state manager -- a crash at boot, from a config
    # that validated.
    if 'dynamic' in cat_config and not isinstance(cat_config['dynamic'], dict):
        raise ConfigValidationError(
            "category_assignment.dynamic must be a dictionary. To turn "
            "dynamic expertise on, write `dynamic: {enabled: true}`.")

    # Validate qualification settings
    if 'qualification' in cat_config:
        qual = cat_config['qualification']
        if not isinstance(qual, dict):
            raise ConfigValidationError("category_assignment.qualification must be a dictionary")

        # Accepted for compatibility but read by nothing: qualifications come
        # only from the training phase (calculate_and_set_qualifications), so
        # these promised a prestudy source and a score combination that never
        # happened.
        inert = [k for k in ('source', 'combine_method') if k in qual]
        if inert:
            logger.warning(
                "category_assignment.qualification.%s %s not used: "
                "qualifications are computed from the training phase only. "
                "Remove %s.",
                " and ".join(inert), "is" if len(inert) == 1 else "are",
                "it" if len(inert) == 1 else "them")

        # Validate source
        if 'source' in qual:
            valid_sources = ['training', 'prestudy', 'both']
            if qual['source'] not in valid_sources:
                raise ConfigValidationError(
                    f"category_assignment.qualification.source must be one of: {', '.join(valid_sources)}"
                )

        # Validate threshold
        if 'threshold' in qual:
            threshold = qual['threshold']
            if not isinstance(threshold, (int, float)) or threshold < 0.0 or threshold > 1.0:
                raise ConfigValidationError(
                    "category_assignment.qualification.threshold must be a number between 0.0 and 1.0"
                )

        # Validate min_questions
        if 'min_questions' in qual:
            min_q = qual['min_questions']
            if not isinstance(min_q, int) or min_q < 1:
                raise ConfigValidationError(
                    "category_assignment.qualification.min_questions must be a positive integer"
                )

        # Validate combine_method (for combining prestudy and training scores)
        if 'combine_method' in qual:
            valid_methods = ['average', 'max', 'sum']
            if qual['combine_method'] not in valid_methods:
                raise ConfigValidationError(
                    f"category_assignment.qualification.combine_method must be one of: {', '.join(valid_methods)}"
                )

    # Validate fallback behavior
    if 'fallback' in cat_config:
        valid_fallbacks = ['uncategorized', 'random', 'none']
        if cat_config['fallback'] not in valid_fallbacks:
            raise ConfigValidationError(
                f"category_assignment.fallback must be one of: {', '.join(valid_fallbacks)}"
            )

    # Validate dynamic expertise settings
    if 'dynamic' in cat_config:
        dynamic = cat_config['dynamic']
        if not isinstance(dynamic, dict):
            raise ConfigValidationError("category_assignment.dynamic must be a dictionary")

        # Validate enabled flag
        if 'enabled' in dynamic:
            if not isinstance(dynamic['enabled'], bool):
                raise ConfigValidationError("category_assignment.dynamic.enabled must be a boolean")

        # If dynamic is not enabled, skip further validation
        if not dynamic.get('enabled', False):
            return

        # Validate agreement_method
        if 'agreement_method' in dynamic:
            valid_methods = ['majority_vote', 'super_majority', 'unanimous']
            if dynamic['agreement_method'] not in valid_methods:
                raise ConfigValidationError(
                    f"category_assignment.dynamic.agreement_method must be one of: {', '.join(valid_methods)}"
                )

        # Validate min_annotations_for_consensus
        if 'min_annotations_for_consensus' in dynamic:
            min_ann = dynamic['min_annotations_for_consensus']
            if not isinstance(min_ann, int) or min_ann < 2:
                raise ConfigValidationError(
                    "category_assignment.dynamic.min_annotations_for_consensus must be an integer >= 2"
                )

        # Validate learning_rate
        if 'learning_rate' in dynamic:
            lr = dynamic['learning_rate']
            if not isinstance(lr, (int, float)) or lr <= 0.0 or lr > 1.0:
                raise ConfigValidationError(
                    "category_assignment.dynamic.learning_rate must be a number between 0.0 (exclusive) and 1.0"
                )

        # Validate update_interval_seconds
        if 'update_interval_seconds' in dynamic:
            interval = dynamic['update_interval_seconds']
            if not isinstance(interval, (int, float)) or interval < 1:
                raise ConfigValidationError(
                    "category_assignment.dynamic.update_interval_seconds must be a number >= 1"
                )

        # Validate base_probability
        if 'base_probability' in dynamic:
            base_prob = dynamic['base_probability']
            if not isinstance(base_prob, (int, float)) or base_prob < 0.0 or base_prob > 1.0:
                raise ConfigValidationError(
                    "category_assignment.dynamic.base_probability must be a number between 0.0 and 1.0"
                )


def validate_diversity_config(config_data: Dict[str, Any]) -> None:
    """
    Validate diversity ordering configuration.

    This function validates the diversity_ordering section which controls
    embedding-based clustering for diverse item ordering.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If diversity ordering configuration is invalid
    """
    if 'diversity_ordering' not in config_data:
        return  # Diversity ordering is optional

    dc = config_data['diversity_ordering']
    if not isinstance(dc, dict):
        raise ConfigValidationError("diversity_ordering must be a dictionary")

    # Validate enabled flag
    if 'enabled' in dc:
        if not isinstance(dc['enabled'], bool):
            raise ConfigValidationError("diversity_ordering.enabled must be a boolean")

    # If not enabled, skip further validation
    if not dc.get('enabled', False):
        return

    # Validate model_name
    if 'model_name' in dc:
        if not isinstance(dc['model_name'], str) or not dc['model_name'].strip():
            raise ConfigValidationError("diversity_ordering.model_name must be a non-empty string")

    # Validate num_clusters
    if 'num_clusters' in dc:
        num_clusters = dc['num_clusters']
        if not isinstance(num_clusters, int) or num_clusters < 2:
            raise ConfigValidationError("diversity_ordering.num_clusters must be an integer >= 2")

    # Validate items_per_cluster
    if 'items_per_cluster' in dc:
        items_per_cluster = dc['items_per_cluster']
        if not isinstance(items_per_cluster, int) or items_per_cluster < 1:
            raise ConfigValidationError("diversity_ordering.items_per_cluster must be a positive integer")

    # Validate auto_clusters
    if 'auto_clusters' in dc:
        if not isinstance(dc['auto_clusters'], bool):
            raise ConfigValidationError("diversity_ordering.auto_clusters must be a boolean")

    # Validate prefill_count
    if 'prefill_count' in dc:
        prefill_count = dc['prefill_count']
        if not isinstance(prefill_count, int) or prefill_count < 0:
            raise ConfigValidationError("diversity_ordering.prefill_count must be a non-negative integer")

    # Validate batch_size
    if 'batch_size' in dc:
        batch_size = dc['batch_size']
        if not isinstance(batch_size, int) or batch_size < 1:
            raise ConfigValidationError("diversity_ordering.batch_size must be a positive integer")

    # Validate recluster_threshold
    if 'recluster_threshold' in dc:
        recluster_threshold = dc['recluster_threshold']
        if not isinstance(recluster_threshold, (int, float)) or recluster_threshold < 0 or recluster_threshold > 1:
            raise ConfigValidationError(
                "diversity_ordering.recluster_threshold must be a number between 0 and 1"
            )

    # Validate preserve_visited
    if 'preserve_visited' in dc:
        if not isinstance(dc['preserve_visited'], bool):
            raise ConfigValidationError("diversity_ordering.preserve_visited must be a boolean")

    # Validate trigger_ai_prefetch
    if 'trigger_ai_prefetch' in dc:
        if not isinstance(dc['trigger_ai_prefetch'], bool):
            raise ConfigValidationError("diversity_ordering.trigger_ai_prefetch must be a boolean")

    # Validate cache_dir
    if 'cache_dir' in dc:
        cache_dir = dc['cache_dir']
        if cache_dir is not None and (not isinstance(cache_dir, str) or not cache_dir.strip()):
            raise ConfigValidationError(
                "diversity_ordering.cache_dir must be a non-empty string or null"
            )


def validate_embeddings_config(config_data: Dict[str, Any]) -> None:
    """Validate the project-wide ``embeddings`` block.

    Deliberately shallow: backend-specific keys belong to the backend, and a
    validator that enumerates them here goes stale the first time someone adds
    one. What is checked is what silently misbehaves — an unknown backend name
    (which would otherwise be discovered only when the corpus map came up
    empty) and a 'custom' backend with nothing to call.

    Raises:
        ConfigValidationError: if the block cannot produce an embedder.
    """
    if 'embeddings' not in config_data:
        return

    block = config_data['embeddings']
    if not isinstance(block, dict):
        raise ConfigValidationError("embeddings must be a dictionary")

    backend = block.get('backend', 'auto')
    if not isinstance(backend, str):
        raise ConfigValidationError("embeddings.backend must be a string")

    from potato.embedders import backend_names
    known = set(backend_names()) | {'auto'}
    if backend not in known:
        raise ConfigValidationError(
            f"embeddings.backend '{backend}' is not a known backend. "
            f"Available: {', '.join(sorted(known))}")

    if backend == 'custom' and not (block.get('entrypoint')
                                    or block.get('endpoint')):
        raise ConfigValidationError(
            "embeddings.backend is 'custom' but neither embeddings.entrypoint "
            "('module.path:callable') nor embeddings.endpoint (an HTTP URL) "
            "was set")

    entrypoint = block.get('entrypoint')
    if entrypoint is not None and (not isinstance(entrypoint, str)
                                   or ':' not in entrypoint):
        raise ConfigValidationError(
            "embeddings.entrypoint must look like 'module.path:callable', "
            f"got {entrypoint!r}")

    for key in ('model', 'source_field', 'cache_dir', 'media_root'):
        if key in block and block[key] is not None and not isinstance(block[key], str):
            raise ConfigValidationError(f"embeddings.{key} must be a string")


def validate_embedding_visualization_config(config_data: Dict[str, Any]) -> None:
    """
    Validate embedding visualization configuration.

    This function validates the embedding_visualization section which controls
    the admin dashboard 2D visualization of embeddings.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If embedding visualization configuration is invalid
    """
    if 'embedding_visualization' not in config_data:
        return  # Embedding visualization is optional

    ev = config_data['embedding_visualization']
    if not isinstance(ev, dict):
        raise ConfigValidationError("embedding_visualization must be a dictionary")

    # Validate enabled flag
    if 'enabled' in ev:
        if not isinstance(ev['enabled'], bool):
            raise ConfigValidationError("embedding_visualization.enabled must be a boolean")

    # If not enabled, skip further validation
    if not ev.get('enabled', True):
        return

    # Validate sample_size
    if 'sample_size' in ev:
        sample_size = ev['sample_size']
        if not isinstance(sample_size, int) or sample_size < 1:
            raise ConfigValidationError(
                "embedding_visualization.sample_size must be a positive integer"
            )

    # Validate include_all_annotated
    if 'include_all_annotated' in ev:
        if not isinstance(ev['include_all_annotated'], bool):
            raise ConfigValidationError(
                "embedding_visualization.include_all_annotated must be a boolean"
            )

    # Validate embedding_model
    if 'embedding_model' in ev:
        if not isinstance(ev['embedding_model'], str) or not ev['embedding_model'].strip():
            raise ConfigValidationError(
                "embedding_visualization.embedding_model must be a non-empty string"
            )

    # Validate image_embedding_model
    if 'image_embedding_model' in ev:
        if not isinstance(ev['image_embedding_model'], str) or not ev['image_embedding_model'].strip():
            raise ConfigValidationError(
                "embedding_visualization.image_embedding_model must be a non-empty string"
            )

    # Validate UMAP configuration
    if 'umap' in ev:
        umap_config = ev['umap']
        if not isinstance(umap_config, dict):
            raise ConfigValidationError("embedding_visualization.umap must be a dictionary")

        # Validate n_neighbors
        if 'n_neighbors' in umap_config:
            n_neighbors = umap_config['n_neighbors']
            if not isinstance(n_neighbors, int) or n_neighbors < 2:
                raise ConfigValidationError(
                    "embedding_visualization.umap.n_neighbors must be an integer >= 2"
                )

        # Validate min_dist
        if 'min_dist' in umap_config:
            min_dist = umap_config['min_dist']
            if not isinstance(min_dist, (int, float)) or min_dist < 0 or min_dist > 1:
                raise ConfigValidationError(
                    "embedding_visualization.umap.min_dist must be a number between 0 and 1"
                )

        # Validate metric
        if 'metric' in umap_config:
            valid_metrics = ['cosine', 'euclidean', 'manhattan', 'correlation']
            if umap_config['metric'] not in valid_metrics:
                raise ConfigValidationError(
                    f"embedding_visualization.umap.metric must be one of: {valid_metrics}"
                )

    # Validate label_source
    if 'label_source' in ev:
        valid_sources = ['mace', 'majority']
        if ev['label_source'] not in valid_sources:
            raise ConfigValidationError(
                f"embedding_visualization.label_source must be one of: {valid_sources}"
            )


# Config blocks that carry LLM endpoint settings (endpoint_type, model,
# base_url, api_key, max_tokens, ...). Environment variable references
# (${VAR}) inside these blocks are substituted at load time so a single set
# of env vars can retarget every config at a different LLM endpoint.
# Substitution is deliberately NOT applied to the whole config: prompt
# templates, layouts, and instance text elsewhere may legitimately contain
# ${...}-looking content.
_LLM_ENV_SUBSTITUTION_BLOCKS = (
    "live_agent",
    "live_coding_agent",
    "solo_mode",
    "labeling_engine",
    "judge_calibration",
    "agent_proxy",
    "chat_support",
)

# Keys whose values must be numeric after env substitution (YAML gives typed
# scalars, but ${VAR} substitution always yields strings).
_NUMERIC_LLM_KEYS = {"max_tokens", "temperature", "timeout", "max_turns", "max_steps", "top_p"}

# Top-level secrets that accept ${VAR}. These are not part of an LLM block, but
# the docs have long shown `secret_key: ${POTATO_SECRET_KEY}` — which silently
# stored the literal string "${POTATO_SECRET_KEY}" as the Flask signing key.
# A fixed, publicly documented signing key means anyone can forge a session
# cookie, so this is a security fix rather than a convenience.
_SECRET_SUBSTITUTION_KEYS = ("secret_key", "admin_api_key")


def server_env(name: str) -> Optional[str]:
    """The server's environment variable `name`, or None while a config from
    a remote caller is being validated (see credentials.sealed_environment)."""
    from potato.data_sources.credentials import server_env as _server_env
    return _server_env(name)


def _substitute_env_typed(value: Any, key: Optional[str] = None) -> Any:
    """Recursively substitute ${VAR} references, coercing numeric LLM settings.

    Behaves like credentials.substitute_env_vars, but when a substitution
    happens under a known-numeric key (e.g. max_tokens), the resulting string
    is converted back to int/float so downstream API clients receive typed
    values.
    """
    from potato.data_sources.credentials import substitute_env_vars

    if isinstance(value, dict):
        return {k: _substitute_env_typed(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_env_typed(v, key) for v in value]
    if isinstance(value, str):
        substituted = substitute_env_vars(value)
        if key in _NUMERIC_LLM_KEYS and isinstance(substituted, str) and substituted != value:
            try:
                return int(substituted)
            except ValueError:
                try:
                    return float(substituted)
                except ValueError:
                    return substituted
        return substituted
    return value


def _substitute_llm_block_env_vars(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Apply env var substitution to the whitelisted LLM config blocks.

    Complements _merge_ai_config_file (which handles ai_support): blocks like
    live_agent, solo_mode, judge_calibration, and agent_proxy configure their
    own endpoints and previously received no substitution (solo_mode only
    expanded api_key itself).
    """
    for block_name in _LLM_ENV_SUBSTITUTION_BLOCKS:
        block = config_data.get(block_name)
        if isinstance(block, dict):
            config_data[block_name] = _substitute_env_typed(block)

    # Top-level secret scalars.
    for key in _SECRET_SUBSTITUTION_KEYS:
        if isinstance(config_data.get(key), str):
            config_data[key] = _substitute_env_typed(config_data[key], key)

    # huggingface_backup.token. The documented form is `token: "${HF_TOKEN}"`,
    # which without this reaches CommitScheduler as that literal string and the
    # backup silently never authenticates.
    backup_block = config_data.get("huggingface_backup")
    if isinstance(backup_block, dict) and isinstance(backup_block.get("token"), str):
        backup_block["token"] = _substitute_env_typed(backup_block["token"], "token")

    # backup.sinks[*] credentials take the same `${VAR}` form.
    backup_settings = config_data.get("backup")
    if isinstance(backup_settings, dict):
        for sink in backup_settings.get("sinks") or []:
            if not isinstance(sink, dict):
                continue
            for key in ("token", "access_key_id", "secret_access_key",
                        "bucket", "endpoint_url"):
                if isinstance(sink.get(key), str):
                    sink[key] = _substitute_env_typed(sink[key], key)

    # OAuth client secrets, which live per-provider under authentication.providers.
    auth_block = config_data.get("authentication")
    if isinstance(auth_block, dict):
        providers = auth_block.get("providers")
        if isinstance(providers, dict):
            for provider_name, provider_cfg in providers.items():
                if not isinstance(provider_cfg, dict):
                    continue
                for key in ("client_secret", "client_id"):
                    if isinstance(provider_cfg.get(key), str):
                        provider_cfg[key] = _substitute_env_typed(provider_cfg[key], key)

    # Anywhere else. The deploy preflight (D006) flags a literal credential at
    # any key path and says to replace it with ${ENV_VAR}; blocks outside the
    # lists above (trace_ingestion, for one) then kept the literal "${API_KEY}"
    # as their secret. A credential-named leaf, or a value that is exactly one
    # ${VAR} reference, is expanded wherever it sits.
    _substitute_secret_references(config_data)

    return config_data


#: Leaf names the deploy preflight treats as credentials (D006); kept in step
#: with potato/deploy/preflight.py by tests/unit/test_secret_env_substitution.py.
_SECRET_LEAF_NAMES = ("api_key", "secret_key", "client_secret", "password",
                      "token", "access_token", "auth_token")
_WHOLE_ENV_REFERENCE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")


def _substitute_secret_references(node: Any) -> None:
    if isinstance(node, dict):
        items = node.items()
    elif isinstance(node, list):
        items = enumerate(node)
    else:
        return
    for key, value in list(items):
        if isinstance(value, str):
            if "${" in value and (key in _SECRET_LEAF_NAMES
                                  or _WHOLE_ENV_REFERENCE.match(value)):
                node[key] = _substitute_env_typed(value, key if isinstance(key, str) else None)
        else:
            _substitute_secret_references(value)


def _merge_ai_config_file(config_data: Dict[str, Any], config_dir: str) -> Dict[str, Any]:
    """
    Merge an external ai-config.yaml into the main config if specified.

    When ai_support.ai_config_file is set, loads that YAML file and merges its
    contents into the ai_support section. The external file provides endpoint-specific
    details (endpoint_type, model, api_key, base_url) while the inline ai_config
    provides defaults (temperature, max_tokens, include settings).

    Args:
        config_data: The parsed main configuration dictionary
        config_dir: Directory containing the main config file (for resolving relative paths)

    Returns:
        The config_data with external AI config merged in (modified in place and returned)
    """
    if "ai_support" not in config_data:
        return config_data

    ai_support = config_data.get("ai_support")
    if not isinstance(ai_support, dict):
        return config_data

    ai_config_file = ai_support.get("ai_config_file")

    if not ai_config_file:
        # No external file specified: substitute env vars across the whole
        # inline block. `endpoint_type` sits beside `ai_config` rather than
        # inside it, and used to be skipped, so a config written as
        # `endpoint_type: ${POTATO_LLM_TEXT_ENDPOINT_TYPE}` reached validation
        # with the literal `${...}` as its value and was rejected as an
        # unknown endpoint type.
        config_data["ai_support"] = _substitute_env_typed(ai_support)
        return config_data

    if not isinstance(ai_config_file, str):
        logger.warning("ai_support.ai_config_file must be a string. Ignoring.")
        return config_data

    from potato.data_sources.credentials import environment_sealed
    if environment_sealed():
        # A config sent over /mcp names a path on the study server's disk.
        # Reading it would merge that file into the config, and validator
        # errors would quote it back to the caller.
        logger.warning(
            f"ai_support.ai_config_file ('{ai_config_file}') was not read: "
            "this validator runs beside a live study and does not open files "
            "a remote config names. Check it locally with `potato validate`.")
        return config_data

    # Resolve relative to config file directory
    ai_config_path = os.path.join(config_dir, ai_config_file)

    if not os.path.exists(ai_config_path):
        logger.warning(
            f"AI config file '{ai_config_file}' not found at {ai_config_path}. "
            f"AI support will be disabled. Create this file with your endpoint details."
        )
        config_data["ai_support"]["enabled"] = False
        return config_data

    # Load external AI config
    try:
        with open(ai_config_path, 'r', encoding='utf-8') as f:
            external_config = yaml.safe_load(f) or {}
    except yaml.YAMLError as e:
        logger.warning(f"Invalid YAML in AI config file '{ai_config_file}': {e}. AI support will be disabled.")
        config_data["ai_support"]["enabled"] = False
        return config_data

    if not isinstance(external_config, dict):
        logger.warning(f"AI config file '{ai_config_file}' must contain a YAML dictionary. AI support will be disabled.")
        config_data["ai_support"]["enabled"] = False
        return config_data

    # Apply environment variable substitution to external config
    external_config = _substitute_env_typed(external_config)

    # Extract endpoint_type from external config (top-level key)
    if "endpoint_type" in external_config:
        ai_support["endpoint_type"] = external_config.pop("endpoint_type")

    # Merge remaining keys into ai_config (external takes precedence)
    ai_config = ai_support.get("ai_config", {})
    if not isinstance(ai_config, dict):
        ai_config = {}
    ai_config.update(external_config)
    ai_support["ai_config"] = ai_config

    # Also apply env var substitution to the final merged ai_config
    ai_support["ai_config"] = _substitute_env_typed(ai_support["ai_config"])

    config_data["ai_support"] = ai_support
    logger.info(f"Loaded AI endpoint config from {ai_config_file}")
    return config_data


#: Boolean keys, mapped back to the words YAML 1.1 ate. `on`/`off` are the only
#: spellings Potato's own keys use (`automatic_assignment.on`, `textarea.on`),
#: so a `True` key is always a mis-parsed `on`.
_YAML_BOOLEAN_KEYS = {True: "on", False: "off"}


def _restore_yaml_boolean_keys(node, config_file: str = "", _path: str = ""):
    """Turn boolean dict *keys* back into the strings they were written as.

    `automatic_assignment: {on: true}` parses as `{True: True}` under YAML 1.1,
    so `config["automatic_assignment"].get("on")` is None and the feature is
    silently off. Four shipped example configs had exactly that, three of them
    disabling automatic assignment without any sign of it.

    It is also a crash: a dict with both a bool and a str key cannot be sorted,
    so `jsonify` on `/api/schemas` raises `TypeError: '<' not supported between
    instances of 'str' and 'bool'` and the annotation form never loads.

    Quoting the key in YAML avoids all of this, and the warning says so -- but a
    config that reads correctly to a human should not need the trick, so the
    value is repaired rather than rejected.
    """
    if isinstance(node, dict):
        repaired = {}
        for key, value in node.items():
            new_key = key
            if isinstance(key, bool):
                new_key = _YAML_BOOLEAN_KEYS[key]
                logger.warning(
                    "%s: `%s:` at %s was read as the boolean %s, because YAML "
                    "treats bare on/off/yes/no as booleans. Reading it as "
                    "`%s` instead; quote the key (`\"%s\":`) to be explicit.",
                    config_file or "config", new_key,
                    _path or "the top level", key, new_key, new_key,
                )
            repaired[new_key] = _restore_yaml_boolean_keys(
                value, config_file, f"{_path}.{new_key}" if _path else str(new_key))
        return repaired
    if isinstance(node, list):
        return [
            _restore_yaml_boolean_keys(item, config_file, f"{_path}[{i}]")
            for i, item in enumerate(node)
        ]
    return node


def load_and_validate_config(config_file: str, project_dir: str) -> Dict[str, Any]:
    """
    Load and validate a YAML configuration file with security checks.

    Args:
        config_file: Path to the configuration file
        project_dir: The project directory

    Returns:
        The validated configuration dictionary

    Raises:
        ConfigSecurityError: If the configuration file is not secure
        ConfigValidationError: If the configuration is invalid
        FileNotFoundError: If the configuration file doesn't exist
    """
    # Validate the config file path itself
    try:
        validated_config_path = validate_path_security(config_file, project_dir)
    except ConfigSecurityError as e:
        raise ConfigSecurityError(f"Configuration file path: {str(e)}")

    if not os.path.exists(validated_config_path):
        raise FileNotFoundError(f"Configuration file not found: {config_file}")

    # Load and parse YAML
    try:
        with open(validated_config_path, 'r', encoding='utf-8') as file_p:
            config_data = yaml.safe_load(file_p)
    except yaml.YAMLError as e:
        raise ConfigValidationError(f"Invalid YAML format in {config_file}: {str(e)}")
    except UnicodeDecodeError as e:
        raise ConfigValidationError(f"Invalid file encoding in {config_file}: {str(e)}")
    except Exception as e:
        raise ConfigValidationError(f"Error reading configuration file {config_file}: {str(e)}")

    # YAML 1.1 turns bare `on`, `off`, `yes` and `no` into booleans, including
    # when they are *keys*. Fix before anything reads the config.
    config_data = _restore_yaml_boolean_keys(config_data, config_file)

    # Get the directory containing the config file for relative path resolution
    config_file_dir = os.path.dirname(validated_config_path)

    config_data = normalize_config_before_validation(config_data, config_file_dir)

    # Fold deprecated keys onto their replacements before anything reads them.
    # Removes the legacy key, so the warn-only pass inside
    # validate_yaml_structure() does not report it a second time.
    apply_deprecated_key_aliases(config_data)

    # Validate the configuration structure
    validate_yaml_structure(config_data, project_dir, config_file_dir)

    # Validate file paths
    validate_file_paths(config_data, project_dir, config_file_dir)

    return config_data


def init_config(args):
    global config

    project_dir = os.getcwd() #get the current working dir as the default project_dir
    config_file = None
    config_file_dir = None

    try:
        # if the .yaml config file is given, directly use it
        if args.config_file[-5:] == '.yaml':
            if os.path.exists(args.config_file):
                print("INFO: when you run the server directly from a .yaml file, please make sure your config file is put in the annotation project folder", file=sys.stderr)
                config_file = args.config_file
                # For direct YAML file usage, we'll determine the project_dir from the config file content
                # after loading it, not from the file path structure
            else:
                raise FileNotFoundError(f"Configuration file not found: {args.config_file}")

        # if the user gives a directory, check if config.yaml or configs/config.yaml exists
        elif os.path.isdir(args.config_file):
            project_dir = args.config_file if os.path.isabs(args.config_file) else os.path.join(project_dir, args.config_file)
            config_folder = os.path.join(args.config_file, 'configs')
            if not os.path.isdir(config_folder):
                raise ConfigValidationError(".yaml file must be put in the configs/ folder under the main project directory when you try to start the project with the project directory, otherwise please directly give the path of the .yaml file")

            #get all the config files
            yamlfiles = [it for it in os.listdir(config_folder) if it[-5:] == '.yaml']

            # if no yaml files found, quit the program
            if len(yamlfiles) == 0:
                raise ConfigValidationError(f"Configuration file not found under {config_folder}, please make sure .yaml file exists in the given directory, or please directly give the path of the .yaml file")
            # if only one yaml file found, directly use it
            elif len(yamlfiles) == 1:
                config_file = os.path.join(config_folder, yamlfiles[0])
                config_file_dir = config_folder

            # if multiple yaml files found, ask the user to choose which one to use
            else:
                # A container has no tty, so input() would block forever with no
                # output and no way to answer it. Fail with the candidate list
                # instead of hanging.
                if os.environ.get("POTATO_NONINTERACTIVE") == "1" or not sys.stdin.isatty():
                    candidates = "\n  ".join(
                        os.path.join(config_folder, name) for name in yamlfiles
                    )
                    raise ConfigValidationError(
                        f"{len(yamlfiles)} config files found under {config_folder} and "
                        "no terminal is attached to choose between them. Pass one "
                        f"explicitly:\n  {candidates}"
                    )
                while True:
                    print("multiple config files found, please select the one you want to use (number 0-%d)"%len(yamlfiles))
                    for i,it in enumerate(yamlfiles):
                        print("[%d] %s"%(i, it))
                    input_id = input("number: ")
                    try:
                        config_file = os.path.join(config_folder, yamlfiles[int(input_id)])
                        config_file_dir = config_folder
                        break
                    except Exception:
                        print("wrong input, please reselect")

        if not config_file:
            raise ConfigValidationError(f"Configuration file not found under {config_folder}, please make sure .yaml file exists in the given directory, or please directly give the path of the .yaml file")

        # Load and validate the configuration
        # For direct config file usage, use current working directory as base for config file path resolution
        if args.config_file[-5:] == '.yaml':
            # First, load the config without full validation to get the task_dir
            try:
                validated_config_path = validate_path_security(config_file, os.getcwd())
                with open(validated_config_path, 'r', encoding='utf-8') as file_p:
                    temp_config_data = yaml.safe_load(file_p)
            except ConfigSecurityError as e:
                # Potato reads only files under the folder it is started
                # from. Someone who cloned a project and ran it from
                # elsewhere got a resolved-path message that did not say
                # what to do about it. Other refusals (an encoded traversal,
                # an invalid path) keep their own message.
                cwd = os.path.realpath(os.getcwd())
                real = os.path.realpath(config_file)
                try:
                    outside = os.path.commonpath([cwd, real]) != cwd
                except ValueError:      # another drive, on Windows
                    outside = True
                if outside:
                    raise ConfigValidationError(
                        config_outside_cwd_message(config_file, os.getcwd())) from None
                raise ConfigValidationError(
                    f"Error loading configuration file: {e}") from None
            except Exception as e:
                raise ConfigValidationError(f"Error loading configuration file: {str(e)}")

            # Get the config file's directory for resolving relative paths
            config_file_abs = os.path.abspath(config_file)
            config_file_dir = os.path.dirname(config_file_abs)

            # Resolve task_dir relative to config file directory if it's '.' or a relative path
            if 'task_dir' in temp_config_data:
                task_dir = temp_config_data['task_dir']
                if task_dir == '.' or not os.path.isabs(task_dir):
                    # Resolve relative to config file's directory
                    task_dir = os.path.normpath(os.path.join(config_file_dir, task_dir))
                    temp_config_data['task_dir'] = task_dir
                    logger.debug(f"Resolved task_dir to: {task_dir}")

            # Validate that config file is in task_dir (skip in test mode)
            skip_path_validation = os.environ.get('POTATO_SKIP_CONFIG_PATH_VALIDATION', '').lower() in ('1', 'true')
            if 'task_dir' in temp_config_data and not skip_path_validation:
                task_dir = temp_config_data['task_dir']
                task_dir_abs = os.path.abspath(task_dir)
                if not config_file_abs.startswith(task_dir_abs):
                    raise ConfigValidationError(f"Configuration file must be in the task_dir. Config file is at '{config_file_abs}' but task_dir is '{task_dir_abs}'")
                project_dir = task_dir

            # Now load and validate with the correct project_dir
            config_data = load_and_validate_config(config_file, os.getcwd())
            # Update config_data with resolved task_dir
            if 'task_dir' in temp_config_data:
                config_data['task_dir'] = temp_config_data['task_dir']
        else:
            config_data = load_and_validate_config(config_file, project_dir)

        # config is updated in place and survives re-initialization (tests run
        # several projects in one process). Project-scoped integration blocks
        # must not leak from a previous project: a stale `crowdsourcing` block
        # would select the wrong crowd provider for this one.
        for project_scoped_key in ('crowdsourcing', 'prolific', 'mturk'):
            if project_scoped_key not in config_data:
                config.pop(project_scoped_key, None)

        config.update(config_data)

        # Only override config settings if command line arguments are explicitly provided
        config_updates = {
            # Store an ABSOLUTE path: the server chdir's into task_dir at startup,
            # so a relative path would be re-resolved against the wrong CWD later
            # (e.g. admin export doubled the project path). CWD is still the
            # original launch dir here (chdir happens further below).
            "__config_file__": os.path.abspath(args.config_file),
        }

        # The comment above was the whole intent, and these five did not honour
        # it: they were written into config_updates unconditionally, so argparse's
        # own default landed on top of the YAML. `persist_sessions: true` in a
        # config file therefore did nothing at all -- no error, no warning, not
        # the behaviour -- and `configure_session`'s refusal to run persistent
        # sessions without a `secret_key` could not fire on the path everyone
        # uses, because the value never reached it. The same shape silently reset
        # `customjs_hostname` to None and `customjs`/`verbose`/`very_verbose` to
        # False for anyone who set them in YAML.
        #
        # None of the four flags has a `--no-` counterpart, so absence can never
        # mean "off" and only the truthy case is a real instruction. The string
        # argument counts as given when it is a string.
        for flag in ("verbose", "very_verbose", "customjs", "persist_sessions"):
            if getattr(args, flag, False):
                config_updates[flag] = True
        cli_customjs_hostname = getattr(args, "customjs_hostname", None)
        if isinstance(cli_customjs_hostname, str):
            config_updates["customjs_hostname"] = cli_customjs_hostname

        # Only override debug if explicitly set to True via command line
        # or if config file doesn't have a debug setting
        if args.debug or "debug" not in config:
            config_updates["debug"] = args.debug

        # Add debug logging mode if specified
        if hasattr(args, 'debug_log') and args.debug_log:
            config_updates["debug_log"] = args.debug_log

        # Add debug phase if specified (requires --debug flag)
        if hasattr(args, 'debug_phase') and args.debug_phase:
            if not args.debug:
                print("⚠️  Warning: --debug-phase requires --debug flag. Enabling debug mode.")
                config_updates["debug"] = True
            config_updates["debug_phase"] = args.debug_phase

        cli_host = getattr(args, "host", None)
        if isinstance(cli_host, str):
            config_updates["host"] = cli_host

        # --ssl-cert / --ssl-key were parsed but never reached app.run(), so a
        # server started with them served plaintext while the operator believed
        # it was serving TLS. Carry them into config so run_server can build an
        # ssl_context; refuse a half-configured pair rather than silently
        # falling back to HTTP.
        # Only strings count as "configured". argparse always yields str or None,
        # but callers that build an args stand-in (create_app's SimpleNamespace,
        # or a Mock in tests) can hand back arbitrary objects.
        ssl_cert = getattr(args, "ssl_cert", None)
        ssl_key = getattr(args, "ssl_key", None)
        ssl_cert = ssl_cert if isinstance(ssl_cert, str) else None
        ssl_key = ssl_key if isinstance(ssl_key, str) else None
        if bool(ssl_cert) != bool(ssl_key):
            raise ConfigValidationError(
                "--ssl-cert and --ssl-key must be given together "
                f"(got ssl_cert={ssl_cert!r}, ssl_key={ssl_key!r})."
            )
        if ssl_cert and ssl_key:
            for label, path in (("--ssl-cert", ssl_cert), ("--ssl-key", ssl_key)):
                if not os.path.isfile(path):
                    raise ConfigValidationError(f"{label} file not found: {path}")
            config_updates["ssl_cert"] = ssl_cert
            config_updates["ssl_key"] = ssl_key

        config.update(config_updates)

        # Apply server config values (CLI args take precedence)
        if "server" in config:
            server_config = config["server"]

            # Apply port from server config if not specified via CLI
            if "port" in server_config and args.port is None:
                config["port"] = server_config["port"]
                logger.debug(f"Port set from config file: {server_config['port']}")

            # Apply host from server config if not specified via CLI
            if "host" in server_config and not isinstance(getattr(args, "host", None), str):
                config["host"] = server_config["host"]
                logger.debug(f"Host set from config file: {server_config['host']}")

            # Apply debug from server config if not specified via CLI
            if "debug" in server_config and not args.debug:
                config["debug"] = server_config["debug"]
                logger.debug(f"Debug mode set from config file: {server_config['debug']}")

        # update the current working dir for the server
        os.chdir(project_dir)

    except (ConfigSecurityError, ConfigValidationError, FileNotFoundError) as e:
        # Printed once for the person at the terminal; at debug level in the
        # log, which goes to the same terminal and showed it twice.
        logger.debug(f"Configuration error: {str(e)}")
        print(f"❌ Configuration error: {str(e)}")
        print("Please check your configuration file and try again.")
        # `potato start` exits quietly on an error already shown here.
        e._potato_reported = True
        raise
    except Exception as e:
        logger.error(f"Unexpected error during configuration initialization: {str(e)}")
        print(f"❌ Unexpected error: {str(e)}")
        raise


def validate_automation_config(config_data: Dict[str, Any]) -> None:
    """Check the shape of `automation.rules` before anything runs them.

    Nothing checked these, so two mistakes were possible in one rule and
    neither was caught: `actions: [skip]` -- a list of strings rather than of
    `{type: ...}` dicts -- validated clean, booted with "AutomationManager
    initialized with 1 rule(s)", and then threw AttributeError on
    /admin/automation; and `sample` instead of `sample_rate` was read as
    nothing and silently defaulted to 1.0, so a rule the author meant to fire
    on half the corpus fired on all of it.
    """
    block = (config_data or {}).get("automation")
    if not isinstance(block, dict) or not block.get("enabled"):
        return

    from potato.automation.actions import FAST_ACTIONS, HEAVY_ACTIONS
    known_actions = sorted(FAST_ACTIONS | HEAVY_ACTIONS)

    rules = block.get("rules")
    if rules is None:
        return
    if not isinstance(rules, list):
        raise ConfigValidationError("automation.rules must be a list of rules")

    known_rule_keys = {"name", "when", "sample_rate", "actions", "enabled"}
    for index, rule in enumerate(rules):
        where = f"automation.rules[{index}]"
        if not isinstance(rule, dict):
            raise ConfigValidationError(
                f"{where} must be a mapping with `when` and `actions`")

        for key in sorted(set(rule) - known_rule_keys):
            suggestion = ""
            if key == "sample":
                suggestion = " Did you mean 'sample_rate'?"
            raise ConfigValidationError(
                f"{where}.{key} is not a rule key. Accepted: "
                f"{', '.join(sorted(known_rule_keys))}.{suggestion}")

        if "sample_rate" in rule:
            try:
                rate = float(rule["sample_rate"])
            except (TypeError, ValueError):
                raise ConfigValidationError(
                    f"{where}.sample_rate must be a number between 0 and 1")
            if not 0.0 <= rate <= 1.0:
                raise ConfigValidationError(
                    f"{where}.sample_rate must be between 0 and 1 "
                    f"(got {rule['sample_rate']})")

        actions = rule.get("actions")
        if actions is None:
            continue
        if not isinstance(actions, list):
            raise ConfigValidationError(
                f"{where}.actions must be a list of "
                f"{{type: ...}} mappings, one per action")
        for action_index, action in enumerate(actions):
            action_where = f"{where}.actions[{action_index}]"
            if not isinstance(action, dict):
                raise ConfigValidationError(
                    f"{action_where} must be a mapping with a `type`, e.g. "
                    f"{{type: add_to_queue, priority: 100}}, not "
                    f"{action!r}. Accepted types: {', '.join(known_actions)}.")
            atype = action.get("type")
            if not atype:
                raise ConfigValidationError(
                    f"{action_where}.type is required. Accepted types: "
                    f"{', '.join(known_actions)}.")
            if atype not in known_actions:
                raise ConfigValidationError(
                    f"{action_where}.type '{atype}' is not an action Potato "
                    f"can run. Accepted types: {', '.join(known_actions)}.")


def _validate_estimator_name(key: str, name: str, *, kind: str) -> None:
    """Reject a classifier/vectorizer name nothing can build.

    The name is either a short alias or a fully qualified import path. A bare
    word that is neither -- `logistic`, `tfidf` -- used to validate clean and
    then fail at the first training run with "not enough values to unpack",
    after which active learning silently trained the fallback estimator. The
    study ran, the log said the model was trained, and it was not the model
    the config asked for.
    """
    from potato.active_learning_manager import (
        CLASSIFIER_ALIASES, VECTORIZER_ALIASES)

    aliases = CLASSIFIER_ALIASES if kind == "classifier" else VECTORIZER_ALIASES
    value = name.strip()
    if value.lower() in aliases or "." in value:
        return
    # An example that is itself a dotted path: some aliases map to another
    # short name ("clip" -> "image"), which is no example of an import path.
    dotted = sorted(v for v in set(aliases.values()) if "." in v)
    example = (f" such as '{dotted[0]}'" if dotted else "")
    raise ConfigValidationError(
        f"{key}: '{name}' is not a {kind} Potato can build. Use a short name "
        f"({', '.join(sorted(set(aliases)))}) or a fully qualified import "
        f"path{example}.")


def validate_active_learning_config(config_data: Dict[str, Any]) -> None:
    """
    Validate active learning configuration.

    Args:
        config_data: The configuration data containing active_learning section

    Raises:
        ConfigValidationError: If the active learning configuration is invalid
    """
    if "active_learning" not in config_data:
        return  # Active learning is optional

    al_config = config_data["active_learning"]

    # Validate enabled flag
    if not isinstance(al_config.get("enabled", False), bool):
        raise ConfigValidationError("active_learning.enabled must be a boolean")

    if not al_config.get("enabled", False):
        return  # Skip validation if not enabled

    # Validate classifier configuration
    if "classifier" in al_config:
        classifier_config = al_config["classifier"]
        if not isinstance(classifier_config, dict):
            raise ConfigValidationError("active_learning.classifier must be a dictionary")

        if "name" not in classifier_config:
            raise ConfigValidationError("active_learning.classifier.name is required")

        if not isinstance(classifier_config["name"], str):
            raise ConfigValidationError("active_learning.classifier.name must be a string")

        _validate_estimator_name(
            "active_learning.classifier.name", classifier_config["name"],
            kind="classifier")

        # Validate hyperparameters if present
        if "hyperparameters" in classifier_config:
            if not isinstance(classifier_config["hyperparameters"], dict):
                raise ConfigValidationError("active_learning.classifier.hyperparameters must be a dictionary")

    # Validate vectorizer configuration
    if "vectorizer" in al_config:
        vectorizer_config = al_config["vectorizer"]
        if not isinstance(vectorizer_config, dict):
            raise ConfigValidationError("active_learning.vectorizer must be a dictionary")

        if "name" not in vectorizer_config:
            raise ConfigValidationError("active_learning.vectorizer.name is required")

        if not isinstance(vectorizer_config["name"], str):
            raise ConfigValidationError("active_learning.vectorizer.name must be a string")

        _validate_estimator_name(
            "active_learning.vectorizer.name", vectorizer_config["name"],
            kind="vectorizer")

        # Validate hyperparameters if present
        if "hyperparameters" in vectorizer_config:
            if not isinstance(vectorizer_config["hyperparameters"], dict):
                raise ConfigValidationError("active_learning.vectorizer.hyperparameters must be a dictionary")

    # Validate training parameters
    if "min_annotations_per_instance" in al_config:
        min_ann = al_config["min_annotations_per_instance"]
        if not isinstance(min_ann, int) or min_ann < 1:
            raise ConfigValidationError("active_learning.min_annotations_per_instance must be a positive integer")

    if "min_instances_for_training" in al_config:
        min_inst = al_config["min_instances_for_training"]
        if not isinstance(min_inst, int) or min_inst < 2:
            raise ConfigValidationError("active_learning.min_instances_for_training must be an integer >= 2")

    if "max_instances_to_reorder" in al_config:
        max_inst = al_config["max_instances_to_reorder"]
        if not isinstance(max_inst, int) or max_inst < 1:
            raise ConfigValidationError("active_learning.max_instances_to_reorder must be a positive integer")

    if "update_frequency" in al_config:
        update_freq = al_config["update_frequency"]
        if not isinstance(update_freq, int) or update_freq < 1:
            raise ConfigValidationError("active_learning.update_frequency must be a positive integer")

    # Validate resolution strategy
    if "resolution_strategy" in al_config:
        strategy = al_config["resolution_strategy"]
        valid_strategies = ["majority_vote", "random", "consensus", "weighted_average"]
        if strategy not in valid_strategies:
            raise ConfigValidationError(f"active_learning.resolution_strategy must be one of: {', '.join(valid_strategies)}")

    # Validate random sample percent
    if "random_sample_percent" in al_config:
        random_pct = al_config["random_sample_percent"]
        if not isinstance(random_pct, (int, float)) or random_pct < 0 or random_pct > 1:
            raise ConfigValidationError("active_learning.random_sample_percent must be between 0 and 1")

    # Validate schema names
    if "schema_names" in al_config:
        schema_names = al_config["schema_names"]
        if not isinstance(schema_names, list):
            raise ConfigValidationError("active_learning.schema_names must be a list")

        for schema in schema_names:
            if not isinstance(schema, str):
                raise ConfigValidationError("active_learning.schema_names must contain only strings")

            # Check for unsupported schema types
            if schema in ["text", "span"]:
                raise ConfigValidationError(f"Text and span annotation schemes are not supported for active learning: {schema}")

    # Validate database configuration
    if "database" in al_config:
        db_config = al_config["database"]
        if not isinstance(db_config, dict):
            raise ConfigValidationError("active_learning.database must be a dictionary")

        if "enabled" in db_config and not isinstance(db_config["enabled"], bool):
            raise ConfigValidationError("active_learning.database.enabled must be a boolean")

    # Validate model persistence configuration
    if "model_persistence" in al_config:
        model_config = al_config["model_persistence"]
        if not isinstance(model_config, dict):
            raise ConfigValidationError("active_learning.model_persistence must be a dictionary")

        if "enabled" in model_config and not isinstance(model_config["enabled"], bool):
            raise ConfigValidationError("active_learning.model_persistence.enabled must be a boolean")

        if "retention_count" in model_config:
            retention = model_config["retention_count"]
            if not isinstance(retention, int) or retention < 1:
                raise ConfigValidationError("active_learning.model_persistence.retention_count must be a positive integer")

    # Validate LLM configuration
    if "llm" in al_config:
        llm_config = al_config["llm"]
        if not isinstance(llm_config, dict):
            raise ConfigValidationError("active_learning.llm must be a dictionary")

        if "enabled" in llm_config and not isinstance(llm_config["enabled"], bool):
            raise ConfigValidationError("active_learning.llm.enabled must be a boolean")

        if "endpoint_url" in llm_config and not isinstance(llm_config["endpoint_url"], str):
            raise ConfigValidationError("active_learning.llm.endpoint_url must be a string")

        if "model_name" in llm_config and not isinstance(llm_config["model_name"], str):
            raise ConfigValidationError("active_learning.llm.model_name must be a string")

        # A misspelt method fell back to verbalized without a word.
        if "confidence_method" in llm_config and \
                llm_config["confidence_method"] not in ("logprobs", "verbalized", "consistency"):
            raise ConfigValidationError(
                "active_learning.llm.confidence_method must be one of: "
                "logprobs, verbalized, consistency")

    # Validate query strategy
    if "query_strategy" in al_config:
        strategy = al_config["query_strategy"]
        valid_strategies = ["uncertainty", "diversity", "badge", "bald", "hybrid"]
        if strategy not in valid_strategies:
            raise ConfigValidationError(
                f"active_learning.query_strategy must be one of: {', '.join(valid_strategies)}"
            )

    # Validate hybrid weights
    if "hybrid_weights" in al_config:
        weights = al_config["hybrid_weights"]
        if not isinstance(weights, dict):
            raise ConfigValidationError("active_learning.hybrid_weights must be a dictionary")
        weight_sum = sum(weights.values())
        if abs(weight_sum - 1.0) > 0.01:
            raise ConfigValidationError(
                f"active_learning.hybrid_weights must sum to 1.0 (got {weight_sum})"
            )

    # Validate cold-start strategy
    if "cold_start_strategy" in al_config:
        cs = al_config["cold_start_strategy"]
        if cs not in ["random", "llm"]:
            raise ConfigValidationError(
                "active_learning.cold_start_strategy must be one of: random, llm"
            )

    # Validate confidence method (for LLM active learning)
    if "consistency_samples" in al_config:
        n = al_config["consistency_samples"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ConfigValidationError(
                "active_learning.consistency_samples must be a positive integer")

    if "confidence_method" in al_config:
        cm = al_config["confidence_method"]
        if cm not in ["logprobs", "verbalized", "consistency"]:
            raise ConfigValidationError(
                "active_learning.confidence_method must be one of: logprobs, verbalized, consistency"
            )

    # Validate classifier_params and vectorizer_params
    if "classifier_params" in al_config:
        if not isinstance(al_config["classifier_params"], dict):
            raise ConfigValidationError("active_learning.classifier_params must be a dictionary")

    if "vectorizer_params" in al_config:
        if not isinstance(al_config["vectorizer_params"], dict):
            raise ConfigValidationError("active_learning.vectorizer_params must be a dictionary")

    # Validate calibrate_probabilities
    if "calibrate_probabilities" in al_config:
        if not isinstance(al_config["calibrate_probabilities"], bool):
            raise ConfigValidationError("active_learning.calibrate_probabilities must be a boolean")

    # Validate BALD params
    if "bald_params" in al_config:
        bp = al_config["bald_params"]
        if not isinstance(bp, dict):
            raise ConfigValidationError("active_learning.bald_params must be a dictionary")
        if "n_estimators" in bp:
            if not isinstance(bp["n_estimators"], int) or bp["n_estimators"] < 2:
                raise ConfigValidationError("active_learning.bald_params.n_estimators must be an integer >= 2")

    # Validate ICL ensemble params
    if "use_icl_ensemble" in al_config:
        if not isinstance(al_config["use_icl_ensemble"], bool):
            raise ConfigValidationError("active_learning.use_icl_ensemble must be a boolean")

    if "icl_ensemble_params" in al_config:
        if not isinstance(al_config["icl_ensemble_params"], dict):
            raise ConfigValidationError("active_learning.icl_ensemble_params must be a dictionary")

    # Validate annotation routing
    if "annotation_routing" in al_config:
        if not isinstance(al_config["annotation_routing"], bool):
            raise ConfigValidationError("active_learning.annotation_routing must be a boolean")

    if "routing_thresholds" in al_config:
        rt = al_config["routing_thresholds"]
        if not isinstance(rt, dict):
            raise ConfigValidationError("active_learning.routing_thresholds must be a dictionary")
        for key in ["auto_label_min_confidence", "show_suggestion_below"]:
            if key in rt:
                val = rt[key]
                if not isinstance(val, (int, float)) or val < 0 or val > 1:
                    raise ConfigValidationError(
                        f"active_learning.routing_thresholds.{key} must be between 0 and 1"
                    )

    # Warn about sentence-transformers dependency
    if al_config.get("vectorizer_name") == "sentence-transformers" or \
       (isinstance(al_config.get("vectorizer"), dict) and
        al_config["vectorizer"].get("name") == "sentence-transformers"):
        try:
            import sentence_transformers  # noqa: F401
        except ImportError:
            logger.warning(
                "sentence-transformers vectorizer configured but package not installed. "
                "Install with: pip install sentence-transformers"
            )


def _api_key_is_reachable(endpoint_type: str, endpoint_config: Dict[str, Any],
                          block: str) -> None:
    """
    Refuse a cloud endpoint that has no way to authenticate.

    Three ways an endpoint gets a key, and the check has to know all of them or
    it rejects working configurations:

    * the config's own ``api_key``;
    * the environment, which the openai and openai_vision endpoints read
      (``OPENAI_API_KEY``) -- so a correctly-configured shell used to fail
      ``validate --strict``;
    * not at all, when ``base_url`` points at a self-hosted OpenAI-compatible
      server. Those have no keys, and the endpoint substitutes ``"EMPTY"``
      itself. The check demanded a key anyway, so the code path written for
      local servers could not be reached through the validator, and the
      workaround was to write the placeholder the endpoint would have supplied.

    anthropic, huggingface and gemini read neither a base_url nor the
    environment, so for those the key really is required.

    Args:
        endpoint_type: The configured endpoint type
        endpoint_config: The ``ai_config`` block
        block: Which top-level block this is, for the message

    Raises:
        ConfigValidationError: If nothing can supply a key
    """
    import os

    openai_shaped = endpoint_type in ("openai", "openai_vision")

    api_key = endpoint_config.get("api_key", "")
    if api_key and isinstance(api_key, str):
        return
    if api_key and not isinstance(api_key, str):
        raise ConfigValidationError(
            f"{block}.ai_config.api_key must be a string")

    if openai_shaped:
        if endpoint_config.get("base_url") or endpoint_config.get("api_base"):
            return
        if server_env("OPENAI_API_KEY"):
            return
        raise ConfigValidationError(
            f"{block}.ai_config.api_key is required for the {endpoint_type} "
            "endpoint. Set it here, set OPENAI_API_KEY in the environment, or "
            f"set {block}.ai_config.base_url to a self-hosted "
            "OpenAI-compatible server (vLLM, SGLang, LM Studio, llama.cpp), "
            "which needs no key.")

    raise ConfigValidationError(
        f"{block}.ai_config.api_key is required for {endpoint_type} endpoint")


def validate_ai_support_config(config_data: Dict[str, Any]) -> None:
    """
    Validate AI support configuration.

    Args:
        config_data: The configuration data containing ai_support section

    Raises:
        ConfigValidationError: If the AI support configuration is invalid
    """
    if "ai_support" not in config_data:
        return  # AI support is optional

    ai_config = config_data["ai_support"]

    # Validate enabled flag
    if not isinstance(ai_config.get("enabled", False), bool):
        raise ConfigValidationError("ai_support.enabled must be a boolean")

    # The comparison group withholds every assist surface (pre-annotations,
    # SAM, the labeling engine), not only ai_support's own, so it is checked
    # whether or not ai_support is enabled. Out-of-range values used to be
    # clamped: 1.5 or 20 (meaning 20%) withheld AI from everyone, and -0.3 or
    # "a lot" left no comparison group, all without a word.
    holdout = ai_config.get("holdout")
    if holdout is not None:
        if not isinstance(holdout, dict):
            raise ConfigValidationError(
                "ai_support.holdout must be a mapping with fraction (and optionally salt)")
        if "fraction" in holdout:
            fraction = holdout["fraction"]
            if (isinstance(fraction, bool) or not isinstance(fraction, (int, float))
                    or not 0 <= fraction <= 1):
                raise ConfigValidationError(
                    f"ai_support.holdout.fraction must be a number from 0 to 1 (the share "
                    f"of each annotator's items shown without AI assistance; 0.2 means "
                    f"20%), got {fraction!r}")

    if not ai_config.get("enabled", False):
        return  # Skip validation if not enabled

    # Validate ai_config_file (optional, string path to external AI config)
    has_external_config = False
    if "ai_config_file" in ai_config:
        if not isinstance(ai_config["ai_config_file"], str):
            raise ConfigValidationError("ai_support.ai_config_file must be a string")
        has_external_config = True

    # Validate endpoint type. When ai_config_file is set, the endpoint_type is
    # expected to live in the external file (which may be gitignored, e.g. when
    # it holds API keys) and is loaded at server start.
    if "endpoint_type" not in ai_config:
        if has_external_config:
            return  # External file provides endpoint_type + model + credentials
        raise ConfigValidationError("ai_support.endpoint_type is required when ai_support is enabled")

    endpoint_type = ai_config["endpoint_type"]
    if not isinstance(endpoint_type, str):
        raise ConfigValidationError("ai_support.endpoint_type must be a string")

    # Decision models (systemone, laya) answer one-of-N questions and cannot
    # generate the text hints, keywords and rationales ai_support produces.
    if endpoint_type in ("systemone", "laya"):
        raise ConfigValidationError(
            f"ai_support.endpoint_type {endpoint_type!r} is a decision model, "
            f"which picks a label but cannot write text, and ai_support's "
            f"assistants all write text. Use it under solo_mode.labeling_models, "
            f"as a solo_mode.confidence_routing tier, or as a labeling_engine "
            f"source with kind: decision instead.")

    # openrouter (and its old spelling open_router) is a registered endpoint
    # the AI support docs show, and was refused here.
    valid_endpoint_types = ["openai", "anthropic", "huggingface", "ollama", "gemini", "vllm",
                            "openrouter", "open_router",
                            "yolo", "ollama_vision", "openai_vision", "anthropic_vision"]
    if endpoint_type not in valid_endpoint_types:
        raise ConfigValidationError(f"ai_support.endpoint_type must be one of: {', '.join(valid_endpoint_types)}")

    # Validate ai_config section
    if "ai_config" in ai_config:
        ai_endpoint_config = ai_config["ai_config"]
        if not isinstance(ai_endpoint_config, dict):
            raise ConfigValidationError("ai_support.ai_config must be a dictionary")

        # Validate model name
        if "model" in ai_endpoint_config:
            model = ai_endpoint_config["model"]
            if not isinstance(model, str) or not model.strip():
                raise ConfigValidationError("ai_support.ai_config.model must be a non-empty string")

        # Validate API key for cloud-based endpoints
        if endpoint_type in ["openai", "openai_vision", "anthropic",
                             "huggingface", "gemini"]:
            _api_key_is_reachable(endpoint_type, ai_endpoint_config, "ai_support")

        # Validate base_url for VLLM
        if endpoint_type == "vllm":
            base_url = ai_endpoint_config.get("base_url", "")
            if base_url and not isinstance(base_url, str):
                raise ConfigValidationError("ai_support.ai_config.base_url must be a string")

        # Validate temperature
        if "temperature" in ai_endpoint_config:
            temperature = ai_endpoint_config["temperature"]
            if not isinstance(temperature, (int, float)) or temperature < 0 or temperature > 2:
                raise ConfigValidationError("ai_support.ai_config.temperature must be between 0 and 2")

        # Validate max_tokens
        if "max_tokens" in ai_endpoint_config:
            max_tokens = ai_endpoint_config["max_tokens"]
            if not isinstance(max_tokens, int) or max_tokens < 1:
                raise ConfigValidationError("ai_support.ai_config.max_tokens must be a positive integer")

        # Validate custom prompts
        for prompt_key in ["hint_prompt", "keyword_prompt"]:
            if prompt_key in ai_endpoint_config:
                prompt = ai_endpoint_config[prompt_key]
                if not isinstance(prompt, str):
                    raise ConfigValidationError(f"ai_support.ai_config.{prompt_key} must be a string")
                if not prompt.strip():
                    raise ConfigValidationError(f"ai_support.ai_config.{prompt_key} cannot be empty")

    # Validate option_highlighting configuration
    if "option_highlighting" in ai_config:
        _validate_option_highlighting_config(ai_config["option_highlighting"])


def validate_chat_support_config(config_data: Dict[str, Any]) -> None:
    """
    Validate chat support configuration for LLM annotator assistance.

    Args:
        config_data: The configuration data containing chat_support section

    Raises:
        ConfigValidationError: If the chat support configuration is invalid
    """
    if "chat_support" not in config_data:
        return  # Chat support is optional

    chat_config = config_data["chat_support"]

    if not isinstance(chat_config.get("enabled", False), bool):
        raise ConfigValidationError("chat_support.enabled must be a boolean")

    if not chat_config.get("enabled", False):
        return  # Skip validation if not enabled

    # Validate endpoint type
    if "endpoint_type" not in chat_config:
        raise ConfigValidationError(
            "chat_support.endpoint_type is required when chat_support is enabled"
        )

    endpoint_type = chat_config["endpoint_type"]
    # Every type here must answer chat_query itself; the base class's
    # flattening fallback cannot call a query() that requires an output format.
    # tests/unit/test_chat_query_every_endpoint.py holds this list to that.
    valid_endpoint_types = [
        "openai", "anthropic", "huggingface", "ollama", "gemini", "vllm", "openrouter",
        "openai_vision", "anthropic_vision", "ollama_vision",
    ]
    if endpoint_type not in valid_endpoint_types:
        raise ConfigValidationError(
            f"chat_support.endpoint_type must be one of: {', '.join(valid_endpoint_types)}"
        )

    # Validate ai_config section
    if "ai_config" in chat_config:
        ai_cfg = chat_config["ai_config"]
        if not isinstance(ai_cfg, dict):
            raise ConfigValidationError("chat_support.ai_config must be a dictionary")

        if "model" in ai_cfg:
            if not isinstance(ai_cfg["model"], str) or not ai_cfg["model"].strip():
                raise ConfigValidationError(
                    "chat_support.ai_config.model must be a non-empty string"
                )

        if "temperature" in ai_cfg:
            temp = ai_cfg["temperature"]
            if not isinstance(temp, (int, float)) or temp < 0 or temp > 2:
                raise ConfigValidationError(
                    "chat_support.ai_config.temperature must be between 0 and 2"
                )

        if "max_tokens" in ai_cfg:
            mt = ai_cfg["max_tokens"]
            if not isinstance(mt, int) or mt < 1:
                raise ConfigValidationError(
                    "chat_support.ai_config.max_tokens must be a positive integer"
                )

        # Validate API key for cloud endpoints
        if endpoint_type in ["openai", "openai_vision", "anthropic",
                             "huggingface", "gemini", "openrouter"]:
            _api_key_is_reachable(endpoint_type, ai_cfg, "chat_support")

    # Validate UI section
    if "ui" in chat_config:
        ui_cfg = chat_config["ui"]
        if not isinstance(ui_cfg, dict):
            raise ConfigValidationError("chat_support.ui must be a dictionary")

        if "sidebar_width" in ui_cfg:
            sw = ui_cfg["sidebar_width"]
            if not isinstance(sw, int) or sw < 200 or sw > 800:
                raise ConfigValidationError(
                    "chat_support.ui.sidebar_width must be an integer between 200 and 800"
                )

        if "max_history_per_instance" in ui_cfg:
            mh = ui_cfg["max_history_per_instance"]
            if not isinstance(mh, int) or mh < 1:
                raise ConfigValidationError(
                    "chat_support.ui.max_history_per_instance must be a positive integer"
                )


def _validate_option_highlighting_config(oh_config: Dict[str, Any]) -> None:
    """
    Validate option highlighting configuration.

    Args:
        oh_config: The option_highlighting configuration section

    Raises:
        ConfigValidationError: If the configuration is invalid
    """
    if not isinstance(oh_config, dict):
        raise ConfigValidationError("ai_support.option_highlighting must be a dictionary")

    # Validate enabled flag
    if "enabled" in oh_config:
        if not isinstance(oh_config["enabled"], bool):
            raise ConfigValidationError("ai_support.option_highlighting.enabled must be a boolean")

    # Validate top_k (number of options to highlight)
    if "top_k" in oh_config:
        top_k = oh_config["top_k"]
        if not isinstance(top_k, int) or top_k < 1 or top_k > 10:
            raise ConfigValidationError("ai_support.option_highlighting.top_k must be an integer between 1 and 10")

    # Validate dim_opacity (opacity for non-highlighted options)
    if "dim_opacity" in oh_config:
        dim_opacity = oh_config["dim_opacity"]
        if not isinstance(dim_opacity, (int, float)) or dim_opacity < 0.1 or dim_opacity > 0.9:
            raise ConfigValidationError("ai_support.option_highlighting.dim_opacity must be a number between 0.1 and 0.9")

    # Validate auto_apply flag
    if "auto_apply" in oh_config:
        if not isinstance(oh_config["auto_apply"], bool):
            raise ConfigValidationError("ai_support.option_highlighting.auto_apply must be a boolean")

    # Validate schemas filter (list of schema names or null)
    if "schemas" in oh_config:
        schemas = oh_config["schemas"]
        if schemas is not None:
            if not isinstance(schemas, list):
                raise ConfigValidationError("ai_support.option_highlighting.schemas must be a list or null")
            for schema in schemas:
                if not isinstance(schema, str):
                    raise ConfigValidationError("ai_support.option_highlighting.schemas must contain only strings")

    # Validate prefetch_count
    if "prefetch_count" in oh_config:
        prefetch_count = oh_config["prefetch_count"]
        if not isinstance(prefetch_count, int) or prefetch_count < 0 or prefetch_count > 100:
            raise ConfigValidationError("ai_support.option_highlighting.prefetch_count must be an integer between 0 and 100")


def parse_active_learning_config(config_data: Dict[str, Any]) -> 'ActiveLearningConfig':
    """
    Parse active learning configuration from YAML data.

    Delegates to the single implementation in
    :func:`potato.active_learning_manager.parse_active_learning_config`. This
    module used to carry a second, independent parser that understood only the
    nested ``classifier:``/``vectorizer:`` blocks and applied different
    defaults. It was the one the documentation described and the tests
    exercised, while the live server ran the other -- so a config copied out
    of the guide quietly got defaults instead of the settings it named.

    Args:
        config_data: The configuration data containing an active_learning section

    Returns:
        ActiveLearningConfig: Parsed configuration, or a default instance when
        active learning is absent or disabled.
    """
    from potato.active_learning_manager import (
        ActiveLearningConfig, parse_active_learning_config as _parse)

    return _parse(config_data) or ActiveLearningConfig()


def _mcp_block(mcp_config: Dict[str, Any], key: str) -> Dict[str, Any]:
    block = mcp_config.get(key)
    if block is None:
        return {}
    if not isinstance(block, dict):
        raise ConfigValidationError(f"'mcp.{key}' must be a mapping")
    return block


def _mcp_bool(block: Dict[str, Any], path: str, key: str) -> None:
    if key in block and not isinstance(block[key], bool):
        raise ConfigValidationError(f"'{path}.{key}' must be true or false")


def _mcp_positive(block: Dict[str, Any], path: str, key: str) -> None:
    if key in block and (isinstance(block[key], bool)
                         or not isinstance(block[key], (int, float))
                         or block[key] <= 0):
        raise ConfigValidationError(f"'{path}.{key}' must be a positive number")


def _mcp_str_list(block: Dict[str, Any], path: str, key: str) -> None:
    if key in block and (not isinstance(block[key], list)
                         or not all(isinstance(v, str) and v for v in block[key])):
        raise ConfigValidationError(f"'{path}.{key}' must be a list of strings")


def _validate_mcp_transport_config(mcp_config: Dict[str, Any]) -> None:
    """mcp.http, mcp.oauth, mcp.rate_limit, mcp.app and mcp.expose_usernames."""
    _mcp_bool(mcp_config, "mcp", "expose_usernames")

    http = _mcp_block(mcp_config, "http")
    _mcp_bool(http, "mcp.http", "enabled")
    _mcp_str_list(http, "mcp.http", "allowed_hosts")
    _mcp_str_list(http, "mcp.http", "allowed_origins")
    from urllib.parse import urlsplit

    public_url = http.get("public_url")
    if public_url is not None:
        parts = urlsplit(str(public_url))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigValidationError(
                "'mcp.http.public_url' must be the study's external origin, such "
                "as https://study.example.org")

    oauth = _mcp_block(mcp_config, "oauth")
    _mcp_bool(oauth, "mcp.oauth", "enabled")
    _mcp_bool(oauth, "mcp.oauth", "allow_dynamic_registration")
    _mcp_positive(oauth, "mcp.oauth", "max_grant_days")
    _mcp_positive(oauth, "mcp.oauth", "access_token_minutes")
    _mcp_str_list(oauth, "mcp.oauth", "allowed_client_hosts")
    roles = ("annotator", "adjudicator", "admin")
    if "max_role" in oauth and oauth["max_role"] not in roles:
        raise ConfigValidationError(
            f"'mcp.oauth.max_role' must be one of {', '.join(roles)}")
    if oauth.get("enabled"):
        if http.get("enabled") is False:
            raise ConfigValidationError(
                "mcp.oauth.enabled needs the /mcp endpoint, but mcp.http.enabled "
                "is false.")
        if not public_url:
            logger.warning(
                "mcp.oauth is on without mcp.http.public_url. The OAuth metadata "
                "will name whatever Host header each request carries; set "
                "public_url to the address connectors reach the study on.")
        elif str(public_url).startswith("http://") and urlsplit(str(public_url)).hostname \
                not in ("localhost", "127.0.0.1", "::1"):
            logger.warning(
                "mcp.http.public_url is plain http. Remote connectors require "
                "https for OAuth; put the study behind a TLS proxy.")

    rate = _mcp_block(mcp_config, "rate_limit")
    _mcp_positive(rate, "mcp.rate_limit", "calls_per_minute")
    _mcp_positive(rate, "mcp.rate_limit", "writes_per_minute")

    app = _mcp_block(mcp_config, "app")
    _mcp_bool(app, "mcp.app", "enabled")


def validate_mcp_config(config_data: Dict[str, Any]) -> None:
    """Validate the `mcp:` block.

    Unlike every other unknown key in this file, an unrecognized tool name here
    RAISES. The warn-only policy is right for a key that turns a feature on: the
    worst case is the feature stays off. It is wrong for an allowlist. An admin
    who writes `read_annotaitons` and gets a warning buried in the startup log
    believes they granted something they did not, and one who typos a name that
    happens to match a real tool grants something they never intended. Failing
    at boot is the only safe reading of a security allowlist.
    """
    mcp_config = config_data.get("mcp")
    if mcp_config is None:
        return
    if not isinstance(mcp_config, dict):
        raise ConfigValidationError("'mcp' must be a mapping")
    if not mcp_config.get("enabled", False):
        return

    from potato.mcp_server.live_tools import DESTRUCTIVE_TOOL_NAMES, TOOL_NAMES

    tools = mcp_config.get("tools", [])
    if not isinstance(tools, list):
        raise ConfigValidationError("'mcp.tools' must be a list of tool names")

    from potato.mcp_server.live_tools import (ANNOTATION_WRITING_TOOL_NAMES,
                                              RENAMED_TOOLS)

    renamed = [t for t in tools if t in RENAMED_TOOLS]
    if renamed:
        raise ConfigValidationError(
            "mcp.tools names renamed tool(s): "
            + ", ".join(f"{t} (now {RENAMED_TOOLS[t]})" for t in renamed)
            + ". Rename them in the config."
        )

    from potato.mcp_server.live_tools import GRANTABLE_TOOL_NAMES

    unknown = [t for t in tools if t not in GRANTABLE_TOOL_NAMES]
    if unknown:
        raise ConfigValidationError(
            f"mcp.tools names unknown tool(s): {', '.join(map(str, unknown))}. "
            f"Valid tools: {', '.join(GRANTABLE_TOOL_NAMES)}. List bare method names "
            f"(get_next_item), not the potato__ names clients show."
        )

    machines = config_data.get("machine_annotators")
    machines_on = isinstance(machines, dict) and machines.get("enabled", False) \
        and machines.get("annotators")
    writers = [t for t in tools if t in ANNOTATION_WRITING_TOOL_NAMES]
    if writers and not machines_on:
        raise ConfigValidationError(
            f"mcp.tools grants {', '.join(writers)}, which record annotations, but "
            f"no machine annotator is declared. An agent's answers are recorded "
            f"only as a declared machine annotator, never as a person. Declare one "
            f"under machine_annotators (enabled: true, annotators: [{{id: ..., "
            f"kind: llm}}]) and issue its token with --machine-id, or drop these "
            f"tools."
        )

    destructive = mcp_config.get("destructive", [])
    if not isinstance(destructive, list):
        raise ConfigValidationError("'mcp.destructive' must be a list of tool names")

    unknown = [t for t in destructive if t not in TOOL_NAMES]
    if unknown:
        raise ConfigValidationError(
            f"mcp.destructive names unknown tool(s): {', '.join(map(str, unknown))}. "
            f"Valid tools: {', '.join(TOOL_NAMES)}"
        )

    not_destructive = [t for t in destructive if t not in DESTRUCTIVE_TOOL_NAMES]
    if not_destructive:
        raise ConfigValidationError(
            f"mcp.destructive lists tool(s) that are not destructive: "
            f"{', '.join(not_destructive)}. Destructive tools are: "
            f"{', '.join(DESTRUCTIVE_TOOL_NAMES)}"
        )

    ungranted = [t for t in destructive if t not in tools]
    if ungranted:
        raise ConfigValidationError(
            f"mcp.destructive lists {', '.join(ungranted)}, which mcp.tools does "
            f"not grant. A destructive tool must appear in both."
        )

    unopted = [t for t in tools if t in DESTRUCTIVE_TOOL_NAMES and t not in destructive]
    if unopted:
        logger.warning(
            f"mcp.tools grants {', '.join(unopted)}, which destroys work, but "
            f"mcp.destructive does not list it. It is not offered to any "
            f"credential until mcp.destructive lists it as well.")

    engine_block = config_data.get("labeling_engine")
    engine_tools = [t for t in tools if str(t).startswith("engine_")]
    if engine_tools and not (isinstance(engine_block, dict)
                             and engine_block.get("enabled", False)):
        logger.warning(
            f"mcp.tools grants {', '.join(engine_tools)}, but the labeling engine is "
            f"off (labeling_engine.enabled), so every call to them is refused.")

    scope = mcp_config.get("scope")
    if scope is not None and not isinstance(scope, dict):
        raise ConfigValidationError("'mcp.scope' must be a mapping")
    scope_users = (scope or {}).get("users")
    if scope_users is not None and not (
            isinstance(scope_users, list)
            and all(isinstance(u, str) and u for u in scope_users)):
        raise ConfigValidationError(
            "'mcp.scope.users' must be a list of usernames, e.g. [alice, bob]")

    auth = mcp_config.get("auth")
    if auth is not None and not isinstance(auth, dict):
        raise ConfigValidationError("'mcp.auth' must be a mapping")

    _validate_mcp_transport_config(mcp_config)

    if tools and config_data.get("debug") and not mcp_config.get("allow_debug"):
        raise ConfigValidationError(
            "mcp.enabled is true alongside debug: true. Debug mode opens admin "
            "pages without a key to requests from this machine, and a tunnel or "
            "proxy on it can make any caller look local. Turn off debug, or set "
            "mcp.allow_debug: true to state that you mean it."
        )


def validate_instance_display_config(config_data: Dict[str, Any]) -> None:
    """
    Validate instance_display configuration.

    The instance_display section defines what content to show annotators,
    separate from what annotations to collect. This allows displaying
    images/videos/audio alongside any annotation type.

    Args:
        config_data: The configuration data

    Raises:
        ConfigValidationError: If the instance_display configuration is invalid
    """
    if "instance_display" not in config_data:
        # Still checks that no viewer_selection scheme is left without a viewer.
        _validate_viewer_displays(config_data)
        return  # instance_display is optional (backwards compatible)

    display_config = config_data["instance_display"]

    if not isinstance(display_config, dict):
        raise ConfigValidationError("instance_display must be a dictionary")

    # Validate fields
    if "fields" not in display_config:
        raise ConfigValidationError("instance_display must contain 'fields' list")

    fields = display_config["fields"]
    if not isinstance(fields, list):
        raise ConfigValidationError("instance_display.fields must be a list")

    if not fields:
        raise ConfigValidationError("instance_display.fields cannot be empty")

    # Track span targets for validation
    span_targets = []

    # Valid display types — sourced from the display registry (single source
    # of truth) so new display types don't require editing this list. Falls
    # back to a static list if the registry can't be imported.
    try:
        from .displays import display_registry
        valid_display_types = display_registry.get_supported_types()
    except Exception:
        valid_display_types = [
            "text", "html", "image", "video", "audio", "dialogue", "pairwise",
            "pdf", "document", "spreadsheet", "code", "agent_trace", "eval_trace",
            "gallery", "conversation_tree", "interactive_chat", "web_agent_trace",
            "live_agent", "coding_trace", "live_coding_agent",
            "multi_agent_discussion", "cot_trace", "audio_dialogue",
            "depth_map", "image_region", "volume",
            "protein_structure", "genome_locus",
            "molecule",
            "vega_chart",
            "spectrum",
            "fits_cutout",
            "time_series",
        ]

    for i, field in enumerate(fields):
        if not isinstance(field, dict):
            raise ConfigValidationError(f"instance_display.fields[{i}] must be a dictionary")

        # Validate required field properties
        if "key" not in field:
            raise ConfigValidationError(f"instance_display.fields[{i}] missing required 'key' property")

        key = field["key"]
        if not isinstance(key, str) or not key.strip():
            raise ConfigValidationError(f"instance_display.fields[{i}].key must be a non-empty string")

        if "type" not in field:
            raise ConfigValidationError(f"instance_display.fields[{i}] missing required 'type' property")

        field_type = field["type"]
        if field_type not in valid_display_types:
            raise ConfigValidationError(
                f"instance_display.fields[{i}].type '{field_type}' is invalid. "
                f"Valid types are: {', '.join(valid_display_types)}"
            )

        # Validate label if present
        if "label" in field:
            if not isinstance(field["label"], str):
                raise ConfigValidationError(f"instance_display.fields[{i}].label must be a string")

        if field_type == "volume":
            # Built by volume_annotation's generator: its label and sequence
            # rules apply, reported here rather than as an error card.
            from potato.server_utils.displays.volume_display import VolumeDisplay
            from potato.server_utils.schemas import volume_annotation as vol
            options = VolumeDisplay().get_display_options(field)
            try:
                if options.get("labels") is not None:
                    vol._labels(options["labels"])
                vol._sequences(options.get("sequences"), str(field.get("key")))
                vol._window_presets(options.get("window_presets"))
            except ValueError as e:
                raise ConfigValidationError(f"instance_display.fields[{i}]: {e}")
            if options.get("labelmap_field") and not options.get("labels"):
                raise ConfigValidationError(
                    f"instance_display.fields[{i}]: labelmap_field needs labels, each with the "
                    f"value it has in the label map")

        # Validate span_target
        if field.get("span_target"):
            # Sourced from the registry, like valid_display_types above. This
            # was a second hardcoded list, and it had drifted: it rejected
            # `eval_trace` and `coding_trace`, both of which declare span
            # support, while allowing pdf/spreadsheet/agent_trace, which
            # declare `supports_span_target = False` because they anchor spans
            # their own way rather than through the `.text-content` contract.
            # `get_span_target_capable_types()` is the union and the only
            # question validation should be asking.
            try:
                from .displays import display_registry
                span_target_types = display_registry.get_span_target_capable_types()
            except Exception:
                span_target_types = [
                    "text", "dialogue", "pdf", "document", "spreadsheet", "code",
                    "agent_trace", "interactive_chat", "multi_agent_discussion",
                    "audio_dialogue", "eval_trace", "coding_trace",
                ]
            if field_type not in span_target_types:
                raise ConfigValidationError(
                    f"instance_display.fields[{i}].span_target is set but type '{field_type}' "
                    f"does not support span annotation. Types that support span_target: {', '.join(span_target_types)}."
                )
            span_targets.append(key)

        # display_logic: the field is shown once annotations meet the rule,
        # the same block a scheme takes.
        if "display_logic" in field:
            where = f"instance_display.fields[{i}]"
            validate_display_logic_structure(field["display_logic"], where)
            from potato.server_utils.display_logic import iter_leaf_conditions
            scheme_names = {s.get("name") for s in _collect_all_annotation_schemes(config_data)
                            if isinstance(s, dict)}
            if f"display_field:{key}" in scheme_names:
                raise ConfigValidationError(
                    f"{where}: an annotation scheme is named 'display_field:{key}', which is "
                    f"the name the page gives this gated field; rename the scheme")
            for path, condition in iter_leaf_conditions(field["display_logic"].get("show_when")):
                if condition.get("schema") not in scheme_names:
                    raise ConfigValidationError(
                        f"{where}.display_logic.{path} names schema "
                        f"'{condition.get('schema')}', which is not an annotation scheme")

        # Validate display_options if present
        if "display_options" in field:
            options = field["display_options"]
            if not isinstance(options, dict):
                raise ConfigValidationError(f"instance_display.fields[{i}].display_options must be a dictionary")

            # Type-specific option validation
            _validate_display_options(field_type, options, f"instance_display.fields[{i}]")

    # Validate layout if present
    if "layout" in display_config:
        layout = display_config["layout"]
        if not isinstance(layout, dict):
            raise ConfigValidationError("instance_display.layout must be a dictionary")

        if "direction" in layout:
            valid_directions = ["vertical", "horizontal"]
            if layout["direction"] not in valid_directions:
                raise ConfigValidationError(
                    f"instance_display.layout.direction must be one of: {', '.join(valid_directions)}"
                )

        if "gap" in layout:
            gap = layout["gap"]
            if not isinstance(gap, str):
                raise ConfigValidationError("instance_display.layout.gap must be a string (e.g., '20px', '1rem')")

    # Validate resizable option (defaults to True)
    if "resizable" in display_config:
        if not isinstance(display_config["resizable"], bool):
            raise ConfigValidationError("instance_display.resizable must be a boolean (true/false)")

    # After the per-field checks, so a field that fails one of those (an
    # unsupported span_target, say) is told so rather than about its viewer
    # options.
    _validate_viewer_displays(config_data)

    # Check for deprecation warning: using annotation schemas for display-only
    _check_display_only_deprecation(config_data)
    _check_span_scheme_has_a_target(config_data)


#: Options the resizable WRAPPER reads, for every display type, rather than any
#: one renderer. `InstanceDisplayRenderer._wrap_resizable` runs on every field
#: unless `resizable` turns it off, and reads all three -- so validating them
#: against a single type's `optional_fields` refused the option that switches
#: the wrapper off (`resizable`, declared by 0 of 24 types) and the one that
#: sets its floor (`min_height`, also 0 of 24). `max_height` is declared by 11
#: types for their own use, so it happened to pass on those and was refused on
#: the other 13.
#:
#: The schema registry has had `UNIVERSAL_OPTIONAL_FIELDS` for the same reason:
#: a key read by shared machinery belongs to the machinery, not to each type.
UNIVERSAL_DISPLAY_OPTIONS = {"resizable", "max_height", "min_height"}


def _reject_unknown_display_options(field_type: str, options: Dict[str, Any], path: str) -> None:
    """Reject a display option the renderer will never read.

    ``get_display_options()`` merges the author's options over the renderer's
    defaults and passes the result through, so an unrecognised key is inert. It
    does not warn, it does not appear in the log, and the page renders at the
    default -- which is why a misspelled option was indistinguishable from a
    correct one, and stayed that way until somebody noticed the page was wrong.

    Not hypothetical. This check found four dead keys already shipped in the
    repo's own examples, including ``show_turn_numbers`` on nine ``agent_trace``
    fields, where the option is spelled ``show_step_numbers``.

    A display whose renderer declares no options at all is skipped: for a plugin
    that never set ``optional_fields`` there is no way to tell "takes no options"
    from "did not say".
    """
    try:
        from .displays import display_registry
        definition = display_registry._displays.get(field_type)
    except Exception:
        return
    if definition is None or not definition.optional_fields:
        return

    accepted = (set(definition.optional_fields or {})
                | set(definition.required_fields or [])
                | UNIVERSAL_DISPLAY_OPTIONS)
    for key in options:
        if key in accepted:
            continue
        suggestion = difflib.get_close_matches(key, sorted(accepted), n=1, cutoff=0.7)
        hint = f" Did you mean '{suggestion[0]}'?" if suggestion else ""
        raise ConfigValidationError(
            f"{path}.display_options.{key} is not an option for display type "
            f"'{field_type}', so it would be ignored silently.{hint} "
            f"Accepted options: {', '.join(sorted(accepted))}."
        )

    _reject_wrongly_shaped_display_options(field_type, options, path,
                                           definition.optional_fields or {})


def _reject_wrongly_shaped_display_options(
    field_type: str, options: Dict[str, Any], path: str,
    declared: Dict[str, Any]) -> None:
    """Reject an option whose value cannot be what the renderer expects.

    display_options were checked for unknown NAMES and for the enums, but not
    for shape: `pane_labels: true`, where a list of three strings is expected,
    validated clean and was then read as a list and ignored.

    Only list- and dict-valued options are checked, from the shape of the
    renderer's own declared default. Scalars are deliberately left alone --
    several accept more than one type on purpose (`max_width` takes 320 or
    "20rem", `zoom` takes a mode name or a number) and a blanket check would
    reject working configs.
    """
    for key, value in options.items():
        default = declared.get(key)
        if isinstance(default, list) and not isinstance(value, list):
            raise ConfigValidationError(
                f"{path}.display_options.{key} must be a list "
                f"(e.g. {default!r}), not {type(value).__name__}. "
                f"A value of another shape is read as a list and ignored.")
        if isinstance(default, dict) and not isinstance(value, dict):
            raise ConfigValidationError(
                f"{path}.display_options.{key} must be a mapping, not "
                f"{type(value).__name__}.")


def _warn_display_option_types(field_type: str, options: Dict[str, Any], path: str) -> None:
    """Warn when a display option's value is not the type its default is.

    Renderers read options straight from the merged dict, so a wrong type
    surfaced only at render time: `screenshot_max_height: tall` on a
    web_agent_trace broke the renderer, and the page silently fell back to
    plain text. The display's own default says what it expects. Only defaults
    that pin a type are checked (bool, number, list, dict); a string or None
    default may legitimately take several shapes. Warnings, not errors, so a
    renderer that accepts more than its default suggests still boots, while
    `validate --strict` reports it.
    """
    from potato.server_utils.displays import display_registry

    display = display_registry.get(field_type)
    defaults = getattr(display, "optional_fields", None) or {}
    for key, value in options.items():
        if key not in defaults or value is None:
            continue
        default = defaults[key]
        if isinstance(default, bool):
            ok, kind = isinstance(value, bool), "true or false"
        elif isinstance(default, (int, float)):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            kind = "a number"
        elif isinstance(default, list):
            ok, kind = isinstance(value, list), "a list"
        elif isinstance(default, dict):
            ok, kind = isinstance(value, dict), "a mapping"
        else:
            continue
        if not ok:
            logger.warning(
                "%s.display_options.%s is %r, but a %s display expects %s "
                "(default %r). The page may render wrongly or fall back to "
                "plain text.", path, key, value, field_type, kind, default)


def _validate_display_options(field_type: str, options: Dict[str, Any], path: str) -> None:
    """
    Validate display options for a specific field type.

    Args:
        field_type: The display type
        options: The display options dictionary
        path: The config path for error messages

    Raises:
        ConfigValidationError: If options are invalid
    """
    _reject_unknown_display_options(field_type, options, path)
    _warn_display_option_types(field_type, options, path)

    # Common option validation
    if "max_width" in options:
        max_width = options["max_width"]
        if not isinstance(max_width, (int, str)):
            raise ConfigValidationError(f"{path}.display_options.max_width must be an integer or string")
        if isinstance(max_width, int) and max_width < 1:
            raise ConfigValidationError(f"{path}.display_options.max_width must be positive")

    if "max_height" in options:
        max_height = options["max_height"]
        if not isinstance(max_height, (int, str)):
            raise ConfigValidationError(f"{path}.display_options.max_height must be an integer or string")
        if isinstance(max_height, int) and max_height < 1:
            raise ConfigValidationError(f"{path}.display_options.max_height must be positive")

    if "min_height" in options:
        min_height = options["min_height"]
        if not isinstance(min_height, (int, str)):
            raise ConfigValidationError(f"{path}.display_options.min_height must be an integer or string")
        if isinstance(min_height, int) and min_height < 1:
            raise ConfigValidationError(f"{path}.display_options.min_height must be positive")

    if "resizable" in options:
        if not isinstance(options["resizable"], bool):
            raise ConfigValidationError(f"{path}.display_options.resizable must be a boolean")

    if field_type == "audio_dialogue" and options.get("highlight_low_confidence") is not None:
        threshold = options["highlight_low_confidence"]
        if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not 0 < threshold <= 1):
            raise ConfigValidationError(
                f"{path}.display_options.highlight_low_confidence must be a "
                f"fraction between 0 and 1 (e.g. 0.6), not {threshold!r}")

    # Text-specific options
    if field_type in ["text", "html"]:
        if "collapsible" in options:
            if not isinstance(options["collapsible"], bool):
                raise ConfigValidationError(f"{path}.display_options.collapsible must be a boolean")

        if "preserve_whitespace" in options:
            if not isinstance(options["preserve_whitespace"], bool):
                raise ConfigValidationError(f"{path}.display_options.preserve_whitespace must be a boolean")

    # Image-specific options
    if field_type == "image":
        if "zoomable" in options:
            if not isinstance(options["zoomable"], bool):
                raise ConfigValidationError(f"{path}.display_options.zoomable must be a boolean")

        if "object_fit" in options:
            valid_fits = ["contain", "cover", "fill", "none", "scale-down"]
            if options["object_fit"] not in valid_fits:
                raise ConfigValidationError(
                    f"{path}.display_options.object_fit must be one of: {', '.join(valid_fits)}"
                )

    # Video-specific options
    if field_type == "video":
        for bool_opt in ["controls", "autoplay", "loop", "muted"]:
            if bool_opt in options:
                if not isinstance(options[bool_opt], bool):
                    raise ConfigValidationError(f"{path}.display_options.{bool_opt} must be a boolean")

    # Audio-specific options
    if field_type == "audio":
        if "controls" in options:
            if not isinstance(options["controls"], bool):
                raise ConfigValidationError(f"{path}.display_options.controls must be a boolean")

        if "show_waveform" in options:
            if not isinstance(options["show_waveform"], bool):
                raise ConfigValidationError(f"{path}.display_options.show_waveform must be a boolean")

    # Dialogue-specific options
    if field_type == "dialogue":
        if "alternating_shading" in options:
            if not isinstance(options["alternating_shading"], bool):
                raise ConfigValidationError(f"{path}.display_options.alternating_shading must be a boolean")

        if "speaker_extraction" in options:
            if not isinstance(options["speaker_extraction"], bool):
                raise ConfigValidationError(f"{path}.display_options.speaker_extraction must be a boolean")

    # Pairwise-specific options
    if field_type == "pairwise":
        if "cell_width" in options:
            cell_width = options["cell_width"]
            if not isinstance(cell_width, str):
                raise ConfigValidationError(f"{path}.display_options.cell_width must be a string (e.g., '50%')")

    # PDF-specific options
    if field_type == "pdf":
        if "view_mode" in options:
            valid_modes = ["scroll", "paginated", "side-by-side"]
            if options["view_mode"] not in valid_modes:
                raise ConfigValidationError(
                    f"{path}.display_options.view_mode must be one of: {', '.join(valid_modes)}"
                )

        if "annotation_mode" in options:
            # "link" enables the multi-page anchor+cross-page-linking mode
            # (text spans + region bboxes as unified linkable anchors).
            valid_anno_modes = ["span", "bounding_box", "link"]
            if options["annotation_mode"] not in valid_anno_modes:
                raise ConfigValidationError(
                    f"{path}.display_options.annotation_mode must be one of: {', '.join(valid_anno_modes)}"
                )

        if "ocr" in options:
            # Opt-in OCR for scanned PDFs in link mode: False | True | "auto".
            if options["ocr"] not in (True, False, "auto"):
                raise ConfigValidationError(
                    f"{path}.display_options.ocr must be true, false, or \"auto\""
                )

        if "text_layer" in options:
            if not isinstance(options["text_layer"], bool):
                raise ConfigValidationError(f"{path}.display_options.text_layer must be a boolean")

        if "zoom" in options:
            zoom = options["zoom"]
            valid_zoom_modes = ["auto", "page-fit", "page-width"]
            if zoom not in valid_zoom_modes:
                try:
                    float(zoom)
                except (TypeError, ValueError):
                    raise ConfigValidationError(
                        f"{path}.display_options.zoom must be one of {valid_zoom_modes} or a number"
                    )

    # Document-specific options
    if field_type == "document":
        if "collapsible" in options:
            if not isinstance(options["collapsible"], bool):
                raise ConfigValidationError(f"{path}.display_options.collapsible must be a boolean")

        if "show_outline" in options:
            if not isinstance(options["show_outline"], bool):
                raise ConfigValidationError(f"{path}.display_options.show_outline must be a boolean")

        if "style_theme" in options:
            valid_themes = ["default", "minimal", "print"]
            if options["style_theme"] not in valid_themes:
                raise ConfigValidationError(
                    f"{path}.display_options.style_theme must be one of: {', '.join(valid_themes)}"
                )

    # Spreadsheet-specific options
    if field_type == "spreadsheet":
        if "annotation_mode" in options:
            valid_modes = ["row", "cell", "range"]
            if options["annotation_mode"] not in valid_modes:
                raise ConfigValidationError(
                    f"{path}.display_options.annotation_mode must be one of: {', '.join(valid_modes)}"
                )

        for bool_opt in ["show_headers", "striped", "hoverable", "sortable", "selectable", "compact"]:
            if bool_opt in options:
                if not isinstance(options[bool_opt], bool):
                    raise ConfigValidationError(f"{path}.display_options.{bool_opt} must be a boolean")

    # Code-specific options
    if field_type == "code":
        if "language" in options:
            if not isinstance(options["language"], (str, type(None))):
                raise ConfigValidationError(f"{path}.display_options.language must be a string or null")

        if "show_line_numbers" in options:
            if not isinstance(options["show_line_numbers"], bool):
                raise ConfigValidationError(f"{path}.display_options.show_line_numbers must be a boolean")

        if "wrap_lines" in options:
            if not isinstance(options["wrap_lines"], bool):
                raise ConfigValidationError(f"{path}.display_options.wrap_lines must be a boolean")

        if "highlight_lines" in options:
            hl = options["highlight_lines"]
            if hl is not None and not isinstance(hl, list):
                raise ConfigValidationError(f"{path}.display_options.highlight_lines must be a list of line numbers or null")

        if "theme" in options:
            valid_themes = ["default", "dark"]
            if options["theme"] not in valid_themes:
                raise ConfigValidationError(
                    f"{path}.display_options.theme must be one of: {', '.join(valid_themes)}"
                )


def validate_format_handling_config(config_data: Dict[str, Any]) -> None:
    """
    Validate format_handling configuration for extended format support.

    Args:
        config_data: The full configuration data

    Raises:
        ConfigValidationError: If the format_handling configuration is invalid
    """
    format_config = config_data.get('format_handling')
    if format_config is None:
        return

    if not isinstance(format_config, dict):
        raise ConfigValidationError("format_handling must be a dictionary")

    # Validate enabled flag
    if "enabled" in format_config:
        if not isinstance(format_config["enabled"], bool):
            raise ConfigValidationError("format_handling.enabled must be a boolean")

    # Validate default_format
    if "default_format" in format_config:
        default = format_config["default_format"]
        valid_defaults = ["auto", "pdf", "docx", "markdown", "spreadsheet", "code"]
        if default not in valid_defaults:
            raise ConfigValidationError(
                f"format_handling.default_format must be one of: {', '.join(valid_defaults)}"
            )

    # Validate PDF-specific options
    if "pdf" in format_config:
        pdf_opts = format_config["pdf"]
        if not isinstance(pdf_opts, dict):
            raise ConfigValidationError("format_handling.pdf must be a dictionary")

        if "extraction_mode" in pdf_opts:
            valid_modes = ["text", "ocr", "hybrid"]
            if pdf_opts["extraction_mode"] not in valid_modes:
                raise ConfigValidationError(
                    f"format_handling.pdf.extraction_mode must be one of: {', '.join(valid_modes)}"
                )

        if "cache_extracted" in pdf_opts:
            if not isinstance(pdf_opts["cache_extracted"], bool):
                raise ConfigValidationError("format_handling.pdf.cache_extracted must be a boolean")

    # Validate spreadsheet-specific options
    if "spreadsheet" in format_config:
        ss_opts = format_config["spreadsheet"]
        if not isinstance(ss_opts, dict):
            raise ConfigValidationError("format_handling.spreadsheet must be a dictionary")

        if "annotation_mode" in ss_opts:
            valid_modes = ["row", "cell", "range"]
            if ss_opts["annotation_mode"] not in valid_modes:
                raise ConfigValidationError(
                    f"format_handling.spreadsheet.annotation_mode must be one of: {', '.join(valid_modes)}"
                )

        if "max_rows" in ss_opts:
            max_rows = ss_opts["max_rows"]
            if not isinstance(max_rows, int) or max_rows < 1:
                raise ConfigValidationError("format_handling.spreadsheet.max_rows must be a positive integer")


def validate_layout_config(config_data: Dict[str, Any]) -> None:
    """
    Validate layout configuration for annotation form grid arrangement.

    The layout section configures how annotation forms are arranged in a grid,
    supports grouping schemas with collapsible headers, and provides responsive
    breakpoints for mobile/tablet displays.

    Args:
        config_data: The full configuration data

    Raises:
        ConfigValidationError: If the layout configuration is invalid
    """
    layout = config_data.get('layout')
    if layout is None:
        return  # layout is optional

    if not isinstance(layout, dict):
        raise ConfigValidationError("layout must be a dictionary")

    # Validate grid configuration
    if 'grid' in layout:
        grid = layout['grid']
        if not isinstance(grid, dict):
            raise ConfigValidationError("layout.grid must be a dictionary")

        # Validate columns (1-6)
        if 'columns' in grid:
            columns = grid['columns']
            if not isinstance(columns, int) or columns < 1 or columns > 6:
                raise ConfigValidationError("layout.grid.columns must be an integer between 1 and 6")

        # Validate gap (CSS value)
        if 'gap' in grid:
            gap = grid['gap']
            if not isinstance(gap, str) or not gap.strip():
                raise ConfigValidationError("layout.grid.gap must be a non-empty CSS value string (e.g., '1rem', '16px')")

        # Validate row_gap (CSS value)
        if 'row_gap' in grid:
            row_gap = grid['row_gap']
            if not isinstance(row_gap, str) or not row_gap.strip():
                raise ConfigValidationError("layout.grid.row_gap must be a non-empty CSS value string")

        # Validate align_items
        if 'align_items' in grid:
            valid_alignments = ['start', 'center', 'end', 'stretch']
            if grid['align_items'] not in valid_alignments:
                raise ConfigValidationError(
                    f"layout.grid.align_items must be one of: {', '.join(valid_alignments)}"
                )

    # Validate breakpoints
    if 'breakpoints' in layout:
        breakpoints = layout['breakpoints']
        if not isinstance(breakpoints, dict):
            raise ConfigValidationError("layout.breakpoints must be a dictionary")

        for bp_name in ['mobile', 'tablet']:
            if bp_name in breakpoints:
                bp_value = breakpoints[bp_name]
                if not isinstance(bp_value, int) or bp_value < 0:
                    raise ConfigValidationError(
                        f"layout.breakpoints.{bp_name} must be a non-negative integer (pixel value)"
                    )

    # Validate groups
    if 'groups' in layout:
        groups = layout['groups']
        if not isinstance(groups, list):
            raise ConfigValidationError("layout.groups must be a list")

        # Collect all schema names for validation
        all_schemas = set()
        schemes = config_data.get('annotation_schemes', [])
        for scheme in schemes:
            if isinstance(scheme, dict) and 'name' in scheme:
                all_schemas.add(scheme['name'])

        group_ids = set()
        for i, group in enumerate(groups):
            if not isinstance(group, dict):
                raise ConfigValidationError(f"layout.groups[{i}] must be a dictionary")

            # Validate required group fields
            if 'id' not in group:
                raise ConfigValidationError(f"layout.groups[{i}] missing required 'id' field")

            group_id = group['id']
            if not isinstance(group_id, str) or not group_id.strip():
                raise ConfigValidationError(f"layout.groups[{i}].id must be a non-empty string")

            if group_id in group_ids:
                raise ConfigValidationError(f"layout.groups[{i}].id '{group_id}' is duplicate")
            group_ids.add(group_id)

            # Validate schemas list
            if 'schemas' not in group:
                raise ConfigValidationError(f"layout.groups[{i}] missing required 'schemas' field")

            group_schemas = group['schemas']
            if not isinstance(group_schemas, list):
                raise ConfigValidationError(f"layout.groups[{i}].schemas must be a list")

            if not group_schemas:
                raise ConfigValidationError(f"layout.groups[{i}].schemas cannot be empty")

            # Validate each schema reference exists
            for j, schema_name in enumerate(group_schemas):
                if not isinstance(schema_name, str):
                    raise ConfigValidationError(
                        f"layout.groups[{i}].schemas[{j}] must be a string"
                    )
                if schema_name not in all_schemas:
                    raise ConfigValidationError(
                        f"layout.groups[{i}].schemas references unknown schema: '{schema_name}'"
                    )

            # Validate optional boolean fields
            if 'collapsible' in group:
                if not isinstance(group['collapsible'], bool):
                    raise ConfigValidationError(f"layout.groups[{i}].collapsible must be a boolean")

            if 'collapsed_default' in group:
                if not isinstance(group['collapsed_default'], bool):
                    raise ConfigValidationError(f"layout.groups[{i}].collapsed_default must be a boolean")

            # Validate optional title
            if 'title' in group:
                if not isinstance(group['title'], str):
                    raise ConfigValidationError(f"layout.groups[{i}].title must be a string")

            # Validate optional description
            if 'description' in group:
                if not isinstance(group['description'], str):
                    raise ConfigValidationError(f"layout.groups[{i}].description must be a string")

    # Validate order
    if 'order' in layout:
        order = layout['order']
        if not isinstance(order, list):
            raise ConfigValidationError("layout.order must be a list")

        for i, schema_name in enumerate(order):
            if not isinstance(schema_name, str):
                raise ConfigValidationError(f"layout.order[{i}] must be a string")

    # Validate styling (advanced options)
    if 'styling' in layout:
        styling = layout['styling']
        if not isinstance(styling, dict):
            raise ConfigValidationError("layout.styling must be a dictionary")

        # Validate align_items
        if 'align_items' in styling:
            valid_alignments = ['start', 'center', 'end', 'stretch']
            if styling['align_items'] not in valid_alignments:
                raise ConfigValidationError(
                    f"layout.styling.align_items must be one of: {', '.join(valid_alignments)}"
                )

        # Validate content_align
        if 'content_align' in styling:
            valid_content_align = ['left', 'center', 'right']
            if styling['content_align'] not in valid_content_align:
                raise ConfigValidationError(
                    f"layout.styling.content_align must be one of: {', '.join(valid_content_align)}"
                )

        # Validate background colors (CSS color values)
        for color_key in ['group_background_odd', 'group_background_even']:
            if color_key in styling:
                color = styling[color_key]
                if not isinstance(color, str) or not color.strip():
                    raise ConfigValidationError(
                        f"layout.styling.{color_key} must be a non-empty CSS color value"
                    )

        # Validate padding values (CSS padding)
        for padding_key in ['group_padding', 'form_padding']:
            if padding_key in styling:
                padding = styling[padding_key]
                if not isinstance(padding, str) or not padding.strip():
                    raise ConfigValidationError(
                        f"layout.styling.{padding_key} must be a non-empty CSS padding value"
                    )

    # Validate per-group background_color if present
    if 'groups' in layout:
        for i, group in enumerate(layout['groups']):
            if 'background_color' in group:
                bg_color = group['background_color']
                if not isinstance(bg_color, str) or not bg_color.strip():
                    raise ConfigValidationError(
                        f"layout.groups[{i}].background_color must be a non-empty CSS color value"
                    )


def validate_adjudication_config(config_data: Dict[str, Any]) -> None:
    """
    Validate adjudication configuration.

    Args:
        config_data: The full configuration data

    Raises:
        ConfigValidationError: If the adjudication configuration is invalid
    """
    adj_config = config_data.get('adjudication', {})
    if not isinstance(adj_config, dict):
        raise ConfigValidationError("adjudication must be a dictionary")

    if not adj_config.get('enabled', False):
        return

    # Require adjudicator_users
    users = adj_config.get('adjudicator_users', [])
    if not isinstance(users, list) or len(users) == 0:
        raise ConfigValidationError(
            "adjudication.adjudicator_users must be a non-empty list of usernames"
        )

    # Validate numeric fields
    min_ann = adj_config.get('min_annotations', 2)
    if not isinstance(min_ann, int) or min_ann < 1:
        raise ConfigValidationError(
            "adjudication.min_annotations must be a positive integer"
        )

    threshold = adj_config.get('agreement_threshold', 0.75)
    if not isinstance(threshold, (int, float)) or threshold < 0 or threshold > 1:
        raise ConfigValidationError(
            "adjudication.agreement_threshold must be a number between 0 and 1"
        )

    consensus = adj_config.get('consensus', 'unanimous')
    if consensus not in ('unanimous', 'majority'):
        raise ConfigValidationError(
            "adjudication.consensus must be unanimous or majority, got "
            f"{consensus!r}")

    audit = adj_config.get('audit_unanimous_rate', 0)
    if (not isinstance(audit, (int, float)) or isinstance(audit, bool)
            or audit < 0 or audit > 1):
        raise ConfigValidationError(
            "adjudication.audit_unanimous_rate must be a number between 0 and 1")
    seed = adj_config.get('audit_seed', 0)
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ConfigValidationError("adjudication.audit_seed must be an integer")

    fast_warn = adj_config.get('fast_decision_warning_ms', 2000)
    if not isinstance(fast_warn, (int, float)) or fast_warn < 0:
        raise ConfigValidationError(
            "adjudication.fast_decision_warning_ms must be a non-negative number"
        )

    # Validate error_taxonomy
    taxonomy = adj_config.get('error_taxonomy')
    if taxonomy is not None:
        if not isinstance(taxonomy, list):
            raise ConfigValidationError(
                "adjudication.error_taxonomy must be a list of strings"
            )
        for item in taxonomy:
            if not isinstance(item, str):
                raise ConfigValidationError(
                    "adjudication.error_taxonomy entries must be strings"
                )

    # Validate similarity config
    sim_config = adj_config.get('similarity', {})
    if isinstance(sim_config, dict) and sim_config.get('enabled', False):
        top_k = sim_config.get('top_k', 5)
        if not isinstance(top_k, int) or top_k < 1 or top_k > 20:
            raise ConfigValidationError(
                "adjudication.similarity.top_k must be an integer between 1 and 20"
            )

        model = sim_config.get('model', 'all-MiniLM-L6-v2')
        if not isinstance(model, str) or not model.strip():
            raise ConfigValidationError(
                "adjudication.similarity.model must be a non-empty string"
            )


def _check_span_scheme_has_a_target(config_data: Dict[str, Any]) -> None:
    """Warn when a span scheme has no field to work on.

    With ``instance_display`` fields the page hides ``#instance-text`` and
    shows the item through those fields, and only a field marked
    ``span_target: true`` takes a selection or draws span overlays. A span
    scheme with no such field loads without complaint, but no span can be made
    and stored spans are drawn nowhere. ``examples/span/coreference`` shipped
    that way.
    """
    fields = (config_data.get("instance_display") or {}).get("fields") or []
    if not fields or any(isinstance(f, dict) and f.get("span_target") for f in fields):
        return
    span_schemes = [s.get("name") for s in _collect_all_annotation_schemes(config_data)
                    if isinstance(s, dict) and s.get("annotation_type") == "span"]
    if span_schemes:
        logger.warning(
            f"Span scheme(s) {span_schemes} have no field to annotate: no "
            f"instance_display field sets span_target: true, so no span can be "
            f"made or shown. Add span_target: true to the field holding the text."
        )


def _check_display_only_deprecation(config_data: Dict[str, Any]) -> None:
    """
    Check for deprecated display-only pattern and log warning.

    Detects when image_annotation, video_annotation, or audio_annotation
    is used with min_annotations: 0 just to display content.

    Args:
        config_data: The configuration data
    """
    # Get annotation schemes
    schemes = []
    if "annotation_schemes" in config_data:
        schemes = config_data["annotation_schemes"]
    elif "phases" in config_data:
        phases = config_data["phases"]
        if isinstance(phases, list):
            for phase in phases:
                schemes.extend(phase.get("annotation_schemes", []))
        elif isinstance(phases, dict):
            for phase_name, phase in phases.items():
                if phase_name != "order" and isinstance(phase, dict):
                    schemes.extend(phase.get("annotation_schemes", []))

    for scheme in schemes:
        if not isinstance(scheme, dict):
            continue

        annotation_type = scheme.get("annotation_type")
        if annotation_type in ["image_annotation", "video_annotation", "audio_annotation"]:
            min_annotations = scheme.get("min_annotations", 1)
            if min_annotations == 0:
                logger.warning(
                    f"Deprecation warning: Using {annotation_type} with min_annotations=0 "
                    f"for display-only is deprecated. Use instance_display instead. "
                    f"See docs/annotation-types/instance_display.md for migration guide."
                )
