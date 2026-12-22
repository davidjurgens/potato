"""potato.model_validation: a model run scored against people, with people's
agreement as the ceiling.

The numbers here are worked by hand from small studies, so a failure says
which definition moved. A model is compared with each person on an item
(weight 1/k), people with each other on the same items, and machine raters,
quality-control items and a run's own training items are never counted.
"""

import json

import pytest

from potato.model_validation import build_report, list_runs, load_run

RADIO = {"annotation_type": "radio", "name": "sentiment",
         "labels": ["positive", "negative", "neutral"], "description": "d"}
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

    def get_instance_ids(self):
        return list(self.items)

    def get_item(self, iid):
        return Item(self.items[iid])


class User:
    def __init__(self, uid, answers, origin=None):
        self.user_id = uid
        self.answers = answers
        if origin:
            self.origin = origin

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


def radio(label):
    return {"sentiment": {label: True}}


@pytest.fixture(autouse=True)
def no_qc(monkeypatch):
    import potato.model_validation.report as report
    monkeypatch.setattr(report, "_is_qc", lambda iid: iid.startswith("qc"))


def study(preds, people, extra_items=None):
    items = {iid: {"id": iid, "predictions": {"sentiment": p}} for iid, p in preds.items()}
    items.update(extra_items or {})
    users = [User(uid, {iid: radio(lbl) for iid, lbl in answers.items()})
             for uid, answers in people.items()]
    config = {"annotation_schemes": [RADIO], "task_dir": "/nonexistent"}
    return config, USM(users), ISM(items)


def test_the_model_against_each_person_and_the_ceiling():
    # i1: model right for both; i2: model agrees with a only; i3: one person.
    config, usm, ism = study(
        {"i1": "positive", "i2": {"label": "negative", "confidence": 0.6}, "i3": "neutral"},
        {"a": {"i1": "positive", "i2": "negative", "i3": "positive"},
         "b": {"i1": "positive", "i2": "neutral"}})
    s = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["sentiment"]
    # Items count once: (1 + 0.5 + 0) / 3.
    assert s["model_accuracy"] == pytest.approx(0.5)
    # People: i1 agree, i2 disagree; i3 has one person.
    assert s["ceiling_accuracy"] == pytest.approx(0.5)
    assert s["n_items_with_two_people"] == 2
    # Gap on the items with two people: (1-1) and (0.5-0).
    assert s["accuracy_gap_to_ceiling"] == pytest.approx(0.25)


def test_per_class_and_confusion_are_weighted_per_item():
    config, usm, ism = study({"i1": "positive", "i2": "negative"},
                             {"a": {"i1": "positive", "i2": "positive"},
                              "b": {"i1": "positive", "i2": "negative"}})
    d = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["sentiment"]["detail"]
    assert d["confusion"] == {"positive": {"positive": 1.0}, "negative": {"positive": 0.5, "negative": 0.5}}
    pos = d["per_class"]["positive"]
    assert pos["precision"] == 1.0 and pos["recall"] == pytest.approx(1 / 1.5)
    assert d["per_class"]["negative"]["precision"] == 0.5


def test_machines_qc_items_and_training_items_are_not_counted(monkeypatch):
    config, usm, ism = study({"i1": "positive", "qc1": "positive"},
                             {"a": {"i1": "negative", "qc1": "positive"}})
    usm.users.append(User("bot", {"i1": radio("positive")}, origin={"kind": "model", "model": "m"}))
    import potato.annotator_origin as ao
    monkeypatch.setattr(ao, "is_machine", lambda u: getattr(u, "origin", None) is not None)
    s = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["sentiment"]
    assert s["n_items"] == 1 and s["model_accuracy"] == 0.0


def test_calibration_needs_ten_scored_items():
    preds = {f"i{n}": {"label": "positive", "confidence": 0.9} for n in range(12)}
    people = {"a": {f"i{n}": ("positive" if n < 9 else "negative") for n in range(12)}}
    config, usm, ism = study(preds, people)
    cal = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["sentiment"]["calibration"]
    assert cal["coverage"] == 1.0 and cal["n"] == 12
    # All at 0.9, 9 of 12 right: ECE = |0.75 - 0.9|.
    assert cal["ece"] == pytest.approx(0.15)
    few = build_report(*study({"i1": {"label": "positive", "confidence": 0.9}},
                              {"a": {"i1": "positive"}}), "field:predictions", n_boot=0)
    assert "ece" not in few["schemes"]["sentiment"]["calibration"]


def test_intervals_slices_and_comparison():
    preds = {f"i{n}": "positive" for n in range(20)}
    people = {"a": {f"i{n}": ("positive" if n % 2 else "negative") for n in range(20)},
              "b": {f"i{n}": "positive" for n in range(20)}}
    extra = {}
    config, usm, ism = study(preds, people)
    for n in range(20):
        ism.items[f"i{n}"]["genre"] = "news" if n < 10 else "fiction"
        ism.items[f"i{n}"]["better"] = {"sentiment": "positive" if n % 2 else "negative"}
    r = build_report(config, usm, ism, "field:predictions", slice_field="genre", n_boot=200)
    s = r["schemes"]["sentiment"]
    lo, hi = s["intervals"]["model_accuracy"]
    assert lo <= s["model_accuracy"] <= hi
    assert set(s["by_slice"]["slices"]) == {"news", "fiction"}
    assert s["by_slice"]["slices"]["news"]["n_items"] == 10


def test_training_runs_leave_out_their_training_items(monkeypatch, tmp_path):
    import potato.model_validation.runs as runs

    class Stored:
        run_id, trainer, created_at, status = "r1", "sklearn-text", 1.0, "success"
        artifact_dir, model_version, schema_names = str(tmp_path), "v1", ["sentiment"]

    (tmp_path / "predictions.jsonl").write_text("\n".join(json.dumps(
        {"instance_id": i, "schema_name": "sentiment", "payload": {"label": "positive"}})
        for i in ("i1", "i2")))
    monkeypatch.setattr("potato.training.store.load_run", lambda config, rid: Stored())
    monkeypatch.setattr("potato.training.store.run_item_splits",
                        lambda config, rid: {"i1": "train", "i2": "test"})
    config, usm, ism = study({}, {"a": {"i1": "positive", "i2": "negative"}},
                             extra_items={"i1": {}, "i2": {}})
    run = load_run(config, ism, "training:r1")
    assert run.excluded == {"i1"}
    s = build_report(config, usm, ism, "training:r1", n_boot=0)["schemes"]["sentiment"]
    assert s["n_items"] == 1 and s["model_accuracy"] == 0.0


def test_runs_are_listed_and_unknown_runs_refused():
    config, usm, ism = study({"i1": "positive"}, {})
    assert [r["key"] for r in list_runs(config, ism)][:1] == ["field:predictions"]
    with pytest.raises(ValueError):
        load_run(config, ism, "nope:x")


def test_boxes_get_average_precision_from_their_scores():
    config = {"annotation_schemes": [BOXES], "task_dir": "/nonexistent"}
    box = {"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.3, 0.3]}
    stored = {"objects": {"_data": json.dumps([{"type": "bbox", "label": "person", "coordinates": {
        "x": 0.1, "y": 0.1, "width": 0.3, "height": 0.3}}])}}
    ism = ISM({"i1": {"predictions": {"objects": [dict(box, score=0.9),
                                                  {"type": "bbox", "label": "car",
                                                   "bbox": [0.6, 0.6, 0.2, 0.2], "score": 0.2}]}}})
    usm = USM([User("a", {"i1": stored})])
    d = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["objects"]["detail"]
    assert d["mAP_50"] is not None and d["per_class_ap_50"]["person"] == 1.0


def test_per_item_rows_for_the_export():
    config, usm, ism = study({"i1": "positive"}, {"a": {"i1": "positive"}})
    r = build_report(config, usm, ism, "field:predictions", n_boot=0, per_item=True)
    [row] = r["schemes"]["sentiment"]["per_item"]
    assert row["prediction"] == "positive" and row["people"] == {"a": "positive"}


def test_the_exporter_writes_json_markdown_and_rows(tmp_path):
    """Through ExportContext, as `python -m potato.export -f model_validation`
    runs it: export records carry `_origin`, and a machine rater's record is
    not a person."""
    from potato.export.base import ExportContext
    from potato.export.model_validation_exporter import ModelValidationExporter
    items = {f"i{n}": {"id": f"i{n}", "predictions": {"sentiment": {"label": "positive",
                                                                      "confidence": 0.8}}}
             for n in range(3)}
    annotations = [{"instance_id": f"i{n}", "user_id": "a", "_origin": {"kind": "human"},
                    "labels": {"sentiment": {"positive" if n else "negative": "true"}}}
                   for n in range(3)]
    annotations.append({"instance_id": "i0", "user_id": "bot",
                        "_origin": {"kind": "model", "model": "m"},
                        "labels": {"sentiment": {"positive": "true"}}})
    from tests.helpers.test_utils import create_test_directory
    out = create_test_directory("model_validation_export")
    ctx = ExportContext(config={"annotation_schemes": [RADIO], "task_dir": out},
                        annotations=annotations, items=items, schemas=[RADIO], output_dir=out)
    result = ModelValidationExporter().export(ctx, out, {"n_boot": 0})
    assert result.success, result.errors
    report = json.load(open(f"{out}/model_validation.json"))
    s = report["schemes"]["sentiment"]
    assert s["model_accuracy"] == pytest.approx(2 / 3)
    rows = open(f"{out}/model_validation_items.csv").read().splitlines()
    assert len(rows) == 4 and "bot" not in "".join(rows)
    assert "Model accuracy against each person" in open(f"{out}/model_validation.md").read()


# --------------------------------------------------------------------------
# Review fixes (potato-skill, Phase V batch 1)
# --------------------------------------------------------------------------

def _boxes_study(people_for_x):
    """Item X: the model's box is right (score .5); item Y: wrong (score .9)."""
    config = {"annotation_schemes": [BOXES], "task_dir": "/nonexistent"}

    def stored(*boxes):
        return {"objects": {"_data": json.dumps([{"type": "bbox", "label": "person", "coordinates": {
            "x": b[0], "y": b[1], "width": b[2], "height": b[3]}} for b in boxes])}}
    right = (0.1, 0.1, 0.3, 0.3)
    ism = ISM({"X": {"predictions": {"objects": [{"type": "bbox", "label": "person",
                                                  "bbox": list(right), "score": 0.5}]}},
               "Y": {"predictions": {"objects": [{"type": "bbox", "label": "person",
                                                  "bbox": [0.6, 0.6, 0.2, 0.2], "score": 0.9}]}}})
    users = [User(f"x{n}", {"X": stored(right)}) for n in range(people_for_x)]
    users.append(User("y0", {"Y": stored(right)}))
    return config, USM(users), ism


def test_ap_counts_each_item_once():
    """Five people on X used to give X five copies of the model's boxes."""
    one = build_report(*_boxes_study(1), "field:predictions", n_boot=0)["schemes"]["objects"]["detail"]
    five = build_report(*_boxes_study(5), "field:predictions", n_boot=0)["schemes"]["objects"]["detail"]
    assert one["mAP_50"] == pytest.approx(five["mAP_50"])


def test_ap_does_not_depend_on_user_ids():
    config = {"annotation_schemes": [BOXES], "task_dir": "/nonexistent"}
    box = [0.1, 0.1, 0.3, 0.3]
    drew = {"objects": {"_data": json.dumps([{"type": "bbox", "label": "person", "coordinates": {
        "x": 0.1, "y": 0.1, "width": 0.3, "height": 0.3}}])}}
    nothing = {"objects": {"_data": "[]"}}
    ism = ISM({"i1": {"predictions": {"objects": [{"type": "bbox", "label": "person",
                                                   "bbox": box, "score": 0.8}]}}})
    a = build_report(config, USM([User("a", {"i1": nothing}), User("b", {"i1": drew})]), ism,
                     "field:predictions", n_boot=0)["schemes"]["objects"]["detail"]["mAP_50"]
    b = build_report(config, USM([User("b", {"i1": nothing}), User("a", {"i1": drew})]), ism,
                     "field:predictions", n_boot=0)["schemes"]["objects"]["detail"]["mAP_50"]
    assert a == pytest.approx(b)


def test_intervals_count_only_the_items_a_figure_uses():
    # 30 predicted items, 5 answered by one person, 3 by two.
    preds = {f"i{n}": "positive" for n in range(30)}
    people = {"a": {f"i{n}": "positive" for n in range(8)}, "b": {f"i{n}": "negative" for n in range(3)}}
    s = build_report(*study(preds, people), "field:predictions", n_boot=200)["schemes"]["sentiment"]
    assert s["intervals"] == {}
    people = {"a": {f"i{n}": "positive" for n in range(12)}, "b": {f"i{n}": "negative" for n in range(3)}}
    s = build_report(*study(preds, people), "field:predictions", n_boot=200)["schemes"]["sentiment"]
    assert "model_accuracy" in s["intervals"] and "ceiling_accuracy" not in s["intervals"]


def test_nan_and_numeric_text_slices():
    preds = {f"i{n}": "positive" for n in range(13)}
    config, usm, ism = study(preds, {"a": {f"i{n}": "positive" for n in range(13)}})
    for n in range(13):
        ism.items[f"i{n}"]["length"] = float("nan") if n >= 11 else n
    slices = build_report(config, usm, ism, "field:predictions", slice_field="length",
                          n_boot=0)["schemes"]["sentiment"]["by_slice"]
    assert slices["quartiles"] and slices["slices"]["(missing)"]["n_items"] == 2
    assert all("nan" not in k for k in slices["slices"])
    for n in range(13):
        ism.items[f"i{n}"]["length"] = str(n)
    slices = build_report(config, usm, ism, "field:predictions", slice_field="length",
                          n_boot=0)["schemes"]["sentiment"]["by_slice"]
    assert slices["quartiles"]


def test_a_dict_bbox_is_read_and_a_bad_one_does_not_sink_the_report():
    config = {"annotation_schemes": [BOXES, RADIO], "task_dir": "/nonexistent"}
    stored = {"objects": {"_data": json.dumps([{"type": "bbox", "label": "person", "coordinates": {
        "x": 0.1, "y": 0.1, "width": 0.3, "height": 0.3}}])}, "sentiment": {"positive": True}}
    ism = ISM({"i1": {"predictions": {
        "objects": [{"type": "bbox", "label": "person", "bbox": {"x": .1, "y": .1, "width": .3, "height": .3}},
                    {"type": "bbox", "label": "person", "bbox": "nonsense"}],
        "sentiment": "positive"}}})
    r = build_report(config, USM([User("a", {"i1": stored})]), ism, "field:predictions", n_boot=0)
    assert r["schemes"]["objects"]["model_accuracy"] == 1.0
    assert r["schemes"]["sentiment"]["model_accuracy"] == 1.0


@pytest.mark.parametrize("payload", [["neutral"], {"value": {"label": "neutral"}}, {"labels": ["neutral"]},
                                     {"positive": 0.2, "neutral": 0.8}])
def test_wrapped_labels_resolve(payload):
    s = build_report(*study({"i1": payload}, {"a": {"i1": "neutral"}}), "field:predictions",
                     n_boot=0)["schemes"]["sentiment"]
    assert s["model_accuracy"] == 1.0 and s["n_unresolved_predictions"] == 0


def test_unresolved_and_null_predictions_count_wrong_and_are_reported():
    s = build_report(*study({"i1": {"positive": 0.2, "zzz": 0.8}, "i2": None, "i3": "positive"},
                            {"a": {"i1": "positive", "i2": "positive", "i3": "positive", "i4": "positive"}}),
                     "field:predictions", n_boot=0)["schemes"]["sentiment"]
    assert s["n_items_with_people"] == 3 and s["model_accuracy"] == pytest.approx(1 / 3)
    assert s["n_unresolved_predictions"] == 2 and "count as wrong" in s["notes"][0]


def test_coverage_counts_answered_items_the_run_did_not_predict():
    config, usm, ism = study({"i1": "positive"}, {"a": {"i1": "positive"}},
                             extra_items={"i2": {"id": "i2"}})
    usm.users[0].answers["i2"] = radio("negative")
    cov = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["sentiment"]["coverage"]
    assert cov == {"items_people_answered": 2, "of_them_predicted": 1, "coverage": 0.5}


def test_likert_floats_match():
    config = {"annotation_schemes": [{"annotation_type": "likert", "name": "q", "size": 5,
                                      "description": "d"}], "task_dir": "/nonexistent"}
    ism = ISM({"i1": {"predictions": {"q": 3.0}}})
    usm = USM([User("a", {"i1": {"q": {"3": "3"}}})])
    assert build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["q"]["model_accuracy"] == 1.0


def test_item_level_and_training_confidences_are_used(tmp_path, monkeypatch):
    preds = {f"i{n}": "positive" for n in range(10)}
    config, usm, ism = study(preds, {"a": {f"i{n}": "positive" for n in range(10)}})
    for n in range(10):
        ism.items[f"i{n}"]["predictions"]["confidence"] = 0.92
    cal = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["sentiment"]["calibration"]
    assert cal["n"] == 10 and cal["ece"] == pytest.approx(0.08)
    from potato.model_validation.runs import Run, _read_predictions_file
    path = tmp_path / "predictions.jsonl"
    path.write_text(json.dumps({"instance_id": "i1", "schema_name": "sentiment",
                                "payload": {"label": "positive"}, "confidence": 0.7}))
    run = Run(key="training:x", origin="training run")
    _read_predictions_file(str(path), run)
    assert run.confidences == {("i1", "sentiment"): 0.7}


def test_ece_interval_follows_the_seed_and_n_boot():
    preds = {f"i{n}": {"label": "positive", "confidence": 0.5 + n / 40} for n in range(20)}
    people = {"a": {f"i{n}": ("positive" if n % 3 else "negative") for n in range(20)}}
    cal = lambda **kw: build_report(*study(preds, people), "field:predictions", **kw)["schemes"]["sentiment"]["calibration"]
    assert "ece_ci" not in cal(n_boot=0)
    assert cal(n_boot=200, seed=1)["ece_ci"] != cal(n_boot=200, seed=2)["ece_ci"]


def test_only_the_configured_field_is_a_field_run():
    config, usm, ism = study({"i1": "positive"}, {})
    with pytest.raises(ValueError, match="use field:predictions"):
        load_run(config, ism, "field:other")


# --------------------------------------------------------------------------
# Spans
# --------------------------------------------------------------------------

NER = {"annotation_type": "span", "name": "ner", "labels": ["PER", "LOC"], "description": "d"}


class SpanPerson(User):
    """A person whose answers are spans, in the span store, not labels."""

    def __init__(self, uid, spans, nothing=()):
        super().__init__(uid, {})
        self.spans = spans
        self.nothing = set(nothing)
        self.saved = self.nothing | set(spans)

    def get_nothing_schemas(self, iid):
        return {"ner"} if iid in self.nothing else set()

    def get_annotated_instance_ids(self):
        return set(self.saved)

    def has_annotated(self, iid):
        return iid in self.saved

    def get_span_annotations(self, iid):
        from potato.item_state_management import SpanAnnotation
        return {SpanAnnotation("ner", lbl, lbl, s, e): True for s, e, lbl in self.spans.get(iid, [])}


def span_study():
    """i1: model exact for a, half for b. i2: model marks nothing; a ticked
    "nothing to mark", b marked one span. i3: one person, model right."""
    items = {
        "i1": {"id": "i1", "predictions": {"ner": [
            {"start": 0, "end": 3, "label": "PER", "score": 0.9},
            {"start": 7, "end": 12, "label": "LOC", "score": 0.6}]}},
        "i2": {"id": "i2", "predictions": {"ner": {"spans": [], "confidence": 0.5}}},
        "i3": {"id": "i3", "predictions": {"ner": [{"start": 0, "end": 4, "label": "LOC"}]}},
    }
    people = [SpanPerson("a", {"i1": [(0, 3, "PER"), (7, 12, "LOC")], "i3": [(0, 4, "LOC")]},
                         nothing={"i2"}),
              SpanPerson("b", {"i1": [(0, 3, "PER"), (7, 10, "LOC")], "i2": [(4, 9, "PER")]})]
    config = {"annotation_schemes": [NER], "task_dir": "/nonexistent"}
    return config, USM(people), ISM(items)


def test_spans_are_scored_against_each_person_and_each_other():
    config, usm, ism = span_study()
    s = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["ner"]
    assert s["family"] == "span" and s["n_items_with_people"] == 3
    # Exact match per item: i1 (1 + 0)/2, i2 (1 + 0)/2, i3 1 -> 2/3.
    assert s["model_accuracy"] == pytest.approx(2 / 3)
    # People agree on neither i1 nor i2.
    assert s["ceiling_accuracy"] == 0.0 and s["n_items_with_two_people"] == 2
    # Agreement is mean span F1: i1 (1 + .5)/2, i2 (1 + 0)/2, i3 1.
    assert s["model_agreement"] == pytest.approx((0.75 + 0.5 + 1) / 3)
    assert any("exactly the spans" in n for n in s["notes"])
    # i3's prediction has no score.
    assert s["calibration"]["n"] == 2


def test_span_f1_is_micro_over_spans_weighted_per_item():
    config, usm, ism = span_study()
    d = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["ner"]["detail"]
    exact = d["span_f1"]["exact"]["model_vs_people"]
    # Weighted (1/k) counts. i1: a tp 2, b tp 1; predicted 2 each, a 2, b 2
    # reference. i2: b 1 reference. i3: tp 1. tp = 1 + .5 + 1 = 2.5;
    # predicted = 2 + 0 + 1 = 3; reference = 2 + .5 + 1 = 3.5.
    assert exact["precision"] == pytest.approx(2.5 / 3)
    assert exact["recall"] == pytest.approx(2.5 / 3.5)
    # Overlap credits b's (7, 10) against the model's (7, 12).
    assert d["span_f1"]["overlap"]["model_vs_people"]["recall"] == pytest.approx(3 / 3.5)
    # People: i1 one of two spans shared each, i2 nothing shared: 2*1/(4+1).
    assert d["span_f1"]["exact"]["people_vs_people"] == {"f1": pytest.approx(2 / 5)}
    assert d["per_label"]["PER"]["recall"] == pytest.approx(1 / 1.5)
    assert d["per_label"]["LOC"]["precision"] == pytest.approx(1.5 / 2)


def test_a_person_who_only_marked_spans_is_a_person():
    """The report used to skip anyone with no label annotations, which is
    everyone on a span-only study."""
    config, usm, ism = span_study()
    usm.users = usm.users[:1]
    s = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["ner"]
    assert s["n_items_with_people"] == 3


def test_the_exporter_reads_spans_from_export_records(tmp_path):
    from potato.export.base import ExportContext
    from potato.export.model_validation_exporter import ModelValidationExporter
    from tests.helpers.test_utils import create_test_directory
    items = {"i1": {"id": "i1", "predictions": {"ner": [{"start": 0, "end": 3, "label": "PER"}]}},
             "i2": {"id": "i2", "predictions": {"ner": [{"start": 0, "end": 3, "label": "PER"}]}}}
    annotations = [
        {"instance_id": "i1", "user_id": "a", "labels": {},
         "spans": {"ner": [{"schema": "ner", "name": "PER", "title": "PER", "start": 0, "end": 3}]}},
        # Saved with nothing marked: the model's span is a false alarm.
        {"instance_id": "i2", "user_id": "a", "labels": {}, "spans": {},
         "_nothing_here": ["ner"]}]
    out = create_test_directory("model_validation_export_spans")
    ctx = ExportContext(config={"annotation_schemes": [NER], "task_dir": out},
                        annotations=annotations, items=items, schemas=[NER], output_dir=out)
    result = ModelValidationExporter().export(ctx, out, {"n_boot": 0})
    assert result.success, result.errors
    s = json.load(open(f"{out}/model_validation.json"))["schemes"]["ner"]
    assert s["model_accuracy"] == 0.5
    md = open(f"{out}/model_validation.md").read()
    assert "| Exact | 50.0% | 100.0% | 66.7% | needs 2+ people |" in md


def test_a_predicted_span_past_the_text_is_unresolved():
    config, usm, ism = span_study()
    ism.items["i3"]["text"] = "Lima"            # four characters: (0, 4) fits
    ism.items["i1"]["text"] = "Ada went"        # (7, 12) runs past it
    s = build_report(config, usm, ism, "field:predictions", n_boot=0)["schemes"]["ner"]
    assert s["n_unresolved_predictions"] == 1
    assert any("past the end of the 8-character text" in n for n in s["notes"])


def test_with_no_spans_anywhere_the_f1_section_says_why_it_is_empty():
    items = {"i1": {"id": "i1", "predictions": {"ner": []}}}
    usm = USM([SpanPerson("a", {}, nothing={"i1"})])
    config = {"annotation_schemes": [NER], "task_dir": "/nonexistent"}
    s = build_report(config, usm, ISM(items), "field:predictions", n_boot=0)["schemes"]["ner"]
    assert s["model_accuracy"] == 1.0
    assert "neither the model nor anyone marked a span" in s["detail"]["note"]


def test_a_label_only_the_model_used_lowers_macro_f1():
    items = {"i1": {"id": "i1", "predictions": {"ner": [{"start": 0, "end": 3, "label": "PER"},
                                                         {"start": 5, "end": 8, "label": "LOC"}]}}}
    usm = USM([SpanPerson("a", {"i1": [(0, 3, "PER")]})])
    config = {"annotation_schemes": [NER], "task_dir": "/nonexistent"}
    d = build_report(config, usm, ISM(items), "field:predictions", n_boot=0)["schemes"]["ner"]["detail"]
    assert d["per_label"]["LOC"]["support"] == 0 and d["per_label"]["LOC"]["f1"] == 0.0
    assert d["macro_f1"] == pytest.approx(0.5)


def test_served_requests_are_weighted_back_to_all_traffic():
    """potato serve-model keeps every low-confidence answer and one in ten of
    the rest. The model is wrong on every low-confidence one and right on
    the rest; the weighted accuracy reflects the traffic, not the sample."""
    items, people = {}, {}
    for k in range(10):          # kept at random: right
        iid = f"a{k}"
        items[iid] = {"text": "t", "predictions": {"sentiment": "positive"},
                      "_served": {"stratum": "audit", "inclusion_prob": 0.1,
                                  "revision": "r1:v1"}}
        people[iid] = radio("positive")
    for k in range(10):          # every low-confidence answer: wrong
        iid = f"l{k}"
        items[iid] = {"text": "t", "predictions": {"sentiment": "positive"},
                      "_served": {"stratum": "low_confidence", "inclusion_prob": 1.0,
                                  "revision": "r1:v1"}}
        people[iid] = radio("negative")
    items["plain"] = {"text": "t", "predictions": {"sentiment": "positive"}}
    people["plain"] = radio("positive")
    config = {"annotation_schemes": [RADIO]}
    s = build_report(config, USM([User("ann", people)]), ISM(items), "field:predictions",
                     n_boot=0)["schemes"]["sentiment"]
    served = s["served"]["r1:v1"]
    assert served["n_items"] == 20
    assert served["by_stratum"] == {"audit": 10, "low_confidence": 10}
    assert served["unweighted_accuracy"] == 0.5
    # 100 random requests stand behind the ten audited, 10 behind the rest.
    assert served["estimated_requests"] == 110.0
    assert served["weighted_accuracy"] == pytest.approx(100 / 110)
    assert served["audit_accuracy"] == 1.0
    from potato.export.model_validation_exporter import _md
    md = _md({"run": {"key": "field:predictions"}, "schemes": {"sentiment": s}})
    assert "| r1:v1 | 20 | 110 | 90.9% | 100.0% | 50.0% |" in md


def test_items_that_were_not_served_have_no_served_section():
    items = {"i": {"text": "t", "predictions": {"sentiment": "positive"}}}
    s = build_report({"annotation_schemes": [RADIO]},
                     USM([User("ann", {"i": radio("positive")})]), ISM(items),
                     "field:predictions", n_boot=0)["schemes"]["sentiment"]
    assert "served" not in s


def test_a_labelling_engine_source_is_a_run(tmp_path):
    """engine:<source version>: the engine's latest prediction per item; an
    abstention is the engine sending the item to people, not a wrong answer."""
    from potato.labeling_engine.model.records import Prediction, SourceVersion
    from potato.labeling_engine.store import EngineStore
    from potato.model_validation.runs import list_runs
    from potato.persistence import clear_db_cache
    clear_db_cache()
    try:
        store = EngineStore(str(tmp_path))
        sv = SourceVersion(source_id="detector-v3", kind="endpoint", model="m",
                           endpoint_type="endpoint", revision="r7")
        store.register_source_version(sv)
        store.add_predictions([
            Prediction("i1", "sentiment", sv.version_id, "negative", raw_conf=0.4),
            Prediction("i1", "sentiment", sv.version_id, "positive", raw_conf=0.9),  # newer
            Prediction("i2", "sentiment", sv.version_id, "positive", raw_conf=0.8,
                       calibrated_conf=0.6),
            Prediction("i3", "sentiment", sv.version_id, None, status="abstain"),
        ])
        items = {i: {"text": "t"} for i in ("i1", "i2", "i3")}
        people = {"i1": radio("positive"), "i2": radio("negative"), "i3": radio("positive")}
        config = {"annotation_schemes": [RADIO], "task_dir": str(tmp_path)}
        runs = list_runs(config, ISM(items))
        assert [r["key"] for r in runs] == [f"engine:{sv.version_id}"]
        report = build_report(config, USM([User("ann", people)]), ISM(items),
                              f"engine:{sv.version_id}", n_boot=0)
        s = report["schemes"]["sentiment"]
        assert s["n_items"] == 2 and s["model_accuracy"] == 0.5
        assert s["coverage"]["items_people_answered"] == 3
        assert s["coverage"]["of_them_predicted"] == 2
        assert "1 abstained and 0 failed" in report["run"]["notes"][0]
        assert report["run"]["version"] == "r7"
    finally:
        clear_db_cache()


def test_no_engine_database_is_made_just_to_list_runs(tmp_path):
    from potato.model_validation.runs import list_runs
    list_runs({"annotation_schemes": [RADIO], "task_dir": str(tmp_path)}, ISM({}))
    assert not (tmp_path / "engine.sqlite").exists()


def test_3d_boxes_get_the_nuscenes_measures():
    cub = lambda x: {"type": "cuboid_3d", "label": "car", "coordinates": {
        "center": [x, 0, 0], "size": [4, 2, 1.5], "rotation": [0, 0, 0, 1]}}
    scheme = {"annotation_type": "spatial_annotation", "name": "objs", "labels": ["car"],
              "tools": ["cuboid_3d"], "description": "d"}
    items = {"i": {"text": "t", "predictions": {"objs": [cub(11.5)]}}}
    users = [User("ann", {"i": {"objs": {"_data": json.dumps([cub(10)])}}})]
    s = build_report({"annotation_schemes": [scheme]}, USM(users), ISM(items),
                     "field:predictions", n_boot=0)["schemes"]["objs"]
    n = s["detail"]["nuscenes"]
    assert n["mAP"] == pytest.approx(0.5) and n["ate"] == pytest.approx(1.5)


def test_the_nuscenes_measures_reach_the_markdown_export():
    from potato.export.model_validation_exporter import _md
    report = {"schemes": {"objs": {"kind": "spatial", "detail": {"nuscenes": {
        "mAP": 0.5, "ate": 1.5, "ase": 0.0, "aoe": 0.0, "nds_subset": 0.5625,
        "thresholds_m": [0.5, 1, 2, 4], "reference_draws": 1, "per_class_ap": {}}}}}}
    text = _md(report)
    line = next(l for l in text.splitlines() if "| 1.50 |" in l)
    cells = [c.strip() for c in line.strip("|").split("|")]
    assert cells[1:4] == ["1.50", "0.00", "0.00"]
    assert cells[0].startswith("50") and cells[4].startswith("56")
    assert "nuScenes-style" in text


def test_sequences_get_amota_in_the_report():
    def box(f, x, conf=None):
        o = {"type": "cuboid_3d", "label": "car", "frame": f, "track_id": "t",
             "coordinates": {"center": [x, 0, 0], "size": [4, 2, 1.5], "rotation": [0, 0, 0, 1]}}
        if conf is not None:
            o["confidence"] = conf
        return o
    scheme = {"annotation_type": "spatial_annotation", "name": "objs", "labels": ["car"],
              "tools": ["cuboid_3d"], "description": "d"}
    items = {"i": {"text": "t", "predictions": {"objs": [box(0, 10, 0.9), box(3, 10, 0.9)]}}}
    users = [User("ann", {"i": {"objs": {"_data": json.dumps([box(0, 10), box(3, 10)])}}})]
    s = build_report({"annotation_schemes": [scheme]}, USM(users), ISM(items),
                     "field:predictions", n_boot=0)["schemes"]["objs"]
    assert s["detail"]["nuscenes"]["amota"] == pytest.approx(1.0)
