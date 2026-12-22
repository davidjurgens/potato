"""
The model-review audit: a random sample of the prelabelled and the empty
items, fixed by a seeded hash, mixed into the worst-first queue, and scored
from the answers people save, so the model's accuracy is measured without the
worst-first bias.
"""

import pytest

from potato import model_review as mr

RADIO = {"annotation_type": "radio", "name": "sentiment",
         "labels": ["positive", "negative"], "description": "d"}
BOXES = {"annotation_type": "image_annotation", "name": "objects",
         "labels": ["person", "car"], "tools": ["bbox"], "description": "d"}


class Item:
    def __init__(self, data):
        self.data = data

    def get_data(self):
        return self.data


class ISM:
    def __init__(self, items):
        self.items = items

    def iter_items(self):
        return [(i, Item(d)) for i, d in self.items.items()]

    def get_instance_ids(self):
        return list(self.items)

    def get_item(self, iid):
        return Item(self.items[iid]) if iid in self.items else None


class User:
    def __init__(self, uid, answers):
        self.user_id = uid
        self.answers = answers

    def get_annotated_instance_ids(self):
        return set(self.answers)

    def get_label_annotations(self, iid):
        return self.answers.get(iid) or {}

    def get_presentation_order(self, iid):
        return {}


class USM:
    def __init__(self, users):
        self.users = users

    def get_all_users(self):
        return self.users


@pytest.fixture(autouse=True)
def no_qc(monkeypatch):
    import potato.model_validation.report as report
    monkeypatch.setattr(report, "_is_qc", lambda iid: False)


def _summaries(items, schemes=("sentiment",)):
    return [mr.summarize_predictions(i, d, "predictions", list(schemes))
            for i, d in items.items()]


def radio(label):
    return {"sentiment": {label: True}}


# --------------------------------------------------------------------------
# The sample
# --------------------------------------------------------------------------

def test_the_sample_is_fixed_and_grows_with_the_rate():
    ids = [f"i{k}" for k in range(2000)]
    s10 = {i for i in ids if mr.sample_fraction(i, 0, "prelabelled") < 0.1}
    s20 = {i for i in ids if mr.sample_fraction(i, 0, "prelabelled") < 0.2}
    assert 150 < len(s10) < 250 and s10 < s20
    again = {i for i in ids if mr.sample_fraction(i, 0, "prelabelled") < 0.1}
    assert again == s10
    other_seed = {i for i in ids if mr.sample_fraction(i, 1, "prelabelled") < 0.1}
    assert other_seed != s10


def test_interleave_spreads_one_list_through_another():
    out = mr.interleave(list("abcdefgh"), ["X", "Y"], 0.25)
    assert sorted(out) == sorted(list("abcdefgh") + ["X", "Y"])
    assert out.index("X") == 3 and out.index("Y") == 7
    assert mr.interleave([], ["X"], 0.25) == ["X"]
    assert mr.interleave(["a"], [], 0.5) == ["a"]


def _project(n=200, empty_every=4):
    items = {}
    for k in range(n):
        iid = f"i{k:03d}"
        if k % empty_every == 0:
            items[iid] = {"text": "t"}
        else:
            items[iid] = {"text": "t", "predictions": {
                "sentiment": {"label": "positive", "confidence": k / n}}}
    return items


def test_the_serving_order_mixes_in_audited_items_from_both_pools():
    items = _project()
    config = {"model_review": {"audit_rate": 0.2, "empty_rate": 0.2, "audit_share": 0.25}}
    summaries = _summaries(items)
    order = mr.serving_order(summaries, config)
    sample = mr.audit_sample(summaries, mr.review_settings(config))
    empty = {s.instance_id for s in summaries if s.empty}
    # Every prelabelled item is served, and of the empty ones only the sampled.
    assert set(order) == {s.instance_id for s in summaries if not s.empty} | set(sample["empty"])
    assert set(sample["empty"]) <= empty and sample["empty"]
    # One in four of the first served items is from the audit.
    head = order[:40]
    audited = set(sample["prelabelled"]) | set(sample["empty"])
    assert sum(i in audited for i in head) == 10
    # The rest is least confident first.
    worst = [i for i in order if i not in audited]
    assert worst == [i for i in mr.review_order(summaries) if i not in audited]


def test_audit_share_zero_is_plain_worst_first_then_the_sample():
    items = _project(40)
    config = {"model_review": {"audit_share": 0, "audit_rate": 0.5, "empty_rate": 0}}
    summaries = _summaries(items)
    order = mr.serving_order(summaries, config)
    sample = mr.audit_sample(summaries, mr.review_settings(config))
    n = len(order) - len(sample["prelabelled"])
    assert set(order[n:]) == set(sample["prelabelled"])


# --------------------------------------------------------------------------
# Scoring the audit
# --------------------------------------------------------------------------

def test_the_audit_estimates_accuracy_without_the_worst_first_bias():
    """The model is wrong exactly on its least confident quarter. Reviewing
    worst first finds mostly errors; the audit finds the true rate."""
    n = 400
    items, users = {}, {}
    for k in range(n):
        iid = f"i{k:03d}"
        conf = k / n
        items[iid] = {"text": "t", "predictions": {
            "sentiment": {"label": "positive", "confidence": conf}}}
        truth = "negative" if conf < 0.25 else "positive"
        users[iid] = radio(truth)
    config = {"annotation_schemes": [RADIO],
              "model_review": {"audit_rate": 0.25, "empty_rate": 0.0}}
    summaries = _summaries(items)
    sample = mr.audit_sample(summaries, mr.review_settings(config))
    # People answered the sample, and the worst-first head.
    head = mr.review_order(summaries)[:60]
    answered = set(sample["prelabelled"]) | set(head)
    usm = USM([User("ann", {i: users[i] for i in answered})])
    report = mr.audit_report(ISM(items), config, summaries, usm=usm)
    entry = report["schemes"]["sentiment"]
    assert entry["prelabelled"]["n_answered"] == len(sample["prelabelled"])
    assert entry["accuracy"] == pytest.approx(0.75, abs=0.08)
    lo, hi = entry["prelabelled"]["interval"]
    assert lo < 0.75 < hi
    # The worst-first head alone would have said almost nothing is right.
    head_right = sum(users[i] == radio("positive") for i in head) / len(head)
    assert head_right < 0.1


def test_the_empty_pool_counts_what_the_model_missed():
    items = {"p1": {"predictions": {"objects": [
                 {"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.2, 0.2]}]}},
             "e1": {"predictions": {"objects": []}},
             "e2": {},
             "e3": {}}
    config = {"annotation_schemes": [BOXES],
              "model_review": {"audit_rate": 1.0, "empty_rate": 1.0}}
    box = lambda label, x: {"type": "bbox", "label": label, "coordinates": {
        "x": x, "y": 0.1, "width": 0.2, "height": 0.2}}
    import json
    stored = lambda *objs: {"objects": {"_data": json.dumps(list(objs))}}
    usm = USM([User("ann", {
        "p1": stored(box("person", 0.1), box("car", 0.6)),   # kept one, added one
        "e1": stored(box("car", 0.3)),                        # the model missed it
        "e2": stored(),                                       # nothing there: right
        "e3": stored(box("car", 0.5))})])                     # missed, no predictions key
    summaries = _summaries(items, ("objects",))
    report = mr.audit_report(ISM(items), config, summaries, usm=usm)
    entry = report["schemes"]["objects"]
    assert entry["empty"]["n_answered"] == 3
    assert entry["empty"]["accuracy"] == pytest.approx(1 / 3)
    counts = entry["objects"]["estimated_counts"]
    assert counts == {"kept": 1.0, "relabelled": 0.0, "deleted": 0.0, "added": 3.0}
    assert entry["objects"]["precision"] == 1.0
    assert entry["objects"]["recall"] == pytest.approx(1 / 4)


def test_an_item_prelabelled_for_another_scheme_is_not_scored_here():
    items = {f"p{k}": {"predictions": {"objects": []}} for k in range(5)}
    config = {"annotation_schemes": [RADIO, BOXES],
              "model_review": {"audit_rate": 1.0, "empty_rate": 1.0}}
    usm = USM([User("ann", {i: radio("positive") for i in items})])
    summaries = _summaries(items, ("sentiment", "objects"))
    report = mr.audit_report(ISM(items), config, summaries, usm=usm)
    # The model said nothing about sentiment: no sentiment accuracy to report.
    assert "sentiment" not in report["schemes"]


def test_object_counts_are_scaled_by_the_sampling_rate():
    items = {f"p{k}": {"predictions": {"objects": [
        {"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.2, 0.2]}]}}
        for k in range(200)}
    config = {"annotation_schemes": [BOXES],
              "model_review": {"audit_rate": 0.1, "empty_rate": 0.0}}
    import json
    stored = {"objects": {"_data": json.dumps([{"type": "bbox", "label": "person",
                                                "coordinates": {"x": 0.1, "y": 0.1,
                                                                "width": 0.2,
                                                                "height": 0.2}}])}}
    summaries = _summaries(items, ("objects",))
    sample = mr.audit_sample(summaries, mr.review_settings(config))["prelabelled"]
    for answered in (sample, sample[: len(sample) // 2]):
        usm = USM([User("ann", {i: stored for i in answered})])
        entry = mr.audit_report(ISM(items), config, summaries, usm=usm)["schemes"]["objects"]
        # 200 boxes, all kept, however much of the sample has been answered.
        assert entry["objects"]["estimated_counts"]["kept"] == pytest.approx(200)
        assert entry["prelabelled"]["population"] == 200


def test_nothing_answered_means_no_estimate():
    items = _project(20)
    config = {"annotation_schemes": [RADIO]}
    report = mr.audit_report(ISM(items), config, _summaries(items), usm=USM([]))
    assert report["schemes"] == {}


# --------------------------------------------------------------------------
# The disagreement queue
# --------------------------------------------------------------------------

def test_disagreement_lists_items_people_dispute():
    items = {k: {"predictions": {"sentiment": "positive"}} for k in ("a", "b", "c", "d")}
    usm = USM([User("u1", {"a": radio("negative"), "b": radio("positive"),
                           "c": radio("positive"), "d": radio("negative")}),
               User("u2", {"a": radio("negative"), "b": radio("positive"),
                           "c": radio("negative")})])
    config = {"annotation_schemes": [RADIO]}
    queue = mr.disagreement_queue(ISM(items), config, _summaries(items), usm=usm)
    assert [(r["instance_id"], r["disagree_with_model"], r["people_disagree"])
            for r in queue] == [("a", ["u1", "u2"], False), ("c", ["u2"], True),
                                ("d", ["u1"], False)]


# --------------------------------------------------------------------------
# The project summary and the config
# --------------------------------------------------------------------------

def test_the_summary_carries_the_audit_and_says_why_precision_is_low(tmp_path):
    items = _project(20)
    config = {"annotation_schemes": [RADIO], "task_dir": str(tmp_path),
              "annotation_task_name": "t"}
    out = mr.summarize_project(ISM(items), config, usm=USM([]))
    assert "understates" in out["metrics"]["precision_note"]
    assert set(out["audit"]["sample"]) == {"prelabelled", "empty"}
    assert out["audit"]["settings"]["audit_rate"] == 0.1
    assert out["disagreement"] == []
    assert len(out["serving_order"]) >= len(out["queue"])


@pytest.mark.parametrize("block,needle", [
    ({"audit_rate": 1.5}, "audit_rate must be a number from 0 to 1"),
    ({"audit_share": "x"}, "audit_share must be a number"),
    ({"seed": 1.5}, "seed must be a whole number"),
    ({"audt_rate": 0.1}, "model_review.audt_rate is not a setting"),
    ("yes", "must be a mapping"),
])
def test_bad_settings_are_named(block, needle):
    from potato.server_utils.config_module import (ConfigValidationError,
                                                   validate_model_review_config)
    with pytest.raises(ConfigValidationError, match=needle):
        validate_model_review_config({"model_review": block})



def test_a_null_setting_falls_back_to_the_default():
    """`audit_rate:` with no value is null: assignment must keep working."""
    settings = mr.review_settings({"model_review": {"audit_rate": None, "seed": "x",
                                                    "empty_rate": 7}})
    assert settings == mr.REVIEW_DEFAULTS
    from potato.server_utils.config_module import (ConfigValidationError,
                                                   validate_model_review_config)
    with pytest.raises(ConfigValidationError, match="audit_rate must be a number"):
        validate_model_review_config({"model_review": {"audit_rate": None}})


def test_each_scheme_stands_for_its_own_items():
    """Items prelabelled for boxes only are not part of the sentiment
    population, so they do not dilute its weighting."""
    items = {f"b{k}": {"predictions": {"objects": [
        {"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.2, 0.2]}]}} for k in range(30)}
    items.update({f"s{k}": {"predictions": {"sentiment": "positive"}} for k in range(10)})
    config = {"annotation_schemes": [RADIO, BOXES],
              "model_review": {"audit_rate": 1.0, "empty_rate": 0.0}}
    usm = USM([User("ann", {f"s{k}": radio("positive") for k in range(10)})])
    summaries = _summaries(items, ("sentiment", "objects"))
    entry = mr.audit_report(ISM(items), config, summaries, usm=usm)["schemes"]["sentiment"]
    assert entry["prelabelled"]["population"] == 10
    assert entry["empty"]["population"] == 0     # a radio has no "nothing" answer


def test_rate_one_samples_every_item():
    ids = [f"x{k}" for k in range(5000)]
    assert all(mr.sample_fraction(i, 0, "empty") < 1.0 for i in ids)


def test_the_summary_says_when_empty_items_go_unserved(tmp_path):
    items = {f"e{k}": {"text": "t"} for k in range(50)}
    config = {"annotation_schemes": [RADIO], "task_dir": str(tmp_path),
              "annotation_task_name": "t"}
    out = mr.summarize_project(ISM(items), config, usm=USM([]))
    assert "not served" in out["audit"]["unserved_note"] or "does not serve" in \
        out["audit"]["unserved_note"]


def test_a_failed_disagreement_queue_is_reported_not_empty(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(mr, "disagreement_queue", boom)
    out = mr.summarize_project(ISM(_project(10)), {"annotation_schemes": [RADIO],
                                                  "task_dir": str(tmp_path)}, usm=USM([]))
    assert "error" in out["disagreement"]


def test_assignment_reuses_summaries_until_the_data_changes(monkeypatch):
    from potato.item_state_management import ItemStateManager
    calls = []
    real = mr.summarize_predictions

    def counting(*a, **k):
        calls.append(a[0])
        return real(*a, **k)
    monkeypatch.setattr(mr, "summarize_predictions", counting)

    class Item:
        def __init__(self, data):
            self.item_data = data

    ism = ItemStateManager.__new__(ItemStateManager)
    item = Item({"predictions": {"sentiment": "positive"}})
    first = ism._review_summary(mr, "i1", item, item.item_data, "predictions", ["sentiment"])
    again = ism._review_summary(mr, "i1", item, item.item_data, "predictions", ["sentiment"])
    assert again is first and calls == ["i1"]
    # set_prediction and its kin install a new dict: summarised again.
    item.item_data = {"predictions": {}}
    fresh = ism._review_summary(mr, "i1", item, item.item_data, "predictions", ["sentiment"])
    assert fresh.empty and calls == ["i1", "i1"]
