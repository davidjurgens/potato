"""
``potato serve-model``: a training run answering the endpoint protocol, and
keeping a sample of its requests, with known inclusion probabilities, as
items for people to label.
"""

import base64
import json
import os

import pytest

from potato.serve_model import ServeError, ServedModel, create_app, main
from potato.training import registry, store as tstore
from potato.training.base import PredictionRecord, SchemaSpec, Trainer, TrainingSpec

RADIO = {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg"]}
BOXES = {"name": "objects", "annotation_type": "image_annotation",
         "labels": ["person"], "tools": ["bbox"]}


class Keyword(Trainer):
    """'good' is positive (sure); anything else negative (unsure)."""
    name = "test-serve-keyword"
    kinds = ("nominal",)

    def fit(self, spec, bundle, report):  # pragma: no cover
        raise AssertionError

    def predict(self, spec, artifact_dir, items, report):
        for item in items:
            good = "good" in item.text
            yield PredictionRecord(item.instance_id, "sentiment",
                                   {"label": "pos" if good else "neg"},
                                   confidence=0.9 if good else 0.3)


class Boxer(Trainer):
    name = "test-serve-boxer"
    kinds = ("geometry",)
    modalities = ("image",)
    seen = []

    def fit(self, spec, bundle, report):  # pragma: no cover
        raise AssertionError

    def predict(self, spec, artifact_dir, items, report):
        for item in items:
            Boxer.seen.append(item.media)
            if item.media and os.path.isfile(item.media):
                yield PredictionRecord(item.instance_id, "objects", [
                    {"type": "bbox", "label": "person", "bbox": [0, 0, 0.5, 0.5],
                     "confidence": 0.8}])


@pytest.fixture(autouse=True)
def trainers():
    Boxer.seen = []
    registry.register(Keyword)
    registry.register(Boxer)
    yield
    registry.unregister(Keyword.name)
    registry.unregister(Boxer.name)


def _config(tmp_path, schemes):
    return {"task_dir": str(tmp_path), "annotation_task_name": "t",
            "output_annotation_dir": "out",
            "item_properties": {"id_key": "id", "text_key": "text"},
            "annotation_schemes": schemes}


def _run(config, run_id, trainer, schemes, status="success"):
    run_dir = tstore.run_dir(config, run_id)
    art = os.path.join(run_dir, "artifacts")
    os.makedirs(art, exist_ok=True)
    TrainingSpec(run_id=run_id, trainer=trainer,
                 schemas=tuple(SchemaSpec(name=s["name"], annotation_type=s["annotation_type"],
                                          kind=registry.kind_of_schema(s),
                                          labels=tuple(s.get("labels", ())))
                               for s in schemes),
                 bundle_dir="", workdir=art).write(os.path.join(run_dir, "spec.json"))
    tstore.record_run(config, tstore.TrainingRun(
        run_id=run_id, trainer=trainer, schema_names=[s["name"] for s in schemes],
        status=status, artifact_dir=art, model_version="v7"))


def _served(path):
    rows = []
    for name in sorted(os.listdir(path)):
        if name.endswith(".jsonl"):
            with open(os.path.join(path, name)) as f:
                rows += [json.loads(l) for l in f if l.strip()]
    return rows


def _client(model, token=""):
    return create_app(model, token).test_client()


def test_it_speaks_the_endpoint_protocol(tmp_path):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    model = ServedModel(config, "r1", sample_rate=0.0)
    c = _client(model)
    info = c.get("/v1/info").get_json()
    assert info["revision"] == "r1:v7" and info["schemas"] == ["sentiment"]
    out = c.post("/v1/predict", json={"schema": {"name": "sentiment"}, "items": [
        {"id": "a", "text": "good film"}, {"id": "b", "text": "dull"}]}).get_json()
    assert [(p["id"], p["prediction"]["label"], p["confidence"])
            for p in out["predictions"]] == [("a", "pos", 0.9), ("b", "neg", 0.3)]


def test_an_endpoint_source_can_label_with_it(tmp_path):
    """The served model is a labeller for another study's engine."""
    import threading
    from werkzeug.serving import make_server
    from potato.labeling_engine.config import parse_engine_config
    from potato.labeling_engine.items import ItemView
    from potato.labeling_engine.runtime import Runner
    from potato.labeling_engine.schemes import SchemeSpec
    from potato.labeling_engine.sources import build_source
    from potato.labeling_engine.store import EngineStore
    from potato.persistence import clear_db_cache
    config = _config(tmp_path / "trained", [RADIO])
    os.makedirs(config["task_dir"])
    _run(config, "r1", Keyword.name, [RADIO])
    srv = make_server("127.0.0.1", 0, create_app(ServedModel(config, "r1",
                                                             sample_rate=0.0)),
                      threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        app = _config(tmp_path, [RADIO])
        eng = parse_engine_config({**app, "labeling_engine": {"enabled": True, "sources": [
            {"id": "ep", "kind": "endpoint", "revision": "r1:v7",
             "base_url": "http://127.0.0.1:%d" % srv.server_port}]}})
        clear_db_cache()
        store = EngineStore(str(tmp_path))
        s = Runner(store, app, eng).predict(build_source(eng.source("ep"), app, eng),
                                            SchemeSpec.from_scheme(RADIO),
                                            [ItemView("x", "good", {"id": "x", "text": "good"})])
        [p] = store.current_predictions("sentiment", s.source_version_id).values()
        assert p.value == "pos" and p.raw_conf == pytest.approx(0.9)
    finally:
        srv.shutdown()
        clear_db_cache()


def test_a_token_is_required_when_set(tmp_path):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    c = _client(ServedModel(config, "r1"), token="t0k")
    assert c.get("/v1/info").status_code == 401
    assert c.get("/v1/info", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/v1/info", headers={"Authorization": "Bearer t0k"}).status_code == 200


@pytest.mark.parametrize("body,needle", [
    ({"schema": {"name": "other"}, "items": []}, "not served here"),
    ({"items": "x"}, "items list"),
    ({"items": [{"id": "a"}, {"id": "a"}]}, "appears twice"),
    ({"items": [{"id": str(k)} for k in range(65)]}, "at most 64"),
])
def test_bad_requests_say_why(tmp_path, body, needle):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    r = _client(ServedModel(config, "r1")).post("/v1/predict", json=body)
    assert r.status_code == 400 and needle in r.get_json()["error"]


def test_an_unfinished_run_is_not_served(tmp_path):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO], status="running")
    with pytest.raises(ServeError, match="not finished"):
        ServedModel(config, "r1")


def test_the_audit_keeps_a_random_share_with_its_probability(tmp_path):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    model = ServedModel(config, "r1", sample_rate=0.25, seed=3)
    c = _client(model)
    for k in range(40):
        c.post("/v1/predict", json={"items": [{"id": f"q{k}", "text": "good"}]})
    kept = _served(model.sample_dir)
    assert 0 < len(kept) < 40
    assert {r["_served"]["stratum"] for r in kept} == {"audit"}
    assert {r["_served"]["inclusion_prob"] for r in kept} == {0.25}
    row = kept[0]
    # An item people can label, with the model's answer as its prelabel.
    assert row["id"].startswith("served-") and row["text"] == "good"
    assert row["predictions"] == {"sentiment": {"label": "pos"}, "confidence": 0.9}
    assert row["_served"]["revision"] == "r1:v7"
    assert len({r["id"] for r in kept}) == len(kept)


def test_low_confidence_answers_are_always_kept(tmp_path):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    model = ServedModel(config, "r1", sample_rate=0.0, low_confidence=0.5)
    _client(model).post("/v1/predict", json={"items": [
        {"id": "a", "text": "good"}, {"id": "b", "text": "dull"}]})
    kept = _served(model.sample_dir)
    assert [(r["_served"]["client_id"], r["_served"]["stratum"],
             r["_served"]["inclusion_prob"]) for r in kept] == [("b", "low_confidence", 1.0)]


def test_images_are_uploaded_and_paths_in_the_request_are_ignored(tmp_path):
    import io
    from PIL import Image
    secret = tmp_path / "private.png"
    Image.new("RGB", (4, 4)).save(secret)
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
    config = _config(tmp_path, [BOXES])
    _run(config, "rb", Boxer.name, [BOXES])
    model = ServedModel(config, "rb", sample_rate=1.0)
    out = _client(model).post("/v1/predict", json={"items": [
        {"id": "up", "media": {"mime": "image/png",
                               "base64": base64.b64encode(buf.getvalue()).decode()}},
        {"id": "path", "data": {"image": str(secret)}},
        {"id": "url", "data": {"image_url": "http://169.254.169.254/latest"}},
    ]}).get_json()
    preds = {p["id"]: p["prediction"] for p in out["predictions"]}
    assert preds["up"] and preds["path"] is None and preds["url"] is None
    # The model never saw the server file or the URL.
    assert not any(m and ("private" in m or m.startswith("http")) for m in Boxer.seen)
    # The kept upload points at its copy under the media directory, by the
    # /media/ reference the annotation page shows for an outside item.
    up = [r for r in _served(model.sample_dir) if r["_served"]["client_id"] == "up"][0]
    assert up["image"].startswith("/media/served/rb/")
    assert os.path.isfile(tmp_path / "media" / up["image"][len("/media/"):])
    from potato.server_utils.item_files import untrusted_source
    assert untrusted_source(up) == "serve-model"


def test_the_command_refuses_to_serve_openly_without_a_token(tmp_path, capsys,
                                                             monkeypatch):
    monkeypatch.delenv("POTATO_SERVE_KEY", raising=False)
    assert main([str(tmp_path / "c.yaml"), "--run", "r1"]) == 2
    assert "POTATO_SERVE_KEY" in capsys.readouterr().out
    assert main([str(tmp_path / "c.yaml"), "--run", "r1", "--no-auth",
                 "--host", "0.0.0.0"]) == 2



# --------------------------------------------------------------------------
# Review round 1
# --------------------------------------------------------------------------

GUI = {"name": "steps", "annotation_type": "gui_trajectory", "labels": ["ok", "wrong"]}


class Clicker(Trainer):
    name = "test-serve-clicker"
    kinds = ("gui_click",)
    seen = []

    def fit(self, spec, bundle, report):  # pragma: no cover
        raise AssertionError

    def predict(self, spec, artifact_dir, items, report):
        for item in items:
            Clicker.seen.append(json.dumps(item.data))
            yield PredictionRecord(item.instance_id, "steps", [])


def test_no_value_in_a_request_is_read_as_a_file(tmp_path):
    """A screenshot path in a step (not a media field) was linked in."""
    from PIL import Image
    Image.new("RGB", (4, 4)).save(tmp_path / "private_in_taskdir.png")
    registry.register(Clicker)
    Clicker.seen = []
    try:
        config = _config(tmp_path, [GUI])
        _run(config, "rg", Clicker.name, [GUI])
        r = _client(ServedModel(config, "rg", sample_rate=0.0)).post("/v1/predict", json={
            "items": [{"id": "1", "data": {"steps": [{"screenshot": "private_in_taskdir.png"}]}}]})
        assert r.status_code == 200, r.get_json()
        # The model got the step, and no file was linked in for it.
        assert Clicker.seen and all('"media"' not in row for row in Clicker.seen)
    finally:
        registry.unregister(Clicker.name)


def test_media_is_written_only_for_kept_requests(tmp_path):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
    config = _config(tmp_path, [BOXES])
    _run(config, "rb", Boxer.name, [BOXES])
    model = ServedModel(config, "rb", sample_rate=0.0)
    out = _client(model).post("/v1/predict", json={"items": [
        {"id": "up", "media": {"mime": "image/png",
                               "base64": base64.b64encode(buf.getvalue()).decode()}}]})
    assert out.get_json()["predictions"][0]["prediction"]   # the model saw it
    assert not os.path.exists(model.media_dir) or not os.listdir(model.media_dir)
    assert not os.path.exists(model.sample_dir)


def test_keeping_stops_at_the_cap(tmp_path, caplog):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    model = ServedModel(config, "r1", sample_rate=1.0, max_kept_mb=0.0005)   # ~500 bytes
    c = _client(model)
    for k in range(20):
        r = c.post("/v1/predict", json={"items": [{"id": f"q{k}", "text": "good " * 10}]})
        assert r.status_code == 200
    kept = _served(model.sample_dir)
    assert 0 < len(kept) < 20
    assert "no more requests are kept" in caplog.text


@pytest.mark.parametrize("body,needle", [
    ({"schema": {"name": ["x"]}, "items": []}, "must be text"),
    ({"items": [{"id": "a", "media": {"mime": "text/html", "base64": "PGI+"}}]},
     "media.mime must be one of"),
])
def test_odd_requests_are_400(tmp_path, body, needle):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    r = _client(ServedModel(config, "r1")).post("/v1/predict", json=body)
    assert r.status_code == 400 and needle in r.get_json()["error"]


def test_a_deeply_nested_body_is_400_not_500(tmp_path):
    config = _config(tmp_path, [RADIO])
    _run(config, "r1", Keyword.name, [RADIO])
    r = _client(ServedModel(config, "r1")).post(
        "/v1/predict", data="[" * 200000, content_type="application/json")
    assert r.status_code == 400


def test_no_auth_only_on_a_loopback_address():
    from potato.serve_model import _is_loopback
    assert _is_loopback("127.0.0.1") and _is_loopback("localhost") and _is_loopback("::1")
    assert _is_loopback("127.0.0.2")
    assert not _is_loopback("0.0.0.0") and not _is_loopback("10.0.0.1")


@pytest.mark.parametrize("shot", ["/media/other_person.png",
                                  "http://169.254.169.254/latest/meta-data",
                                  "private_in_taskdir.png"])
def test_a_step_may_name_no_media_at_all(tmp_path, shot):
    """Round 2: a /media/ file (another caller's upload) or a URL in a step."""
    from PIL import Image
    (tmp_path / "media").mkdir()
    Image.new("RGB", (4, 4)).save(tmp_path / "media" / "other_person.png")
    Image.new("RGB", (4, 4)).save(tmp_path / "private_in_taskdir.png")
    registry.register(Clicker)
    Clicker.seen = []
    try:
        config = _config(tmp_path, [GUI])
        _run(config, "rg", Clicker.name, [GUI])
        model = ServedModel(config, "rg", sample_rate=1.0)
        r = _client(model).post("/v1/predict", json={
            "items": [{"id": "1", "data": {"steps": [{"screenshot": shot}]}}]})
        assert r.status_code == 200, r.get_json()
        assert Clicker.seen and all('"media"' not in row for row in Clicker.seen)
        # Nor does the kept copy show annotators the reference.
        if shot.startswith("/media/"):
            assert shot not in json.dumps(_served(model.sample_dir))
    finally:
        registry.unregister(Clicker.name)


def test_an_inline_step_screenshot_still_reaches_the_model(tmp_path):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    registry.register(Clicker)
    Clicker.seen = []
    try:
        config = _config(tmp_path, [GUI])
        _run(config, "rg", Clicker.name, [GUI])
        _client(ServedModel(config, "rg", sample_rate=0.0)).post("/v1/predict", json={
            "items": [{"id": "1", "data": {"steps": [{"screenshot": uri}]}}]})
        assert any('"media"' in row for row in Clicker.seen)
    finally:
        registry.unregister(Clicker.name)


# --------------------------------------------------------------------------
# Review round 3: every reader of a file, not only the media linker
# --------------------------------------------------------------------------

def _predict_bundle(tmp_path, schemes, data):
    from types import SimpleNamespace
    from potato.server_utils.item_files import mark_untrusted
    from potato.training.dataset import build_bundle
    config = _config(tmp_path, schemes)
    context = SimpleNamespace(config=config, annotations=[],
                              items={"1": mark_untrusted(dict(data), "serve-model")})
    bundle, _s, _i = build_bundle(context, str(tmp_path / "bundle"),
                                  [schemes[0]["name"]], predict_only=True)
    return [json.dumps(r) for r in bundle.read_split("unlabeled")], tmp_path / "bundle"


def test_a_served_basemap_is_not_read(tmp_path):
    from PIL import Image
    (tmp_path / "media").mkdir()
    Image.new("RGB", (8, 8)).save(tmp_path / "media" / "other_person.png")
    geo = {"name": "map", "annotation_type": "geo_annotation", "labels": ["field"],
           "basemap_field": "basemap"}
    rows, bundle = _predict_bundle(tmp_path, [geo], {
        "basemap": {"image": "/media/other_person.png", "extent": [0, 0, 1, 1]}})
    # Without a basemap the item has nothing to predict on and is left out;
    # nothing was copied in.
    assert all('"media"' not in r and "other_person" not in r for r in rows)
    assert not list(bundle.rglob("*.png"))


def test_the_schemes_own_basemap_still_serves_a_geo_model(tmp_path):
    from PIL import Image
    (tmp_path / "media").mkdir()
    Image.new("RGB", (8, 8)).save(tmp_path / "media" / "admin_map.png")
    geo = {"name": "map", "annotation_type": "geo_annotation", "labels": ["field"],
           "basemap": {"image": "/media/admin_map.png", "extent": [0, 0, 1, 1]}}
    rows, _bundle = _predict_bundle(tmp_path, [geo], {"text": "x"})
    assert rows and '"georef"' in rows[0] and '"media": "geo/' in rows[0]


def test_a_served_structure_file_is_not_read(tmp_path):
    from potato.server_utils.item_files import UNTRUSTED_KEY, reading_item
    from potato.training.science import molecule_text
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "x.smi").write_text("CCO\n")
    with reading_item({UNTRUSTED_KEY: "serve-model"}):
        assert molecule_text("/media/x.smi", str(tmp_path)) is None
        assert molecule_text("CCO", str(tmp_path)) == "CCO"      # text is text
    # The same file for an ordinary outside item, as before.
    with reading_item({UNTRUSTED_KEY: "trace_ingestion"}):
        assert molecule_text("/media/x.smi", str(tmp_path)) == "CCO"
