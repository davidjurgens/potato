"""
Unit tests for Quality Control module.

Tests attention checks, gold standards, pre-annotation support,
and response validation logic.
"""

import pytest
import json
import tempfile
import unittest.mock
import os
from pathlib import Path
from datetime import datetime
from unittest.mock import Mock, patch

from potato.quality_control import (
    QualityControlManager,
    QualityControlConfig,
    AttentionCheckResult,
    GoldStandardResult,
    init_quality_control_manager,
    get_quality_control_manager,
    clear_quality_control_manager
)


class TestQualityControlConfig:
    """Tests for QualityControlConfig parsing."""

    def test_empty_config(self):
        """Test that empty config results in all features disabled."""
        manager = QualityControlManager({}, "/tmp")
        assert not manager.qc_config.attention_checks_enabled
        assert not manager.qc_config.gold_standards_enabled
        assert not manager.qc_config.pre_annotation_enabled

    def test_attention_checks_config(self):
        """Test attention checks configuration parsing."""
        config = {
            "attention_checks": {
                "enabled": True,
                "items_file": "attention.json",
                "frequency": 10,
                "min_response_time": 3.0,
                "failure_handling": {
                    "warn_threshold": 2,
                    "warn_message": "Please be careful!",
                    "block_threshold": 5,
                    "block_message": "You are blocked."
                }
            }
        }
        manager = QualityControlManager(config, "/tmp")

        assert manager.qc_config.attention_checks_enabled
        assert manager.qc_config.attention_items_file == "attention.json"
        assert manager.qc_config.attention_frequency == 10
        assert manager.qc_config.attention_min_response_time == 3.0
        assert manager.qc_config.attention_warn_threshold == 2
        assert manager.qc_config.attention_warn_message == "Please be careful!"
        assert manager.qc_config.attention_block_threshold == 5
        assert manager.qc_config.attention_block_message == "You are blocked."

    def test_gold_standards_config(self):
        """Test gold standards configuration parsing."""
        config = {
            "gold_standards": {
                "enabled": True,
                "items_file": "gold.json",
                "mode": "mixed",
                "frequency": 20,
                "accuracy": {
                    "min_threshold": 0.8,
                    "evaluation_count": 5
                },
                "feedback": {
                    "show_correct_answer": True,
                    "show_explanation": False
                }
            }
        }
        manager = QualityControlManager(config, "/tmp")

        assert manager.qc_config.gold_standards_enabled
        assert manager.qc_config.gold_items_file == "gold.json"
        assert manager.qc_config.gold_mode == "mixed"
        assert manager.qc_config.gold_frequency == 20
        assert manager.qc_config.gold_min_accuracy == 0.8
        assert manager.qc_config.gold_evaluation_count == 5
        assert manager.qc_config.gold_show_correct_answer is True
        assert manager.qc_config.gold_show_explanation is False

    def test_pre_annotation_config(self):
        """Test pre-annotation configuration parsing."""
        config = {
            "pre_annotation": {
                "enabled": True,
                "field": "model_predictions",
                "allow_modification": False,
                "show_confidence": True,
                "highlight_low_confidence": 0.5
            }
        }
        manager = QualityControlManager(config, "/tmp")

        assert manager.qc_config.pre_annotation_enabled
        assert manager.qc_config.pre_annotation_field == "model_predictions"
        assert manager.qc_config.pre_annotation_allow_modification is False
        assert manager.qc_config.pre_annotation_show_confidence is True
        assert manager.qc_config.pre_annotation_highlight_threshold == 0.5


class TestAttentionChecks:
    """Tests for attention check functionality."""

    @pytest.fixture
    def attention_check_items(self, tmp_path):
        """Create temporary attention check items file."""
        items = [
            {
                "id": "attn_001",
                "text": "Select positive for this item.",
                "expected_answer": {"sentiment": "positive"}
            },
            {
                "id": "attn_002",
                "text": "Select negative for this item.",
                "expected_answer": {"sentiment": "negative"}
            },
            {
                "id": "attn_003",
                "text": "Select neutral for this item.",
                "expected_answer": {"sentiment": "neutral"}
            },
            {
                "id": "attn_004",
                "text": "Select positive for this item.",
                "expected_answer": {"sentiment": "positive"}
            },
            {
                "id": "attn_005",
                "text": "Select negative for this item.",
                "expected_answer": {"sentiment": "negative"}
            },
        ]
        file_path = tmp_path / "attention.json"
        file_path.write_text(json.dumps(items))
        return str(file_path), items

    @pytest.fixture
    def manager_with_attention(self, attention_check_items):
        """Create manager with attention checks enabled."""
        file_path, items = attention_check_items
        config = {
            "attention_checks": {
                "enabled": True,
                "items_file": os.path.basename(file_path),
                "frequency": 5,
                "failure_handling": {
                    "warn_threshold": 2,
                    "block_threshold": 4
                }
            }
        }
        return QualityControlManager(config, os.path.dirname(file_path))

    def test_load_attention_items(self, manager_with_attention):
        """Test that attention check items are loaded correctly."""
        assert len(manager_with_attention.attention_items) == 5
        for i in range(1, 6):
            assert f"attn_00{i}" in manager_with_attention.attention_expected

    def test_is_user_blocked(self, manager_with_attention):
        """is_user_blocked flips once failures reach block_threshold (4)."""
        manager = manager_with_attention
        assert manager.is_user_blocked("worker") is False

        # Fail four distinct attention checks
        for i in range(1, 5):
            manager.validate_attention_response(
                "worker", f"attn_00{i}", {"sentiment": "wrong_answer"})
        assert manager.is_user_blocked("worker") is True
        # Unknown users are never blocked
        assert manager.is_user_blocked("someone_else") is False

    def test_is_user_blocked_disabled_when_no_attention_checks(self):
        manager = QualityControlManager({}, "/tmp")
        assert manager.is_user_blocked("anyone") is False

    def test_is_attention_check(self, manager_with_attention):
        """Test attention check identification."""
        assert manager_with_attention.is_attention_check("attn_001")
        assert manager_with_attention.is_attention_check("attn_002")
        assert not manager_with_attention.is_attention_check("regular_item")

    def test_should_inject_frequency(self, manager_with_attention):
        """Test frequency-based injection."""
        # Initially should not inject
        assert not manager_with_attention.should_inject_attention_check("user1")

        # Record items until threshold
        for i in range(5):
            manager_with_attention.record_regular_item("user1")

        # Now should inject
        assert manager_with_attention.should_inject_attention_check("user1")

    def test_validate_correct_response(self, manager_with_attention):
        """Test validation of correct attention check response."""
        response = {"sentiment": "positive"}
        result = manager_with_attention.validate_attention_response(
            "user1", "attn_001", response
        )

        assert result is not None
        assert result["passed"] is True
        assert "warning" not in result
        assert "blocked" not in result

    def test_validate_incorrect_response(self, manager_with_attention):
        """Test validation of incorrect attention check response."""
        response = {"sentiment": "negative"}  # Wrong answer for attn_001
        result = manager_with_attention.validate_attention_response(
            "user1", "attn_001", response
        )

        assert result is not None
        assert result["passed"] is False

    def test_warning_threshold(self, manager_with_attention):
        """Test that warning is triggered at threshold."""
        # Fail on 2 distinct items to trigger warning (warn_threshold=2)
        manager_with_attention.validate_attention_response(
            "user1", "attn_001", {"sentiment": "wrong"}
        )
        result = manager_with_attention.validate_attention_response(
            "user1", "attn_002", {"sentiment": "wrong"}
        )

        assert result["passed"] is False
        assert result.get("warning") is True
        assert "message" in result

    def test_correct_response_after_prior_failures_does_not_warn(self, manager_with_attention):
        """A correct response should not keep warning once the current answer is right."""
        manager_with_attention.validate_attention_response(
            "user1", "attn_001", {"sentiment": "wrong"}
        )
        manager_with_attention.validate_attention_response(
            "user1", "attn_002", {"sentiment": "wrong"}
        )

        result = manager_with_attention.validate_attention_response(
            "user1", "attn_003", {"sentiment": "neutral"}
        )

        assert result["passed"] is True
        assert "warning" not in result
        assert "blocked" not in result

    def test_block_threshold(self, manager_with_attention):
        """Test that blocking is triggered at threshold."""
        # Fail on 4 distinct items to trigger block (block_threshold=4)
        for i in range(1, 5):
            result = manager_with_attention.validate_attention_response(
                "user1", f"attn_00{i}", {"sentiment": "wrong"}
            )

        assert result["passed"] is False
        assert result.get("blocked") is True
        assert "message" in result

    def test_resave_same_item_does_not_duplicate(self, manager_with_attention):
        """Re-saving the same attention check item should not increase failure count."""
        # Fail on attn_001 three times (autosave simulation)
        for _ in range(3):
            result = manager_with_attention.validate_attention_response(
                "user1", "attn_001", {"sentiment": "wrong"}
            )

        stats = manager_with_attention.get_attention_check_stats("user1")
        # Only 1 failure, not 3
        assert stats["failed"] == 1
        assert stats["total"] == 1
        # warn_threshold is 2, so no warning from a single item
        assert result.get("warning") is None

    def test_correcting_answer_removes_failure(self, manager_with_attention):
        """If a user corrects their answer on re-save, failure should be removed."""
        # First save: wrong answer
        manager_with_attention.validate_attention_response(
            "user1", "attn_001", {"sentiment": "wrong"}
        )
        stats = manager_with_attention.get_attention_check_stats("user1")
        assert stats["failed"] == 1

        # Second save: correct answer (replaces the failure)
        manager_with_attention.validate_attention_response(
            "user1", "attn_001", {"sentiment": "positive"}
        )
        stats = manager_with_attention.get_attention_check_stats("user1")
        assert stats["failed"] == 0
        assert stats["passed"] == 1

    def test_threshold_log_only_on_crossing(self, manager_with_attention):
        """Warning/block logs should only fire when threshold is first crossed."""
        import logging

        with unittest.mock.patch.object(manager_with_attention.logger, 'info') as mock_info:
            # First failure — no warning (below threshold)
            manager_with_attention.validate_attention_response(
                "user1", "attn_001", {"sentiment": "wrong"}
            )
            warn_calls = [c for c in mock_info.call_args_list if "warned" in str(c)]
            assert len(warn_calls) == 0

            # Second failure on different item — crosses warn_threshold=2
            manager_with_attention.validate_attention_response(
                "user1", "attn_002", {"sentiment": "wrong"}
            )
            warn_calls = [c for c in mock_info.call_args_list if "warned" in str(c)]
            assert len(warn_calls) == 1

            # Re-save attn_002 — still at 2 failures but already crossed, no new log
            manager_with_attention.validate_attention_response(
                "user1", "attn_002", {"sentiment": "wrong"}
            )
            warn_calls = [c for c in mock_info.call_args_list if "warned" in str(c)]
            assert len(warn_calls) == 1  # still just 1

    def test_get_stats(self, manager_with_attention):
        """Test getting attention check statistics."""
        # Pass one, fail one
        manager_with_attention.validate_attention_response(
            "user1", "attn_001", {"sentiment": "positive"}
        )
        manager_with_attention.validate_attention_response(
            "user1", "attn_002", {"sentiment": "wrong"}
        )

        stats = manager_with_attention.get_attention_check_stats("user1")
        assert stats["total"] == 2
        assert stats["passed"] == 1
        assert stats["failed"] == 1
        assert stats["pass_rate"] == 0.5

    def test_load_attention_items_from_jsonl(self, tmp_path):
        """Attention check files should also load from JSONL."""
        jsonl_content = "\n".join([
            json.dumps({"id": "attn_jsonl_001", "text": "Select positive.", "expected_answer": {"sentiment": "positive"}}),
            json.dumps({"id": "attn_jsonl_002", "text": "Select negative.", "expected_answer": {"sentiment": "negative"}}),
        ])
        file_path = tmp_path / "attention.json"
        file_path.write_text(jsonl_content, encoding="utf-8")

        manager = QualityControlManager(
            {
                "attention_checks": {
                    "enabled": True,
                    "items_file": file_path.name,
                    "frequency": 5,
                }
            },
            str(tmp_path),
        )

        assert len(manager.attention_items) == 2
        assert manager.attention_expected["attn_jsonl_001"] == {"sentiment": "positive"}
        assert manager.attention_expected["attn_jsonl_002"] == {"sentiment": "negative"}

    def test_invalid_attention_jsonl_logs_parse_error(self, tmp_path, caplog):
        """Invalid JSONL attention files should log a parse error and load nothing."""
        file_path = tmp_path / "attention.json"
        file_path.write_text(
            '{"id": "attn_valid", "expected_answer": {"sentiment": "positive"}}\nnot-json\n',
            encoding="utf-8",
        )

        with caplog.at_level("ERROR"):
            manager = QualityControlManager(
                {
                    "attention_checks": {
                        "enabled": True,
                        "items_file": file_path.name,
                    }
                },
                str(tmp_path),
            )

        assert manager.attention_items == []
        assert "Failed to parse attention checks file" in caplog.text
        assert "Invalid JSON at line 2" in caplog.text

class TestGoldStandards:
    """Tests for gold standard functionality."""

    @pytest.fixture
    def gold_standard_items(self, tmp_path):
        """Create temporary gold standard items file."""
        items = [
            {
                "id": "gold_001",
                "text": "I love this product!",
                "gold_label": {"sentiment": "positive"},
                "explanation": "Strong positive language."
            },
            {
                "id": "gold_002",
                "text": "This is terrible.",
                "gold_label": {"sentiment": "negative"},
                "explanation": "Clear negative sentiment."
            }
        ]
        file_path = tmp_path / "gold.json"
        file_path.write_text(json.dumps(items))
        return str(file_path), items

    @pytest.fixture
    def manager_with_gold(self, gold_standard_items):
        """Create manager with gold standards enabled."""
        file_path, items = gold_standard_items
        config = {
            "gold_standards": {
                "enabled": True,
                "items_file": os.path.basename(file_path),
                "mode": "mixed",
                "frequency": 10,
                "accuracy": {
                    "min_threshold": 0.7,
                    "evaluation_count": 3
                },
                "feedback": {
                    "show_correct_answer": True,
                    "show_explanation": True
                }
            }
        }
        return QualityControlManager(config, os.path.dirname(file_path))

    def test_load_gold_items(self, manager_with_gold):
        """Test that gold standard items are loaded correctly."""
        assert len(manager_with_gold.gold_items) == 2
        assert "gold_001" in manager_with_gold.gold_labels
        assert "gold_002" in manager_with_gold.gold_labels
        assert "gold_001" in manager_with_gold.gold_explanations

    def test_is_gold_standard(self, manager_with_gold):
        """Test gold standard identification."""
        assert manager_with_gold.is_gold_standard("gold_001")
        assert manager_with_gold.is_gold_standard("gold_002")
        assert not manager_with_gold.is_gold_standard("regular_item")

    def test_validate_correct_response(self, manager_with_gold):
        """Test validation of correct gold standard response."""
        response = {"sentiment": "positive"}
        result = manager_with_gold.validate_gold_response(
            "user1", "gold_001", response
        )

        assert result is not None
        assert result["correct"] is True
        assert result["gold_label"] == {"sentiment": "positive"}
        assert result["explanation"] == "Strong positive language."

    def test_validate_incorrect_response(self, manager_with_gold):
        """Test validation of incorrect gold standard response."""
        response = {"sentiment": "negative"}  # Wrong answer for gold_001
        result = manager_with_gold.validate_gold_response(
            "user1", "gold_001", response
        )

        assert result is not None
        assert result["correct"] is False
        assert result["gold_label"] == {"sentiment": "positive"}

    def test_accuracy_warning(self, manager_with_gold):
        """Test that accuracy warning is triggered below threshold."""
        # The fixture holds two gold items, and each counts once however many
        # times it is answered, so evaluate after two rather than three.
        manager_with_gold.qc_config.gold_evaluation_count = 2

        manager_with_gold.validate_gold_response(
            "user1", "gold_001", {"sentiment": "wrong"}
        )
        result = manager_with_gold.validate_gold_response(
            "user1", "gold_002", {"sentiment": "wrong"}
        )

        assert result.get("accuracy_warning") is True
        assert result["current_accuracy"] < 0.7
        assert result["required_accuracy"] == 0.7

    def test_get_accuracy(self, manager_with_gold):
        """Test getting gold standard accuracy."""
        # 1 correct, 1 incorrect
        manager_with_gold.validate_gold_response(
            "user1", "gold_001", {"sentiment": "positive"}
        )
        manager_with_gold.validate_gold_response(
            "user1", "gold_002", {"sentiment": "wrong"}
        )

        accuracy = manager_with_gold.get_gold_accuracy("user1")
        assert accuracy["total"] == 2
        assert accuracy["correct"] == 1
        assert abs(accuracy["accuracy"] - 0.5) < 0.01

    def test_resaving_a_gold_item_replaces_its_result(self, manager_with_gold):
        """The denominator counts gold items, not saves.

        Every save against a gold item used to append another result, so an
        annotator who changed their mind twice on a correct answer scored 1/3,
        and one who nudged a slider seven times was scored as having answered
        seven gold items.
        """
        for answer in ("wrong", "also wrong", "positive"):
            manager_with_gold.validate_gold_response(
                "user1", "gold_001", {"sentiment": answer}
            )

        accuracy = manager_with_gold.get_gold_accuracy("user1")
        assert accuracy["total"] == 1
        assert accuracy["correct"] == 1
        assert accuracy["accuracy"] == 1.0

    def test_load_gold_items_from_jsonl(self, tmp_path):
        """Gold standard files should also load from JSONL."""
        jsonl_content = "\n".join([
            json.dumps({"id": "gold_jsonl_001", "text": "Great product", "gold_label": {"sentiment": "positive"}, "explanation": "Positive sentiment."}),
            json.dumps({"id": "gold_jsonl_002", "text": "Terrible product", "gold_label": {"sentiment": "negative"}, "explanation": "Negative sentiment."}),
        ])
        file_path = tmp_path / "gold.json"
        file_path.write_text(jsonl_content, encoding="utf-8")

        manager = QualityControlManager(
            {
                "gold_standards": {
                    "enabled": True,
                    "items_file": file_path.name,
                    "mode": "mixed",
                }
            },
            str(tmp_path),
        )

        assert len(manager.gold_items) == 2
        assert manager.gold_labels["gold_jsonl_001"] == {"sentiment": "positive"}
        assert manager.gold_labels["gold_jsonl_002"] == {"sentiment": "negative"}
        assert manager.gold_explanations["gold_jsonl_001"] == "Positive sentiment."


class TestPreAnnotation:
    """Tests for pre-annotation functionality."""

    @pytest.fixture
    def manager_with_preannotation(self):
        """Create manager with pre-annotation enabled."""
        config = {
            "pre_annotation": {
                "enabled": True,
                "field": "predictions",
                "allow_modification": True,
                "show_confidence": True,
                "highlight_low_confidence": 0.7
            }
        }
        return QualityControlManager(config, "/tmp")

    def test_extract_pre_annotations(self, manager_with_preannotation):
        """Test extracting pre-annotations from item data."""
        item_data = {
            "text": "Some text",
            "predictions": {
                "sentiment": "positive",
                "confidence": 0.85
            }
        }

        result = manager_with_preannotation.extract_pre_annotations("item_001", item_data)

        assert result is not None
        assert result["sentiment"] == "positive"
        assert result["confidence"] == 0.85

    def test_extract_no_predictions(self, manager_with_preannotation):
        """Test extracting pre-annotations when field is missing."""
        item_data = {
            "text": "Some text"
        }

        result = manager_with_preannotation.extract_pre_annotations("item_001", item_data)
        assert result is None

    def test_get_pre_annotation_config(self, manager_with_preannotation):
        """Test getting pre-annotation configuration for frontend."""
        config = manager_with_preannotation.get_pre_annotation_config()

        assert config["enabled"] is True
        assert config["allow_modification"] is True
        assert config["show_confidence"] is True
        assert config["highlight_threshold"] == 0.7

    def test_disabled_returns_empty(self):
        """Test that disabled pre-annotation returns empty config."""
        manager = QualityControlManager({}, "/tmp")
        config = manager.get_pre_annotation_config()

        assert config["enabled"] is False


class TestResponseComparison:
    """Tests for response comparison logic."""

    @pytest.fixture
    def manager(self):
        """Create a basic manager for testing."""
        return QualityControlManager({}, "/tmp")

    def test_simple_match(self, manager):
        """Test simple string value comparison."""
        expected = {"sentiment": "positive"}
        actual = {"sentiment": "positive"}
        assert manager._compare_responses(expected, actual) is True

    def test_simple_mismatch(self, manager):
        """Test simple string value mismatch."""
        expected = {"sentiment": "positive"}
        actual = {"sentiment": "negative"}
        assert manager._compare_responses(expected, actual) is False

    def test_case_insensitive(self, manager):
        """Test case-insensitive comparison."""
        expected = {"sentiment": "Positive"}
        actual = {"sentiment": "positive"}
        assert manager._compare_responses(expected, actual) is True

    def test_list_match(self, manager):
        """Test list value comparison (multiselect)."""
        expected = {"topics": ["sports", "news"]}
        actual = {"topics": ["news", "sports"]}
        assert manager._compare_responses(expected, actual) is True

    def test_list_mismatch(self, manager):
        """Test list value mismatch."""
        expected = {"topics": ["sports", "news"]}
        actual = {"topics": ["sports"]}
        assert manager._compare_responses(expected, actual) is False

    def test_partial_key_match(self, manager):
        """Test matching with schema:label format keys."""
        expected = {"sentiment": "positive"}
        actual = {"sentiment:label_1": "positive"}
        # Should still match since we check for prefix
        assert manager._compare_responses(expected, actual) is True


class TestQualityMetrics:
    """Tests for quality metrics aggregation."""

    @pytest.fixture
    def manager_with_data(self, tmp_path):
        """Create manager with test data."""
        attention_items = [
            {"id": "attn_001", "text": "Test", "expected_answer": {"s": "a"}}
        ]
        gold_items = [
            {"id": "gold_001", "text": "Test", "gold_label": {"s": "a"}}
        ]

        attn_file = tmp_path / "attention.json"
        attn_file.write_text(json.dumps(attention_items))
        gold_file = tmp_path / "gold.json"
        gold_file.write_text(json.dumps(gold_items))

        config = {
            "attention_checks": {
                "enabled": True,
                "items_file": "attention.json",
                "frequency": 10
            },
            "gold_standards": {
                "enabled": True,
                "items_file": "gold.json"
            },
            "pre_annotation": {
                "enabled": True,
                "field": "predictions"
            }
        }
        manager = QualityControlManager(config, str(tmp_path))

        # Add some results
        manager.validate_attention_response("user1", "attn_001", {"s": "a"})
        manager.validate_attention_response("user2", "attn_001", {"s": "wrong"})
        manager.validate_gold_response("user1", "gold_001", {"s": "a"})
        manager.validate_gold_response("user2", "gold_001", {"s": "wrong"})

        return manager

    def test_get_quality_metrics(self, manager_with_data):
        """Test getting comprehensive quality metrics."""
        metrics = manager_with_data.get_quality_metrics()

        # Attention checks
        attn = metrics["attention_checks"]
        assert attn["enabled"] is True
        assert attn["total_checks"] == 2
        assert attn["total_passed"] == 1
        assert attn["total_failed"] == 1
        assert "user1" in attn["by_user"]
        assert "user2" in attn["by_user"]

        # Gold standards
        gold = metrics["gold_standards"]
        assert gold["enabled"] is True
        assert gold["total_evaluations"] == 2
        assert gold["total_correct"] == 1
        assert gold["total_incorrect"] == 1

        # Pre-annotation
        pre = metrics["pre_annotation"]
        assert pre["enabled"] is True


class TestAutoPromotion:
    """Tests for gold standard auto-promotion functionality."""

    @pytest.fixture
    def manager_with_auto_promote(self):
        """Create manager with auto-promotion enabled."""
        config = {
            "gold_standards": {
                "enabled": True,
                "auto_promote": {
                    "enabled": True,
                    "min_annotators": 3,
                    "agreement_threshold": 1.0
                }
            }
        }
        return QualityControlManager(config, "/tmp")

    def test_auto_promote_config(self, manager_with_auto_promote):
        """Test auto-promotion config parsing."""
        assert manager_with_auto_promote.qc_config.gold_auto_promote_enabled
        assert manager_with_auto_promote.qc_config.gold_auto_promote_min_annotators == 3
        assert manager_with_auto_promote.qc_config.gold_auto_promote_agreement == 1.0

    def test_record_annotation_insufficient_annotators(self, manager_with_auto_promote):
        """Test that items aren't promoted with too few annotators."""
        # Only 2 annotators - shouldn't promote yet
        result1 = manager_with_auto_promote.record_item_annotation(
            "item_001", "user1", {"sentiment": "positive"}
        )
        result2 = manager_with_auto_promote.record_item_annotation(
            "item_001", "user2", {"sentiment": "positive"}
        )

        assert result1 is None
        assert result2 is None
        assert not manager_with_auto_promote.is_gold_standard("item_001")

    def test_record_annotation_unanimous_agreement(self, manager_with_auto_promote):
        """Test promotion when all annotators agree."""
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user1", {"sentiment": "positive"}
        )
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user2", {"sentiment": "positive"}
        )
        result = manager_with_auto_promote.record_item_annotation(
            "item_001", "user3", {"sentiment": "positive"}
        )

        assert result is not None
        assert result["promoted"] is True
        assert result["item_id"] == "item_001"
        assert result["consensus_label"]["sentiment"] == "positive"
        assert manager_with_auto_promote.is_gold_standard("item_001")

    def test_record_annotation_no_agreement(self, manager_with_auto_promote):
        """Test that items aren't promoted when annotators disagree."""
        manager_with_auto_promote.record_item_annotation(
            "item_002", "user1", {"sentiment": "positive"}
        )
        manager_with_auto_promote.record_item_annotation(
            "item_002", "user2", {"sentiment": "negative"}
        )
        result = manager_with_auto_promote.record_item_annotation(
            "item_002", "user3", {"sentiment": "positive"}
        )

        # 2/3 agree, but threshold is 1.0 (unanimous)
        assert result is None
        assert not manager_with_auto_promote.is_gold_standard("item_002")

    def test_partial_agreement_threshold(self):
        """Test promotion with partial agreement threshold."""
        config = {
            "gold_standards": {
                "enabled": True,
                "auto_promote": {
                    "enabled": True,
                    "min_annotators": 3,
                    "agreement_threshold": 0.66  # 2/3 (0.666...) must agree
                }
            }
        }
        manager = QualityControlManager(config, "/tmp")

        manager.record_item_annotation("item_001", "user1", {"sentiment": "positive"})
        manager.record_item_annotation("item_001", "user2", {"sentiment": "negative"})
        result = manager.record_item_annotation("item_001", "user3", {"sentiment": "positive"})

        # 2/3 agree (0.666...), threshold is 0.66
        assert result is not None
        assert result["promoted"] is True

    def test_get_promoted_gold_standards(self, manager_with_auto_promote):
        """Test retrieving promoted gold standards."""
        # Promote an item
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user1", {"sentiment": "positive"}
        )
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user2", {"sentiment": "positive"}
        )
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user3", {"sentiment": "positive"}
        )

        promoted = manager_with_auto_promote.get_promoted_gold_standards()
        assert len(promoted) == 1
        assert promoted[0]["id"] == "item_001"
        assert promoted[0]["auto_promoted"] is True
        assert promoted[0]["annotator_count"] == 3

    def test_get_promotion_candidates(self, manager_with_auto_promote):
        """Test retrieving promotion candidates."""
        # Add some annotations but not enough to promote
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user1", {"sentiment": "positive"}
        )
        manager_with_auto_promote.record_item_annotation(
            "item_001", "user2", {"sentiment": "positive"}
        )

        candidates = manager_with_auto_promote.get_promotion_candidates()
        assert len(candidates) == 1
        assert candidates[0]["item_id"] == "item_001"
        assert candidates[0]["annotator_count"] == 2
        assert candidates[0]["needed_annotators"] == 3


class TestSingleton:
    """Tests for singleton pattern."""

    def teardown_method(self):
        """Clean up singleton after each test."""
        clear_quality_control_manager()

    def test_init_and_get(self):
        """Test singleton initialization and retrieval."""
        config = {"attention_checks": {"enabled": False}}
        manager = init_quality_control_manager(config, "/tmp")
        retrieved = get_quality_control_manager()

        assert manager is retrieved

    def test_clear(self):
        """Test singleton clearing."""
        config = {"attention_checks": {"enabled": False}}
        init_quality_control_manager(config, "/tmp")
        clear_quality_control_manager()

        assert get_quality_control_manager() is None


def test_attention_check_injection_wires_into_annotate_flow(monkeypatch):
    """Loaded attention checks should be injected into the live annotation flow when due."""
    from potato.routes import _inject_quality_control_item_if_needed
    from potato.quality_control import QualityControlManager
    from potato.phase import UserPhase
    import potato.routes as routes

    config = {
        "item_properties": {"text_key": "text"},
        "attention_checks": {
            "enabled": True,
            "items_file": "attention.json",
            "frequency": 2,
        }
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        attn_file = os.path.join(tmpdir, "attention.json")
        with open(attn_file, "w", encoding="utf-8") as f:
            json.dump([
                {"id": "attn_live_001", "text": "Select positive", "expected_answer": {"sentiment": "positive"}}
            ], f)

        qc_manager = QualityControlManager(config, tmpdir)
        qc_manager.user_items_since_attention["user1"] = 2

        class StubItem:
            def __init__(self, item_id, data=None):
                self._item_id = item_id
                self._data = data or {"id": item_id, "text": item_id}
            def get_id(self):
                return self._item_id
            def get_data(self):
                return self._data

        class StubISM:
            def __init__(self):
                self.items = {}
            def add_item(self, item_id, item_data):
                self.items[item_id] = StubItem(item_id, item_data)
            def has_item(self, item_id):
                return item_id in self.items
            def get_item(self, item_id):
                return self.items[item_id]

        class StubUserState:
            def __init__(self):
                self.current_instance_index = 0
                self.instance_id_ordering = ["item_001", "item_002"]
                self.assigned_instance_ids = set(self.instance_id_ordering)
                self.current_phase_and_page = (UserPhase.ANNOTATION, "annotation")
            def get_current_instance(self):
                return StubItem("item_001")
            def get_current_instance_index(self):
                return self.current_instance_index
            def get_assigned_instance_ids(self):
                return set(self.assigned_instance_ids)
            def get_annotated_instance_ids(self):
                return set()
            def assign_instance_at_index(self, item, index):
                if item.get_id() in self.assigned_instance_ids:
                    return False
                self.instance_id_ordering.insert(index, item.get_id())
                self.assigned_instance_ids.add(item.get_id())
                if self.current_instance_index >= index:
                    self.current_instance_index += 1
                return True
            def generate_id_order_mapping(self, ordering):
                return {iid: idx for idx, iid in enumerate(ordering)}

        stub_ism = StubISM()
        user_state = StubUserState()

        # Patch the managers where they LIVE, not where routes imported them.
        # The injector moved to server_utils.quality_control_injection so
        # /pocket/api/batch could call it (a blueprint cannot import routes at
        # request time -- the @app.route decorators re-run and Flask refuses).
        # Patching potato.routes measured the import site rather than the
        # behaviour, so it went green while the shared function ran unpatched.
        monkeypatch.setattr("potato.quality_control.get_quality_control_manager", lambda: qc_manager)
        monkeypatch.setattr("potato.item_state_management.get_item_state_manager", lambda: stub_ism)
        monkeypatch.setattr(routes, "config", config, raising=False)
        monkeypatch.setattr("potato.flask_server.get_displayed_text", lambda text: f"rendered::{text}")

        _inject_quality_control_item_if_needed("user1", user_state)

        assert "attn_live_001" in user_state.instance_id_ordering
        assert user_state.instance_id_ordering[1] == "attn_live_001"
        assert "attn_live_001" in user_state.assigned_instance_ids
        assert "attn_live_001" in stub_ism.items
        assert stub_ism.get_item("attn_live_001").get_data()["displayed_text"] == "rendered::Select positive"


def test_render_page_with_injected_qc_item_without_displayed_text(monkeypatch):
    """QC items injected at runtime should render even if they only contain raw text."""
    from flask import Flask
    import potato.flask_server as fs
    from potato.phase import UserPhase
    from potato.server_utils.html_sanitizer import register_jinja_filters

    template_folder = Path(__file__).resolve().parents[2] / "potato" / "templates"
    app = Flask(__name__, template_folder=str(template_folder))
    app.secret_key = "test-secret"
    register_jinja_filters(app)

    class StubItem:
        def get_id(self):
            return "attn_runtime_001"
        def get_data(self):
            return {
                "id": "attn_runtime_001",
                "text": "Select positive for this check.",
                "expected_answer": {"sentiment": "positive"},
            }
        def get_text(self):
            return "Select positive for this check."
        def get_displayed_text(self):
            return "Select positive for this check."

    class StubUserState:
        instance_id_ordering = ["attn_runtime_001"]
        def prelabels_resolved(self, instance_id):
            return False
        def get_current_phase_and_page(self):
            return (UserPhase.ANNOTATION, "Sentiment Analysis with Quality Control")
        def get_current_instance(self):
            return StubItem()
        def get_current_instance_index(self):
            return 0
        def get_annotation_count(self):
            return 0
        def get_annotated_instance_ids(self):
            return set()
        def get_max_assignments(self):
            return 1
        def has_annotated(self, instance_id):
            return False
        def generate_user_statistics(self):
            return {}

    class StubUSM:
        def get_user_state(self, username):
            return StubUserState()
        def get_phase_html_fname(self, phase, page):
            return "base_template_v2.html"
        def can_user_go_back(self, username):
            return True

    class StubISM:
        def get_total_assignable_items_for_user(self, user_state):
            return 1

        def get_progress_pending_ids_for_user(self, user_state):
            return ["i1"]

    monkeypatch.setattr(fs, "app", app, raising=False)
    monkeypatch.setattr(fs, "config", {
        "annotation_task_name": "Sentiment Analysis with Quality Control",
        "annotation_schemes": [{
            "name": "sentiment",
            "annotation_type": "radio",
            "description": "What is the overall sentiment of this text?",
            "labels": [{"name": "positive"}, {"name": "negative"}, {"name": "neutral"}],
        }],
        "item_properties": {"text_key": "text", "kwargs": []},
        "site_file": "base_template_v2.html",
        "ui": {},
        "customjs": False,
        "debug": False,
        "alert_time_each_instance": 10000000,
    }, raising=False)
    monkeypatch.setattr(fs, "get_user_state_manager", lambda: StubUSM())
    monkeypatch.setattr(fs, "get_item_state_manager", lambda: StubISM())
    monkeypatch.setattr(fs, "get_quality_control_manager", lambda: None)
    monkeypatch.setattr(fs, "get_annotations_for_user_on", lambda username, instance_id: None)
    monkeypatch.setattr(fs, "get_span_annotations_for_user_on", lambda username, instance_id: [])
    monkeypatch.setattr(fs, "get_label_suggestions", lambda item, config, prefill: set())
    monkeypatch.setattr(fs, "_is_user_adjudicator", lambda username: False)

    with app.test_request_context("/annotate"):
        rendered = fs.render_page_with_annotations("user1")

    assert "Select positive for this check." in rendered


def test_attention_check_injection_reuses_existing_global_item_without_duplicate(monkeypatch):
    """Existing QC items in the global item manager should be reused, not re-added."""
    from potato.routes import _inject_quality_control_item_if_needed
    from potato.quality_control import QualityControlManager
    from potato.phase import UserPhase
    import potato.routes as routes

    config = {
        "item_properties": {"text_key": "text"},
        "attention_checks": {
            "enabled": True,
            "items_file": "attention.json",
            "frequency": 2,
        }
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        attn_file = os.path.join(tmpdir, "attention.json")
        with open(attn_file, "w", encoding="utf-8") as f:
            json.dump([
                {"id": "attn_live_002", "text": "Select neutral", "expected_answer": {"sentiment": "neutral"}}
            ], f)

        qc_manager = QualityControlManager(config, tmpdir)
        qc_manager.user_items_since_attention["user1"] = 2

        class StubItem:
            def __init__(self, item_id, data=None):
                self._item_id = item_id
                self._data = data or {"id": item_id, "text": item_id}
            def get_id(self):
                return self._item_id
            def get_data(self):
                return self._data

        class StubISM:
            def __init__(self):
                self.items = {
                    "attn_live_002": StubItem("attn_live_002", {"id": "attn_live_002", "text": "Select neutral"})
                }
                self.add_calls = 0
            def add_item(self, item_id, item_data):
                self.add_calls += 1
                raise AssertionError("add_item should not be called for an existing global QC item")
            def has_item(self, item_id):
                return item_id in self.items
            def get_item(self, item_id):
                return self.items[item_id]

        class StubUserState:
            def __init__(self):
                self.current_instance_index = 0
                self.instance_id_ordering = ["item_001", "item_002"]
                self.assigned_instance_ids = set(self.instance_id_ordering)
                self.current_phase_and_page = (UserPhase.ANNOTATION, "annotation")
            def get_current_instance(self):
                return StubItem("item_001")
            def get_current_instance_index(self):
                return self.current_instance_index
            def get_assigned_instance_ids(self):
                return set(self.assigned_instance_ids)
            def get_annotated_instance_ids(self):
                return set()
            def assign_instance_at_index(self, item, index):
                if item.get_id() in self.assigned_instance_ids:
                    return False
                self.instance_id_ordering.insert(index, item.get_id())
                self.assigned_instance_ids.add(item.get_id())
                if self.current_instance_index >= index:
                    self.current_instance_index += 1
                return True
            def generate_id_order_mapping(self, ordering):
                return {iid: idx for idx, iid in enumerate(ordering)}

        stub_ism = StubISM()
        user_state = StubUserState()

        # Patch the managers where they LIVE, not where routes imported them.
        # The injector moved to server_utils.quality_control_injection so
        # /pocket/api/batch could call it (a blueprint cannot import routes at
        # request time -- the @app.route decorators re-run and Flask refuses).
        # Patching potato.routes measured the import site rather than the
        # behaviour, so it went green while the shared function ran unpatched.
        monkeypatch.setattr("potato.quality_control.get_quality_control_manager", lambda: qc_manager)
        monkeypatch.setattr("potato.item_state_management.get_item_state_manager", lambda: stub_ism)
        monkeypatch.setattr(routes, "config", config, raising=False)
        monkeypatch.setattr("potato.flask_server.get_displayed_text", lambda text: f"rendered::{text}")

        _inject_quality_control_item_if_needed("user1", user_state)

        assert stub_ism.add_calls == 0
        assert "attn_live_002" in user_state.instance_id_ordering
        assert user_state.instance_id_ordering[1] == "attn_live_002"
        assert "attn_live_002" in user_state.assigned_instance_ids
        assert stub_ism.get_item("attn_live_002").get_data()["displayed_text"] == "rendered::Select neutral"


def test_attention_check_is_not_reinjected_for_same_user(monkeypatch):
    """A QC item already seen by a user must not be injected again later."""
    from potato.routes import _inject_quality_control_item_if_needed
    from potato.quality_control import QualityControlManager
    from potato.phase import UserPhase
    import potato.routes as routes

    config = {
        "item_properties": {"text_key": "text"},
        "attention_checks": {
            "enabled": True,
            "items_file": "attention.json",
            "frequency": 2,
        }
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        attn_file = os.path.join(tmpdir, "attention.json")
        with open(attn_file, "w", encoding="utf-8") as f:
            json.dump([
                {"id": "attn_seen_001", "text": "Select negative", "expected_answer": {"sentiment": "negative"}}
            ], f)

        qc_manager = QualityControlManager(config, tmpdir)
        qc_manager.user_items_since_attention["user1"] = 2

        class StubItem:
            def __init__(self, item_id):
                self._item_id = item_id
            def get_id(self):
                return self._item_id

        class StubISM:
            def __init__(self):
                self.items = {}
                self.add_calls = 0
            def add_item(self, item_id, item_data):
                self.add_calls += 1
                self.items[item_id] = item_data
            def has_item(self, item_id):
                return item_id in self.items
            def get_item(self, item_id):
                return self.items[item_id]

        class StubUserState:
            def __init__(self):
                self.current_instance_index = 0
                self.instance_id_ordering = ["item_009", "item_010"]
                self.assigned_instance_ids = {"item_009", "item_010", "attn_seen_001"}
                self.current_phase_and_page = (UserPhase.ANNOTATION, "annotation")
            def get_current_instance(self):
                return StubItem("item_009")
            def get_current_instance_index(self):
                return self.current_instance_index
            def get_assigned_instance_ids(self):
                return set(self.assigned_instance_ids)
            def assign_instance_at_index(self, item, index):
                if item.get_id() in self.assigned_instance_ids:
                    return False
                self.instance_id_ordering.insert(index, item.get_id())
                self.assigned_instance_ids.add(item.get_id())
                if self.current_instance_index >= index:
                    self.current_instance_index += 1
                return True
            def generate_id_order_mapping(self, ordering):
                return {iid: idx for idx, iid in enumerate(ordering)}
            def get_annotated_instance_ids(self):
                return {"attn_seen_001"}

        stub_ism = StubISM()
        user_state = StubUserState()

        # Patch the managers where they LIVE, not where routes imported them.
        # The injector moved to server_utils.quality_control_injection so
        # /pocket/api/batch could call it (a blueprint cannot import routes at
        # request time -- the @app.route decorators re-run and Flask refuses).
        # Patching potato.routes measured the import site rather than the
        # behaviour, so it went green while the shared function ran unpatched.
        monkeypatch.setattr("potato.quality_control.get_quality_control_manager", lambda: qc_manager)
        monkeypatch.setattr("potato.item_state_management.get_item_state_manager", lambda: stub_ism)
        monkeypatch.setattr(routes, "config", config, raising=False)
        monkeypatch.setattr("potato.flask_server.get_displayed_text", lambda text: f"rendered::{text}")

        before = list(user_state.instance_id_ordering)
        _inject_quality_control_item_if_needed("user1", user_state)

        assert user_state.instance_id_ordering == before
        assert stub_ism.add_calls == 0


def test_gold_standard_uses_separate_counter_from_attention(tmp_path):
    """Gold injection must still become due even when attention checks reset their own counter."""
    config = {
        "attention_checks": {
            "enabled": True,
            "items_file": "attention.json",
            "frequency": 3,
        },
        "gold_standards": {
            "enabled": True,
            "items_file": "gold.json",
            "mode": "mixed",
            "frequency": 5,
        },
    }

    attention_items = [
        {"id": "attn_001", "text": "Select positive", "expected_answer": {"sentiment": "positive"}}
    ]
    gold_items = [
        {"id": "gold_001", "text": "Gold item", "gold_label": {"sentiment": "neutral"}}
    ]

    (tmp_path / "attention.json").write_text(json.dumps(attention_items), encoding="utf-8")
    (tmp_path / "gold.json").write_text(json.dumps(gold_items), encoding="utf-8")

    manager = QualityControlManager(config, str(tmp_path))

    for _ in range(3):
        manager.record_regular_item("user1")
    assert manager.should_inject_attention_check("user1") is True
    manager.get_attention_check_item("user1")
    assert manager.user_items_since_attention["user1"] == 0
    assert manager.user_items_since_gold["user1"] == 3

    for _ in range(2):
        manager.record_regular_item("user1")

    assert manager.should_inject_gold_standard("user1") is True
    gold_item = manager.get_gold_standard_item("user1")
    assert gold_item is not None
    assert gold_item["id"] == "gold_001"
    assert manager.user_items_since_gold["user1"] == 0



def _qc_study(tmp_path, **overrides):
    """A one-item-each QC config rooted at tmp_path, results written alongside."""
    config = {
        "output_annotation_dir": str(tmp_path / "annotation_output"),
        "attention_checks": {
            "enabled": True,
            "items_file": "attention.json",
            "frequency": 3,
            "failure_handling": {"warn_threshold": 1, "block_threshold": 1},
        },
        "gold_standards": {
            "enabled": True,
            "items_file": "gold.json",
            "frequency": 5,
        },
    }
    for key, value in overrides.items():
        config[key] = value

    (tmp_path / "attention.json").write_text(json.dumps([
        {"id": "attn_001", "text": "Select positive",
         "expected_answer": {"sentiment": "positive"}},
    ]), encoding="utf-8")
    (tmp_path / "gold.json").write_text(json.dumps([
        {"id": "gold_001", "text": "Gold item",
         "gold_label": {"sentiment": "neutral"}},
    ]), encoding="utf-8")
    return config


class TestResultPersistence:
    """Results must outlive the process that recorded them.

    They used to live only in ``QualityControlManager`` memory, so a restart
    for a deploy, a crash or a config change returned the admin API to a clean
    zero with ``enabled: true`` — indistinguishable from "nobody has failed a
    check" — and unblocked everyone who had been blocked.
    """

    def test_results_survive_a_restart(self, tmp_path):
        config = _qc_study(tmp_path)

        first = QualityControlManager(config, str(tmp_path))
        first.validate_attention_response("alice", "attn_001", {"sentiment": "negative"})
        first.validate_gold_response("alice", "gold_001", {"sentiment": "neutral"})

        # A second manager over the same output dir is what a restart produces.
        second = QualityControlManager(config, str(tmp_path))

        metrics = second.get_quality_metrics()
        assert metrics["attention_checks"]["total_checks"] == 1
        assert metrics["attention_checks"]["total_failed"] == 1
        assert metrics["gold_standards"]["total_evaluations"] == 1
        assert metrics["gold_standards"]["total_correct"] == 1
        assert metrics["gold_standards"]["by_user"]["alice"]["accuracy"] == 1.0

    def test_a_block_survives_a_restart(self, tmp_path):
        config = _qc_study(tmp_path)

        first = QualityControlManager(config, str(tmp_path))
        first.validate_attention_response("alice", "attn_001", {"sentiment": "negative"})
        assert first.is_user_blocked("alice") is True

        assert QualityControlManager(config, str(tmp_path)).is_user_blocked("alice") is True

    def test_injection_cadence_survives_a_restart(self, tmp_path):
        config = _qc_study(tmp_path)

        first = QualityControlManager(config, str(tmp_path))
        for _ in range(3):
            first.record_regular_item("alice")
        assert first.should_inject_attention_check("alice") is True

        assert QualityControlManager(config, str(tmp_path)).should_inject_attention_check("alice") is True

    def test_no_output_dir_is_not_an_error(self, tmp_path):
        """A config with nowhere to write still records in memory."""
        config = _qc_study(tmp_path)
        del config["output_annotation_dir"]

        manager = QualityControlManager(config, str(tmp_path))
        manager.validate_gold_response("alice", "gold_001", {"sentiment": "neutral"})
        assert manager.get_gold_accuracy("alice")["total"] == 1

    def test_malformed_results_file_does_not_block_startup(self, tmp_path):
        config = _qc_study(tmp_path)
        results_dir = tmp_path / "annotation_output"
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / "quality_control_results.json").write_text("{not json", encoding="utf-8")

        manager = QualityControlManager(config, str(tmp_path))
        assert manager.get_quality_metrics()["attention_checks"]["total_checks"] == 0


class TestMinResponseTime:
    """``min_response_time`` was unreachable and, if reached, decided nothing.

    The server derived the response time from ``client_timestamp``, which
    ``annotation.js`` never sent on this path, so the branch never ran; and the
    branch only logged, while the key is documented as failing the check.
    """

    def test_a_fast_response_fails_the_check(self, tmp_path):
        config = _qc_study(tmp_path)
        config["attention_checks"]["min_response_time"] = 8.0
        manager = QualityControlManager(config, str(tmp_path))

        result = manager.validate_attention_response(
            "alice", "attn_001", {"sentiment": "positive"}, response_time_seconds=1.5
        )

        assert result["passed"] is False
        assert manager.attention_results["alice"][0].too_fast is True

    def test_a_considered_response_still_passes(self, tmp_path):
        config = _qc_study(tmp_path)
        config["attention_checks"]["min_response_time"] = 8.0
        manager = QualityControlManager(config, str(tmp_path))

        result = manager.validate_attention_response(
            "alice", "attn_001", {"sentiment": "positive"}, response_time_seconds=12.0
        )

        assert result["passed"] is True
        assert manager.attention_results["alice"][0].too_fast is False

    def test_no_timing_leaves_the_verdict_to_the_content(self, tmp_path):
        config = _qc_study(tmp_path)
        config["attention_checks"]["min_response_time"] = 8.0
        manager = QualityControlManager(config, str(tmp_path))

        result = manager.validate_attention_response(
            "alice", "attn_001", {"sentiment": "positive"}, response_time_seconds=None
        )

        assert result["passed"] is True


class TestNewlyBlocked:
    """Every graded check after the block also returned blocked, and each
    would send another quality.attention_check_failed (website item 37)."""

    def test_only_the_crossing_check_is_a_new_block(self, tmp_path):
        items = [{"id": f"attn_{i}", "text": "x", "expected_answer": {"s": "a"}}
                 for i in range(1, 4)]
        (tmp_path / "attention.json").write_text(json.dumps(items))
        manager = QualityControlManager({"attention_checks": {
            "enabled": True, "items_file": "attention.json", "frequency": 5,
            "failure_handling": {"warn_threshold": 1, "block_threshold": 2}}}, str(tmp_path))
        manager.validate_attention_response("w", "attn_1", {"s": "b"})
        crossing = manager.validate_attention_response("w", "attn_2", {"s": "b"})
        assert crossing["blocked"] and crossing["newly_blocked"] is True
        after = manager.validate_attention_response("w", "attn_3", {"s": "b"})
        assert after["blocked"] and after["newly_blocked"] is False
