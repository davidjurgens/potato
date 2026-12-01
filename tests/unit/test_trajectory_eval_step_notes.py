"""
``trajectory_eval`` ``step_notes``: a note box on every step.

By default (``errors``) the only free text on a step is the rationale inside
the error panel, which opens only on a step marked wrong and is cleared when
the step is re-marked correct. ``always`` adds a note box outside that panel,
stored as the step's ``note``.

The step cards are built in the browser from templates the generator embeds;
these tests read the note template out of the generated page and parse it.
The Selenium test (tests/selenium/test_trajectory_eval_step_notes_ui.py)
drives the cards themselves.
"""

import json
import re

import pytest
from bs4 import BeautifulSoup

from potato.server_utils.config_module import (ConfigValidationError,
                                               validate_single_annotation_scheme)
from potato.server_utils.schemas.registry import schema_registry
from potato.server_utils.schemas.trajectory_eval import generate_trajectory_eval_layout


def scheme(**overrides):
    base = {"annotation_type": "trajectory_eval", "name": "step_eval",
            "description": "Evaluate steps", "steps_key": "steps",
            "error_types": [{"name": "reasoning"}]}
    base.update(overrides)
    return base


def note_template(html):
    """The HTML each step card gets for its note box, with step 3 filled in."""
    match = re.search(r"var NOTE_FIELD_TEMPLATE = (\".*?\");\n", html)
    assert match, "the generator no longer embeds a note template"
    return json.loads(match.group(1)).replace("STEPIDX", "3")


class TestTheGeneratorOutput:
    @pytest.mark.parametrize("overrides", [{}, {"step_notes": "errors"},
                                           {"step_notes": None}])
    def test_no_note_box_by_default(self, overrides):
        html, _ = generate_trajectory_eval_layout(scheme(**overrides))
        assert note_template(html) == ""
        # The rationale in the error panel is still there.
        assert "traj-rationale" in html

    def test_always_gives_each_step_a_labelled_note_box(self):
        html, _ = generate_trajectory_eval_layout(scheme(step_notes="always"))
        soup = BeautifulSoup(note_template(html), "html.parser")
        box = soup.find("textarea", class_="traj-note")
        assert box is not None
        assert box["data-step"] == "3"
        label = soup.find("label")
        assert label["for"] == box["id"] == "step_eval-note-3"

    def test_the_mode_reaches_the_page_config(self):
        html, _ = generate_trajectory_eval_layout(scheme(step_notes="always"))
        config = json.loads(re.search(r"var CONFIG = (\{.*?\});\n", html).group(1))
        assert config["step_notes"] == "always"

    def test_a_schema_name_is_escaped_in_the_note_ids(self):
        html, _ = generate_trajectory_eval_layout(
            scheme(name='a"b', step_notes="always"))
        soup = BeautifulSoup(note_template(html), "html.parser")
        assert soup.find("textarea")["id"] == 'a"b-note-3'


class TestValidation:
    @pytest.mark.parametrize("value", ["errors", "always"])
    def test_accepted(self, value):
        validate_single_annotation_scheme(scheme(step_notes=value), "annotation_schemes[0]")

    def test_absent_is_accepted(self):
        validate_single_annotation_scheme(scheme(), "annotation_schemes[0]")

    @pytest.mark.parametrize("value", ["sometimes", "Always", True, 1, ["always"]])
    def test_refused(self, value):
        with pytest.raises(ConfigValidationError, match=r"step_notes.*errors, always"):
            validate_single_annotation_scheme(scheme(step_notes=value),
                                              "annotation_schemes[0]")

    def test_declared_in_the_registry(self):
        schema = schema_registry.get("trajectory_eval")
        assert "step_notes" in schema.optional_fields
