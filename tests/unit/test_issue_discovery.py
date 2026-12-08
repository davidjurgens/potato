"""Issue discovery from judge rationales: synthesize recurring issues, map
failed examples to them (several at once), and check the mapping with people."""

import json
import re

import pytest

from potato.curation import issue_discovery as idis
from potato.experiments.models import Experiment, ExperimentResult

ISSUES = {"issues": [
    {"name": "Skips verification", "description": "Acts on an account before verifying the customer."},
    {"name": "Wrong refund amount", "description": "Refunds a different amount than the order."},
    {"name": "skips verification", "description": "duplicate in other case"},
]}


class FakeModel:
    """Synthesis: the issues above. Assignment: by words in each critique."""

    def __init__(self):
        self.prompts = []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        if "Name the recurring issues" in prompt:
            return json.dumps(ISSUES)
        failures = prompt.split("Failures:", 1)[1].split("Respond as JSON", 1)[0]
        out = []
        for line in failures.strip().splitlines():
            m = re.match(r"(\d+)\. (.*)", line)
            if not m:
                continue
            ids = []
            if "verif" in m.group(2):
                ids.append("i1")
            if "amount" in m.group(2):
                ids.append("i2")
            if "bogus" in m.group(2):
                ids.append("i9")  # not an issue: dropped
            out.append({"n": int(m.group(1)), "issues": ids})
        return json.dumps({"assignments": out})


def judge(model=None):
    from potato.evaluators.judge_calls import JudgeClient
    return JudgeClient({"evaluators": {"cache": {"enabled": False}}}, model or FakeModel())


def result(i, items):
    return ExperimentResult(example_id=f"e{i}", outputs={"messages": [
        {"role": "user", "content": f"refund order {i}"}, {"role": "assistant", "content": "Done."}]},
        results=items)


def experiment(n=30):
    results = []
    for i in range(n):
        items = [{"key": "tool_policy", "score": 1.0, "comment": "fine"}]
        if i % 3 == 0:
            items.append({"key": "unauthorized_action", "score": 0.0,
                          "comment": "It refunded before it could verify the customer.",
                          "metadata": {"evidence": "issue_refund called first"}})
        if i % 5 == 0:
            items.append({"key": "policy_adherence", "score": 0.0,
                          "comment": "The refund amount was wrong.", "metadata": {}})
        if i == 1:
            items.append({"key": "policy_adherence", "score": 0.2, "comment": "bogus complaint"})
        results.append(result(i, items))
    return Experiment(id="exp-0004", dataset_name="d", dataset_version="v", results=results)


class TestSteps:
    def test_critiques_are_the_reasons_behind_low_scores(self):
        found = idis.critiques(experiment())
        assert {c["evaluator"] for c in found} == {"unauthorized_action", "policy_adherence"}
        assert all(c["score"] < 0.5 for c in found)
        first = next(c for c in found if c["evaluator"] == "unauthorized_action")
        assert "issue_refund called first" in first["text"]
        assert idis.critiques(experiment(), keys=["policy_adherence"])[0]["evaluator"] == "policy_adherence"

    def test_synthesis_names_issues_once(self):
        issues = idis.synthesize(idis.critiques(experiment()), judge())
        assert [i["name"] for i in issues] == ["Skips verification", "Wrong refund amount"]
        assert [i["id"] for i in issues] == ["i1", "i2"]

    def test_an_example_can_show_several_issues_and_unknown_ids_are_dropped(self):
        found = idis.critiques(experiment())
        issues = idis.synthesize(found, judge())
        mapping = idis.assign(found, issues, judge())
        assert sorted(mapping["e0"]) == ["i1", "i2"]  # verification and amount
        assert mapping["e3"] == ["i1"] and mapping["e5"] == ["i2"]
        assert mapping["e1"] == []  # the bogus id was dropped

    def test_counts_over_the_system_and_per_evaluator(self):
        found = idis.critiques(experiment())
        issues = idis.synthesize(found, judge())
        c = idis.counts(found, issues, idis.assign(found, issues, judge()))
        assert c["system"] == {"i1": 10, "i2": 6}
        assert c["by_evaluator"]["unauthorized_action"]["i1"] == 10
        assert c["unassigned"] == 1

    def test_assignment_is_batched(self):
        model = FakeModel()
        found = idis.critiques(experiment(90))
        issues = idis.synthesize(found, judge(model))
        idis.assign(found, issues, judge(model))
        assigning = [p for p in model.prompts if "Failures:" in p]
        assert len(assigning) == 3  # 49 failed examples, 20 per batch


class FakeISM:
    def __init__(self):
        self.items = {}

    def has_item(self, iid):
        return iid in self.items

    def add_item(self, iid, data):
        self.items[iid] = data

    def get_item(self, iid):
        return self.items[iid]


class Manager:
    def __init__(self, tmp_path):
        self.config = {"output_annotation_dir": str(tmp_path)}

    @staticmethod
    def _resolve_base_dir(config):
        from potato.eval_datasets.manager import DatasetsManager
        return DatasetsManager._resolve_base_dir(config)


def discovered(tmp_path):
    exp = experiment()
    return exp, idis.discover(Manager(tmp_path), exp, judge())


def test_discovery_is_stored(tmp_path):
    exp, report = discovered(tmp_path)
    assert idis.load(Manager(tmp_path), "exp-0004") == json.loads(json.dumps(report))
    assert report["model"] is not None and report["threshold"] == 0.5


@pytest.mark.parametrize("kwargs, message", [
    ({"threshold": 0}, "threshold"), ({"threshold": 1.5}, "threshold"),
    ({"max_issues": 0}, "max_issues"), ({"keys": ["nothing"]}, "no low score"),
])
def test_refusals(tmp_path, kwargs, message):
    with pytest.raises(idis.IssueProblem, match=message):
        idis.discover(Manager(tmp_path), experiment(), judge(), **kwargs)


class TestReview:
    def test_mapped_pairs_and_a_sample_of_the_rest_without_the_answer(self, tmp_path):
        exp, report = discovered(tmp_path)
        items = idis.review_items(report, exp, sample_absent=0.5, seed=1)
        mapped = sum(len(ids) for ids in report["assignments"].values())
        absent = sum(len(report["assignments"]) - n for n in report["counts"]["system"].values())
        assert len(items) == mapped + sum(-(-a // 2) for a in
                                          [len(report["assignments"]) - n
                                           for n in report["counts"]["system"].values()])
        assert absent > 0
        # Nothing on an item says what the model decided.
        blob = json.dumps(items[0])
        assert "assignments" not in blob and set(items[0]["issue_review"]) == {
            "experiment_id", "example_id", "issue", "discovery"}
        assert "Skips verification" in items[0]["issue"] or "Wrong refund" in items[0]["issue"]
        assert "user: refund order" in items[0]["conversation_text"]

    def test_the_order_is_mixed_and_repeatable(self, tmp_path):
        exp, report = discovered(tmp_path)
        a = [i["id"] for i in idis.review_items(report, exp, sample_absent=0.5, seed=2)]
        assert a == [i["id"] for i in idis.review_items(report, exp, sample_absent=0.5, seed=2)]
        mapped = {idis.item_id(report, e, i) for e, ids in report["assignments"].items() for i in ids}
        # Within one issue, some pair the model left out comes before one it mapped.
        flags = [x in mapped for x in a if "-i1-" in x]
        assert True in flags and False in flags
        assert flags.index(False) < len(flags) - 1 - flags[::-1].index(True)

    def test_agreement_per_issue(self, tmp_path):
        exp, report = discovered(tmp_path)
        ism = FakeISM()
        for item in idis.review_items(report, exp, sample_absent=1.0):
            ism.add_item(item["id"], item)
        # People agree with the model except: e0 does not show i2, and e3 does.
        def read(user, iid):
            _, _, rest = iid.partition(f"exp-0004-{report['salt']}-")
            issue, _, example = rest.partition("-")
            model = issue in report["assignments"].get(example, [])
            human = model
            if (example, issue) in (("e0", "i2"), ("e3", "i2")):
                human = not model
            return {idis.SCHEME: {idis.YES if human else idis.NO: "true"}}
        summary = idis.review_summary(report, ism, ["a"], read)["issues"]
        assert summary["i1"]["agreement"] == 1.0 and summary["i1"]["confirmed"] == 10
        assert summary["i2"]["wrongly_mapped"] == 1 and summary["i2"]["missed"] == 1
        assert summary["i2"]["agreement"] < 1.0 and summary["i2"]["kappa"] is not None

    def test_the_scheme_is_required(self):
        assert "no issue_present scheme" in idis.scheme_problem({})


def test_a_task_reviewing_issues_does_not_cap_annotators_at_the_boot_count():
    from potato.flask_server import _default_max_annotations_per_user

    class ISM:
        def get_instance_ids(self):
            return ["practice"]
    scheme = {"annotation_type": "radio", "name": idis.SCHEME, "labels": [idis.YES, idis.NO]}
    assert _default_max_annotations_per_user({"annotation_schemes": [scheme]}, ISM()) == -1


def test_a_new_discovery_does_not_inherit_the_old_reviews(tmp_path):
    """Issue ids restart at i1 on every discovery; the old items and votes
    must not count for the new i1."""
    exp, first = discovered(tmp_path)
    ism = FakeISM()
    from potato.redteam.review import enqueue
    enqueue({}, ism, idis.review_items(first, exp))
    second = idis.discover(Manager(tmp_path), exp, judge())
    assert second["salt"] != first["salt"]
    added = enqueue({}, ism, idis.review_items(second, exp))
    assert added["added"] > 0 and added["already_queued"] == 0
    votes = lambda user, iid: {idis.SCHEME: {idis.YES: "true"}} if first["salt"] in iid else {}
    summary = idis.review_summary(second, ism, ["a"], votes)["issues"]
    assert all(entry["reviewed"] == 0 for entry in summary.values())
