"""Labeling-engine sources declared as machine raters by ``machine_annotator``.

The roster every sign-in page and measurement reads has to include them, the
flag must not change the source's version (that would re-label everything
and stale the certificates), and nobody may sign in under the id.
"""

import pytest

from potato.annotator_origin import (
    engine_source_annotators,
    parse_machine_annotators,
    web_login_refused,
)


def _config(*sources, engine_enabled=True, machine_block=None):
    config = {
        "annotation_schemes": [{"annotation_type": "radio", "name": "s",
                                "labels": ["x", "y"]}],
        "labeling_engine": {"enabled": engine_enabled, "sources": list(sources)},
    }
    if machine_block is not None:
        config["machine_annotators"] = machine_block
    return config


LLM = {"id": "gpt_a", "kind": "llm", "endpoint_type": "openai",
       "model": "gpt-4o", "prompt": "Label: ${text}", "machine_annotator": True}


class TestRoster:
    def test_a_flagged_source_is_declared(self):
        roster = parse_machine_annotators(_config(LLM))
        rater = roster["gpt_a"]
        assert rater.kind == "llm"
        assert rater.model == "gpt-4o"
        assert rater.declared_in == "labeling_engine"

    def test_an_unflagged_source_is_not(self):
        source = dict(LLM)
        source.pop("machine_annotator")
        assert parse_machine_annotators(_config(source)) == {}

    def test_a_disabled_engine_declares_nothing(self):
        assert engine_source_annotators(_config(LLM, engine_enabled=False)) == []

    def test_a_non_llm_source_is_a_tool(self):
        detector = {"id": "yolo_a", "kind": "detector", "endpoint_type": "yolo",
                    "machine_annotator": True}
        rater = parse_machine_annotators(_config(detector))["yolo_a"]
        assert rater.kind == "tool" and rater.tool == "yolo"

    def test_an_explicit_declaration_wins(self):
        block = {"enabled": True, "annotators": [
            {"id": "gpt_a", "kind": "llm", "model": "gpt-4o", "version": "2024-08-06"}]}
        rater = parse_machine_annotators(_config(LLM, machine_block=block))["gpt_a"]
        assert rater.version == "2024-08-06"
        assert rater.declared_in == "config"

    def test_nobody_signs_in_as_an_engine_rater(self):
        # Without MCP a declared id may sign in by default; an engine rater's
        # answers are rewritten from the store, so a person under the id
        # would share its state and lose their answers on the next pass.
        assert web_login_refused(_config(LLM), "gpt_a") is True


class TestEngineConfig:
    def test_the_flag_is_accepted(self):
        from potato.labeling_engine.config import parse_engine_config
        cfg = parse_engine_config(_config(LLM))
        assert cfg.source("gpt_a") is not None

    def test_a_non_boolean_flag_is_refused(self):
        from potato.labeling_engine.config import parse_engine_config
        from potato.labeling_engine.config.schema import EngineConfigError
        with pytest.raises(EngineConfigError, match="machine_annotator"):
            parse_engine_config(_config(dict(LLM, machine_annotator="yes")))

    def test_the_flag_does_not_change_the_source_version(self):
        from potato.labeling_engine.config import parse_engine_config
        plain = dict(LLM)
        plain.pop("machine_annotator")
        with_flag = parse_engine_config(_config(LLM)).source("gpt_a")
        without = parse_engine_config(_config(plain)).source("gpt_a")
        assert with_flag.public_params() == without.public_params()
