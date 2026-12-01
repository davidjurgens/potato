"""Regressions for the audit-17 findings."""


# --------------------------------------------------------------- finding 1 --
# MCP-written annotations never reached the item-side accounting, so agreement
# and progress reported nothing on a fully annotated study.

# MCP writes reach the item side: since 2.15 an agent writes only as a declared
# machine annotator, through the browser's own /updateinstance path, and
# tests/server/test_mcp_agent_annotator.py asserts the annotator lands on the
# item (test_the_loop_records_work_as_the_machine) and that a second submit
# replaces the answer rather than adding an annotator
# (test_resubmitting_replaces_the_answer).


# --------------------------------------------------------------- finding 2 --
# show_turn_numbers was documented, implemented on both sides, and inert --
# because it only took effect nested under `display_options`.

class TestDisplayOptionsAcceptTheFlatForm:
    TURNS = [{"speaker": "Customer", "text": "I want a refund."},
             {"speaker": "Agent", "text": "Let me check."}]

    def _render(self, field_config):
        from potato.server_utils.displays.dialogue_display import DialogueDisplay
        return DialogueDisplay().render(field_config, self.TURNS)

    def test_an_option_written_at_the_field_level_takes_effect(self):
        """`describe_display_type` lists these as the type's optional fields.

        Writing one there did nothing, silently.
        """
        html = self._render({"key": "turns", "type": "dialogue",
                             "show_turn_numbers": True})
        assert html.count("turn-number") == 2

    def test_the_nested_form_still_works(self):
        html = self._render({"key": "turns", "type": "dialogue",
                             "display_options": {"show_turn_numbers": True}})
        assert html.count("turn-number") == 2

    def test_display_options_wins_when_both_are_given(self):
        html = self._render({"key": "turns", "type": "dialogue",
                             "show_turn_numbers": True,
                             "display_options": {"show_turn_numbers": False}})
        assert html.count("turn-number") == 0

    def test_the_default_is_unchanged(self):
        assert self._render({"key": "turns", "type": "dialogue"}).count(
            "turn-number") == 0

    def test_a_structural_key_is_never_read_as_an_option(self):
        """`key`, `type`, `span_target` belong to the field, not the display."""
        from potato.server_utils.displays.base import BaseDisplay
        for name in ("key", "type", "span_target", "display_options"):
            assert name in BaseDisplay.STRUCTURAL_FIELD_KEYS

    def test_an_undeclared_top_level_key_is_still_ignored(self):
        from potato.server_utils.displays.dialogue_display import DialogueDisplay
        options = DialogueDisplay().get_display_options(
            {"key": "turns", "type": "dialogue", "not_an_option": "x"})
        assert "not_an_option" not in options

    def test_the_server_anchor_grows_the_numbers_with_the_dom(self):
        """If numbers reach the DOM the anchor must grow them in step.

        Otherwise every dialogue span offset shifts by the width of the
        numbering, silently.
        """
        from potato.server_utils.displays.base import reconstruct_dialogue_dom_text

        plain = reconstruct_dialogue_dom_text(self.TURNS)
        numbered = reconstruct_dialogue_dom_text(self.TURNS, show_turn_numbers=True)
        assert plain.startswith("Customer: ")
        assert numbered.startswith("[1] Customer: ")
        assert len(numbered) > len(plain)
