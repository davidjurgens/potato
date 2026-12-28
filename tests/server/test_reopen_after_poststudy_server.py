"""
An annotator sent back to annotating after the post-study pages does not see
those pages again, and what they annotate afterwards is marked in the export.

The post-study pages can change how someone reads the task, so an analyst
needs to tell those answers apart: ``after_poststudy`` is ``new`` for an item
first answered after the return, ``revised`` for one changed after it, and
``no`` for one left as it was.
"""

import csv
import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory)

SCHEMES = [{"name": "mood", "description": "Mood", "annotation_type": "radio",
            "labels": ["calm", "upset"]}]
POSTSTUDY_PAGE = [{"name": "how_was_it", "description": "How was the task?",
                   "annotation_type": "radio", "labels": ["fine", "hard"]}]
PHASES = {"order": ["annotation", "poststudy"],
          "annotation": {"type": "annotation"},
          "poststudy": {"type": "poststudy", "file": "surveys/poststudy.json"}}
FINISHED = "Thank"
SURVEY = "How was the task?"


class Study:
    def __init__(self, name, phases=PHASES, **config):
        self.dir = create_test_directory(name)
        surveys = os.path.join(self.dir, "surveys")
        os.makedirs(surveys, exist_ok=True)
        with open(os.path.join(surveys, "poststudy.json"), "w") as f:
            json.dump(POSTSTUDY_PAGE, f)
        data_file = create_test_data_file(self.dir, [{"id": "first", "text": "hello"}])
        extra = {"phases": phases} if phases else {}
        if config:
            extra["additional_config"] = config
        self.config_file = create_test_config(
            self.dir, SCHEMES, data_files=[data_file], require_password=False,
            max_annotations_per_user=-1, **extra)
        self.server = FlaskTestServer(config_file=self.config_file, debug=False)
        if not self.server.start():
            pytest.fail("server did not start")
        self.url = self.server.base_url

    def close(self):
        self.server.stop()
        cleanup_test_directory(self.dir)

    def add_item(self, iid="later"):
        from potato.item_state_management import get_item_state_manager
        get_item_state_manager().add_item(iid, {"id": iid, "text": "a later item"})

    def login(self, user="ann"):
        s = requests.Session()
        s.post(f"{self.url}/register", data={"email": user, "pass": "pw"})
        s.post(f"{self.url}/auth", data={"email": user, "pass": "pw"})
        return s

    def page(self, s, path="/annotate"):
        r = s.get(f"{self.url}{path}")
        assert r.status_code == 200, r.text
        return r.text

    def answer(self, s, iid, label="calm"):
        r = s.post(f"{self.url}/updateinstance", json={
            "instance_id": iid, "annotations": {f"mood:::{label}": label},
            "span_annotations": []})
        assert r.status_code == 200, r.text

    def take_survey(self, s):
        assert SURVEY in self.page(s)
        r = s.post(f"{self.url}/updateinstance", json={
            "instance_id": "__phase_page__", "annotations": {"how_was_it:::fine": "fine"},
            "span_annotations": []})
        assert r.status_code == 200, r.text
        r = s.post(f"{self.url}/poststudy", data={})
        assert r.status_code == 200, r.text

    def state(self, user="ann"):
        from potato.user_state_management import get_user_state_manager
        return get_user_state_manager().get_user_state(user)

    def save(self, user="ann"):
        from potato.user_state_management import get_user_state_manager
        get_user_state_manager().save_user_state(self.state(user))

    def export_rows(self):
        from potato.export.cli import build_export_context
        from potato.export.registry import export_registry
        out = os.path.join(self.dir, "export_csv")
        result = export_registry.export("csv", build_export_context(self.config_file), out)
        assert result.success, result.errors
        with open(os.path.join(out, "annotations.csv"), newline="", encoding="utf-8") as f:
            return {row["instance_id"]: row for row in csv.DictReader(f)}

    def export_jsonl(self):
        from potato.export.cli import build_export_context
        from potato.export.registry import export_registry
        out = os.path.join(self.dir, "export_jsonl")
        result = export_registry.export("jsonl", build_export_context(self.config_file), out)
        assert result.success, result.errors
        with open(os.path.join(out, "annotations.jsonl"), encoding="utf-8") as f:
            return {r["instance_id"]: r for r in map(json.loads, f)}


@pytest.fixture
def study(request):
    made = []

    def make(**kw):
        made.append(Study(f"rps_{request.node.name[:40]}", **kw))
        return made[-1]

    yield make
    for st in made:
        st.close()


def _finish_first_round(st, s):
    assert 'value="first"' in st.page(s)
    st.answer(s, "first")
    st.take_survey(s)
    assert FINISHED in st.page(s)


def test_the_post_study_pages_are_not_shown_again(study):
    st = study()
    s = st.login()
    _finish_first_round(st, s)

    st.add_item()
    assert 'value="later"' in st.page(s, "/done")   # sent back, on the new item
    st.answer(s, "later")
    page = st.page(s)
    assert SURVEY not in page
    assert FINISHED in page

    rec = st.state().flow_record
    # Recorded as they left the page, not worked out afterwards.
    assert rec["poststudy_pages_seen"] == ["poststudy"]
    assert rec["poststudy_pages_passed"] == ["poststudy"]
    # Passing over a page they saw is not a show_when skip.
    assert not any(e.get("page") == "poststudy" for e in rec.get("skipped_pages") or [])
    # Their first post-study answer is kept.
    assert "fine" in json.dumps(st.state().to_json(), default=str)

def test_answers_after_the_return_are_marked_in_the_export(study):
    st = study()
    s = st.login()
    _finish_first_round(st, s)
    st.add_item("later")
    st.add_item("untouched_after")
    assert 'value="later"' in st.page(s, "/done")
    st.answer(s, "later")
    st.save()

    rows = st.export_rows()
    assert rows["first"]["after_poststudy"] == "no"
    assert rows["later"]["after_poststudy"] == "new"
    assert st.export_jsonl()["later"]["after_poststudy"] == "new"

    # Changing an answer given before the post-study pages marks it revised.
    st.answer(s, "first", label="upset")
    st.save()
    assert st.export_rows()["first"]["after_poststudy"] == "revised"


def test_a_second_return_keeps_the_first_snapshot(study):
    """Every return after the post-study pages comes after them, so the
    answers are measured against the first."""
    st = study()
    s = st.login()
    _finish_first_round(st, s)
    st.add_item("later")
    st.page(s, "/done")
    st.answer(s, "later")
    assert FINISHED in st.page(s)

    st.add_item("latest")
    assert 'value="latest"' in st.page(s, "/done")
    st.answer(s, "latest")
    assert FINISHED in st.page(s)
    st.save()

    rows = st.export_rows()
    assert (rows["first"]["after_poststudy"], rows["later"]["after_poststudy"],
            rows["latest"]["after_poststudy"]) == ("no", "new", "new")
    assert len(st.state().flow_record["reentries"]) == 2


def test_a_study_without_post_study_pages_marks_nothing(study):
    st = study(phases=None)
    s = st.login()
    st.answer(s, "first")
    assert FINISHED in st.page(s)
    st.add_item()
    assert 'value="later"' in st.page(s, "/done")
    st.answer(s, "later")
    assert FINISHED in st.page(s)
    st.save()

    rows = st.export_rows()
    assert "after_poststudy" not in rows["later"]
    assert "after_poststudy" not in st.export_jsonl()["later"]


def test_going_back_from_the_post_study_pages_is_marked(study):
    """With allow_phase_back_navigation, an annotator can step back from the
    first post-study page into the items. They have seen that page, so what
    they change is marked; they had not finished, so they see it again."""
    st = study(allow_phase_back_navigation=True)
    s = st.login()
    assert 'value="first"' in st.page(s)
    st.answer(s, "first")
    assert SURVEY in st.page(s)

    r = s.post(f"{st.url}/annotate", data={"action": "prev_instance"})
    assert r.status_code == 200
    assert 'value="first"' in st.page(s)
    st.answer(s, "first", label="upset")

    r = s.post(f"{st.url}/annotate", data={"action": "next_instance"})
    assert r.status_code == 200
    st.take_survey(s)
    assert FINISHED in st.page(s)
    st.save()

    rec = st.state().flow_record
    assert "poststudy_pages_passed" not in rec
    assert rec["reentries"][0]["from"] == "poststudy"
    assert st.export_rows()["first"]["after_poststudy"] == "revised"


def _unblock(st, monkeypatch, user="ann"):
    """Lift a quality-control block through the admin endpoint, with the
    block itself stubbed."""
    from unittest.mock import MagicMock
    import potato.quality_control as quality_control
    import potato.routes as routes
    blocked = {user}
    qc = MagicMock()
    qc.is_user_blocked.side_effect = lambda u: u in blocked
    qc.unblock.side_effect = lambda u: (blocked.discard(u), {"lifted": ["gold"]})[1]
    qc.should_inject_attention_check.return_value = False
    qc.should_inject_gold_standard.return_value = False
    with monkeypatch.context() as m:       # for this request only
        m.setattr(quality_control, "get_quality_control_manager", lambda: qc)
        m.setattr(routes, "validate_admin_api_key", lambda *a, **k: True)
        r = requests.post(f"{st.url}/admin/api/user/{user}/unblock",
                          headers={"X-API-Key": "k"})
    assert r.status_code == 200, r.text
    assert r.json()["reopened"] is True


def test_lifting_a_block_mid_task_keeps_the_post_study_pages(study, monkeypatch):
    """A block sends someone to the end page before the post-study pages.
    When it is lifted they have still not seen those pages, so they are
    shown and nothing is marked."""
    from potato.phase import UserPhase
    st = study()
    s = st.login()
    st.add_item()
    st.page(s)
    st.answer(s, "first")
    st.state().advance_to_phase(UserPhase.DONE, None)       # what the block did

    _unblock(st, monkeypatch)
    rec = st.state().flow_record
    assert "poststudy_pages_passed" not in rec
    assert "answers_at_poststudy_return" not in rec
    assert 'value="later"' in st.page(s)
    st.answer(s, "later")
    assert SURVEY in st.page(s)


def test_lifting_a_block_after_finishing_does_not_repeat_them(study, monkeypatch):
    from potato.phase import UserPhase
    st = study()
    s = st.login()
    _finish_first_round(st, s)
    _unblock(st, monkeypatch)
    assert st.state().get_phase() == UserPhase.ANNOTATION
    assert st.state().flow_record["poststudy_pages_passed"] == ["poststudy"]
