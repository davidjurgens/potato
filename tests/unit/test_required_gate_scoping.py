"""
The server's required-answer gate counts only an answer to the scheme itself.

Three ways it disagreed with what a required scheme means:

1. Any span on the item answered every required scheme. Marking one entity
   let a required radio, image or triage question go unanswered past a
   direct POST, and past Next for widgets the browser cannot check.
2. span_link, coreference and event_annotation keep their answers in the
   link and event stores. Their spans sit under another scheme, so they
   passed only through (1), with no link or event at all.
3. `label_requirement.required_label` ("I agree") was checked on phase pages
   but not on annotation pages.

And pure_display/video store nothing, so a required one (set by hand, or
stamped by `require_fully_annotated`) refused every item for good.

The user state, labels, spans, links and events are the real classes.
"""

from unittest.mock import patch

import pytest

from potato.item_state_management import EventAnnotation, Label, SpanAnnotation, SpanLink
from potato.phase import UserPhase
from potato.user_state_management import InMemoryUserState

IID = "item-1"


def _state():
    us = InMemoryUserState("annotator")
    # Annotation-phase writes are keyed by instance; other phases by page.
    us.advance_to_phase(UserPhase.ANNOTATION, None)
    return us


def _unsatisfied(schemes, user_state):
    from potato import flask_server
    with patch.object(flask_server, "config", {"annotation_schemes": schemes}):
        return flask_server._instance_meets_required_annotation_rules(user_state, IID)


RADIO = {"annotation_type": "radio", "name": "stance", "labels": ["a", "b"], "required": True}
SPANS = {"annotation_type": "span", "name": "ents", "labels": ["PER"], "required": True}
LINKS = {"annotation_type": "span_link", "name": "rels", "span_schema": "ents",
         "link_types": [{"name": "knows"}], "required": True}
COREF = {"annotation_type": "coreference", "name": "chains", "span_schema": "ents",
         "required": True}
EVENTS = {"annotation_type": "event_annotation", "name": "evts", "span_schema": "ents",
          "event_types": [{"type": "attack"}], "required": True}


def _add_span(us, schema="ents"):
    us.add_span_annotation(IID, SpanAnnotation(schema, "PER", "PER", 0, 4), True)


class TestSpansBelongToTheirScheme:
    def test_a_span_does_not_answer_a_required_radio(self):
        us = _state()
        _add_span(us)
        assert _unsatisfied([RADIO, {**SPANS, "required": False}], us) == ["stance"]

    def test_a_span_answers_its_own_required_span_scheme(self):
        us = _state()
        _add_span(us)
        assert _unsatisfied([SPANS], us) == []

    def test_a_span_of_another_scheme_does_not(self):
        us = _state()
        _add_span(us, schema="other")
        assert _unsatisfied([SPANS], us) == ["ents"]


@pytest.mark.parametrize("scheme", [LINKS, COREF], ids=["span_link", "coreference"])
class TestLinkSchemes:
    def test_spans_without_a_link_do_not_answer_it(self, scheme):
        us = _state()
        _add_span(us)
        assert _unsatisfied([scheme], us) == [scheme["name"]]

    def test_a_link_in_this_scheme_answers_it(self, scheme):
        us = _state()
        _add_span(us)
        us.add_link_annotation(IID, SpanLink(scheme["name"], "knows", ["s1", "s2"]))
        assert _unsatisfied([scheme], us) == []

    def test_a_link_in_another_scheme_does_not(self, scheme):
        us = _state()
        us.add_link_annotation(IID, SpanLink("unrelated", "knows", ["s1", "s2"]))
        assert _unsatisfied([scheme], us) == [scheme["name"]]


class TestEventScheme:
    def test_spans_without_an_event_do_not_answer_it(self):
        us = _state()
        _add_span(us)
        assert _unsatisfied([EVENTS], us) == ["evts"]

    def test_an_event_in_this_scheme_answers_it(self):
        us = _state()
        us.add_event_annotation(IID, EventAnnotation("evts", "attack", "s1", []))
        assert _unsatisfied([EVENTS], us) == []

    def test_an_event_in_another_scheme_does_not(self):
        us = _state()
        us.add_event_annotation(IID, EventAnnotation("other", "attack", "s1", []))
        assert _unsatisfied([EVENTS], us) == ["evts"]


CONSENT = {"annotation_type": "multiselect", "name": "consent", "labels": ["agree", "later"],
           "label_requirement": {"required_label": "agree"}}


class TestRequiredLabelOnAnnotationPages:
    def test_nothing_chosen_is_unmet(self):
        assert _unsatisfied([CONSENT], _state()) == ["consent"]

    def test_another_label_is_unmet(self):
        us = _state()
        us.add_label_annotation(IID, Label("consent", "later"), "later")
        assert _unsatisfied([CONSENT], us) == ["consent"]

    def test_a_cleared_required_label_is_unmet(self):
        us = _state()
        us.add_label_annotation(IID, Label("consent", "agree"), "false")
        assert _unsatisfied([CONSENT], us) == ["consent"]

    def test_the_required_label_meets_it(self):
        us = _state()
        us.add_label_annotation(IID, Label("consent", "agree"), "agree")
        assert _unsatisfied([CONSENT], us) == []

    def test_a_list_of_required_labels_takes_any_one(self):
        scheme = {**CONSENT, "label_requirement": {"required_label": ["agree", "later"]}}
        us = _state()
        us.add_label_annotation(IID, Label("consent", "later"), "later")
        assert _unsatisfied([scheme], us) == []

    def test_a_radio_stores_the_option_as_its_value(self):
        scheme = {"annotation_type": "radio", "name": "q", "labels": ["yes", "no"],
                  "label_requirement": {"required_label": "yes"}}
        us = _state()
        us.add_label_annotation(IID, Label("q", "no"), "no")
        assert _unsatisfied([scheme], us) == ["q"]
        us = _state()
        us.add_label_annotation(IID, Label("q", "yes"), "yes")
        assert _unsatisfied([scheme], us) == []


class TestDisplayOnlyTypesAreNeverRequired:
    @pytest.mark.parametrize("kind", ["pure_display", "video"])
    def test_a_required_display_scheme_does_not_block(self, kind):
        scheme = {"annotation_type": kind, "name": "shown", "required": True}
        assert _unsatisfied([scheme], _state()) == []

    def test_require_fully_annotated_does_not_stamp_them(self):
        from potato.server_utils.config_module import _apply_require_fully_annotated
        cfg = {"require_fully_annotated": True, "annotation_schemes": [
            {"annotation_type": "pure_display", "name": "shown"},
            {"annotation_type": "video", "name": "clip"},
            {"annotation_type": "radio", "name": "q", "labels": ["a", "b"]},
        ]}
        _apply_require_fully_annotated(cfg)
        stamped = {s["name"]: "label_requirement" in s for s in cfg["annotation_schemes"]}
        assert stamped == {"shown": False, "clip": False, "q": True}
        assert _unsatisfied(cfg["annotation_schemes"], _state()) == ["q"]


LIKERT_5 = {"annotation_type": "likert", "name": "agree", "description": "Agree?",
            "size": 5, "min_label": "no", "max_label": "yes",
            "label_requirement": {"required_label": 5}}


class TestIntegerRequiredLabel:
    """YAML reads `required_label: 5` as an int. set() on it raised TypeError,
    so every Next and reload on the item returned 500 and the annotator was
    locked out (found by potato-skill on a live server)."""

    def test_normalised_to_strings(self):
        from potato.server_utils.annotation_values import required_label_set
        lr = lambda v: {"label_requirement": {"required_label": v}}
        assert required_label_set(lr(5)) == {"5"}
        assert required_label_set(lr(2.5)) == {"2.5"}
        assert required_label_set(lr("I agree")) == {"I agree"}
        assert required_label_set(lr([3, "4", None, ""])) == {"3", "4"}
        assert required_label_set(lr(None)) == set()
        assert required_label_set({"label_requirement": True}) == set()
        assert required_label_set({}) == set()

    def test_annotation_page_judges_the_point(self):
        us = _state()
        us.add_label_annotation(IID, Label("agree", "3"), "3")
        assert _unsatisfied([LIKERT_5], us) == ["agree"]
        us = _state()
        us.add_label_annotation(IID, Label("agree", "5"), "5")
        assert _unsatisfied([LIKERT_5], us) == []

    def test_phase_page_judges_the_point(self):
        from potato import routes
        us = InMemoryUserState("participant")
        us.advance_to_phase(UserPhase.PRESTUDY, "survey")
        us.add_label_annotation(None, Label("agree", "3"), "3")
        with patch.object(routes, "config", {"_phase_page_schemes": {"survey": [LIKERT_5]}}):
            assert routes._unmet_required_labels(us) == ["agree"]
            us.add_label_annotation(None, Label("agree", "5"), "5")
            assert routes._unmet_required_labels(us) == []


class TestRequiredLabelReachesTheBrowser:
    """Likert rendered every point with the scheme-level validation and select
    had nowhere to put it, so the browser never enforced `required_label` on
    either; only the server's refusal did."""

    def _render(self, scheme):
        from potato.server_utils.schemas.registry import schema_registry
        return schema_registry.generate(scheme)[0]

    def test_likert_marks_only_the_required_point(self):
        import re
        html = self._render(LIKERT_5)
        points = dict(re.findall(r'value="(\d)"[^>]*?validation="([a-z_]*)"', html))
        assert points == {"1": "", "2": "", "3": "", "4": "", "5": "required_label"}

    def test_select_carries_the_required_labels(self):
        import html as html_lib
        import json
        import re
        html = self._render({"annotation_type": "select", "name": "pick", "description": "Pick",
                             "labels": ["yes", "no", "3"],
                             "label_requirement": {"required_label": ["yes", 3]}})
        tag = re.search(r"<select[^>]*>", html).group(0)
        assert 'validation="required_label"' in tag
        wanted = re.search(r'data-required-labels="([^"]*)"', tag).group(1)
        assert sorted(json.loads(html_lib.unescape(wanted))) == ["3", "yes"]
