"""What an agent annotating a study must not be able to read.

A machine annotator is graded on training and checked by attention items, so
the answers to both have to stay on the server. An annotator-role token reads
only the items its machine was given. A token's name carries no permissions,
even when it matches a person on the adjudicator roster.
"""

import json
import os

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

MACHINE = "leak-bot"
FRESH = "fresh-labeller"
SCHEMES = [{"annotation_type": "radio", "name": "sentiment",
            "description": "Sentiment?", "labels": ["positive", "negative"]}]
TRAINING = {"training_instances": [
    {"id": "t1", "text": "Loved it.", "correct_answers": {"sentiment": "positive"},
     "explanation": "TRAINING-EXPLANATION-LEAK"},
    {"id": "t2", "text": "Hated it.", "correct_answers": {"sentiment": "negative"},
     "explanation": "TRAINING-EXPLANATION-LEAK"},
]}
CHECKS = [{"id": f"attn_{n}", "text": "Pick negative.",
           "expected_answer": {"sentiment": "negative"}} for n in range(3)]
TOOLS = ["get_current_page", "submit_page", "get_next_item", "submit_annotation",
         "propose_annotation", "export_data", "get_item", "search_items"]


def _issue(config_file, **kwargs):
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file))
    return issue_token(kwargs.pop("name"), config=config, **kwargs)


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "mcp_item_leaks", SCHEMES, num_items=8,
        additional_config={
            "phases": {"order": ["training", "annotation"],
                       "training": {"type": "training"},
                       "annotation": {"type": "annotation"}},
            "training": {"enabled": True, "data_file": "training.json",
                         "allow_retry": True,
                         "passing_criteria": {"min_correct": 2}},
            "attention_checks": {"enabled": True, "items_file": "checks.json",
                                 "frequency": 1},
            "max_annotations_per_user": 2,
            "adjudication": {"enabled": True, "adjudicator_users": ["dana"]},
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": MACHINE, "kind": "llm"}, {"id": FRESH, "kind": "llm"}]},
            "mcp": {"enabled": True, "allow_debug": True, "tools": TOOLS},
        },
    ) as cfg:
        here = os.path.dirname(cfg.config_path)
        with open(os.path.join(here, "training.json"), "w") as f:
            json.dump(TRAINING, f)
        with open(os.path.join(here, "checks.json"), "w") as f:
            json.dump(CHECKS, f)
        srv = FlaskTestServer(port=9750, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.machine = _issue(cfg.config_path, name="labeller", role="annotator",
                             machine_id=MACHINE)
        # A second machine that never leaves training, for the test that
        # reads a training page whatever order the tests run in.
        srv.fresh = _issue(cfg.config_path, name="fresh", role="annotator",
                           machine_id=FRESH)
        srv.namesake = _issue(cfg.config_path, name="dana", role="annotator")
        srv.operator = _issue(cfg.config_path, name="ops", role="admin")
        yield srv
        srv.stop()


def _call(server, token, tool, **payload):
    return requests.post(f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
                         headers={"Authorization": f"Bearer {token}"}, timeout=30)


def _pass_training(server):
    """Answer the training pages until the machine reaches annotation.

    Safe to repeat, so a test that needs the annotation phase does not depend
    on another test having run first.
    """
    for _ in range(4):
        page = _call(server, server.machine, "get_current_page").json()
        if page["phase"] != "training":
            return
        label = "positive" if page["untrusted_item"]["text"] == "Loved it." \
            else "negative"
        _call(server, server.machine, "submit_page",
              answers={"sentiment": label}, page=page.get("page"))


class TestAnswersStayOnTheServer:
    def test_a_training_question_comes_without_its_answer(self, server):
        page = _call(server, server.fresh, "get_current_page").json()
        assert page["phase"] == "training", page
        text = json.dumps(page)
        assert "correct_answers" not in text
        assert "TRAINING-EXPLANATION-LEAK" not in text
        assert page["untrusted_item"]["text"] in ("Loved it.", "Hated it.")

    def test_an_attention_check_comes_without_its_answer(self, server):
        # Pass training, then walk the items until a check is served.
        _pass_training(server)
        seen = []
        for _ in range(8):
            item = _call(server, server.machine, "get_next_item").json()
            if item.get("done") or "instance_id" not in item:
                break
            seen.append(item)
            if item["instance_id"].startswith("attn_"):
                break
            _call(server, server.machine, "submit_annotation",
                  instance_id=item["instance_id"], answers={"sentiment": "positive"})
        checks = [i for i in seen if i["instance_id"].startswith("attn_")]
        assert checks, [i.get("instance_id") for i in seen]
        for item in checks:
            assert "expected_answer" not in json.dumps(item)

    def test_the_operator_reads_the_stored_item_without_the_key(self, server):
        ids = [r["instance_id"] for r in
               _call(server, server.operator, "search_items", limit=100).json()["items"]]
        checks = [i for i in ids if i.startswith("attn_")]
        assert checks, ids
        item = _call(server, server.operator, "get_item", instance_id=checks[0])
        assert item.status_code == 200
        # The key is held by quality control, never copied into the item store.
        assert "expected_answer" not in json.dumps(item.json())
        assert item.json()["untrusted_item"]["text"] == "Pick negative."


class TestProposalsStayOnAssignedItems:
    def test_a_machine_cannot_propose_for_an_item_it_was_not_given(self, server):
        from potato.user_state_management import get_user_state_manager

        mine = get_user_state_manager().get_user_state(MACHINE).get_assigned_instance_ids()
        ids = [r["instance_id"] for r in
               _call(server, server.operator, "search_items", limit=100).json()["items"]]
        others = [i for i in ids if i not in mine]
        assert others, (ids, mine)
        r = _call(server, server.machine, "propose_annotation",
                  instance_id=others[0], answers={"sentiment": "positive"})
        assert r.status_code == 403, r.text
        assert "untrusted_item" not in r.text

    def test_a_machine_can_propose_for_its_own_item(self, server):
        _pass_training(server)
        item = _call(server, server.machine, "get_next_item").json()
        if item.get("done"):
            pytest.skip("nothing left to assign")
        r = _call(server, server.machine, "propose_annotation",
                  instance_id=item["instance_id"], answers={"sentiment": "positive"})
        assert r.status_code == 200, r.text
        assert r.json()["untrusted_item"]

    def test_a_token_without_a_machine_cannot_read_items_this_way(self, server):
        ids = [r["instance_id"] for r in
               _call(server, server.operator, "search_items", limit=100).json()["items"]]
        r = _call(server, server.namesake, "propose_annotation",
                  instance_id=ids[0], answers={"sentiment": "positive"})
        assert r.status_code == 403, r.text
        assert "untrusted_item" not in r.text


class TestATokensNameIsNotARole:
    def test_a_token_named_after_an_adjudicator_gets_no_more_than_its_role(self, server):
        r = _call(server, server.namesake, "export_data", format="json")
        assert r.status_code == 403, r.text


class TestAMachinesIdIsNotAnAccount:
    def test_a_person_cannot_register_a_declared_machine_id(self, server):
        r = requests.post(f"{server.base_url}/register",
                          data={"email": MACHINE, "pass": "pw"}, timeout=10)
        assert "That username is reserved on this task." in r.text
        assert "logout" not in r.text.lower()


class TestExportsStayInTheExportsFolder:
    @pytest.mark.parametrize("options", [
        {"corpus_dir": "/tmp", "write_into_corpus": True},
        {"synonyms": "/etc/hosts"},
        {"_task_dir": "/"},
        {"token": "hf_x"},
        {"filename": "../../escape.json"},
        {"filename": "/abs/escape.json"},
    ])
    def test_a_path_option_is_refused(self, server, options):
        r = _call(server, server.operator, "export_data", format="jsonl", options=options)
        assert r.status_code == 400, r.text

    def test_publishing_to_the_hub_is_refused(self, server):
        r = _call(server, server.operator, "export_data", format="huggingface")
        assert r.status_code == 403, r.text

    def test_an_export_reports_paths_inside_the_exports_folder(self, server):
        # An export needs at least one annotation to write.
        _pass_training(server)
        item = _call(server, server.machine, "get_next_item").json()
        if "instance_id" in item:
            _call(server, server.machine, "submit_annotation",
                  instance_id=item["instance_id"], answers={"sentiment": "positive"})
        r = _call(server, server.operator, "export_data", format="jsonl")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["files"], body
        assert all(not os.path.isabs(f) and ".." not in f for f in body["files"])


class TestIdsAreNotProbed:
    def test_a_missing_id_and_someone_elses_id_answer_alike(self, server):
        from potato.user_state_management import get_user_state_manager

        mine = get_user_state_manager().get_user_state(MACHINE).get_assigned_instance_ids()
        ids = [r["instance_id"] for r in
               _call(server, server.operator, "search_items", limit=100).json()["items"]]
        other = next(i for i in ids if i not in mine)
        for tool in ("propose_annotation", "get_annotations"):
            real = _call(server, server.machine, tool, instance_id=other,
                         answers={"sentiment": "positive"})
            fake = _call(server, server.machine, tool, instance_id="no-such-item",
                         answers={"sentiment": "positive"})
            assert real.status_code == fake.status_code, (tool, real.text, fake.text)
            assert real.json()["error"].replace(other, "ID") == \
                fake.json()["error"].replace("no-such-item", "ID")


class TestTheBridgeListsWhatMcpLists:
    """`potato mcp connect` lists the manifest's tools. It listed every tool
    the token's own set allowed, so an annotator saw the operator tools and
    got 403 calling them."""

    def _listed(self, server, token):
        r = requests.get(f"{server.base_url}/api/mcp/manifest", timeout=10,
                         headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200, r.text
        return sorted(t["name"] for t in r.json()["tools"])

    def test_an_annotator_machine_is_not_listed_operator_tools(self, server):
        listed = self._listed(server, server.machine)
        assert "submit_annotation" in listed
        for operator_tool in ("export_data", "get_item", "search_items"):
            assert operator_tool not in listed, listed

    def test_a_token_without_a_machine_is_not_listed_writing_tools(self, server):
        listed = self._listed(server, server.namesake)
        assert "submit_annotation" not in listed
        assert "propose_annotation" not in listed

    def test_the_operator_is_listed_its_tools(self, server):
        listed = self._listed(server, server.operator)
        assert {"export_data", "get_item", "search_items"} <= set(listed)


class TestExportAnswers:
    def test_output_comes_back_as_written_for_a_real_name_and_an_unknown_one(self, server):
        """Scrubbing `output` turned a real username into its pseudonym and
        left an unknown one alone, which confirmed a guessed username."""
        s = requests.Session()
        s.post(f"{server.base_url}/register",
               data={"email": "alice_real", "pass": "pw"}, timeout=10)
        _pass_training(server)
        item = _call(server, server.machine, "get_next_item").json()
        if "instance_id" in item:
            _call(server, server.machine, "submit_annotation",
                  instance_id=item["instance_id"], answers={"sentiment": "positive"})
        answers = {}
        for guess in ("alice_real", "zzz_nobody"):
            r = _call(server, server.operator, "export_data", format="jsonl",
                      output=guess)
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["output"] == guess
            assert all(guess not in f for f in body["files"]), body["files"]
            answers[guess] = body["files"]
        assert answers["alice_real"] == answers["zzz_nobody"]

    def test_an_unknown_format_is_a_400_naming_the_formats(self, server):
        r = _call(server, server.operator, "export_data", format="no-such-format")
        assert r.status_code == 400, r.text
        assert "jsonl" in r.json()["available"]
        assert "huggingface" not in r.json()["available"]
