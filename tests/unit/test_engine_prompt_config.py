"""Engine sources take their prompt from a file, and per scheme.

A study whose prompt is part of its method keeps it in a file under version
control, and a study with several questions writes one prompt each. The
version hash has to follow the file's text, or editing the prompt would keep
the old version's certificates.
"""

import os

import pytest

from potato.labeling_engine.config import parse_engine_config
from potato.labeling_engine.config.schema import EngineConfigError
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SCHEMES = [{"annotation_type": "radio", "name": "stance", "labels": ["favor", "against"]},
           {"annotation_type": "radio", "name": "topic", "labels": ["tax", "wage"]}]


@pytest.fixture
def task_dir():
    path = create_test_directory("engine_prompt_config")
    yield os.path.abspath(path)
    cleanup_test_directory(path)


def _config(task_dir, **source):
    base = {"id": "gpt_a", "kind": "llm", "endpoint_type": "openai", "model": "m"}
    base.update(source)
    return {"task_dir": task_dir, "annotation_schemes": SCHEMES,
            "labeling_engine": {"enabled": True, "sources": [base]}}


def _source(config):
    from potato.labeling_engine.sources import build_source
    cfg = parse_engine_config(config)
    return build_source(cfg.source("gpt_a"), config, cfg)


def _spec(config, name):
    from potato.labeling_engine.schemes import scheme_specs
    return next(s for s in scheme_specs(config) if s.name == name)


class TestPromptFile:
    def test_the_file_is_the_prompt(self, task_dir):
        with open(os.path.join(task_dir, "p.txt"), "w") as f:
            f.write("Stance of {text}?\n{labels}")
        config = _config(task_dir, prompt_file="p.txt")
        source = _source(config)
        prompt = source.build_prompt(_spec(config, "stance"), "a post")
        assert prompt.startswith("Stance of a post?")

    def test_editing_the_file_makes_a_new_version(self, task_dir):
        path = os.path.join(task_dir, "p.txt")
        with open(path, "w") as f:
            f.write("First: {text}")
        config = _config(task_dir, prompt_file="p.txt")
        before = _source(config).version(_spec(config, "stance")).version_id
        with open(path, "w") as f:
            f.write("Second: {text}")
        after = _source(config).version(_spec(config, "stance")).version_id
        assert before != after

    def test_a_missing_file_says_so(self, task_dir):
        from potato.labeling_engine.sources.base import SourceError
        config = _config(task_dir, prompt_file="absent.txt")
        with pytest.raises(SourceError, match="absent.txt"):
            _source(config).build_prompt(_spec(config, "stance"), "x")


class TestPerScheme:
    def test_each_scheme_gets_its_prompt_and_default_covers_the_rest(self, task_dir):
        config = _config(task_dir, prompt={"stance": "STANCE {text}",
                                           "default": "OTHER {text}"})
        source = _source(config)
        assert source.build_prompt(_spec(config, "stance"), "x") == "STANCE x"
        assert source.build_prompt(_spec(config, "topic"), "x") == "OTHER x"

    def test_a_scheme_without_a_prompt_uses_the_built_in_one(self, task_dir):
        config = _config(task_dir, prompt={"stance": "STANCE {text}"})
        prompt = _source(config).build_prompt(_spec(config, "topic"), "x")
        assert "STANCE" not in prompt and "x" in prompt


class TestValidation:
    def test_both_prompt_and_prompt_file_are_refused(self, task_dir):
        with pytest.raises(EngineConfigError, match="both prompt and prompt_file"):
            parse_engine_config(_config(task_dir, prompt="a", prompt_file="b"))

    def test_an_unknown_scheme_name_is_refused(self, task_dir):
        with pytest.raises(EngineConfigError, match="not annotation schemes"):
            parse_engine_config(_config(task_dir, prompt={"stanse": "a"}))

    def test_a_list_is_refused(self, task_dir):
        with pytest.raises(EngineConfigError, match="string or a mapping"):
            parse_engine_config(_config(task_dir, prompt=["a"]))
