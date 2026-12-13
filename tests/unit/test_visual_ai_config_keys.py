"""
ai_support.visual_endpoint_type and ai_support.visual_ai_config are read by
the AI cache (a second endpoint for image and video items) and shown in the
AI support docs, but were not declared, so the documented setup warned
"unrecognized" and failed `validate --strict`.
"""

import logging

from potato.server_utils.config_module import validate_unknown_keys


def _warnings(caplog, config):
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        validate_unknown_keys(config)
    return [r.getMessage() for r in caplog.records if "nrecognized" in r.getMessage()]


def test_the_documented_visual_endpoint_is_recognised(caplog):
    config = {"ai_support": {
        "enabled": True, "endpoint_type": "ollama", "ai_config": {"model": "llama3"},
        "visual_endpoint_type": "ollama_vision",
        "visual_ai_config": {"model": "llava", "base_url": "http://localhost:11434",
                             "confidence_threshold": 0.5},
    }}
    assert _warnings(caplog, config) == []


def test_a_typo_inside_visual_ai_config_is_still_caught(caplog):
    config = {"ai_support": {"visual_endpoint_type": "yolo",
                             "visual_ai_config": {"modle": "yolov8n.pt"}}}
    found = _warnings(caplog, config)
    assert any("ai_support.visual_ai_config.modle" in w for w in found), found


def test_both_keys_are_in_the_published_schema():
    import json
    from pathlib import Path
    for copy in ("potato/schemas/potato-config.schema.json",
                 "docs/schemas/potato-config.schema.json"):
        schema = json.loads(Path(copy).read_text())
        props = schema["properties"]["ai_support"]["properties"]
        assert "visual_endpoint_type" in props and "visual_ai_config" in props, copy


def test_adjudication_require_fully_annotated_is_recognised(caplog):
    """Read by the adjudication queue but undeclared, so a real setting
    warned and failed `validate --strict`."""
    config = {"adjudication": {"enabled": True, "require_fully_annotated": True}}
    assert _warnings(caplog, config) == []
