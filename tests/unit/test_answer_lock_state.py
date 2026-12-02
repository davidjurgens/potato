"""lock_after_answer: locks survive a save and reload of the user state, and
the refusal compares what a save would store with what is stored."""

import json

from potato.item_state_management import Label
from potato.server_utils import answer_lock
from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.registry import schema_registry
from potato.phase import UserPhase
from potato.user_state_management import InMemoryUserState

import pytest


def _state():
    user = InMemoryUserState("annotator")
    user.current_phase_and_page = (UserPhase.ANNOTATION, None)
    user.add_label_annotation("i1", Label("overall", "A"), "A")
    return user


def test_locks_round_trip_through_to_json():
    user = _state()
    answer_lock.lock_scheme(user, "i1", "overall")
    restored = InMemoryUserState.from_json_dict(json.loads(json.dumps(user.to_json())))
    assert restored.get_answer_locks("i1") == ["overall"]
    assert restored.get_answer_locks("i2") == []


def test_locking_twice_records_one_lock():
    user = _state()
    answer_lock.lock_scheme(user, "i1", "overall")
    assert answer_lock.lock_scheme(user, "i1", "overall") == ["overall"]


@pytest.mark.parametrize("incoming, complete, refused", [
    ({"overall": {"A": "A"}}, True, False),
    ({"overall": {"B": "B"}}, True, True),
    ({"overall": {"A": "A", "B": "B"}}, True, True),
    ({"overall": {}}, True, True),
    ({"notes": {"text_box": "x"}}, True, False),
    ({"overall": {"A": "A"}}, False, False),
    ({"overall": {"B": "B"}}, False, True),
])
def test_refusal(incoming, complete, refused):
    user = _state()
    answer_lock.lock_scheme(user, "i1", "overall")
    message = answer_lock.refusal(user, "i1", incoming, complete_set=complete)
    assert bool(message) is refused


def test_nothing_is_refused_before_a_lock():
    assert answer_lock.refusal(_state(), "i1", {"overall": {"B": "B"}}) is None


def test_the_validator_wants_a_boolean():
    scheme = {"annotation_type": "radio", "name": "overall", "description": "d",
              "labels": ["A", "B"], "lock_after_answer": "yes"}
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")
    scheme["lock_after_answer"] = True
    validate_single_annotation_scheme(scheme, "annotation_schemes[0]")


def test_the_scheme_renders_inside_a_lock_container():
    html, _ = schema_registry.generate({"annotation_type": "radio", "name": "ov\"er", "description": "d",
                                        "labels": ["A", "B"], "lock_after_answer": True})
    assert html.startswith('<div class="answer-lock-container" data-lock-schema="ov&quot;er">')
    assert 'class="answer-lock-btn" disabled' in html


@pytest.mark.parametrize("atype", ["span", "coreference", "event_annotation"])
def test_lock_is_refused_on_span_types(atype):
    scheme = {"annotation_type": atype, "name": "s", "description": "d", "labels": ["x"],
              "lock_after_answer": True}
    with pytest.raises(ConfigValidationError, match="not supported"):
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")


def test_lock_is_refused_with_collaborative_sessions():
    from potato.server_utils.config_module import _validate_answer_locks_without_collab
    config = {"collab": {"enabled": True}, "annotation_schemes": [
        {"annotation_type": "radio", "name": "o", "labels": ["A"], "lock_after_answer": True}]}
    with pytest.raises(ConfigValidationError, match="collab"):
        _validate_answer_locks_without_collab(config)
    _validate_answer_locks_without_collab(dict(config, collab={"enabled": False}))


def test_a_one_input_clear_is_a_change():
    user = _state()
    answer_lock.lock_scheme(user, "i1", "overall")
    assert answer_lock.refusal(user, "i1", {"overall": {"A": ""}}, complete_set=False)
    assert answer_lock.refusal(user, "i1", {"overall": {"B": ""}}, complete_set=False) is None
