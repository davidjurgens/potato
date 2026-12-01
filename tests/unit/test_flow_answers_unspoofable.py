"""A participant's stored answers cannot rewrite who they are or their arm.

The browser posts whatever keys it is sent to /updateinstance, so a phase
page answer named `participant.kind` or `condition.<factor>` arrives at the
server like any other. Only a question the config declares may carry those
names; the participant's kind always comes from the study's own record.
"""

from types import SimpleNamespace
from unittest import mock

from potato.server_utils import phase_flow


def _state(answers):
    pages = {"screener": [[{"schema": k, "name": v}, v] for k, v in answers.items()]}
    return SimpleNamespace(user_id="p1", phase_to_page_to_label_to_value={"prestudy": pages})


def _collect(config, answers, conditions=None):
    with mock.patch.object(phase_flow, "conditions_for", return_value=conditions or {}), \
            mock.patch.object(phase_flow, "flow_record", return_value={}), \
            mock.patch("potato.annotator_origin.origin_of", return_value={"kind": "human"}):
        return phase_flow.collect_flow_answers(config, _state(answers))


def test_a_person_cannot_answer_their_way_to_machine_pages():
    flat = _collect({}, {"participant.kind": "llm", "age": "30"})
    assert flat["participant.kind"] == "human"
    assert flat["age"] == "30"


def test_a_person_cannot_move_their_own_condition():
    flat = _collect({}, {"condition.arm": "treatment"}, conditions={"arm": "control"})
    assert flat["condition.arm"] == "control"


def test_a_declared_question_of_that_name_still_answers():
    config = {"annotation_schemes": [{"name": "condition.arm", "annotation_type": "radio"}]}
    flat = _collect(config, {"condition.arm": "treatment"}, conditions={"arm": "control"})
    assert flat["condition.arm"] == "treatment"
