"""
The ``trained`` source: a distilled one-of-n model (unchanged), and a stored
training run of any family the engine scores, predicting on inputs built the
way its training inputs were.
"""

import json
import os

import pytest

from potato.labeling_engine.config import parse_engine_config
from potato.labeling_engine.config.schema import SourceConfig
from potato.labeling_engine.families import family_for
from potato.labeling_engine.items import ItemView
from potato.labeling_engine.runtime import Runner
from potato.labeling_engine.schemes import SchemeSpec
from potato.labeling_engine.sources import build_source
from potato.labeling_engine.sources.trained import TrainedSource
from potato.labeling_engine.store import EngineStore
from potato.persistence import clear_db_cache
from potato.training import registry, store as tstore
from potato.training.base import (PredictionRecord, SchemaSpec, Trainer,
                                  TrainingSpec)

RADIO = {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg"],
         "description": "How does it feel?"}
SPANS = {"name": "ner", "annotation_type": "span", "labels": ["PER", "ORG"]}
BOXES = {"name": "objects", "annotation_type": "image_annotation",
         "labels": ["person", "vehicle"], "tools": ["bbox"]}


@pytest.fixture
def store(tmp_path):
    clear_db_cache()
    yield EngineStore(str(tmp_path))
    clear_db_cache()


# --------------------------------------------------------------------------
# The distilled path is unchanged
# --------------------------------------------------------------------------

def _distilled_cfg():
    return SourceConfig(
        id="distilled-sentiment", kind="trained", endpoint_type="trained",
        schemas=["sentiment"],
        options={"artifact_dir": "/x/engine_models/r1", "trainer": "sklearn-text",
                 "run_id": "distill-sentiment-1", "scheme": "sentiment",
                 "bundle_digest": "abc", "modality": "text"},
        raw={"id": "distilled-sentiment", "kind": "trained"})


def test_a_distilled_source_keeps_its_version_id():
    # Pinned before the stored-run path was added: a changed id would stale
    # every certificate a distilled tier already holds.
    src = TrainedSource(_distilled_cfg(), {"task_dir": "/x"})
    scheme = SchemeSpec.from_scheme(RADIO)
    assert src.supports(scheme)
    assert src.version(scheme).version_id == "30118ea3c61bfd642e65a4a11c76be40"


def test_a_distilled_source_labels_one_of_n_schemes_only():
    src = TrainedSource(_distilled_cfg(), {"task_dir": "/x"})
    boxes = SchemeSpec.from_scheme(dict(BOXES, name="sentiment"))
    assert not src.supports(boxes)


def test_a_trained_source_needs_a_run_or_a_model():
    with pytest.raises(Exception, match="options.run_id"):
        parse_engine_config({"annotation_schemes": [RADIO], "labeling_engine": {
            "enabled": True, "sources": [{"id": "t", "kind": "trained"}]}})


# --------------------------------------------------------------------------
# A stored run
# --------------------------------------------------------------------------

class SpanTagger(Trainer):
    """Marks every capitalised word as a PER span, with its own score."""
    name = "test-span-tagger"
    kinds = ("span",)
    seen = []

    def fit(self, spec, bundle, report):  # pragma: no cover - never fitted here
        raise AssertionError

    def predict(self, spec, artifact_dir, items, report):
        for item in items:
            SpanTagger.seen.append((item.instance_id, item.text, artifact_dir))
            spans, pos = [], 0
            for word in item.text.split(" "):
                if word[:1].isupper():
                    spans.append({"start": pos, "end": pos + len(word), "label": "PER",
                                  "confidence": 0.8})
                pos += len(word) + 1
            yield PredictionRecord(item.instance_id, "ner", spans)


class BoxModel(Trainer):
    """One box per image it can open; none for an item without one."""
    name = "test-box-model"
    kinds = ("geometry",)
    modalities = ("image",)
    seen = []

    def fit(self, spec, bundle, report):  # pragma: no cover
        raise AssertionError

    def predict(self, spec, artifact_dir, items, report):
        for item in items:
            readable = bool(item.media) and os.path.isfile(item.media)
            BoxModel.seen.append((item.instance_id, readable))
            if not readable:
                continue
            yield PredictionRecord(item.instance_id, "objects", [
                {"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.2, 0.3],
                 "confidence": 0.9},
                {"type": "bbox", "label": "vehicle", "bbox": [0.5, 0.5, 0.3, 0.2],
                 "confidence": 0.6}])


@pytest.fixture
def trainers():
    SpanTagger.seen, BoxModel.seen = [], []
    registry.register(SpanTagger)
    registry.register(BoxModel)
    yield
    registry.unregister(SpanTagger.name)
    registry.unregister(BoxModel.name)


def _app(tmp_path, schemes):
    return {"task_dir": str(tmp_path), "annotation_task_name": "t",
            "output_annotation_dir": "out",
            "item_properties": {"id_key": "id", "text_key": "text"},
            "annotation_schemes": schemes}


def _stored_run(app, run_id, trainer, schemes, status="success"):
    run_dir = tstore.run_dir(app, run_id)
    art = os.path.join(run_dir, "artifacts")
    os.makedirs(art, exist_ok=True)
    spec = TrainingSpec(run_id=run_id, trainer=trainer,
                        schemas=tuple(SchemaSpec(name=s["name"],
                                                 annotation_type=s["annotation_type"],
                                                 kind=registry.kind_of_schema(s),
                                                 labels=tuple(s.get("labels", ())))
                                      for s in schemes),
                        bundle_dir=os.path.join(run_dir, "bundle"), workdir=art)
    spec.write(os.path.join(run_dir, "spec.json"))
    tstore.record_run(app, tstore.TrainingRun(
        run_id=run_id, trainer=trainer, schema_names=[s["name"] for s in schemes],
        status=status, artifact_dir=art, model_version="m1"))
    return art


def _source(app, run_id, **extra):
    eng = parse_engine_config({**app, "labeling_engine": {"enabled": True, "sources": [
        {"id": "mine", "kind": "trained", "options": {"run_id": run_id, **extra}}]}})
    return eng, build_source(eng.source("mine"), app, eng)


def test_a_stored_span_run_labels_spans(tmp_path, store, trainers):
    app = _app(tmp_path, [SPANS])
    art = _stored_run(app, "r-span", SpanTagger.name, [SPANS])
    eng, src = _source(app, "r-span")
    scheme = SchemeSpec.from_scheme(SPANS)
    assert src.supports(scheme)
    items = [ItemView("a", "met Ada at noon", {"id": "a", "text": "met Ada at noon"}),
             ItemView("b", "nothing here", {"id": "b", "text": "nothing here"})]
    s = Runner(store, app, eng).predict(src, scheme, items)
    preds = store.current_predictions("ner", s.source_version_id)
    # The model ran on its own artifacts, on the items' text.
    assert {(i, t) for i, t, _a in SpanTagger.seen} == {("a", "met Ada at noon"),
                                                       ("b", "nothing here")}
    assert {a for _i, _t, a in SpanTagger.seen} == {art}
    a, b = preds["a"], preds["b"]
    assert [(sp["start"], sp["end"], sp["label"]) for sp in a.value] == [(4, 7, "PER")]
    assert a.raw_conf == pytest.approx(0.8)
    # No spans is an answer for a span tagger: an empty list, not an abstention.
    assert b.value == [] and b.status == "ok"
    # Scored the way a person's spans are.
    fam = family_for(scheme)
    human = fam.human_value([{"start": 4, "end": 7, "name": "PER", "schema": "ner"}])
    assert fam.correct(a.value, human)


def test_a_stored_box_run_reads_images_as_it_was_trained(tmp_path, store, trainers):
    from PIL import Image
    Image.new("RGB", (8, 8)).save(tmp_path / "img1.png")
    app = _app(tmp_path, [BOXES])
    _stored_run(app, "r-box", BoxModel.name, [BOXES])
    eng, src = _source(app, "r-box")
    scheme = SchemeSpec.from_scheme(BOXES)
    items = [ItemView("i1", "img1.png", {"id": "i1", "text": "img1.png",
                                          "image": "img1.png"}),
             ItemView("i2", "gone.png", {"id": "i2", "text": "gone.png",
                                          "image": "gone.png"})]
    s = Runner(store, app, eng).predict(src, scheme, items)
    preds = store.current_predictions("objects", s.source_version_id)
    # The model was handed an image file it could open, linked as in training.
    assert dict(BoxModel.seen) == {"i1": True, "i2": False}
    assert preds["i1"].value and [o["label"] for o in preds["i1"].value] == \
        ["person", "vehicle"]
    # Item confidence is the least sure box; each box keeps its own score.
    assert preds["i1"].raw_conf == pytest.approx(0.6)
    assert preds["i1"].conf == {"boxes": [0.9, 0.6]}
    # An image the model could not read is an abstention, not an empty answer.
    assert preds["i2"].value is None and preds["i2"].status == "abstain"


def test_a_scheme_the_run_was_not_trained_on_is_refused_with_the_reason(
        tmp_path, trainers):
    app = _app(tmp_path, [SPANS, RADIO])
    _stored_run(app, "r-span", SpanTagger.name, [SPANS])
    _eng, src = _source(app, "r-span")
    radio = SchemeSpec.from_scheme(RADIO)
    assert not src.supports(radio)
    assert "trained on ner, not 'sentiment'" in src.unsupported_reason(radio)


def test_a_trainer_that_does_not_predict_the_kind_is_refused(tmp_path, trainers):
    app = _app(tmp_path, [SPANS])
    # Recorded as a box model's run, but on a span scheme.
    _stored_run(app, "r-odd", BoxModel.name, [SPANS])
    _eng, src = _source(app, "r-odd")
    scheme = SchemeSpec.from_scheme(SPANS)
    assert not src.supports(scheme)
    assert "does not predict span answers" in src.unsupported_reason(scheme)


@pytest.mark.parametrize("status", ["running", "error"])
def test_an_unfinished_run_is_not_a_labeler(tmp_path, trainers, status):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "r-wip", SpanTagger.name, [SPANS], status=status)
    _eng, src = _source(app, "r-wip")
    scheme = SchemeSpec.from_scheme(SPANS)
    assert not src.supports(scheme)
    assert f"is {status}, not finished" in src.unsupported_reason(scheme)


def test_a_missing_run_says_where_it_looked(tmp_path, trainers):
    app = _app(tmp_path, [SPANS])
    _eng, src = _source(app, "nope")
    reason = src.unsupported_reason(SchemeSpec.from_scheme(SPANS))
    # The absolute folder: a relative task_dir means nothing to the reader.
    assert "not in this project's training ledger" in reason
    assert os.path.join(str(tmp_path), "out", "training") in reason


def test_each_retrain_is_a_new_labeler(tmp_path, trainers):
    app = _app(tmp_path, [SPANS])
    scheme = SchemeSpec.from_scheme(SPANS)
    _stored_run(app, "r1", SpanTagger.name, [SPANS])
    _stored_run(app, "r2", SpanTagger.name, [SPANS])
    v1 = _source(app, "r1")[1].version(scheme).version_id
    v2 = _source(app, "r2")[1].version(scheme).version_id
    assert v1 != v2


def test_a_record_confidence_outside_0_1_falls_back_to_the_payload(
        tmp_path, store, trainers, monkeypatch):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "r-span", SpanTagger.name, [SPANS])
    eng, src = _source(app, "r-span")
    monkeypatch.setattr(src, "_model_records", lambda spec, art, items: {
        ("a", "ner"): [{"spans": [{"start": 0, "end": 3, "label": "PER"}],
                        "confidence": 0.7}, 4.2]})
    scheme = SchemeSpec.from_scheme(SPANS)
    s = Runner(store, app, eng).predict(src, scheme, [ItemView("a", "Ada", {"id": "a"})])
    [p] = store.current_predictions("ner", s.source_version_id).values()
    assert p.raw_conf == pytest.approx(0.7)


class Refiner(SpanTagger):
    """Predicts only from the annotators' own answer: held-out scoring only."""
    name = "test-refiner"

    def predict(self, spec, artifact_dir, items, report):
        for rec in super().predict(spec, artifact_dir, items, report):
            rec.heldout_only = True
            yield rec


def test_held_out_only_predictions_are_never_labels(tmp_path, store, trainers):
    registry.register(Refiner)
    try:
        app = _app(tmp_path, [SPANS])
        _stored_run(app, "r-ref", Refiner.name, [SPANS])
        eng, src = _source(app, "r-ref")
        scheme = SchemeSpec.from_scheme(SPANS)
        s = Runner(store, app, eng).predict(
            src, scheme, [ItemView("a", "met Ada", {"id": "a", "text": "met Ada"})])
        [p] = store.current_predictions("ner", s.source_version_id).values()
        assert p.value is None and p.status == "abstain"
    finally:
        registry.unregister(Refiner.name)


# --------------------------------------------------------------------------
# Review round 1
# --------------------------------------------------------------------------

def test_the_items_the_run_trained_on_are_not_labelled(tmp_path, store, trainers):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "r-span", SpanTagger.name, [SPANS])
    tstore.record_run_items(app, "r-span", {"train": ["a"], "val": ["v"], "test": ["b"]})
    # Another run's training items are not this model's.
    tstore.record_run_items(app, "r-other", {"train": ["b"]})
    eng, src = _source(app, "r-span")
    items = [ItemView(i, f"met {n}", {"id": i, "text": f"met {n}"})
             for i, n in (("a", "Ada"), ("v", "Vi"), ("b", "Bo"))]
    s = Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(SPANS), items)
    preds = store.current_predictions("ner", s.source_version_id)
    for own in ("a", "v"):     # fitted on, and chosen with
        assert preds[own].value is None and preds[own].status == "abstain"
        assert "fitted on this item" in preds[own].reasoning
    assert preds["b"].value
    # The model was not even asked about its own training items.
    assert [i for i, _t, _a in SpanTagger.seen] == ["b"]


def test_an_unreadable_ledger_stops_the_run_and_is_asked_again(
        tmp_path, store, trainers, monkeypatch):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "r-span", SpanTagger.name, [SPANS])
    tstore.record_run_items(app, "r-span", {"train": ["a"]})
    eng, src = _source(app, "r-span")
    real = tstore.fitted_split_ids

    def broken(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(tstore, "fitted_split_ids", broken)
    items = [ItemView("a", "met Ada", {"id": "a", "text": "met Ada"})]
    s = Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(SPANS), items)
    assert s.status == "failed" and "database is locked" in s.message
    assert SpanTagger.seen == []
    monkeypatch.setattr(tstore, "fitted_split_ids", real)
    s = Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(SPANS), items)
    assert store.current_predictions("ner", s.source_version_id)["a"].status == "abstain"


def test_a_run_missing_from_the_ledger_is_not_a_labeler(tmp_path, trainers):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "ghost", SpanTagger.name, [SPANS])
    from potato.persistence import get_db
    get_db(str(tmp_path)).execute("DELETE FROM training_runs WHERE run_id = 'ghost'")
    get_db(str(tmp_path)).commit()
    _eng, src = _source(app, "ghost")
    scheme = SchemeSpec.from_scheme(SPANS)
    assert not src.supports(scheme)
    assert "not in this project's training ledger" in src.unsupported_reason(scheme)


@pytest.mark.parametrize("run_id", ["../x", "a/b", "..", "a\\b"])
def test_a_run_id_is_never_a_path(tmp_path, trainers, run_id):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "x", SpanTagger.name, [SPANS])
    _eng, src = _source(app, run_id)
    scheme = SchemeSpec.from_scheme(SPANS)
    assert not src.supports(scheme)
    assert "is not a training run id" in src.unsupported_reason(scheme)


def test_a_run_that_finishes_later_becomes_a_labeler(tmp_path, trainers):
    app = _app(tmp_path, [SPANS])
    _stored_run(app, "r-late", SpanTagger.name, [SPANS], status="running")
    _eng, src = _source(app, "r-late")
    scheme = SchemeSpec.from_scheme(SPANS)
    assert not src.supports(scheme)
    run = tstore.load_run(app, "r-late")
    run.status = "success"
    tstore.record_run(app, run)
    # The same source object: the engine keeps its sources while it runs.
    assert src.supports(scheme)


class LabelReader(SpanTagger):
    """Reads the bundle's label vocabulary at predict time."""
    name = "test-label-reader"
    labels_seen = []

    def predict(self, spec, artifact_dir, items, report):
        from potato.training.base import BundleRef
        LabelReader.labels_seen.append(BundleRef.load(spec.bundle_dir).labels("ner"))
        yield from super().predict(spec, artifact_dir, items, report)


def test_the_model_sees_its_own_label_vocabulary(tmp_path, store, trainers):
    registry.register(LabelReader)
    LabelReader.labels_seen = []
    try:
        app = _app(tmp_path, [SPANS])
        _stored_run(app, "r-lab", LabelReader.name, [SPANS])
        eng, src = _source(app, "r-lab")
        Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(SPANS),
                                        [ItemView("a", "Ada", {"id": "a", "text": "Ada"})])
        assert LabelReader.labels_seen == [["PER", "ORG"]]
    finally:
        registry.unregister(LabelReader.name)


class TwoSchemes(Trainer):
    name = "test-two-schemes"
    kinds = ("span", "nominal")
    calls = 0

    def fit(self, spec, bundle, report):  # pragma: no cover
        raise AssertionError

    def predict(self, spec, artifact_dir, items, report):
        TwoSchemes.calls += 1
        for item in items:
            yield PredictionRecord(item.instance_id, "ner", [])
            yield PredictionRecord(item.instance_id, "sentiment", {"label": "pos"})


def test_a_run_on_two_schemes_predicts_once_per_batch(tmp_path, store, trainers):
    registry.register(TwoSchemes)
    TwoSchemes.calls = 0
    try:
        app = _app(tmp_path, [SPANS, RADIO])
        _stored_run(app, "r-two", TwoSchemes.name, [SPANS, RADIO])
        eng, src = _source(app, "r-two")
        items = [ItemView("a", "x", {"id": "a", "text": "x"})]
        runner = Runner(store, app, eng)
        s1 = runner.predict(src, SchemeSpec.from_scheme(SPANS), items)
        s2 = runner.predict(src, SchemeSpec.from_scheme(RADIO), items)
        assert store.current_predictions("ner", s1.source_version_id)["a"].value == []
        assert store.current_predictions("sentiment", s2.source_version_id)["a"].value == "pos"
        assert TwoSchemes.calls == 1
    finally:
        registry.unregister(TwoSchemes.name)
