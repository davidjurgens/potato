"""The simulator's llm strategy with a fixed prompt.

Without one it builds a prompt from the scheme description, so a study whose
prompt is part of its method could not run its own prompt through it.
"""

import os
from unittest.mock import patch

import pytest
import yaml

from potato.simulator.annotation_strategies import LLMStrategy, PromptTemplateError
from potato.simulator.config import LLMStrategyConfig, SimulatorConfig
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SCHEME = {"annotation_type": "radio", "name": "stance",
          "description": "Stance toward the claim",
          "labels": ["favor", "against", "none"]}
ITEM = {"id": "i1", "text": "A long post " * 80, "claim": "Taxes should rise"}


@pytest.fixture
def workdir():
    path = create_test_directory("simulator_fixed_prompt")
    yield path
    cleanup_test_directory(path)


def _strategy(**kwargs):
    with patch.object(LLMStrategy, "_create_endpoint", return_value=None):
        return LLMStrategy(LLMStrategyConfig(**kwargs))


class TestTemplate:
    def test_the_template_is_filled(self):
        strategy = _strategy(prompt_template=(
            "Claim: {claim}\nPost: {text}\n{instructions} ({schema}):\n{labels}"))
        prompt = strategy._fill_template(ITEM, ["favor", "against", "none"], SCHEME)
        assert prompt.startswith("Claim: Taxes should rise\n")
        assert prompt.endswith("Stance toward the claim (stance):\n"
                               "- favor\n- against\n- none")

    def test_the_text_is_not_truncated(self):
        # The built-in prompt cuts the text at 500 characters.
        strategy = _strategy(prompt_template="{text}")
        assert strategy._fill_template(ITEM, [], SCHEME) == ITEM["text"]

    def test_an_unknown_placeholder_is_an_error(self):
        strategy = _strategy(prompt_template="{txet}")
        with pytest.raises(PromptTemplateError, match="txet"):
            strategy._fill_template(ITEM, [], SCHEME)

    def test_literal_braces_are_doubled(self):
        strategy = _strategy(prompt_template='Reply as {{"label": ...}}')
        assert strategy._fill_template(ITEM, [], SCHEME) == 'Reply as {"label": ...}'

    def test_a_bad_template_is_not_replaced_by_a_random_answer(self):
        strategy = _strategy(prompt_template="{txet}", add_noise=False)
        strategy.endpoint = object()
        with pytest.raises(PromptTemplateError):
            strategy.generate_annotation(ITEM, SCHEME, competence=None)

    def test_each_scheme_can_have_its_own_template(self):
        strategy = _strategy(prompt_template={"stance": "S {text}",
                                              "default": "D {text}"})
        assert strategy._fill_template({"text": "x"}, [], SCHEME) == "S x"
        other = dict(SCHEME, name="topic")
        assert strategy._fill_template({"text": "x"}, [], other) == "D x"

    def test_the_built_in_prompt_is_used_without_one(self):
        strategy = _strategy()
        assert strategy.prompt_template is None


class TestPromptFile:
    def test_a_file_is_read_beside_the_simulator_config(self, workdir):
        with open(os.path.join(workdir, "prompt.txt"), "w") as f:
            f.write("Fixed: {text}")
        config_path = os.path.join(workdir, "sim.yaml")
        with open(config_path, "w") as f:
            yaml.safe_dump({"server_url": "http://localhost:8000",
                            "strategy": "llm",
                            "llm_config": {"endpoint_type": "openai",
                                           "prompt_file": "prompt.txt"}}, f)
        config = SimulatorConfig.from_yaml(config_path)
        assert config.llm_config.prompt_file == os.path.join(
            os.path.abspath(workdir), "prompt.txt")
        with patch.object(LLMStrategy, "_create_endpoint", return_value=None):
            strategy = LLMStrategy(config.llm_config)
        assert strategy.prompt_template == "Fixed: {text}"

    def test_a_missing_file_is_an_error_not_a_fallback(self, workdir):
        with pytest.raises(FileNotFoundError):
            _strategy(prompt_file=os.path.join(workdir, "absent.txt"))

    def test_both_at_once_is_refused(self, workdir):
        with pytest.raises(ValueError, match="set one"):
            _strategy(prompt_template="a", prompt_file="b")


class TestTheModelSeesIt:
    def test_the_filled_template_is_what_is_sent(self):
        sent = []

        class Endpoint:
            def query(self, prompt, *_):
                sent.append(prompt)
                return '{"label": "favor"}'

        strategy = _strategy(prompt_template="Claim: {claim}", add_noise=False)
        strategy.endpoint = Endpoint()
        strategy.generate_annotation(ITEM, SCHEME, competence=None)
        assert sent == ["Claim: Taxes should rise"]
