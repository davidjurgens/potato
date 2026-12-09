"""
A machine annotator working a live study over the MCP JSON surface.

The agent never names a user: every write lands on the declared machine
annotator the token is bound to, on both the user side and the item side, and
an agreement report keeps it apart from the people. These run against a real
server because the handlers dispatch to the browser routes in-process.
"""

import os

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

MACHINE = "gpt-test"

SCHEMES = [
    {"annotation_type": "radio", "name": "sentiment",
     "description": "Sentiment?", "labels": ["positive", "negative", "neutral"]},
    {"annotation_type": "multiselect", "name": "topics",
     "description": "Topics?", "labels": ["sports", "politics", "tech"]},
    {"annotation_type": "text", "name": "notes", "description": "Notes"},
    {"annotation_type": "likert", "name": "clarity", "description": "Clarity",
     "size": 5, "min_label": "low", "max_label": "high"},
]

TOOLS = ["get_task_spec", "get_current_page", "submit_page", "get_next_item",
         "get_annotations", "submit_annotation", "search_items",
         "get_item_disagreement", "get_agreement", "list_annotators",
         "delete_annotations", "get_item"]


def _issue(config_file, **kwargs):
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file)) \
        if not os.path.isabs(config.get("task_dir", ".")) else config["task_dir"]
    return issue_token(kwargs.pop("name", "agent"), config=config, **kwargs)


class TestMachineAnnotatorLoop:
    @pytest.fixture(scope="class")
    def server(self, request):
        with TestConfigManager(
            "mcp_agent_annotator", SCHEMES, num_items=4,
            additional_config={
                "machine_annotators": {"enabled": True, "annotators": [
                    {"id": MACHINE, "kind": "llm", "model": "test-model"}]},
                "mcp": {"enabled": True, "tools": TOOLS, "allow_debug": True,
                        "destructive": ["delete_annotations"]},
                "max_annotations_per_item": 2,
            },
        ) as cfg:
            server = FlaskTestServer(port=9741, config_file=cfg.config_path)
            if not server.start():
                pytest.fail("server did not start")
            request.cls.machine_token = _issue(
                cfg.config_path, name="labeller", role="admin",
                machine_id=MACHINE)
            request.cls.reader_token = _issue(
                cfg.config_path, name="reader", role="admin")
            yield server
            server.stop()

    def call(self, server, tool, token=None, **payload):
        return requests.post(
            f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
            headers={"Authorization": f"Bearer {token or self.machine_token}"},
            timeout=30)

    def test_the_spec_describes_every_answer_shape(self, server):
        spec = self.call(server, "get_task_spec").json()
        shapes = {s["name"]: s["answer"]["kind"] for s in spec["schemes"]}
        assert shapes == {"sentiment": "one label", "topics": "list of labels",
                          "notes": "text", "clarity": "integer"}

    def test_the_loop_records_work_as_the_machine(self, server):
        from potato.annotator_origin import origin_of
        from potato.item_state_management import get_item_state_manager
        from potato.user_state_management import get_user_state_manager

        page = self.call(server, "get_current_page").json()
        assert page["phase"] == "annotation"

        item = self.call(server, "get_next_item").json()
        iid = item["instance_id"]
        assert "untrusted_item" in item

        answers = {"sentiment": "positive", "topics": ["sports", "tech"],
                   "notes": "fine", "clarity": 4}
        r = self.call(server, "submit_annotation", instance_id=iid,
                      answers=answers, rationale="obvious")
        assert r.status_code == 200, r.text
        assert r.json()["written"] == 1

        # Both sides, and the origin.
        state = get_user_state_manager().get_user_state(MACHINE)
        assert origin_of(state)["kind"] == "llm"
        assert MACHINE in get_item_state_manager().get_annotators_for_item(iid)

        # Reads back in the shape it was written in.
        back = self.call(server, "get_annotations", instance_id=iid).json()
        assert back["answers"] == answers

    def test_resubmitting_replaces_the_answer(self, server):
        from potato.item_state_management import get_item_state_manager

        item = self.call(server, "get_next_item").json()
        iid = item["instance_id"]
        for label in ("negative", "neutral"):
            r = self.call(server, "submit_annotation", instance_id=iid,
                          answers={"sentiment": label})
            assert r.status_code == 200, r.text
        back = self.call(server, "get_annotations", instance_id=iid).json()
        assert back["answers"] == {"sentiment": "neutral"}
        annotators = get_item_state_manager().get_annotators_for_item(iid)
        assert sorted(annotators).count(MACHINE) == 1

    def test_a_wrong_label_is_refused_with_the_choices(self, server):
        item = self.call(server, "get_next_item").json()
        r = self.call(server, "submit_annotation", instance_id=item["instance_id"],
                      answers={"sentiment": "joyful", "clarity": 9})
        assert r.status_code == 400
        problems = r.json()["problems"][0]["error"]
        assert "positive" in problems and "1 to 5" in problems

    def test_naming_a_user_is_refused(self, server):
        r = self.call(server, "submit_annotation", username="alice",
                      instance_id="1", answers={"sentiment": "positive"})
        assert r.status_code == 400
        assert "never be recorded as a person" in r.json()["error"]

    def test_a_token_without_a_machine_cannot_write(self, server):
        r = self.call(server, "submit_annotation", token=self.reader_token,
                      instance_id="1", answers={"sentiment": "positive"})
        assert r.status_code == 403
        assert "--machine-id" in r.json()["error"]

    def test_dry_run_writes_nothing(self, server):
        from potato.user_state_management import get_user_state_manager

        item = self.call(server, "get_next_item", skip_current=False).json()
        iid = item["instance_id"]
        before = dict(get_user_state_manager().get_user_state(MACHINE)
                      .get_label_annotations(iid) or {})
        r = self.call(server, "submit_annotation", instance_id=iid,
                      answers={"sentiment": "negative"}, dry_run=True)
        assert r.status_code == 200 and r.json()["dry_run"] is True
        after = dict(get_user_state_manager().get_user_state(MACHINE)
                     .get_label_annotations(iid) or {})
        assert before == after

    def test_operators_see_pseudonyms_not_usernames(self, server):
        s = requests.Session()
        s.post(f"{server.base_url}/register",
               data={"email": "alice@example.org", "pass": "pw"})
        s.post(f"{server.base_url}/auth",
               data={"email": "alice@example.org", "pass": "pw"})
        s.get(f"{server.base_url}/annotate")
        listed = self.call(server, "list_annotators",
                           token=self.reader_token).text
        assert "alice@example.org" not in listed
        assert "annotator_" in listed
        assert MACHINE in listed

    def test_destructive_needs_confirmation(self, server):
        r = self.call(server, "delete_annotations", token=self.reader_token,
                      annotator=MACHINE, instance_id="1")
        assert r.status_code == 400
        assert "confirm" in r.json()["error"]


CONSENT = [
    {"annotation_type": "pure_display", "name": "consent_text",
     "description": "You are taking part in a study."},
    {"annotation_type": "radio", "name": "consent_agree",
     "description": "Do you agree?", "labels": ["I agree", "I do not agree"],
     "label_requirement": {"required": True}},
]
MACHINE_NOTES = [
    {"annotation_type": "pure_display", "name": "machine_notes",
     "description": "Notes for model annotators only."},
]
TRAINING = {"training_instances": [
    {"id": "t1", "text": "Great match!", "correct_answers": {"sentiment": "positive"},
     "explanation": "It praises the match."},
    {"id": "t2", "text": "Awful service.", "correct_answers": {"sentiment": "negative"},
     "explanation": "It complains."},
]}


def _phased_study(name, phases_switch=None):
    import json as _json

    machine_block = {"enabled": True, "annotators": [{"id": MACHINE, "kind": "llm"}]}
    if phases_switch is not None:
        machine_block["phases"] = phases_switch
    manager = TestConfigManager(
        name, SCHEMES[:1], num_items=3,
        additional_config={
            "machine_annotators": machine_block,
            "mcp": {"enabled": True, "allow_debug": True, "tools": TOOLS},
            "phases": {
                "order": ["consent", "machine_notes", "training", "annotation"],
                "consent": {"type": "consent", "file": "consent.jsonl"},
                "machine_notes": {
                    "type": "instructions", "file": "machine_notes.jsonl",
                    "show_when": [{"schema": "participant.kind",
                                   "operator": "equals", "value": "llm"}]},
                "training": {"type": "training"},
                "annotation": {"type": "annotation"},
            },
            # The walk answers one question wrong, then right on the retry.
            # Since 2.16.0 only first attempts count, so with the defaults that
            # mistake would end training; count_retries keeps the old scoring.
            "training": {"enabled": True, "data_file": "training.json",
                         "allow_retry": True,
                         "passing_criteria": {"count_retries": True}},
        })
    cfg = manager.__enter__()
    for fname, rows in (("consent.jsonl", CONSENT),
                        ("machine_notes.jsonl", MACHINE_NOTES)):
        with open(os.path.join(cfg.test_dir, fname), "w") as f:
            f.write("\n".join(_json.dumps(r) for r in rows))
    with open(os.path.join(cfg.test_dir, "training.json"), "w") as f:
        _json.dump(TRAINING, f)
    return manager, cfg


class TestMachinesPassThePhasesPeopleDo:
    @pytest.fixture(scope="class")
    def server(self, request):
        manager, cfg = _phased_study("mcp_agent_phases")
        server = FlaskTestServer(port=9744, config_file=cfg.config_path)
        if not server.start():
            pytest.fail("server did not start")
        request.cls.token = _issue(cfg.config_path, role="annotator",
                                   machine_id=MACHINE)
        yield server
        server.stop()
        manager.__exit__(None, None, None)

    def call(self, server, tool, **payload):
        return requests.post(
            f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
            headers={"Authorization": f"Bearer {self.token}"}, timeout=30)

    def test_the_walk_from_consent_to_the_first_item(self, server):
        # Not in annotation yet: the next item says where to go instead.
        nxt = self.call(server, "get_next_item").json()
        assert nxt["phase"] == "consent" and nxt["item"] is None
        # An annotation sent before the machine reaches the annotation phase
        # has nowhere to go, and says so rather than reporting success.
        early = self.call(server, "submit_annotation", instance_id="1",
                          answers={"sentiment": "positive"})
        assert early.status_code == 409, early.text

        page = self.call(server, "get_current_page").json()
        names = [q["name"] for q in page["questions"]]
        assert names == ["consent_text", "consent_agree"]

        # A required question left unanswered keeps the machine on the page.
        r = self.call(server, "submit_page", page="consent")
        assert r.status_code == 400 and "consent_agree" in r.json()["error"]

        r = self.call(server, "submit_page", answers={"consent_agree": "I agree"})
        assert r.status_code == 200, r.text
        # The machines-only page comes next, because this participant is an llm.
        assert r.json()["now"]["page"] == "machine_notes"

        r = self.call(server, "submit_page")
        assert r.json()["now"]["phase"] == "training"

        # Training is graded, with the feedback a person gets.
        page = self.call(server, "get_current_page").json()
        assert page.get("instance_id") == "t1", page
        wrong = self.call(server, "submit_page",
                          answers={"sentiment": "negative"}).json()
        assert "Incorrect" in (wrong["training"]["feedback"] or "")
        assert wrong["now"]["phase"] == "training"
        self.call(server, "submit_page", answers={"sentiment": "positive"})
        self.call(server, "submit_page", answers={"sentiment": "negative"})

        page = self.call(server, "get_current_page").json()
        assert page["phase"] == "annotation"
        item = self.call(server, "get_next_item").json()
        assert item["instance_id"]


class TestAdminsCanSwitchPhasesOffForMachines:
    @pytest.fixture(scope="class")
    def server(self, request):
        manager, cfg = _phased_study(
            "mcp_agent_phases_off",
            phases_switch={"consent": False, "instructions": False,
                           "training": False})
        server = FlaskTestServer(port=9745, config_file=cfg.config_path)
        if not server.start():
            pytest.fail("server did not start")
        request.cls.token = _issue(cfg.config_path, role="annotator",
                                   machine_id=MACHINE)
        yield server
        server.stop()
        manager.__exit__(None, None, None)

    def test_the_switched_off_phases_are_skipped_and_recorded(self, server):
        from potato.server_utils.phase_flow import flow_record
        from potato.user_state_management import get_user_state_manager

        page = requests.post(f"{server.base_url}/api/mcp/tools/get_current_page",
                             json={}, headers={"Authorization": f"Bearer {self.token}"},
                             timeout=30).json()
        # The machine's own briefing stays: its show_when names
        # participant.kind, so `instructions: false` does not remove it.
        assert page["page"] == "machine_notes", page
        skipped = flow_record(get_user_state_manager().get_user_state(MACHINE)) \
            .get("skipped_pages", [])
        assert {s["page"] for s in skipped} >= {"consent"}
        assert "machine_notes" not in {s["page"] for s in skipped}
        assert all(s.get("reason") == "machine_annotator" for s in skipped)

    def test_after_its_briefing_the_machine_goes_to_annotation(self, server):
        from potato.server_utils.phase_flow import flow_record
        from potato.user_state_management import get_user_state_manager

        headers = {"Authorization": f"Bearer {self.token}"}
        requests.post(f"{server.base_url}/api/mcp/tools/submit_page",
                      json={"answers": {}, "page": "machine_notes"},
                      headers=headers, timeout=30)
        r = requests.post(f"{server.base_url}/api/mcp/tools/get_next_item",
                          json={}, headers=headers, timeout=30)
        assert r.json().get("instance_id"), r.text
        skipped = flow_record(get_user_state_manager().get_user_state(MACHINE)) \
            .get("skipped_pages", [])
        assert {s["page"] for s in skipped} >= {"consent", "training"}

    def test_people_still_see_every_phase(self, server):
        s = requests.Session()
        s.post(f"{server.base_url}/register", data={"email": "p1", "pass": "pw"})
        s.post(f"{server.base_url}/auth", data={"email": "p1", "pass": "pw"})
        page = s.get(f"{server.base_url}/").text
        assert "Do you agree?" in page


class TestEveryWritableShapeRoundTrips:
    """Each answer shape goes through the browser's save path and reads back
    in the shape it was written in, so get_annotations returns what
    submit_annotation accepts."""

    SHAPES = [
        {"annotation_type": "number", "name": "count", "description": "How many?"},
        {"annotation_type": "slider", "name": "confidence", "description": "Sure?",
         "min_value": 0, "max_value": 100, "starting_value": 50},
        {"annotation_type": "multirate", "name": "aspects", "description": "Rate",
         "options": ["grammar", "style"], "labels": ["bad", "ok", "good"]},
        {"annotation_type": "span", "name": "entities", "description": "Mark",
         "labels": ["PER", "ORG"]},
        {"annotation_type": "multiselect", "name": "tags", "description": "Tags",
         "labels": ["a", "b", "c"]},
    ]

    @pytest.fixture(scope="class")
    def server(self, request):
        with TestConfigManager(
            "mcp_agent_shapes", self.SHAPES, num_items=2,
            additional_config={
                "machine_annotators": {"enabled": True, "annotators": [
                    {"id": MACHINE, "kind": "llm"}]},
                "mcp": {"enabled": True, "allow_debug": True,
                        "tools": ["get_next_item", "submit_annotation",
                                  "get_annotations", "get_task_spec"]},
            },
        ) as cfg:
            server = FlaskTestServer(port=9748, config_file=cfg.config_path)
            if not server.start():
                pytest.fail("server did not start")
            request.cls.token = _issue(cfg.config_path, role="annotator",
                                       machine_id=MACHINE)
            yield server
            server.stop()

    def call(self, server, tool, **payload):
        return requests.post(
            f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
            headers={"Authorization": f"Bearer {self.token}"}, timeout=30)

    def test_each_shape_reads_back_as_written(self, server):
        spec = {s["name"]: s for s in self.call(server, "get_task_spec").json()["schemes"]}
        assert spec["count"]["answer"]["kind"] == "number"
        assert spec["aspects"]["answer"]["kind"] != "one label"

        item = self.call(server, "get_next_item").json()
        text = item["untrusted_item"]["text"]
        assert len(text) >= 4, text
        answers = {"count": 3, "confidence": 72.5,
                   "aspects": {"grammar": "good", "style": "ok"},
                   "tags": ["a", "c"]}
        spans = [{"schema": "entities", "label": "PER", "start": 0, "end": 4}]
        r = self.call(server, "submit_annotation", instance_id=item["instance_id"],
                      answers=answers, spans=spans)
        assert r.status_code == 200, r.text

        back = self.call(server, "get_annotations",
                         instance_id=item["instance_id"]).json()
        assert back["answers"] == answers
        assert back["spans"] == spans

    def test_a_span_past_the_text_is_refused(self, server):
        item = self.call(server, "get_next_item").json()
        end = len(item["untrusted_item"]["text"]) + 5
        r = self.call(server, "submit_annotation", instance_id=item["instance_id"],
                      spans=[{"schema": "entities", "label": "ORG",
                              "start": 0, "end": end}])
        assert r.status_code == 400
        assert "past the item text" in r.text

    def test_a_row_that_does_not_exist_is_refused(self, server):
        item = self.call(server, "get_next_item").json()
        r = self.call(server, "submit_annotation", instance_id=item["instance_id"],
                      answers={"aspects": {"tone": "good"}})
        assert r.status_code == 400
        assert "grammar" in r.text
