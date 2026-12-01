"""
`potato start` with a config outside the folder it was started from.

Potato reads files only under the folder it is started in, so this is
refused. The message used to be a resolved-path error that did not say what
to do; people running a cloned project from elsewhere had to work it out.
"""

import os
import shutil
from types import SimpleNamespace

import pytest
import yaml

from potato.server_utils.config_module import ConfigValidationError, init_config
from tests.helpers.test_utils import create_test_directory


def test_the_error_says_to_start_from_the_config_folder(monkeypatch):
    root = create_test_directory("config_outside_cwd")
    project = os.path.join(root, "my project")
    elsewhere = os.path.join(root, "elsewhere")
    os.makedirs(project)
    os.makedirs(elsewhere)
    config_file = os.path.join(project, "config.yaml")
    with open(config_file, "w") as f:
        yaml.dump({"annotation_task_name": "t", "task_dir": "."}, f)
    monkeypatch.chdir(elsewhere)
    try:
        with pytest.raises(ConfigValidationError) as raised:
            init_config(SimpleNamespace(config_file=config_file))
        message = str(raised.value)
        assert "outside the folder Potato was started from" in message
        assert f"cd '{project}'" in message
        assert "potato start config.yaml" in message
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_potato_start_prints_it_without_a_traceback():
    """The message was followed by a traceback that pushed it off screen."""
    import subprocess
    import sys

    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    root = create_test_directory("config_outside_cwd_cli")
    project = os.path.join(root, "proj")
    elsewhere = os.path.join(root, "else")
    os.makedirs(elsewhere)
    shutil.copytree(os.path.join(repo, "examples", "classification", "single-choice"),
                    project)
    try:
        run = subprocess.run(
            [sys.executable, "-m", "potato.flask_server", "start",
             os.path.join("..", "proj", "config.yaml"), "-p", "8799"],
            cwd=elsewhere, capture_output=True, text=True, timeout=60,
            env={**os.environ, "PYTHONPATH": repo})
        output = run.stdout + run.stderr
        assert run.returncode == 1
        assert "Traceback" not in output
        assert "potato start config.yaml" in output
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _start(args, cwd):
    import subprocess
    import sys
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    run = subprocess.run([sys.executable, "-m", "potato.flask_server", "start", *args],
                         cwd=cwd, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": repo})
    return run.returncode, run.stdout + run.stderr


def test_a_missing_config_is_one_message_without_a_traceback():
    root = create_test_directory("config_missing_cli")
    try:
        code, output = _start(["nope.yaml", "-p", "8799"], root)
        assert code == 1
        assert "Traceback" not in output
        assert output.count("Configuration file not found") == 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_other_path_refusals_keep_their_own_message(monkeypatch):
    """A config in the cwd whose name the path check refuses is not
    "outside the folder"; telling the user to cd where they are is wrong."""
    root = create_test_directory("config_odd_name")
    config_file = os.path.join(root, "my....cfg.yaml")
    with open(config_file, "w") as f:
        yaml.dump({"annotation_task_name": "t", "task_dir": "."}, f)
    monkeypatch.chdir(root)
    try:
        try:
            init_config(SimpleNamespace(config_file="my....cfg.yaml"))
        except ConfigValidationError as e:
            assert "outside the folder Potato was started from" not in str(e)
    finally:
        shutil.rmtree(root, ignore_errors=True)
