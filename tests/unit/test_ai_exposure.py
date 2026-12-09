"""Exposure records (rule R5): what a server-side assistance feature showed,
when, in which arm, and from which model and calibration."""

import pytest

from potato.ai.exposure import exposures, log_exposure
from potato.interaction_tracking import AIUsageEvent


class State:
    def __init__(self):
        self.instance_id_to_behavioral_data = {}


def test_an_exposure_is_recorded_on_the_items_ai_usage():
    state = State()
    record = log_exposure(state, "item1", "sentiment", "second_look", "after_answer",
                          arm="second_look", model="systemone:openjev", calibration="abc123",
                          placebo=False)
    assert record == {"surface": "second_look", "timing": "after_answer", "arm": "second_look",
                      "model": "systemone:openjev", "calibration": "abc123", "placebo": False}
    assert exposures(state, "item1") == [record]
    assert exposures(state, "item1", surface="option_sets") == []


def test_the_record_survives_a_save_and_load():
    event = AIUsageEvent(request_timestamp=1.0, schema_name="s",
                         exposure={"surface": "option_sets", "timing": "before_answer"})
    assert AIUsageEvent.from_dict(event.to_dict()).exposure == event.exposure
    # Records without one serialize as before.
    assert "exposure" not in AIUsageEvent(request_timestamp=1.0, schema_name="s").to_dict()


@pytest.mark.parametrize("surface, timing", [("telepathy", "after_answer"),
                                             ("second_look", "during")])
def test_unknown_surfaces_and_timings_are_refused(surface, timing):
    with pytest.raises(ValueError):
        log_exposure(State(), "i", "s", surface, timing)
