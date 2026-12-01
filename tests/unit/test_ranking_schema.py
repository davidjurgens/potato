"""
Unit tests for ranking annotation schema.

Tests the ranking schema generator functionality including:
- HTML generation
- Ranking item elements
- Hidden input for storing order
- data-modified attribute
- Initial order as comma-separated labels
- Config validation
- Registry integration
"""

import pytest
import sys
import os

# Add the potato directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from potato.server_utils.schemas.ranking import generate_ranking_layout


class TestRankingSchema:
    """Tests for ranking schema generation."""

    def test_basic_generation(self):
        """Test basic schema generation with minimal config."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, keybindings = generate_ranking_layout(scheme)

        assert html is not None
        assert isinstance(html, str)
        assert "test_rank" in html
        assert "Test" in html
        assert 'data-annotation-type="ranking"' in html

    def test_three_ranking_items(self):
        """Test that three labels produce three ranking-item divs."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert html.count('class="ranking-item"') == 3

    def test_ranking_order_input(self):
        """Test that a ranking-order-input hidden input is present."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert "ranking-order-input" in html

    def test_not_marked_modified_until_the_annotator_reorders(self):
        """The hidden input must not arrive claiming to hold an answer.

        It used to render with `data-modified="true"` and the config order
        already in it, which is what `syncAnnotationsFromDOM` reads: an
        untouched ranking was stored for every item merely opened, and on a
        return visit the same mechanism overwrote the annotator's real order
        with the config order.
        """
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert 'data-modified="true"' not in html

    def test_hidden_input_present(self):
        """Test that a hidden input element is present for storing order."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert 'type="hidden"' in html

    def test_the_config_order_is_a_placeholder_not_a_value(self):
        """The comma-joined label list is still rendered, on its own attribute.

        `clearAllFormInputs()` reads `data-placeholder-order` to put the rows
        back between instances. Keeping it in `value` is what made the config
        order look like an answer.
        """
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert 'data-placeholder-order="A,B,C"' in html
        assert 'value=""' in html

    def test_all_labels_present(self):
        """Test that all label names appear in the HTML."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["Alpha", "Beta", "Gamma"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert "Alpha" in html
        assert "Beta" in html
        assert "Gamma" in html

    def test_labels_required(self):
        """Test that missing labels produces an error."""
        scheme = {
            "name": "test_rank_no_labels",
            "description": "Test",
            "annotation_type": "ranking",
        }

        html, _ = generate_ranking_layout(scheme)

        assert "annotation-error" in html

    def test_no_keybindings(self):
        """Test that ranking returns no keybindings."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        _, keybindings = generate_ranking_layout(scheme)

        assert keybindings == []

    def test_annotation_input_class(self):
        """Test that the hidden input carries annotation-input class."""
        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B"],
        }

        html, _ = generate_ranking_layout(scheme)

        assert "annotation-input" in html

    def test_dict_label_format(self):
        """Test that labels can be provided as dicts with a 'name' key."""
        scheme = {
            "name": "test_rank_dict",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": [{"name": "Item1"}, {"name": "Item2"}],
        }

        html, _ = generate_ranking_layout(scheme)

        assert "Item1" in html
        assert "Item2" in html


class TestRankingSchemaValidation:
    """Tests for ranking schema validation."""

    def test_missing_name_error(self):
        """Test error when name is missing."""
        scheme = {
            "description": "Missing name",
            "annotation_type": "ranking",
            "labels": ["A", "B"],
        }

        html, keybindings = generate_ranking_layout(scheme)
        assert "annotation-error" in html

    def test_missing_description_error(self):
        """Test error when description is missing."""
        scheme = {
            "name": "no_description",
            "annotation_type": "ranking",
            "labels": ["A", "B"],
        }

        html, keybindings = generate_ranking_layout(scheme)
        assert "annotation-error" in html


class TestRankingSchemaRegistry:
    """Tests for schema registry integration."""

    def test_registered(self):
        """Test that ranking is registered in schema registry."""
        from potato.server_utils.schemas.registry import schema_registry

        assert schema_registry.is_registered("ranking")

    def test_in_supported_types(self):
        """Test that ranking is in the supported types list."""
        from potato.server_utils.schemas.registry import schema_registry

        assert "ranking" in schema_registry.get_supported_types()

    def test_generate_via_registry(self):
        """Test generation through registry."""
        from potato.server_utils.schemas.registry import schema_registry

        scheme = {
            "name": "test_rank",
            "description": "Test",
            "annotation_type": "ranking",
            "labels": ["A", "B", "C"],
        }

        html, kb = schema_registry.generate(scheme)

        assert html is not None
        assert len(html) > 0


class TestRankingConfigModuleValidation:
    """Tests for config module validation integration."""

    def test_type_in_valid_types(self):
        """Test that ranking is accepted by config module validation."""
        from potato.server_utils.config_module import validate_single_annotation_scheme

        scheme = {
            "annotation_type": "ranking",
            "name": "test",
            "description": "Test",
            "labels": ["A", "B"],
        }

        # Should not raise
        validate_single_annotation_scheme(scheme, "test_scheme")

    def test_invalid_type_rejected(self):
        """Test that invalid types are still rejected."""
        from potato.server_utils.config_module import (
            validate_single_annotation_scheme,
            ConfigValidationError,
        )

        scheme = {
            "annotation_type": "nonexistent_type",
            "name": "test",
            "description": "Test",
        }

        with pytest.raises(ConfigValidationError):
            validate_single_annotation_scheme(scheme, "test_scheme")


# ---------------------------------------------------------------------------
# top_k and allow_ties
# ---------------------------------------------------------------------------

LABELS = ["A", "B", "C", "D", "E", "F", "G"]
TOP3 = {"annotation_type": "ranking", "name": "pick", "description": "Pick",
        "labels": LABELS, "top_k": 3}


class TestTopKAndTiesConfig:

    @pytest.mark.parametrize("extra, message", [
        ({"top_k": 0}, "between 1 and the number of labels"),
        ({"top_k": 8}, r"between 1 and the number of labels \(7\)"),
        ({"top_k": "3"}, "whole number"),
        ({"top_k": True}, "whole number"),
        ({"top_k": 2.5}, "whole number"),
        ({"allow_ties": "yes"}, "allow_ties must be true or false"),
    ])
    def test_bad_settings_are_refused(self, extra, message):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_single_annotation_scheme)
        with pytest.raises(ConfigValidationError, match=message):
            validate_single_annotation_scheme({**TOP3, **extra}, "annotation_schemes[0]")

    def test_a_label_with_an_equals_sign_cannot_be_tied(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_single_annotation_scheme)
        scheme = {**TOP3, "labels": ["x=y", "z", "w"], "top_k": 2, "allow_ties": True}
        with pytest.raises(ConfigValidationError, match="'x=y'"):
            validate_single_annotation_scheme(scheme, "annotation_schemes[0]")
        # Without ties the label is fine.
        validate_single_annotation_scheme({**scheme, "allow_ties": False}, "annotation_schemes[0]")

    @pytest.mark.parametrize("top_k", [1, 3, 7])
    def test_good_settings_pass(self, top_k):
        from potato.server_utils.config_module import validate_single_annotation_scheme
        validate_single_annotation_scheme({**TOP3, "top_k": top_k, "allow_ties": True},
                                          "annotation_schemes[0]")

    def test_both_keys_are_declared(self):
        from potato.server_utils.schemas.registry import schema_registry
        fields = schema_registry.get("ranking").optional_fields
        assert "top_k" in fields and "allow_ties" in fields


class TestTopKMarkup:

    def test_every_row_starts_in_the_not_ranked_pool(self):
        import re
        html, _ = generate_ranking_layout(dict(TOP3))
        assert 'data-top-k="3"' in html
        top = html[html.index('class="ranking-list"'):html.index('class="ranking-zone ranking-zone-pool"')]
        pool = html[html.index('class="ranking-pool"'):html.index('class="ranking-message"')]
        assert 'class="ranking-item"' not in top
        assert re.findall(r'data-value="([^"]+)"', pool) == LABELS
        assert "Your top 3" in html

    def test_still_opens_unanswered(self):
        html, _ = generate_ranking_layout({**TOP3, "allow_ties": True})
        hidden = html[html.index('class="annotation-input ranking-order-input"'):]
        hidden = hidden[:hidden.index(">")]
        assert 'value=""' in hidden and "data-modified" not in hidden

    def test_tie_controls_only_with_allow_ties(self):
        with_ties, _ = generate_ranking_layout({**TOP3, "allow_ties": True})
        without, _ = generate_ranking_layout(dict(TOP3))
        assert with_ties.count('class="ranking-tie"') == len(LABELS)
        assert 'data-allow-ties="true"' in with_ties
        assert 'class="ranking-tie"' not in without

    def test_a_schema_name_cannot_close_the_script(self):
        html, _ = generate_ranking_layout({**TOP3, "name": "x</script><b>"})
        script = html[html.index("<script>") + len("<script>"):]
        assert "</script><b>" not in script[:script.index("</script>")]


class TestTopKReaders:
    """What the readers make of a top-k answer ("C,A,F") and of a tie."""

    def test_iaa_places_unranked_labels_level_below_the_ranked(self):
        from potato.server_utils.iaa.dispatcher import packed_answer
        atoms = packed_answer(TOP3, {"rank_order": "C,A,F"})
        assert atoms == ["C", "A", "F", "B=D=E=G"]

    def test_iaa_leaves_full_and_empty_answers_alone(self):
        from potato.server_utils.iaa.dispatcher import packed_answer
        assert packed_answer(TOP3, {"rank_order": ""}) == []
        full = ",".join(LABELS)
        assert packed_answer(TOP3, {"rank_order": full}) == LABELS
        no_k = {k: v for k, v in TOP3.items() if k != "top_k"}
        assert packed_answer(no_k, {"rank_order": "C,A,F"}) == ["C", "A", "F"]

    def test_iaa_expansion_keeps_a_tie_in_the_top(self):
        from potato.server_utils.iaa.dispatcher import packed_answer
        assert packed_answer({**TOP3, "allow_ties": True}, {"rank_order": "C=A,F"}) == \
            ["A=C", "F", "B=D=E=G"]

    def test_agreement_on_the_top_k_counts_the_unranked_ones(self):
        """Same top 3, different order, against same top 3, same order: the
        unranked labels add agreement (both put them below), so tau is high,
        and a disjoint top 3 is negative."""
        from potato.server_utils.iaa import ranking
        from potato.server_utils.iaa.dispatcher import packed_answer
        a = packed_answer(TOP3, {"rank_order": "A,B,C"})
        b = packed_answer(TOP3, {"rank_order": "B,A,C"})
        c = packed_answer(TOP3, {"rank_order": "E,F,G"})
        assert ranking.kendall_tau(a, b) > 0.7
        assert ranking.kendall_tau(a, c) < 0
        # Read raw, the two disjoint answers shared nothing to compare.
        assert ranking.kendall_tau(["A", "B", "C"], ["E", "F", "G"]) != \
            ranking.kendall_tau(["A", "B", "C"], ["E", "F", "G"])   # NaN

    def test_training_target_is_the_expanded_order(self):
        from potato.training.base import SchemaSpec
        from potato.training.dataset import _target_for
        spec = SchemaSpec(name="pick", annotation_type="ranking", kind="ranking",
                          labels=tuple(LABELS))
        assert _target_for(spec, {"rank_order": "C,A,F"}, TOP3) == ["C", "A", "F", "B=D=E=G"]
        # top_k 1: one ranked label is still a ranking, against the rest.
        assert _target_for(spec, {"rank_order": "C"}, {**TOP3, "top_k": 1}) == \
            ["C", "A=B=D=E=F=G"]

    def test_training_scores_a_full_prediction_against_a_top_k_answer(self):
        from potato.server_utils.iaa.dispatcher import packed_answer
        from potato.training.structured_metrics import score_rankings
        gold = packed_answer(TOP3, {"rank_order": "C,A,F"})
        right = {"order": ["C", "A", "F", "B", "D", "E", "G"]}
        wrong = {"order": list(reversed(right["order"]))}
        assert score_rankings([gold], [right])["kendall_tau"] == pytest.approx(1.0)
        assert score_rankings([gold], [wrong])["kendall_tau"] == pytest.approx(-1.0)

    def test_reward_model_pairs_ranked_above_unranked_but_not_unranked_pairs(self):
        from potato.server_utils.iaa.dispatcher import packed_answer
        from potato.training.trainers.reward_model import comparisons
        gold = packed_answer({**TOP3, "top_k": 1}, {"rank_order": "C"})
        units = comparisons("ranking", {"text": "ctx", "targets": {"pick": gold}}, "pick", LABELS)
        pairs = {tuple(u["order"]) for u in units}
        assert pairs == {("C", other) for other in LABELS if other != "C"}


class TestTopKPrelabels:

    def test_exactly_top_k_is_accepted(self):
        from potato.server_utils.prelabel_values import prelabel_values
        assert prelabel_values(TOP3, {"order": ["C", "A", "F"]}) == {"rank_order": "C,A,F"}

    @pytest.mark.parametrize("order", [["C", "A", "F", "B", "D", "E", "G"],
                                       ["C", "A", "F", "B"]])
    def test_a_longer_order_is_cut_to_the_top_k(self, order):
        from potato.server_utils.prelabel_values import prelabel_values
        assert prelabel_values(TOP3, {"order": order}) == {"rank_order": "C,A,F"}

    @pytest.mark.parametrize("order", [["C", "A"], ["C", "C", "A"]])
    def test_a_short_or_repeating_order_is_refused(self, order):
        from potato.server_utils.prelabel_values import prelabel_values
        assert prelabel_values(TOP3, {"order": order}) is None

    def test_ties_only_where_the_scheme_allows_them(self):
        from potato.server_utils.prelabel_values import prelabel_values
        assert prelabel_values(TOP3, "C=A,F") is None
        assert prelabel_values({**TOP3, "allow_ties": True}, "C=A,F") == {"rank_order": "C=A,F"}

    def test_without_top_k_every_label_is_still_required(self):
        from potato.server_utils.prelabel_values import prelabel_values
        scheme = {k: v for k, v in TOP3.items() if k != "top_k"}
        assert prelabel_values(scheme, "C,A,F") is None
        assert prelabel_values(scheme, ",".join(LABELS)) == {"rank_order": ",".join(LABELS)}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
