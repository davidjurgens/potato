"""
`potato validate` refuses what `potato start` refuses.

Two configs passed validate and then failed at boot:

- a training span answer given as words the question does not contain
  ({"label": "PER", "text": "Grace"}), which boot reports as "'Grace' does not
  occur 1 time(s) in the text" when it loads the training file;
- a live coding agent display whose ``live_coding_agent.working_dir`` is the
  task directory or the annotation output, which boot refuses in the sandbox
  preflight.

Each case is checked both ways: the bad config fails validate with boot's
message, and the corrected one passes.
"""

import json
import os

import pytest

from potato.validate_cli import validate_config_file
from tests.helpers.test_utils import create_test_directory


def _write(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path


def _base(task_dir):
    return f"""
annotation_task_name: validate matches start
task_dir: .
output_annotation_dir: annotation_output
data_files:
  - data.jsonl
item_properties:
  id_key: id
  text_key: text
"""


class TestTrainingSpanGold:
    @pytest.fixture
    def task(self):
        d = create_test_directory("validate_matches_start_training")
        _write(d, "data.jsonl", '{"id": "1", "text": "Ada wrote code."}\n')
        return d

    def _config(self, task, gold_text):
        _write(task, "training.json", json.dumps({"training_instances": [{
            "id": "t1",
            "text": "Ada Lovelace wrote the first program.",
            "correct_answers": {"ner": [{"label": "PER", "text": gold_text}]},
        }]}))
        return _write(task, "config.yaml", _base(task) + """
annotation_schemes:
  - annotation_type: span
    name: ner
    description: Mark people
    labels: [PER]
training:
  enabled: true
  data_file: training.json
""")

    def test_words_not_in_the_question_fail_validate(self, task):
        report = validate_config_file(self._config(task, "Grace"))
        assert not report.ok
        assert any("'Grace' does not occur 1 time(s) in the text" in e
                   for e in report.errors), report.errors

    def test_words_in_the_question_pass(self, task):
        report = validate_config_file(self._config(task, "Ada Lovelace"))
        assert report.ok, report.errors


class TestCodingAgentWorkspace:
    @pytest.fixture
    def task(self):
        d = create_test_directory("validate_matches_start_agent")
        _write(d, "data.jsonl", '{"id": "1", "text": "Fix the bug."}\n')
        os.makedirs(os.path.join(d, "workspace"), exist_ok=True)
        return d

    def _config(self, task, working_dir, display=True):
        fields = """
instance_display:
  fields:
    - key: structured_turns
      type: live_coding_agent
      label: Session
""" if display else ""
        return _write(task, "config.yaml", _base(task) + f"""
annotation_schemes:
  - annotation_type: radio
    name: success
    description: Did it work?
    labels: [yes_done, not_done]
live_coding_agent:
  backend_type: ollama_tool_use
  working_dir: {working_dir}
  sandbox_mode: container
""" + fields)

    @pytest.mark.parametrize("working_dir, fragment", [
        (".", "is the task directory or contains it"),
        ("./annotation_output", "overlaps the annotation output directory"),
    ])
    def test_unsafe_workspace_fails_validate(self, task, working_dir, fragment):
        report = validate_config_file(self._config(task, working_dir))
        assert not report.ok
        assert any(fragment in e for e in report.errors), report.errors

    def test_a_separate_workspace_passes(self, task):
        report = validate_config_file(self._config(task, "./workspace"))
        assert report.ok, report.errors

    def test_not_checked_without_the_display(self, task):
        # Boot checks working_dir only when it registers the display.
        report = validate_config_file(self._config(task, ".", display=False))
        assert not any("working_dir" in e for e in report.errors), report.errors
