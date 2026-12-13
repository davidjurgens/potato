"""
The video AI assistant buttons reach the model they are meant for.

Three faults made every video button except Hint return an error:

1. `ModelCapabilities.supports_assistant` had no case for the video task
   types (scene_detection, keyframe_detection, tracking_suggestion,
   frame_classification), so it answered False and the compatibility gate
   refused them on every endpoint that declares CAPABILITIES.
2. The gate chose the endpoint from `_is_image_url(item text)`. A video URL is
   not an image, so it checked the TEXT endpoint, while
   `generate_video_annotation` sends the request to the visual one.
3. "Auto" (pre_annotate) was grouped with detection and needed
   bounding_box_output. On a video it asks for scene segments, which only the
   LLM vision endpoints can write, and none of them declares box output.

Also covered: tracking positions name frames by their index in the sampled
list, and the server now stamps each with the time that frame came from.
"""

from types import SimpleNamespace

import pytest

from potato.ai.ai_endpoint import ModelCapabilities

VIDEO_TYPES = ["scene_detection", "keyframe_detection",
               "tracking_suggestion", "frame_classification"]

#: What the OpenAI, Anthropic and Ollama vision endpoints declare (see
#: TestEndpointDeclarations for the real classes).
LLM_VISION = ModelCapabilities(
    text_generation=True, vision_input=True, bounding_box_output=False,
    text_classification=True, image_classification=True,
    rationale_generation=True, keyword_extraction=True,
)
#: YOLO: reads images, writes boxes, no text.
DETECTOR = ModelCapabilities(
    vision_input=True, bounding_box_output=True, image_classification=True,
)
#: A text-only LLM.
TEXT_ONLY = ModelCapabilities(
    text_generation=True, text_classification=True,
    rationale_generation=True, keyword_extraction=True,
)


class TestSupportsAssistantForVideo:

    @pytest.mark.parametrize("assistant", VIDEO_TYPES)
    def test_a_vision_llm_supports_every_video_type(self, assistant):
        assert LLM_VISION.supports_assistant(assistant, has_video_input=True)

    @pytest.mark.parametrize("assistant", VIDEO_TYPES)
    def test_the_video_types_imply_frames_without_the_flag(self, assistant):
        # ai_help_wrapper filters with (key, is_image) only; the answer for a
        # video-only type must not depend on a flag that caller cannot pass.
        assert LLM_VISION.supports_assistant(assistant)
        assert LLM_VISION.supports_assistant(assistant, has_image_input=True)

    @pytest.mark.parametrize("assistant", VIDEO_TYPES)
    def test_a_text_only_model_supports_none(self, assistant):
        assert not TEXT_ONLY.supports_assistant(assistant, has_video_input=True)

    @pytest.mark.parametrize("assistant", VIDEO_TYPES)
    def test_a_detector_supports_none(self, assistant):
        # YOLO answers with per-frame boxes ({"frames": [...]}), which none
        # of the segment / keyframe / track / label shapes can carry.
        assert not DETECTOR.supports_assistant(assistant, has_video_input=True)

    def test_auto_on_a_video_needs_vision_and_text_not_boxes(self):
        assert LLM_VISION.supports_assistant("pre_annotate", has_video_input=True)
        assert not DETECTOR.supports_assistant("pre_annotate", has_video_input=True)
        assert not TEXT_ONLY.supports_assistant("pre_annotate", has_video_input=True)

    def test_auto_on_an_image_is_unchanged(self):
        assert DETECTOR.supports_assistant("pre_annotate", has_image_input=True)
        assert not LLM_VISION.supports_assistant("pre_annotate", has_image_input=True)

    def test_a_hint_on_a_video_needs_vision(self):
        assert LLM_VISION.supports_assistant("hint", has_video_input=True)
        assert not TEXT_ONLY.supports_assistant("hint", has_video_input=True)

    def test_supported_list_for_video_includes_the_video_types(self):
        supported = LLM_VISION.get_supported_assistants(has_video_input=True)
        for assistant in VIDEO_TYPES + ["pre_annotate", "hint"]:
            assert assistant in supported
        assert "keyword" not in supported
        assert "detection" not in supported


class TestEndpointDeclarations:
    """The real endpoint classes, not a copy of their flags."""

    @pytest.mark.parametrize("module,cls", [
        ("potato.ai.openai_vision_endpoint", "OpenAIVisionEndpoint"),
        ("potato.ai.ollama_vision_endpoint", "OllamaVisionEndpoint"),
        ("potato.ai.anthropic_vision_endpoint", "AnthropicVisionEndpoint"),
    ])
    def test_vision_llms_get_every_video_button(self, module, cls):
        if "anthropic" in module:
            pytest.importorskip("anthropic")
        import importlib
        caps = getattr(importlib.import_module(module), cls).CAPABILITIES
        for assistant in VIDEO_TYPES + ["pre_annotate", "hint"]:
            assert caps.supports_assistant(assistant, has_video_input=True), assistant


class _Endpoint:
    """An endpoint stand-in: CAPABILITIES, and optionally query_with_image."""

    def __init__(self, caps, vision):
        self.CAPABILITIES = caps
        if vision:
            self.query_with_image = lambda *a, **k: None


def _manager(monkeypatch, scheme_type, ai_endpoint, visual_endpoint=None,
             item_text="https://example.org/clip.mp4"):
    from potato.ai import ai_cache

    scheme = {"annotation_type": scheme_type, "name": "s",
              "description": "d", "labels": ["a", "b"]}
    monkeypatch.setattr(ai_cache, "config",
                        {"annotation_schemes": [scheme]}, raising=False)
    monkeypatch.setattr(ai_cache, "_get_instance_text", lambda _id: item_text)
    manager = ai_cache.AiCacheManager.__new__(ai_cache.AiCacheManager)
    manager.ai_endpoint = ai_endpoint
    manager.visual_endpoint = visual_endpoint
    manager.endpoint_supports_vision = hasattr(ai_endpoint, "query_with_image")
    return manager


class TestTheGateChecksTheEndpointTheGeneratorUses:

    @pytest.mark.parametrize("assistant", VIDEO_TYPES + ["pre_annotate", "hint"])
    def test_a_video_scheme_is_checked_against_the_visual_endpoint(
            self, monkeypatch, assistant):
        # The common setup: a text model for text schemes plus
        # visual_endpoint_type for the media ones.
        manager = _manager(monkeypatch, "video_annotation",
                           ai_endpoint=_Endpoint(TEXT_ONLY, vision=False),
                           visual_endpoint=_Endpoint(LLM_VISION, vision=True))
        ok, message = manager._validate_assistant_compatibility("i1", 0, assistant)
        assert ok, message

    def test_the_visual_endpoint_is_used_even_when_it_cannot_do_it(self, monkeypatch):
        # The text endpoint here could write segments as JSON; the request
        # would still go to the detector, so that is what is checked.
        manager = _manager(monkeypatch, "video_annotation",
                           ai_endpoint=_Endpoint(LLM_VISION, vision=False),
                           visual_endpoint=_Endpoint(DETECTOR, vision=True))
        ok, message = manager._validate_assistant_compatibility(
            "i1", 0, "scene_detection")
        assert not ok
        assert "video content" in message

    def test_a_vision_main_endpoint_serves_video(self, monkeypatch):
        manager = _manager(monkeypatch, "video_annotation",
                           ai_endpoint=_Endpoint(LLM_VISION, vision=True))
        for assistant in VIDEO_TYPES + ["pre_annotate"]:
            ok, message = manager._validate_assistant_compatibility("i1", 0, assistant)
            assert ok, message

    def test_image_schemes_keep_their_rules(self, monkeypatch):
        manager = _manager(monkeypatch, "image_annotation",
                           ai_endpoint=_Endpoint(TEXT_ONLY, vision=False),
                           visual_endpoint=_Endpoint(LLM_VISION, vision=True),
                           item_text="https://example.org/cat.jpg")
        ok, _ = manager._validate_assistant_compatibility("i1", 0, "hint")
        assert ok
        # Auto on an image still means boxes, which an LLM does not declare.
        ok, message = manager._validate_assistant_compatibility("i1", 0, "pre_annotate")
        assert not ok
        assert "image content" in message


class TestTrackPositionTimes:

    def test_sampled_times_follow_the_extraction_interval(self):
        from potato.ai.ai_cache import _sampled_frame_times
        endpoint = SimpleNamespace(default_video_fps=1)
        assert _sampled_frame_times(endpoint, {"fps": 30}, 3) == [0.0, 1.0, 2.0]
        # 25 fps sampled at 2 fps reads every int(25 / 2) = 12th frame.
        endpoint = SimpleNamespace(default_video_fps=2)
        assert _sampled_frame_times(endpoint, {"fps": 25}, 3) == [0.0, 0.48, 0.96]
        # Sampling at or above the video's rate reads every frame.
        endpoint = SimpleNamespace(default_video_fps=60)
        assert _sampled_frame_times(endpoint, {"fps": 10}, 2) == [0.0, 0.1]

    def test_an_unknown_rate_gives_no_times(self):
        from potato.ai.ai_cache import _sampled_frame_times
        assert _sampled_frame_times(SimpleNamespace(), {}, 3) == []

    def test_generate_video_annotation_stamps_each_position(self, monkeypatch):
        from potato.ai import ai_cache

        frames = ["f0", "f1", "f2"]
        answer = {"tracks": [
            {"track_id": 1, "label": "car", "positions": [
                {"frame_index": 0, "bbox": {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2},
                 "confidence": 0.9},
                {"frame_index": 2, "bbox": {"x": 0.3, "y": 0.1, "width": 0.2, "height": 0.2},
                 "confidence": 0.8},
                # Not a frame the model was sent.
                {"frame_index": 7, "bbox": {"x": 0.5, "y": 0.1, "width": 0.2, "height": 0.2},
                 "confidence": 0.7},
            ]},
            {"track_id": 2, "label": "dog", "positions": [
                {"frame_index": 9, "bbox": {"x": 0, "y": 0, "width": 0.1, "height": 0.1},
                 "confidence": 0.5},
            ]},
        ]}
        endpoint = SimpleNamespace(
            default_video_fps=1, model="vision-model",
            query_with_image=lambda *a, **k: None,
            extract_video_frames=lambda url: list(frames),
            get_video_metadata=lambda url: {"fps": 30, "duration": 3.0},
            get_visual_ai=lambda data, fmt: dict(answer),
        )
        manager = _manager(monkeypatch, "video_annotation",
                           ai_endpoint=endpoint)
        monkeypatch.setattr(ai_cache, "_resolve_item", lambda _id: SimpleNamespace(
            get_data=lambda: {"video": "https://example.org/clip.mp4"}))
        monkeypatch.setattr(ai_cache, "get_ai_prompt", lambda: {})
        manager.model_manager = SimpleNamespace(get_model_class_by_name=lambda n: None)

        result = manager.generate_video_annotation("i1", 0, "tracking_suggestion")

        assert [t["label"] for t in result["tracks"]] == ["car"], (
            "a track with no position in the sampled frames has nowhere to go")
        positions = result["tracks"][0]["positions"]
        assert [(p["frame_index"], p["time"]) for p in positions] == [(0, 0.0), (2, 2.0)]
        assert result["model"] == "vision-model"


class TestLocalVideoFiles:
    """A project that ships its videos puts a bare filename in the item and
    sets media_directory. The display resolves it; the frame reader was given
    the bare name and could not open it."""

    @pytest.fixture
    def media_project(self, tmp_path):
        media = tmp_path / "media"
        media.mkdir()
        (media / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
        from potato.server_utils.config_module import config
        previous = dict(config)
        config.clear()
        config.update({"task_dir": str(tmp_path), "media_directory": "media"})
        yield tmp_path
        config.clear()
        config.update(previous)

    @pytest.mark.parametrize("reference", ["clip.mp4", "/media/clip.mp4", "media/clip.mp4"])
    def test_a_local_reference_reaches_the_frame_reader_as_a_file(
            self, monkeypatch, media_project, reference):
        from potato.ai import ai_cache
        opened = []
        endpoint = SimpleNamespace(
            default_video_fps=1, model="vision-model",
            query_with_image=lambda *a, **k: None,
            extract_video_frames=lambda url: opened.append(url) or ["f0"],
            get_video_metadata=lambda url: {"fps": 1, "duration": 1.0},
            get_visual_ai=lambda data, fmt: {"segments": []},
        )
        manager = _manager(monkeypatch, "video_annotation", ai_endpoint=endpoint)
        ai_cache.config.update({"task_dir": str(media_project), "media_directory": "media"})
        monkeypatch.setattr(ai_cache, "_resolve_item", lambda _id: SimpleNamespace(
            get_data=lambda: {"video": reference}))
        monkeypatch.setattr(ai_cache, "get_ai_prompt", lambda: {})
        manager.model_manager = SimpleNamespace(get_model_class_by_name=lambda n: None)
        manager.generate_video_annotation("i1", 0, "scene_detection")
        import os
        assert opened == [os.path.realpath(media_project / "media" / "clip.mp4")]

    def test_a_remote_url_is_passed_as_given(self, monkeypatch, media_project):
        from potato.ai.ai_cache import _local_video_path
        assert _local_video_path("https://example.org/clip.mp4") is None


def test_an_image_scheme_is_checked_against_the_visual_endpoint_whatever_its_text(monkeypatch):
    """An image_annotation item whose text is a caption, not an image URL,
    was checked against the text endpoint's rules, while
    generate_image_annotation sends it to the visual endpoint."""
    text_endpoint = SimpleNamespace(CAPABILITIES=TEXT_ONLY)
    visual = SimpleNamespace(CAPABILITIES=DETECTOR, query_with_image=lambda *a, **k: None)
    manager = _manager(monkeypatch, "image_annotation", ai_endpoint=text_endpoint,
                       visual_endpoint=visual, item_text="A shelf of cereal boxes")
    ok, why = manager._validate_assistant_compatibility("i1", 0, "detection")
    assert ok, why
