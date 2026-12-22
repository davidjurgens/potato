"""
The ``endpoint`` source: a model served elsewhere, over Potato's JSON
protocol (a real HTTP server in a thread here) or a training bridge.
"""

import json
import os
import threading

import pytest

from potato.labeling_engine.config import parse_engine_config
from potato.labeling_engine.items import ItemView
from potato.labeling_engine.runtime import Runner
from potato.labeling_engine.schemes import SchemeSpec
from potato.labeling_engine.sources import build_source
from potato.labeling_engine.store import EngineStore
from potato.persistence import clear_db_cache
from potato.training import registry
from potato.training.base import FitResult, PredictionRecord, Trainer

RADIO = {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg"]}
SPANS = {"name": "ner", "annotation_type": "span", "labels": ["PER", "ORG"]}
BOXES = {"name": "objects", "annotation_type": "image_annotation",
         "labels": ["person", "vehicle"], "tools": ["bbox"]}


class Model:
    """What the fake model server does; tests change its fields."""

    def __init__(self):
        self.requests = []
        self.headers = []
        self.revision = "r1"
        self.fail_first = 0          # answer 503 this many times first
        self.retry_after = None
        self.answer = None           # override the /v1/predict body
        self.info_calls = 0
        self.info_status = 200
        self.redirect_to = None      # 307 every /v1/predict there

    def predict(self, body):
        if self.answer is not None:
            return self.answer
        schema = body["schema"]
        out = []
        for item in body["items"]:
            if schema["annotation_type"] == "radio":
                out.append({"id": item["id"], "prediction": "pos" if "good" in item["text"]
                            else "neg", "confidence": 0.9})
            elif schema["annotation_type"] == "span":
                k = item["text"].find("Ada")
                out.append({"id": item["id"], "prediction": [] if k < 0 else
                            [{"start": k, "end": k + 3, "label": "PER"}]})
            else:
                out.append({"id": item["id"], "prediction": [
                    {"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.2, 0.2],
                     "confidence": 0.7}] if item.get("media") else None})
        return {"predictions": out}


@pytest.fixture
def server():
    from flask import Flask, jsonify, request
    from werkzeug.serving import make_server
    model = Model()
    app = Flask("endpoint-test")

    @app.get("/v1/info")
    def info():
        model.info_calls += 1
        if model.info_status != 200:
            return "down", model.info_status
        return jsonify({"model": "toy", "revision": model.revision})

    @app.post("/v1/predict")
    def predict():
        if model.redirect_to:
            from flask import redirect
            return redirect(model.redirect_to, code=307)
        model.headers.append(dict(request.headers))
        body = request.get_json()
        model.requests.append(body)
        if model.fail_first:
            model.fail_first -= 1
            headers = {"Retry-After": model.retry_after} if model.retry_after else {}
            # Echo the request, as some servers do: the token must not
            # reach the error Potato stores.
            return "busy: %s" % request.headers.get("Authorization", ""), 503, headers
        return jsonify(model.predict(body))

    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    model.url = "http://127.0.0.1:%d" % srv.server_port
    yield model
    srv.shutdown()



@pytest.fixture
def store(tmp_path):
    clear_db_cache()
    yield EngineStore(str(tmp_path))
    clear_db_cache()


def _app(tmp_path, schemes):
    return {"task_dir": str(tmp_path), "annotation_task_name": "t",
            "item_properties": {"id_key": "id", "text_key": "text"},
            "annotation_schemes": schemes}


def _source(app, source, **block):
    eng = parse_engine_config({**app, "labeling_engine": {
        "enabled": True, "sources": [dict({"id": "ep", "kind": "endpoint"}, **source)],
        **block}})
    return eng, build_source(eng.source("ep"), app, eng)


def _items(*texts):
    return [ItemView(f"i{k}", t, {"id": f"i{k}", "text": t}) for k, t in enumerate(texts)]


def _run(store, app, eng, src, scheme, items):
    s = Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(scheme), items)
    return store.current_predictions(scheme["name"], s.source_version_id)


# --------------------------------------------------------------------------
# protocol potato
# --------------------------------------------------------------------------

def test_labels_come_back_through_the_scheme_reader(tmp_path, store, server):
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url})
    preds = _run(store, app, eng, src, RADIO, _items("good film", "dull film"))
    assert (preds["i0"].value, preds["i1"].value) == ("pos", "neg")
    assert preds["i0"].raw_conf == pytest.approx(0.9)
    # The server was told what it is labelling.
    [body] = server.requests
    assert body["schema"] == {"name": "sentiment", "annotation_type": "radio",
                              "labels": ["pos", "neg"], "description": ""}
    assert [i["id"] for i in body["items"]] == ["i0", "i1"]
    assert body["items"][0]["data"] == {"id": "i0", "text": "good film"}


def test_spans_and_no_spans(tmp_path, store, server):
    app = _app(tmp_path, [SPANS])
    eng, src = _source(app, {"base_url": server.url})
    preds = _run(store, app, eng, src, SPANS, _items("met Ada", "nobody"))
    assert [(s["start"], s["end"], s["label"]) for s in preds["i0"].value] == [(4, 7, "PER")]
    assert preds["i1"].value == [] and preds["i1"].status == "ok"


def test_a_bearer_token_from_the_environment(tmp_path, store, server, monkeypatch):
    monkeypatch.setenv("MY_MODEL_KEY", "s3cret-token")
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url,
                             "options": {"api_key_env": "MY_MODEL_KEY"}})
    _run(store, app, eng, src, RADIO, _items("good"))
    assert server.headers[0]["Authorization"] == "Bearer s3cret-token"


def test_the_sources_api_key_is_a_bearer_token_too(tmp_path, store, server):
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url, "api_key": "k-123"})
    _run(store, app, eng, src, RADIO, _items("good"))
    assert server.headers[0]["Authorization"] == "Bearer k-123"


def test_items_go_in_batches(tmp_path, store, server):
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url, "options": {"batch_size": 2}})
    preds = _run(store, app, eng, src, RADIO, _items(*["good"] * 5))
    assert [len(b["items"]) for b in server.requests] == [2, 2, 1]
    assert len(preds) == 5


def test_a_busy_server_is_retried(tmp_path, store, server):
    server.fail_first, server.retry_after = 1, "0"
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url})
    preds = _run(store, app, eng, src, RADIO, _items("good"))
    assert len(server.requests) == 2 and preds["i0"].value == "pos"


def test_an_error_names_the_status_without_the_token(tmp_path, store, server, monkeypatch):
    monkeypatch.setenv("MY_MODEL_KEY", "s3cret-token")
    server.fail_first = 99
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url,
                             "options": {"api_key_env": "MY_MODEL_KEY"}},
                       runtime={"retries": 1})
    preds = _run(store, app, eng, src, RADIO, _items("good"))
    p = preds["i0"]
    assert p.status == "error" and "status 503" in p.reasoning
    assert "s3cret" not in p.reasoning
    assert len(server.requests) == 2     # one try and one retry


def test_an_item_the_server_skips_abstains(tmp_path, store, server):
    server.answer = {"predictions": [{"id": "i0", "prediction": "pos"},
                                     {"id": "i1", "prediction": "maybe"}]}
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url})
    preds = _run(store, app, eng, src, RADIO, _items("a", "b", "c"))
    assert preds["i0"].value == "pos"
    assert preds["i0"].raw_conf == pytest.approx(0.5)    # no confidence given
    assert preds["i2"].value is None and preds["i2"].status == "abstain"
    # A label the scheme does not have is never accepted.
    assert preds["i1"].value is None


def test_another_revision_behind_the_url_is_refused(tmp_path, store, server):
    server.revision = "r2"
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url, "revision": "r1"})
    s = Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(RADIO), _items("good"))
    assert s.status == "failed" and "serves revision 'r2'" in s.message
    assert server.requests == []


def test_the_revision_makes_the_labeler(tmp_path, server):
    app = _app(tmp_path, [RADIO])
    scheme = SchemeSpec.from_scheme(RADIO)
    v1 = _source(app, {"base_url": server.url, "revision": "r1"})[1].version(scheme)
    v2 = _source(app, {"base_url": server.url, "revision": "r2"})[1].version(scheme)
    assert v1.version_id != v2.version_id


def test_images_are_sent_for_image_schemes(tmp_path, store, server):
    from PIL import Image
    Image.new("RGB", (4, 4)).save(tmp_path / "a.png")
    app = _app(tmp_path, [BOXES])
    eng, src = _source(app, {"base_url": server.url})
    items = [ItemView("i0", "a.png", {"id": "i0", "text": "a.png"}),
             ItemView("i1", "gone.png", {"id": "i1", "text": "gone.png"})]
    preds = _run(store, app, eng, src, BOXES, items)
    sent = {i["id"]: i.get("media") for i in server.requests[0]["items"]}
    assert sent["i0"]["mime"] == "image/png" and sent["i0"]["base64"]
    assert sent["i1"] is None
    assert [o["label"] for o in preds["i0"].value] == ["person"]
    assert preds["i0"].conf == {"boxes": [0.7]}
    assert preds["i1"].status == "abstain"


def test_text_leaving_the_machine_is_redacted(tmp_path, store, server, monkeypatch):
    # The test server is on this machine; pretend it is not.
    from potato.labeling_engine.runtime import calls
    monkeypatch.setattr(calls, "_is_local", lambda *a, **k: False)
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url},
                       features={"pii_redaction": True})
    _run(store, app, eng, src, RADIO, _items("good, mail jane.doe@example.com"))
    sent = json.dumps(server.requests[0])
    assert "jane.doe@example.com" not in sent and "[EMAIL]" in sent


@pytest.mark.parametrize("source,needle", [
    ({}, "base_url"),
    ({"base_url": "ftp://x"}, "base_url"),
    ({"base_url": "http://x", "options": {"protocol": "nope"}}, "neither potato"),
    ({"base_url": "http://x", "options": {"api_key_env": "sk-abc 123"}},
     "name of an environment variable"),
])
def test_config_mistakes_are_named(tmp_path, source, needle):
    with pytest.raises(Exception, match=needle):
        _source(_app(tmp_path, [RADIO]), source)


def test_a_scheme_the_engine_cannot_score_is_unsupported(tmp_path, server):
    free = {"name": "note", "annotation_type": "text"}
    _eng, src = _source(_app(tmp_path, [free]), {"base_url": server.url})
    scheme = SchemeSpec.from_scheme(free)
    assert not src.supports(scheme)
    assert "cannot score text" in src.unsupported_reason(scheme)


# --------------------------------------------------------------------------
# A training bridge
# --------------------------------------------------------------------------

class ToyBridge(Trainer):
    """Checks its 'service' in fit and writes a card predict reads."""
    name = "test-toy-bridge"
    kinds = ("nominal",)
    predict_only = True
    fits = 0

    @classmethod
    def default_params(cls):
        return {"answer": "pos"}

    @classmethod
    def params_schema(cls):
        return {"type": "object", "properties": {"answer": {"type": "string"}},
                "additionalProperties": False}

    def fit(self, spec, bundle, report):
        ToyBridge.fits += 1
        os.makedirs(spec.workdir, exist_ok=True)
        with open(os.path.join(spec.workdir, "bridge.json"), "w") as f:
            json.dump({"answer": spec.params["answer"]}, f)
        return FitResult(model_version="toy")

    def predict(self, spec, artifact_dir, items, report):
        with open(os.path.join(artifact_dir, "bridge.json")) as f:
            answer = json.load(f)["answer"]
        for item in items:
            yield PredictionRecord(item.instance_id, spec.schemas[0].name,
                                   {"label": answer}, confidence=0.8)


@pytest.fixture
def bridge():
    ToyBridge.fits = 0
    registry.register(ToyBridge)
    yield ToyBridge
    registry.unregister(ToyBridge.name)


def test_a_bridge_checks_once_and_labels(tmp_path, store, bridge):
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"options": {"protocol": bridge.name, "answer": "neg"}})
    runner = Runner(store, app, eng)
    scheme = SchemeSpec.from_scheme(RADIO)
    runner.predict(src, scheme, _items("a", "b"))
    s = runner.predict(src, scheme, _items("c", "d", "e")[2:])
    preds = store.current_predictions("sentiment", s.source_version_id)
    assert {p.value for p in preds.values()} == {"neg"}
    assert all(p.raw_conf == pytest.approx(0.8) for p in preds.values())
    assert bridge.fits == 1


def test_a_bridge_refuses_an_unknown_parameter(tmp_path, store, bridge):
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"options": {"protocol": bridge.name, "answr": "neg"}})
    s = Runner(store, app, eng).predict(src, SchemeSpec.from_scheme(RADIO), _items("a"))
    # A misspelt parameter would otherwise be ignored and the default used.
    assert s.status == "failed" and "does not take answr" in s.message
    assert bridge.fits == 0


def test_a_bridge_labels_only_its_kinds(tmp_path, bridge):
    _eng, src = _source(_app(tmp_path, [SPANS]), {"options": {"protocol": bridge.name}})
    scheme = SchemeSpec.from_scheme(SPANS)
    assert not src.supports(scheme)
    assert "does not predict span answers" in src.unsupported_reason(scheme)


def test_a_trainer_that_fits_is_not_an_endpoint(tmp_path):
    _eng, src = _source(_app(tmp_path, [RADIO]), {"options": {"protocol": "sklearn-text"}})
    assert "use a training run" in src.unsupported_reason(SchemeSpec.from_scheme(RADIO))



# --------------------------------------------------------------------------
# Review round 1
# --------------------------------------------------------------------------

@pytest.fixture
def other():
    """A second server, to be redirected to."""
    from flask import Flask, request
    from werkzeug.serving import make_server
    seen = []
    app = Flask("other")

    @app.post("/v1/predict")
    def predict():
        seen.append(request.get_data())
        return {"predictions": []}

    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield type("Other", (), {"url": "http://127.0.0.1:%d" % srv.server_port, "seen": seen})
    srv.shutdown()


def test_a_redirect_is_not_followed_with_the_items(tmp_path, store, server, other):
    server.redirect_to = other.url + "/v1/predict"
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url})
    preds = _run(store, app, eng, src, RADIO, _items("secret text"))
    assert other.seen == []
    assert preds["i0"].status == "error" and "redirect" in preds["i0"].reasoning
    assert "Set base_url to the final address" in preds["i0"].reasoning


def test_a_link_out_of_the_project_is_not_sent(tmp_path, store, server):
    from PIL import Image
    outside = tmp_path / "outside"
    outside.mkdir()
    Image.new("RGB", (4, 4)).save(outside / "secret.png")
    task = tmp_path / "task"
    task.mkdir()
    os.symlink(outside / "secret.png", task / "link.png")
    Image.new("RGB", (4, 4)).save(task / "ok.png")
    app = _app(task, [BOXES])
    eng, src = _source(app, {"base_url": server.url})
    _run(store, app, eng, src, BOXES, [
        ItemView("i0", "link.png", {"id": "i0", "text": "link.png"}),
        ItemView("i1", "ok.png", {"id": "i1", "text": "ok.png"})])
    sent = {i["id"]: i.get("media") for i in server.requests[0]["items"]}
    assert sent["i0"] is None and sent["i1"]


def test_an_image_goes_out_without_its_file_name(tmp_path, store, server):
    from PIL import Image
    Image.new("RGB", (4, 4)).save(tmp_path / "john.smith@example.com.png")
    app = _app(tmp_path, [BOXES])
    eng, src = _source(app, {"base_url": server.url})
    _run(store, app, eng, src, BOXES, [ItemView("i0", "john.smith@example.com.png", {
        "id": "i0", "text": "john.smith@example.com.png"})])
    media = server.requests[0]["items"][0]["media"]
    assert media["name"] == "image.png"


def test_retry_after_is_waited_once_between_tries(tmp_path, store, server):
    import time as _time
    server.fail_first, server.retry_after = 99, "1"
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url}, runtime={"retries": 1})
    started = _time.time()
    preds = _run(store, app, eng, src, RADIO, _items("good"))
    took = _time.time() - started
    assert preds["i0"].status == "error" and len(server.requests) == 2
    # One wait before the retry, none after the last try.
    assert 1.0 <= took < 1.9


@pytest.mark.parametrize("value,expected", [
    ("2", 2.0), ("1e9", 30.0), ("nan", 0.0), ("-5", 0.0), ("soon", 0.0),
    ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0)])
def test_retry_after_values(value, expected):
    from potato.labeling_engine.sources.endpoint import _retry_after
    assert _retry_after(value) == expected


def test_a_proxy_5xx_is_retried():
    from potato.labeling_engine.runtime.calls import _is_transient
    assert _is_transient(RuntimeError("x answered status 522: origin timed out"))
    assert _is_transient(RuntimeError("x answered status 503: busy"))
    assert not _is_transient(RuntimeError("x answered 404: no"))


def test_a_short_token_is_scrubbed_too(tmp_path, store, server, monkeypatch):
    monkeypatch.setenv("MY_MODEL_KEY", "abc")
    server.fail_first = 99
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url, "options": {"api_key_env": "MY_MODEL_KEY"}},
                       runtime={"retries": 0})
    preds = _run(store, app, eng, src, RADIO, _items("good"))
    assert "Bearer abc" not in preds["i0"].reasoning
    assert "status 503" in preds["i0"].reasoning


def test_the_stored_version_holds_no_credentials(tmp_path):
    app = _app(tmp_path, [RADIO])
    _eng, src = _source(app, {"base_url": "https://u:pw@models.example.org/m?key=k123",
                              "options": {"api_key": "sk-1", "api_key_env": "X",
                                          "batch_size": 4, "threshold": 0.5}})
    sv = src.version(SchemeSpec.from_scheme(RADIO))
    stored = json.dumps(sv.params) + src.prompt_template(SchemeSpec.from_scheme(RADIO))
    for secret in ("pw", "k123", "sk-1"):
        assert secret not in stored
    assert sv.params["options"] == {"threshold": 0.5}
    assert sv.params["base_url"] == "https://models.example.org/m?key=*"


def test_batch_size_and_the_token_name_are_not_the_model(tmp_path, server):
    app = _app(tmp_path, [RADIO])
    scheme = SchemeSpec.from_scheme(RADIO)
    a = _source(app, {"base_url": server.url, "options": {"batch_size": 4}})[1]
    b = _source(app, {"base_url": server.url, "options": {"batch_size": 8,
                                                          "api_key_env": "K"}})[1]
    assert a.version(scheme).version_id == b.version(scheme).version_id


def test_an_unreadable_info_is_asked_once_and_warned(tmp_path, store, server, caplog):
    server.info_status = 503
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url, "revision": "r1",
                             "options": {"batch_size": 1}})
    with caplog.at_level("WARNING"):
        _run(store, app, eng, src, RADIO, _items("good", "good"))
        _run(store, app, eng, src, RADIO, _items("good", "good", "good"))
    assert server.info_calls == 1
    assert "could not be checked" in caplog.text


@pytest.mark.parametrize("source,needle", [
    ({"base_url": "http://x", "revision": 1.10}, "revision must be text"),
    ({"base_url": "http://x", "options": {"batch_size": "abc"}}, "batch_size"),
    ({"base_url": "http://x", "options": {"batch_size": 0}}, "batch_size"),
])
def test_more_config_mistakes_are_named(tmp_path, source, needle):
    with pytest.raises(Exception, match=needle):
        _source(_app(tmp_path, [RADIO]), source)


class SlowBridge(ToyBridge):
    name = "test-slow-bridge"

    def fit(self, spec, bundle, report):
        import time as _time
        _time.sleep(0.2)
        return super().fit(spec, bundle, report)


def test_a_bridge_is_checked_once_under_threads(tmp_path, bridge):
    from concurrent.futures import ThreadPoolExecutor
    registry.register(SlowBridge)
    try:
        app = _app(tmp_path, [RADIO])
        eng, src = _source(app, {"options": {"protocol": SlowBridge.name, "answer": "pos"}})
        scheme = SchemeSpec.from_scheme(RADIO)
        sv = src.version(scheme)

        class Ctx:
            def call(self, sv, ep, prompt, invoke=None, **k):
                reply, _u = invoke(prompt)
                return type("R", (), {"ok": True, "reply": reply, "call_id": 1,
                                      "error": None})()

        def one(n):
            return src.predict_batch(_items(f"t{n}"), scheme, Ctx(), sv)

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(one, range(4)))
        assert all(r[0].value == "pos" for r in results)
        assert ToyBridge.fits == 1
    finally:
        registry.unregister(SlowBridge.name)



# --------------------------------------------------------------------------
# Review round 2
# --------------------------------------------------------------------------

def _vid(tmp_path, source):
    app = _app(tmp_path, [RADIO])
    return _source(app, source)[1].version(SchemeSpec.from_scheme(RADIO))


@pytest.mark.parametrize("name", ["max_tokens", "tokenizer", "label_key", "key_field",
                                  "max_secrets"])
def test_model_options_with_key_like_names_are_versioned(tmp_path, name):
    a = _vid(tmp_path, {"base_url": "http://h", "options": {name: 3}})
    b = _vid(tmp_path, {"base_url": "http://h", "options": {name: 4}})
    assert a.version_id != b.version_id


@pytest.mark.parametrize("name", ["api_key", "secret_key", "auth_token", "password",
                                  "client_secret", "token", "bearer", "jwt", "cookie",
                                  "session_id", "pwd", "db_credentials", "code"])
def test_secret_options_are_not_versioned_or_stored(tmp_path, name):
    a = _vid(tmp_path, {"base_url": "http://h", "options": {name: "s3cr3t-a"}})
    b = _vid(tmp_path, {"base_url": "http://h", "options": {name: "s3cr3t-b"}})
    assert a.version_id == b.version_id and "s3cr3t" not in json.dumps(a.params)


def test_a_query_that_chooses_the_model_is_versioned(tmp_path):
    a = _vid(tmp_path, {"base_url": "http://h:1/p?model=a&key=k1"})
    b = _vid(tmp_path, {"base_url": "http://h:1/p?model=b&key=k1"})
    c = _vid(tmp_path, {"base_url": "http://h:1/p?model=a&key=k2"})
    assert a.version_id != b.version_id
    assert a.version_id == c.version_id      # a new key is the same model
    assert "k1" not in json.dumps(a.params)
    assert a.params["base_url"] == "http://h:1/p?key=*&model=a"


def test_protocol_potato_said_or_not_is_one_labeler(tmp_path):
    a = _vid(tmp_path, {"base_url": "http://h"})
    b = _vid(tmp_path, {"base_url": "http://h", "options": {"protocol": "potato"}})
    assert a.version_id == b.version_id


def test_a_token_in_a_redirect_path_is_scrubbed(tmp_path, store, server, monkeypatch):
    monkeypatch.setenv("MY_MODEL_KEY", "tok-98765")
    server.redirect_to = "http://elsewhere.example/v1/predict/tok-98765"
    app = _app(tmp_path, [RADIO])
    eng, src = _source(app, {"base_url": server.url,
                             "options": {"api_key_env": "MY_MODEL_KEY"}})
    preds = _run(store, app, eng, src, RADIO, _items("x"))
    assert "redirect" in preds["i0"].reasoning and "tok-98765" not in preds["i0"].reasoning
