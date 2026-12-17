"""Load-time checks for the machine-panel keys."""

import os

import pytest

from potato.server_utils.config_module import (
    ConfigValidationError,
    validate_adjudication_config,
    validate_file_paths,
)
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


def _adjudication(**extra):
    block = {"enabled": True, "adjudicator_users": ["adj"]}
    block.update(extra)
    return {"adjudication": block}


@pytest.mark.parametrize("extra", [{"consensus": "plurality"},
                                   {"audit_unanimous_rate": 1.5},
                                   {"audit_unanimous_rate": True},
                                   {"audit_seed": "7"}])
def test_bad_values_are_refused(extra):
    with pytest.raises(ConfigValidationError):
        validate_adjudication_config(_adjudication(**extra))


def test_good_values_pass():
    validate_adjudication_config(_adjudication(consensus="majority",
                                               audit_unanimous_rate=0.1, audit_seed=3))


@pytest.fixture
def project():
    path = os.path.abspath(create_test_directory("panel_config_validation"))
    with open(os.path.join(path, "items.json"), "w") as f:
        f.write("{}\n")
    yield path
    cleanup_test_directory(path)


def test_a_missing_human_annotations_file_stops_the_load(project):
    config = {"task_dir": project, "data_files": ["items.json"],
              "human_annotations_file": "absent.csv"}
    with pytest.raises(ConfigValidationError, match="human_annotations_file"):
        validate_file_paths(config, project)


def test_a_list_of_human_files_is_checked_one_by_one(project):
    with open(os.path.join(project, "a.csv"), "w") as f:
        f.write("id,coder\n")
    config = {"task_dir": project, "data_files": ["items.json"],
              "human_annotations_file": ["a.csv", "b.csv"]}
    with pytest.raises(ConfigValidationError, match="b.csv"):
        validate_file_paths(config, project)


def test_a_missing_engine_prompt_file_stops_the_load(project):
    config = {"task_dir": project, "data_files": ["items.json"],
              "labeling_engine": {"enabled": True, "sources": [
                  {"id": "g", "kind": "llm", "prompt_file": {"stance": "absent.txt"}}]}}
    with pytest.raises(ConfigValidationError, match="prompt_file"):
        validate_file_paths(config, project)
