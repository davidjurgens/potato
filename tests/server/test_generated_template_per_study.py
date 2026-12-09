"""Two studies with the same task name each render their own pages.

Potato bakes each study's annotation page and phase pages into one shared
generated-templates directory. The file name used to depend only on
``annotation_task_name``, so two servers started from one install with the same
task name (a pilot and the main study, condition A and condition B, two test
fixtures in parallel workers) wrote the same file, and the last one to boot
served its page to both. Nothing logged it: the earlier server showed the other
study's questions and styling.

The boots run in subprocesses, concurrently. The state managers are
process-wide singletons, so two in-process boots would share one config; and
the collision only shows when the first server renders after the second one
has written its files.
"""

import json
import os
import subprocess
import sys
import time

import pytest
import yaml

from potato.server_utils.generated_templates import (
    generated_template_name, site_name_prefix, study_tag)
from tests.helpers.test_utils import create_test_directory

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TASK_NAME = "Review sentiment"


def _write_study(label, hand_written_layout):
    """A study named TASK_NAME whose pages carry *label* in visible text."""
    test_dir = create_test_directory(f"same_task_name_{label}")
    data = os.path.join(test_dir, "data.jsonl")
    with open(data, "w") as f:
        for i in range(2):
            f.write(json.dumps({"id": f"{label}-{i}", "text": f"item {i}"}) + "\n")

    surveys = os.path.join(test_dir, "surveys")
    os.makedirs(surveys)
    with open(os.path.join(surveys, "consent.json"), "w") as f:
        json.dump([{"name": "consent_agree",
                    "description": f"Consent question for study {label}",
                    "annotation_type": "radio",
                    "labels": ["agree"]}], f)

    config = {
        "annotation_task_name": TASK_NAME,
        "task_dir": test_dir,
        "output_annotation_dir": os.path.join(test_dir, "out"),
        "data_files": [data],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "annotation_schemes": [{"annotation_type": "radio",
                                "name": f"scheme_{label}",
                                "description": f"Annotation question for study {label}",
                                "labels": ["positive", "negative"]}],
        "phases": {"order": ["consent", "annotation"],
                   "consent": {"type": "consent", "file": "surveys/consent.json"},
                   "annotation": {"type": "annotation"}},
        "user_config": {"allow_all_users": True},
        "require_password": False,
        "alert_time_each_instance": 0,
    }
    if hand_written_layout:
        # The reported case: one study has a hand-written layout and its own
        # stylesheet, the other is generated from its schemes.
        layouts = os.path.join(test_dir, "layouts")
        os.makedirs(layouts)
        with open(os.path.join(layouts, "custom.html"), "w") as f:
            f.write(f'<div class="annotation_schema"><p id="hand-written-{label}">'
                    f"Hand-written layout for study {label}</p></div>")
        with open(os.path.join(test_dir, "study.css"), "w") as f:
            f.write(f".stylesheet-of-study-{label} {{ color: red; }}\n")
        config["task_layout"] = "layouts/custom.html"
        config["base_css"] = "study.css"

    path = os.path.join(test_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(config, f)
    return test_dir, path


_BODY = """
import json, os, sys, time
import potato.routes
from potato.flask_server import create_app, config
app = create_app(CONFIG)
open(READY_ME, "w").close()
deadline = time.time() + 240
while not os.path.exists(READY_OTHER) and time.time() < deadline:
    time.sleep(0.1)
client = app.test_client()
client.post("/register", data={"email": "u", "pass": "p"})
client.post("/auth", data={"email": "u", "pass": "p"})
out = {"site_file": config["site_file"]}
out["consent"] = client.get("/", follow_redirects=True).get_data(as_text=True)
from potato.phase import UserPhase
from potato.user_state_management import get_user_state_manager
get_user_state_manager().get_user_state("u").advance_to_phase(
    UserPhase.ANNOTATION, "annotation")
out["annotation"] = client.get("/annotate", follow_redirects=True).get_data(as_text=True)
print("RESULT" + json.dumps(out))
"""


def _start(config_path, ready_me, ready_other):
    code = (f"CONFIG = {config_path!r}\nREADY_ME = {ready_me!r}\n"
            f"READY_OTHER = {ready_other!r}\n" + _BODY)
    return subprocess.Popen([sys.executable, "-c", code], cwd=REPO,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)


def _result(process):
    stdout, stderr = process.communicate(timeout=300)
    lines = [line for line in stdout.splitlines() if line.startswith("RESULT")]
    assert lines, stdout[-2000:] + stderr[-4000:]
    return json.loads(lines[-1][len("RESULT"):])


@pytest.fixture(scope="module")
def two_studies():
    dir_a, config_a = _write_study("A", hand_written_layout=True)
    dir_b, config_b = _write_study("B", hand_written_layout=False)
    ready_a = os.path.join(dir_a, "ready")
    ready_b = os.path.join(dir_b, "ready")

    # A boots first; B boots, and bakes its pages, while A is up. Only then
    # does either render, so A's pages are read after B's were written.
    first = _start(config_a, ready_a, ready_b)
    deadline = time.time() + 240
    while not os.path.exists(ready_a):
        if first.poll() is not None or time.time() > deadline:
            pytest.fail("study A did not boot: " + first.communicate()[1][-4000:])
        time.sleep(0.1)
    second = _start(config_b, ready_b, ready_a)
    return _result(first), _result(second)


class TestSameTaskNameServers:

    def test_each_annotation_page_shows_its_own_questions(self, two_studies):
        a, b = two_studies
        assert "Hand-written layout for study A" in a["annotation"]
        assert "Annotation question for study B" not in a["annotation"]
        assert "Annotation question for study B" in b["annotation"]
        assert "Hand-written layout for study A" not in b["annotation"]

    def test_each_annotation_page_keeps_its_own_stylesheet(self, two_studies):
        a, b = two_studies
        assert "stylesheet-of-study-A" in a["annotation"]
        assert "stylesheet-of-study-A" not in b["annotation"]

    def test_each_phase_page_shows_its_own_questions(self, two_studies):
        a, b = two_studies
        assert "Consent question for study A" in a["consent"]
        assert "Consent question for study B" not in a["consent"]
        assert "Consent question for study B" in b["consent"]
        assert "Consent question for study A" not in b["consent"]

    def test_the_two_studies_bake_different_files(self, two_studies):
        a, b = two_studies
        assert a["site_file"] != b["site_file"]


class TestGeneratedTemplateName:

    def _config(self, task_dir, config_file, name=TASK_NAME):
        return {"annotation_task_name": name, "task_dir": task_dir,
                "__config_file__": config_file}

    def test_same_study_gets_the_same_name_on_every_boot(self, tmp_path):
        """A restart, or a gunicorn worker, must find the file it baked."""
        config = self._config(str(tmp_path), str(tmp_path / "config.yaml"))
        assert (generated_template_name(config, "consent.html", "_")
                == generated_template_name(dict(config), "consent.html", "_"))

    def test_a_different_task_dir_gets_a_different_name(self, tmp_path):
        a = self._config(str(tmp_path / "a"), str(tmp_path / "a" / "config.yaml"))
        b = self._config(str(tmp_path / "b"), str(tmp_path / "b" / "config.yaml"))
        assert (generated_template_name(a, "base_template_v2.html", "-")
                != generated_template_name(b, "base_template_v2.html", "-"))

    def test_two_configs_in_one_task_dir_get_different_names(self, tmp_path):
        """pilot.yaml and main.yaml side by side in one project directory."""
        pilot = self._config(str(tmp_path), str(tmp_path / "pilot.yaml"))
        main = self._config(str(tmp_path), str(tmp_path / "main.yaml"))
        assert study_tag(pilot) != study_tag(main)

    def test_a_relative_path_names_the_same_study_as_its_absolute_form(
            self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        relative = self._config(".", "config.yaml")
        absolute = self._config(str(tmp_path), str(tmp_path / "config.yaml"))
        assert study_tag(relative) == study_tag(absolute)

    def test_the_name_still_starts_with_the_task_name(self, tmp_path):
        """People find the file by task name when debugging a page."""
        config = self._config(str(tmp_path), str(tmp_path / "c.yaml"),
                              name="Pairwise left/right")
        name = generated_template_name(config, "consent.html", "_")
        assert name.startswith(site_name_prefix("Pairwise left/right", "_") + "-")
        assert name.endswith("-consent.html")
        assert os.sep not in name
