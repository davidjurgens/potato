"""
The visual AI toolbar and the critique route offer only what the configured
endpoint can do.

Four defects, one cause: the capability declarations existed but the places
that decide what to offer did not consult them.

* YOLO declared image_classification, but its only answer is a list of boxes,
  so Classify drew boxes and gave no label.
* The Review (critique) route checked only that the endpoint takes images,
  which YOLO does; a YOLO review came back with no objections and read as a
  pass.
* The image and video toolbars chose buttons from ``ai_support.features``
  alone, so Detect/Auto rendered with a vision LLM and Hint/Review with YOLO,
  and each failed on click.
* The video Track button rendered only in ``mode: tracking``, although the
  tracking UI also runs in ``mode: combined``.
"""

import pytest

from potato.ai.ai_endpoint import ModelCapabilities
from potato.server_utils import config_module
from potato.server_utils.schemas.image_annotation import generate_image_annotation_layout
from potato.server_utils.schemas.video_annotation import generate_video_annotation_layout


def _button(action):
    return f'class="ai-btn" data-action="{action}"'


IMAGE_FEATURES = {"detection": True, "pre_annotate": True,
                  "classification": True, "hint": True, "critique": True}
VIDEO_FEATURES = {"scene_detection": True, "frame_classification": True,
                  "keyframe_detection": True, "tracking": True,
                  "pre_annotate": True, "hint": True}


def _image_scheme(features=None):
    return {
        "name": "objects",
        "description": "Objects",
        "annotation_type": "image_annotation",
        "tools": ["bbox"],
        "labels": [{"name": "car", "color": "#f00"}],
        "ai_support": {"enabled": True,
                       "features": dict(features or IMAGE_FEATURES)},
    }


def _video_scheme(mode, features=None):
    return {
        "name": "clips",
        "description": "Clips",
        "annotation_type": "video_annotation",
        "mode": mode,
        "labels": ["car", "person"],
        "ai_support": {"enabled": True,
                       "features": dict(features or VIDEO_FEATURES)},
    }


@pytest.fixture
def project_ai(monkeypatch):
    """Set the project's global ai_support, as config_module.config holds it
    while load_all_data generates the page template."""
    def _set(ai_support):
        cfg = {} if ai_support is None else {"ai_support": ai_support}
        monkeypatch.setattr(config_module, "config", cfg)
    return _set


# ---------------------------------------------------------------------------
# 23. YOLO does not claim image classification
# ---------------------------------------------------------------------------

class TestYoloCapabilities:
    def test_yolo_does_not_declare_image_classification(self):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        assert YOLOEndpoint.CAPABILITIES.image_classification is False

    def test_classify_on_an_image_is_refused_for_yolo(self):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        caps = YOLOEndpoint.CAPABILITIES
        assert not caps.supports_assistant("classification", has_image_input=True)
        # Detection is what it does, and stays.
        assert caps.supports_assistant("detection", has_image_input=True)
        assert caps.supports_assistant("pre_annotate", has_image_input=True)


# ---------------------------------------------------------------------------
# 24. The critique route refuses an endpoint that cannot critique
# ---------------------------------------------------------------------------

class TestCritiqueRouteRefusesADetector:

    @pytest.fixture
    def routes(self, monkeypatch):
        from potato import routes
        import potato.server_utils.item_access as item_access
        import potato.ai.critique_service as critique_service

        scheme = {"annotation_type": "image_annotation", "name": "objects",
                  "description": "Objects",
                  "labels": [{"name": "car"}],
                  "ai_support": {"enabled": True}}

        class _UserState:
            def get_current_instance_index(self):
                return 0
            instance_id_ordering = ["img_1"]

        class _Item:
            def get_data(self):
                return {"id": "img_1", "image_url": "/media/one.png"}

        class _ISM:
            def has_item(self, iid):
                return iid == "img_1"

            def get_item(self, iid):
                return _Item()

        calls = []

        class _Result:
            def to_dict(self):
                return {"verdicts": [], "missed": [], "summary": {}}

        class _FakeService:
            def __init__(self, config, endpoint, options):
                calls.append(endpoint)

            def critique(self, *args, **kwargs):
                return _Result()

        state = {"endpoint": None}

        class _Cache:
            def _get_visual_endpoint(self):
                return state["endpoint"]

        monkeypatch.setattr(routes.app, "secret_key", "test")
        monkeypatch.setattr(routes, "get_user_state", lambda u: _UserState())
        monkeypatch.setattr(item_access, "item_refusal", lambda *a, **k: None)
        monkeypatch.setattr(routes, "_engine_blind_refusal", lambda *a, **k: None)
        monkeypatch.setattr(routes, "_find_scheme_by_name",
                            lambda name: scheme if name == "objects" else None)
        monkeypatch.setattr(routes, "get_item_state_manager", lambda: _ISM())
        monkeypatch.setattr(routes, "_critique_image_reference",
                            lambda item, sch: "/media/one.png")
        monkeypatch.setattr(routes, "_CRITIQUE_CACHE", {})
        monkeypatch.setattr(routes, "get_ai_cache_manager", lambda: _Cache())
        monkeypatch.setattr(critique_service, "CritiqueService", _FakeService)
        return routes, state, calls

    def _post(self, routes):
        body = {"schema": "objects", "instance_id": "img_1",
                "objects": [{"type": "bbox", "label": "car",
                             "coordinates": {"x": 0.1, "y": 0.1,
                                             "width": 0.2, "height": 0.2}}]}
        with routes.app.test_request_context(
                "/api/critique_annotations", method="POST", json=body):
            routes.session["username"] = "annotator"
            result = routes.critique_annotations()
        if isinstance(result, tuple):
            response, status = result
        else:
            response, status = result, result.status_code
        return response, status

    def test_a_yolo_endpoint_is_refused_with_a_reason(self, routes):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        routes_mod, state, calls = routes
        # A real YOLOEndpoint without loading weights: the route reads only
        # its class, its CAPABILITIES and whether it has query_with_image.
        state["endpoint"] = YOLOEndpoint.__new__(YOLOEndpoint)
        response, status = self._post(routes_mod)

        assert status == 503
        error = response.get_json()["error"]
        assert "YOLOEndpoint" in error
        assert "cannot review" in error
        assert calls == [], "the critique service must not run on a detector"

    def test_a_vision_llm_is_still_served(self, routes):
        routes_mod, state, calls = routes

        class _VisionLLM:
            CAPABILITIES = ModelCapabilities(
                text_generation=True, vision_input=True,
                image_classification=True, rationale_generation=True)

            def query_with_image(self, *a, **k):
                raise AssertionError("not reached: the service is faked")

        state["endpoint"] = _VisionLLM()
        response, status = self._post(routes_mod)

        assert status == 200
        assert len(calls) == 1

    def test_an_endpoint_without_capabilities_is_still_served(self, routes):
        """No declaration keeps the old behaviour, as the assistant gate does."""
        routes_mod, state, calls = routes

        class _Undeclared:
            def query_with_image(self, *a, **k):
                raise AssertionError("not reached")

        state["endpoint"] = _Undeclared()
        _response, status = self._post(routes_mod)
        assert status == 200
        assert len(calls) == 1


# ---------------------------------------------------------------------------
# 25. The image toolbar follows the configured endpoint's capabilities
# ---------------------------------------------------------------------------

class TestImageToolbarFollowsTheEndpoint:

    def test_yolo_shows_detect_and_auto_only(self, project_ai):
        project_ai({"enabled": True, "endpoint_type": "yolo",
                    "ai_config": {"model": "yolov8n.pt"}})
        html, _ = generate_image_annotation_layout(_image_scheme())

        assert _button("detect") in html
        assert _button("pre_annotate") in html
        assert _button("hint") not in html
        assert _button("critique") not in html
        assert _button("classification") not in html

    def test_a_vision_llm_hides_detect_and_auto(self, project_ai):
        project_ai({"enabled": True, "endpoint_type": "ollama_vision",
                    "ai_config": {"model": "llava"}})
        html, _ = generate_image_annotation_layout(_image_scheme())

        assert _button("detect") not in html
        assert _button("pre_annotate") not in html
        assert _button("hint") in html
        assert _button("critique") in html
        assert _button("classification") in html

    def test_visual_endpoint_type_wins_over_endpoint_type(self, project_ai):
        project_ai({"enabled": True, "endpoint_type": "openai",
                    "visual_endpoint_type": "yolo"})
        html, _ = generate_image_annotation_layout(_image_scheme())

        assert _button("detect") in html
        assert _button("hint") not in html

    def test_a_text_only_main_endpoint_keeps_the_feature_buttons(self, project_ai):
        """The runtime probes for a visual endpoint on the first request, so
        the config alone does not say which one answers."""
        project_ai({"enabled": True, "endpoint_type": "ollama"})
        html, _ = generate_image_annotation_layout(_image_scheme())

        for action in ("detect", "pre_annotate", "classification", "hint",
                       "critique"):
            assert _button(action) in html

    def test_no_global_ai_support_keeps_the_feature_buttons(self, project_ai):
        project_ai(None)
        html, _ = generate_image_annotation_layout(_image_scheme())

        for action in ("detect", "pre_annotate", "classification", "hint",
                       "critique"):
            assert _button(action) in html

    def test_an_unknown_endpoint_type_keeps_the_feature_buttons(self, project_ai):
        project_ai({"enabled": True, "endpoint_type": "no_such_endpoint"})
        html, _ = generate_image_annotation_layout(_image_scheme())
        assert _button("detect") in html
        assert _button("hint") in html

    def test_features_still_switch_buttons_off(self, project_ai):
        project_ai({"enabled": True, "endpoint_type": "yolo"})
        html, _ = generate_image_annotation_layout(
            _image_scheme({"detection": False, "pre_annotate": True,
                           "hint": True, "critique": True}))
        assert _button("detect") not in html
        assert _button("pre_annotate") in html

    def test_every_button_filtered_still_renders_the_toolbar_shell(self, project_ai):
        """VisualAIAssistantManager builds its own Detect/Auto/Hint toolbar
        when the page has none, which would put the filtered buttons back."""
        project_ai({"enabled": True, "endpoint_type": "yolo"})
        html, _ = generate_image_annotation_layout(
            _image_scheme({"detection": False, "pre_annotate": False,
                           "hint": True, "critique": True}))
        # Hidden until the client has suggestions to show: an empty toolbar
        # draws as a bare bar above the image.
        assert '<div class="ai-toolbar" style="display: none;">' in html
        assert "ai-toolbar-group" not in html
        assert 'class="ai-btn"' not in html.replace(
            'class="ai-btn ai-btn-', "")


# ---------------------------------------------------------------------------
# 25 (video) and 26. The video toolbar follows the endpoint; Track in combined
# ---------------------------------------------------------------------------

class TestVideoToolbar:

    def test_track_renders_in_combined_mode(self, project_ai):
        project_ai(None)
        html, _ = generate_video_annotation_layout(_video_scheme("combined"))
        assert _button("tracking_suggestion") in html
        assert '<div class="ai-toolbar">' in html

    def test_track_still_renders_in_tracking_mode(self, project_ai):
        project_ai(None)
        html, _ = generate_video_annotation_layout(_video_scheme("tracking"))
        assert _button("tracking_suggestion") in html

    def test_track_does_not_render_in_segment_mode(self, project_ai):
        project_ai(None)
        html, _ = generate_video_annotation_layout(_video_scheme("segment"))
        assert _button("tracking_suggestion") not in html

    def test_a_vision_llm_gets_every_video_button_in_combined(self, project_ai):
        project_ai({"enabled": True, "endpoint_type": "ollama_vision"})
        html, _ = generate_video_annotation_layout(_video_scheme("combined"))
        for action in ("scene_detection", "pre_annotate", "frame_classification",
                       "keyframe_detection", "tracking_suggestion", "hint"):
            assert _button(action) in html, action

    def test_yolo_gets_no_video_buttons(self, project_ai):
        """Every video assistant sends frames and expects JSON text; a
        detector answers none of them, so none is offered."""
        project_ai({"enabled": True, "endpoint_type": "yolo"})
        html, _ = generate_video_annotation_layout(_video_scheme("combined"))
        for action in ("scene_detection", "pre_annotate", "frame_classification",
                       "keyframe_detection", "tracking_suggestion", "hint"):
            assert _button(action) not in html, action
        # The shell stays, so the client adopts it instead of building a
        # Detect/Auto/Hint toolbar of its own.
        assert '<div class="ai-toolbar" style="display: none;">' in html


# ---------------------------------------------------------------------------
# Found during the browser check: YOLO's label filter read the wrong line
# ---------------------------------------------------------------------------

class TestYoloLabelFilterReadsTheLabelLine:
    """YOLO filters its detections to the labels named in the prompt. The
    parser took the first "detect"/"labels" followed by whitespace, which on
    the detection template is "TASK: Detect objects in this image ...", so
    Detect returned no boxes at all; on the Auto template a description such
    as "Detect and label objects" did the same."""

    @staticmethod
    def _prompt(assistant, description, labels):
        import json
        import pathlib
        from string import Template

        import potato
        templates = json.loads(
            (pathlib.Path(potato.__file__).parent / "ai" / "prompt"
             / "image_annotation.json").read_text())
        return Template(templates[assistant]["prompt"]).safe_substitute(
            description=description, labels=labels, confidence_threshold=0.5)

    @pytest.mark.parametrize("assistant", ["detection", "pre_annotate"])
    @pytest.mark.parametrize("description", ["Detect and label objects",
                                             "Objects in the street"])
    def test_the_label_line_is_what_filters(self, assistant, description):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        prompt = self._prompt(assistant, description, "person, car")
        assert YOLOEndpoint._parse_prompt_for_labels(None, prompt) == ["person", "car"]

    @pytest.mark.parametrize("assistant", ["detection", "pre_annotate"])
    def test_no_labels_means_no_filter(self, assistant):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        # The templates say "any objects" when the scheme has no labels.
        prompt = self._prompt(assistant, "Detect and label objects", "any objects")
        assert YOLOEndpoint._parse_prompt_for_labels(None, prompt) == []

    def test_an_empty_label_line_does_not_read_the_next_line(self):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        prompt = ("Description: street\nLabels to detect: \n"
                  "Minimum confidence: 0.5\n")
        assert YOLOEndpoint._parse_prompt_for_labels(None, prompt) == []

    def test_labels_on_the_label_line_are_never_stop_words(self):
        """A scheme may name a label "image", "objects", "the" or "any"; on
        the template's own label line every entry is a real label."""
        from potato.ai.yolo_endpoint import YOLOEndpoint

        prompt = self._prompt("pre_annotate", "Scene",
                              "image, objects, the, any, person")
        assert YOLOEndpoint._parse_prompt_for_labels(None, prompt) == [
            "image", "objects", "the", "any", "person"]

    def test_stop_words_still_apply_to_a_free_form_prompt(self):
        from potato.ai.yolo_endpoint import YOLOEndpoint

        assert YOLOEndpoint._parse_prompt_for_labels(
            None, "detect: the, person, any") == ["person"]
