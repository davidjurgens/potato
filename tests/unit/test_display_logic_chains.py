"""A question gated on a hidden question is hidden too, however long the chain.

`compute_hidden_schemas` evaluated every rule once against all stored
answers, so a hidden question's answer still counted. In the ACS module,
`acs_available` is gated on `acs_looking`, which is gated on the layoff
questions: once a participant's later answer hid `acs_looking`, its stored
"yes" kept `acs_available` visible and required, and the drop of hidden
answers removed `acs_looking` but kept `acs_available`, so the export carried
an answer to a question the participant should never have seen.
"""

from potato.server_utils.display_logic import compute_hidden_schemas
from potato.survey_instruments import get_instrument_questions


def gate(on, value):
    return {"show_when": [{"schema": on, "operator": "equals", "value": value}]}


CHAIN = [
    {"name": "a"},
    {"name": "b", "display_logic": gate("a", "yes")},
    {"name": "c", "display_logic": gate("b", "yes")},
    {"name": "d", "display_logic": gate("c", "yes")},
]


def test_hiding_a_question_hides_what_depends_on_it():
    answers = {"a": "no", "b": "yes", "c": "yes", "d": "yes"}
    assert compute_hidden_schemas(CHAIN, answers) == {"b", "c", "d"}


def test_a_visible_chain_stays_visible():
    answers = {"a": "yes", "b": "yes", "c": "yes"}
    assert compute_hidden_schemas(CHAIN, answers) == set()


def test_a_break_in_the_middle_hides_only_below_it():
    answers = {"a": "yes", "b": "no", "c": "yes", "d": "yes"}
    assert compute_hidden_schemas(CHAIN, answers) == {"c", "d"}


def test_rules_listed_out_of_order_still_settle():
    answers = {"a": "no", "b": "yes", "c": "yes", "d": "yes"}
    assert compute_hidden_schemas(list(reversed(CHAIN)), answers) == {"b", "c", "d"}


def test_the_acs_labour_chain():
    """The reported case: laid off, not recalled, looking and available; then
    the answer changes to not laid off but temporarily absent. acs_looking's
    gate is no longer met, and acs_available, gated on acs_looking's "yes",
    must go with it."""
    questions = get_instrument_questions("acs-demographics")
    answers = {"acs_work_status": "no", "acs_work_any": "no", "acs_layoff": "no",
               "acs_temp_absent": "yes", "acs_recall": "no", "acs_looking": "yes",
               "acs_available": "yes_could_have_gone_to_work"}
    hidden = compute_hidden_schemas(questions, answers)
    assert "acs_looking" in hidden
    assert "acs_available" in hidden
