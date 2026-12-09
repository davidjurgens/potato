"""The MONAI Label loop (potato/media/monai_loop.py) against a stubbed
requests session: what is uploaded, when a label counts as final, training
after N labels, retries, and the active-learning query's fallbacks."""

import gzip
import json
import os
from types import SimpleNamespace
from urllib.parse import urlsplit

import numpy as np
import pytest

nib = pytest.importorskip("nibabel")

from potato.media import monai_loop  # noqa: E402
from potato.media.volume_masks import masks_from_volume  # noqa: E402
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory  # noqa: E402

SHAPE = (8, 6, 4)
SCHEME = {"annotation_type": "volume_annotation", "name": "ct", "source_field": "volume",
          "description": "Segment",
          "labels": [{"name": "Lesion", "value": 3}, {"name": "Bone", "value": 7}]}


class Response:
    def __init__(self, status=200, body=None, raw=None):
        self.status_code = status
        self.content = raw if raw is not None else (json.dumps(body).encode() if body is not None
                                                     else b"")
        self.text = self.content.decode("latin-1")

    def json(self):
        return json.loads(self.content or b"null")


class Session:
    """Records each call; answers from ``routes[(method, path)]``."""

    def __init__(self):
        self.calls = []
        self.routes = {("GET", "/info/"): Response(body={"models": {
            "seg": {"labels": {"lesion": 1, "spleen": 5}}}})}

    def request(self, method, url, **kwargs):
        path = urlsplit(url).path
        self.calls.append(SimpleNamespace(method=method, url=url, path=path, **kwargs))
        answer = self.routes.get((method, path), Response(body={}))
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer()
        return answer

    def to(self, path):
        return [c for c in self.calls if c.path == path]


class Source:
    def __init__(self, items):
        self.items = items
        self.answer_map = {}
        self.decisions = {}
        self.queued = set()

    def item_ids(self):
        return list(self.items)

    def item(self, iid):
        return self.items.get(iid, {})

    def annotator_count(self, iid):
        return len(self.answer_map.get(iid, {}))

    def answers(self, iid):
        return dict(self.answer_map.get(iid, {}))

    def decision(self, iid):
        return self.decisions.get(iid)

    def awaiting_adjudication(self, iid):
        return iid in self.queued


@pytest.fixture
def study(monkeypatch):
    test_dir = create_test_directory("monai_loop_unit")
    media = os.path.join(test_dir, "media")
    os.makedirs(media, exist_ok=True)
    data = np.arange(np.prod(SHAPE), dtype=np.int16).reshape(SHAPE)
    # x flipped: the canonical grid differs from the file's.
    image = nib.Nifti1Image(data, np.diag([-2.0, 2.0, 3.0, 1.0]))
    image.header["descrip"] = b"Doe^Jane DOB 1970"
    image.header.extensions.append(nib.nifti1.Nifti1Extension("comment", b"MRN-0042-SECRET"))
    nib.save(image, os.path.join(media, "scan.nii.gz"))
    monkeypatch.setenv("MONAI_TEST_TOKEN", "t0ken")
    config = {"task_dir": test_dir, "media_directory": "media", "annotation_schemes": [SCHEME],
              "monai_label": {"servers": {"local": {"url": "http://127.0.0.1:9",
                                                    "token_env": "MONAI_TEST_TOKEN"}},
                              "loop": {"server": "local", "model": "seg", "train_after": 2,
                                       "train_params": {"max_epochs": 3}}}}
    source = Source({"v1": {"id": "v1", "volume": "scan.nii.gz"},
                     "v2": {"id": "v2", "volume": "scan.nii.gz"},
                     "bad/id": {"id": "bad/id", "volume": "scan.nii.gz"}})
    session = Session()
    loop = monai_loop.Loop(config, monai_loop.settings(config),
                           monai_loop.Store(monai_loop.store_path(config)), source, session=session)
    yield SimpleNamespace(loop=loop, session=session, source=source, config=config,
                          path=os.path.join(media, "scan.nii.gz"))
    cleanup_test_directory(test_dir)


def _volume(study):
    from potato.media.volumes import load_volume
    return load_volume(study.path)


def _answer(study, mask, label="Lesion"):
    return {"volume": "scan.nii.gz", "shape": list(_volume(study).shape), "labels": [label],
            "masks": {label: masks_from_volume(mask)}, "shapes": []}


def _cube(x0):
    mask = np.zeros(SHAPE, bool)
    mask[x0:x0 + 3, 1:4, 1:3] = True
    return mask


def _uploaded(call, field):
    name, payload, _type = call.files[field]
    return nib.Nifti1Image.from_bytes(gzip.decompress(payload)), payload


# -- config --------------------------------------------------------------------

def _config(**loop):
    return {"annotation_schemes": [SCHEME],
            "monai_label": {"servers": {"local": {"url": "http://127.0.0.1:8000"}},
                            "loop": {"server": "local", "model": "seg", **loop}}}


@pytest.mark.parametrize("change, message", [
    ({"server": "elsewhere"}, "'elsewhere' is not under monai_label.servers"),
    ({"model": "../x"}, "model is required"),
    ({"trigger": "on"}, "trigger must be fully_annotated or adjudicated"),
    ({"trigger": "adjudicated"}, "adjudication.enabled is not true"),
    ({"strategy": "random"}, "only under assignment_strategy: active_learning"),
    ({"strategy": "a/b"}, "strategy must be a MONAI Label strategy name"),
    ({"train_after": -1}, "train_after must be a whole number"),
    ({"min_annotators": 0}, "min_annotators must be a whole number of at least 1"),
    ({"schema": "nope"}, "'nope' is not a volume_annotation scheme"),
    ({"strategy_timeout": 90}, "strategy_timeout must be a number of seconds"),
    ({"consensus": "mean"}, "consensus must be majority or staple"),
])
def test_bad_loop_config_is_refused_with_the_reason(change, message):
    with pytest.raises(ValueError, match="Invalid monai_label") as exc:
        monai_loop.validate_config(_config(**change))
    assert message in str(exc.value)


def test_a_server_url_must_be_http():
    config = _config()
    config["monai_label"]["servers"]["local"]["url"] = "file:///etc/passwd"
    with pytest.raises(ValueError, match="url must be an http"):
        monai_loop.validate_config(config)


def test_two_volume_schemes_need_schema():
    config = _config()
    config["annotation_schemes"] = [SCHEME, {**SCHEME, "name": "mr"}]
    with pytest.raises(ValueError, match="schema is required"):
        monai_loop.validate_config(config)
    config["monai_label"]["loop"]["schema"] = "mr"
    monai_loop.validate_config(config)
    assert monai_loop.settings(config)["scheme"]["name"] == "mr"


def test_a_good_config_passes_and_resolves_defaults():
    config = _config(strategy="random", train_after=5)
    config["assignment_strategy"] = {"name": "active_learning"}
    config["num_annotators_per_item"] = 2
    monai_loop.validate_config(config)
    cfg = monai_loop.settings(config)
    assert (cfg["min_annotators"], cfg["trigger"], cfg["strategy_timeout"]) == (2, "fully_annotated", 2.0)


def test_the_config_loader_runs_the_check():
    from potato.server_utils.config_module import ConfigValidationError, validate_yaml_structure
    test_dir = create_test_directory("monai_loop_config")
    with open(os.path.join(test_dir, "d.jsonl"), "w") as fh:
        fh.write('{"id": "v1", "volume": "scan.nii.gz"}\n')
    config = {**_config(server="elsewhere"), "task_dir": test_dir, "annotation_task_name": "t",
              "output_annotation_dir": os.path.join(test_dir, "out"), "data_files": ["d.jsonl"],
              "item_properties": {"id_key": "id", "text_key": "volume"}}
    try:
        with pytest.raises(ConfigValidationError, match="not under monai_label.servers"):
            validate_yaml_structure(config, test_dir, test_dir)
        config["monai_label"]["loop"]["server"] = "local"
        validate_yaml_structure(config, test_dir, test_dir)
    finally:
        cleanup_test_directory(test_dir)


def test_the_loop_keys_are_known_config_keys():
    from potato.server_utils.config_module import KNOWN_CONFIG_KEYS
    assert set(KNOWN_CONFIG_KEYS["monai_label"]["loop"]) == set(monai_loop.LOOP_KEYS)


# -- images --------------------------------------------------------------------

def test_the_image_goes_with_a_fresh_header_never_the_file(study):
    with gzip.open(study.path) as raw:
        source = raw.read()
    assert b"Doe^Jane" in source and b"MRN-0042" in source       # the file has them
    study.loop.push_image("v1")
    (call,) = study.session.to("/datastore/image")
    image, payload = _uploaded(call, "file")
    sent = gzip.decompress(payload)
    assert b"Doe^Jane" not in sent and b"MRN-0042" not in sent
    assert not image.header.extensions
    from potato.media.volumes import engine_nifti
    assert payload == engine_nifti(_volume(study))
    assert call.method == "PUT" and call.params == {"image": "v1"}
    assert call.allow_redirects is False and call.timeout == 120.0
    assert call.headers == {"Authorization": "Bearer t0ken"}
    assert call.url.startswith("http://127.0.0.1:9/")
    assert study.loop.store.row("images", "v1")["status"] == "sent"


def test_an_id_that_is_not_a_plain_name_is_never_sent(study):
    with pytest.raises(ValueError, match="cannot be a MONAI Label image id"):
        study.loop.push_image("bad/id")
    with pytest.raises(ValueError, match="cannot be a MONAI Label image id"):
        study.loop.push_label("bad/id")
    assert study.session.calls == []


# -- labels --------------------------------------------------------------------

def test_one_answer_is_sent_in_the_models_values_on_the_images_grid(study):
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    assert study.loop.push_label("v1") == "sent"
    # The image goes first, then the label.
    assert [c.path for c in study.session.calls if c.method == "PUT"] == [
        "/datastore/image", "/datastore/label"]
    image, _ = _uploaded(study.session.to("/datastore/image")[0], "file")
    label_call = study.session.to("/datastore/label")[0]
    label, _ = _uploaded(label_call, "label")
    assert label_call.params == {"image": "v1", "tag": "final"}
    assert label.shape == image.shape and np.allclose(label.affine, image.affine)
    data = np.asanyarray(label.dataobj)
    # Lesion is the model's "lesion" (1), not the scheme's own 3.
    assert set(np.unique(data)) == {0, 1}
    assert np.array_equal(data == 1, _cube(1))
    info = json.loads(label_call.data["params"])
    assert info == {"source": "potato", "method": "single", "annotators": 1}
    assert "alice" not in label_call.data["params"]


def test_too_few_answers_wait_and_send_nothing(study):
    study.loop.cfg["min_annotators"] = 2
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    assert study.loop.push_label("v1") == "waiting"
    assert study.session.to("/datastore/label") == []
    assert study.loop.store.row("labels", "v1")["detail"] == "1 of 2 annotators"


def test_several_answers_are_sent_as_their_majority(study):
    study.loop.cfg["min_annotators"] = 3
    study.source.answer_map["v1"] = {u: _answer(study, _cube(x)) for u, x in
                                     (("a", 1), ("b", 1), ("c", 4))}
    assert study.loop.push_label("v1") == "sent"
    label, _ = _uploaded(study.session.to("/datastore/label")[0], "label")
    assert np.array_equal(np.asanyarray(label.dataobj) == 1, _cube(1))
    assert json.loads(study.session.to("/datastore/label")[0].data["params"])["method"] == "majority"


def test_an_adjudicated_decision_wins_over_the_answers(study):
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    study.source.decisions["v1"] = _answer(study, _cube(4))
    assert study.loop.push_label("v1") == "sent"
    label, _ = _uploaded(study.session.to("/datastore/label")[0], "label")
    assert np.array_equal(np.asanyarray(label.dataobj) == 1, _cube(4))


def test_an_item_in_the_adjudication_queue_is_held(study):
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    study.source.queued.add("v1")
    assert study.loop.push_label("v1") == "waiting"
    assert study.loop.store.row("labels", "v1")["detail"] == "waiting for adjudication"


def test_trigger_adjudicated_sends_only_decisions(study):
    study.loop.cfg["trigger"] = "adjudicated"
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    assert study.loop.push_label("v1") == "waiting"
    study.source.decisions["v1"] = _answer(study, _cube(1))
    assert study.loop.push_label("v1") == "sent"


def test_an_unchanged_label_is_not_sent_again(study):
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    study.loop.push_label("v1")
    assert study.loop.push_label("v1") == "unchanged"
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(2))}
    assert study.loop.push_label("v1") == "sent"
    assert len(study.session.to("/datastore/label")) == 2
    assert len(study.session.to("/datastore/image")) == 1


def test_an_answer_on_another_shape_is_refused(study):
    stale = _answer(study, _cube(1))
    stale["shape"] = [9, 9, 9]
    study.source.answer_map["v1"] = {"alice": stale}
    with pytest.raises(ValueError, match="drawn on a volume of shape"):
        study.loop.push_label("v1")


# -- training ------------------------------------------------------------------

def test_training_starts_after_train_after_labels(study):
    for iid in ("v1", "v2"):
        study.source.answer_map[iid] = {"alice": _answer(study, _cube(1))}
    study.loop.push_label("v1")
    assert study.session.to("/train/seg") == []
    study.loop.push_label("v2")
    (call,) = study.session.to("/train/seg")
    assert call.method == "POST" and call.json == {"max_epochs": 3}
    assert study.loop.store.get_meta("labels_since_training") == 0
    assert study.loop.store.get_meta("last_training")["trigger"] == "auto"


def test_a_busy_server_keeps_the_count_and_says_why(study):
    study.session.routes[("POST", "/train/seg")] = Response(429, {"detail": "Task is Already Running"})
    for iid in ("v1", "v2"):
        study.source.answer_map[iid] = {"alice": _answer(study, _cube(1))}
        study.loop.push_label(iid)
    record = study.loop.store.get_meta("last_training")
    assert record["started"] is False and record["error"] == "a training task is already running"
    assert study.loop.store.get_meta("labels_since_training") == 2


def test_manual_training_and_status(study):
    study.session.routes[("GET", "/train/")] = Response(body={
        "id": "t1", "status": "RUNNING", "start_ts": 1, "details": ["a long log ..."]})
    assert study.loop.train("cli")["started"] is True
    status = study.loop.status()
    assert status["training"]["server_status"] == {"id": "t1", "status": "RUNNING", "start_ts": 1}
    assert status["training"]["last_trigger"]["trigger"] == "cli"


# -- the worker ------------------------------------------------------------------

def test_an_unreachable_server_is_retried_then_given_up(study):
    import requests
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    study.session.routes[("GET", "/info/")] = requests.ConnectionError("refused")
    study.loop.store.queue("labels", "v1")
    assert study.loop.process_due() == 0
    row = study.loop.store.row("labels", "v1")
    assert row["status"] == "pending" and row["attempts"] == 1
    assert "could not reach MONAI Label" in row["last_error"]
    assert study.loop.process_due() == 0              # not due again yet
    assert study.loop.store.row("labels", "v1")["attempts"] == 1
    import time
    for _ in range(monai_loop.MAX_ATTEMPTS - 1):
        study.loop.process_due(now=time.time() + 10 ** 7)
    row = study.loop.store.row("labels", "v1")
    assert row["status"] == "failed" and row["attempts"] == monai_loop.MAX_ATTEMPTS
    errors = study.loop.status(remote=False)["recent_errors"]
    assert errors and errors[0]["item_id"] == "v1"


def test_a_refusal_fails_at_once_and_is_shown(study):
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    study.session.routes[("PUT", "/datastore/image")] = Response(400, {"detail": "bad image"})
    study.loop.store.queue("labels", "v1")
    study.loop.process_due()
    row = study.loop.store.row("labels", "v1")
    assert row["status"] == "failed" and "HTTP 400" in row["last_error"]
    assert "bad image" in row["last_error"]
    assert study.loop.status(remote=False)["labels"]["failed"] == 1


def test_a_redirect_is_not_followed(study):
    study.session.routes[("PUT", "/datastore/image")] = Response(302, {})
    from potato.media.monai_label import MonaiLabelError
    with pytest.raises(MonaiLabelError, match="HTTP 302"):
        study.loop.push_image("v1")


# -- active learning ---------------------------------------------------------------

def test_the_strategy_is_asked_with_a_short_timeout(study):
    study.loop.cfg.update(strategy="random", strategy_timeout=1.5)
    study.session.routes[("POST", "/activelearning/random")] = Response(body={"id": "v2"})
    assert study.loop.suggest("alice") == "v2"
    (call,) = study.session.to("/activelearning/random")
    assert call.timeout == 1.5 and call.allow_redirects is False
    assert "alice" not in json.dumps(call.json)


def test_a_failing_strategy_pauses_the_query(study):
    import requests
    study.loop.cfg["strategy"] = "random"
    study.session.routes[("POST", "/activelearning/random")] = requests.Timeout("slow")
    assert study.loop.suggest("alice") is None
    assert study.loop.suggest("bob") is None
    assert len(study.session.to("/activelearning/random")) == 1
    assert study.loop.al["errors"] == 1 and study.loop.al["skipped"] == 1


def test_an_empty_answer_means_no_pick(study):
    study.loop.cfg["strategy"] = "first"
    study.session.routes[("POST", "/activelearning/first")] = Response(body={})
    assert study.loop.suggest("alice") is None


# -- hooks -------------------------------------------------------------------------

def test_the_save_hook_only_queues(study, monkeypatch):
    monkeypatch.setattr(monai_loop, "_LOOP", study.loop)
    study.loop.cfg["min_annotators"] = 1
    study.source.answer_map["v1"] = {"alice": _answer(study, _cube(1))}
    assert monai_loop.on_save("v1") is True
    assert study.session.calls == []                  # nothing on the save path
    assert study.loop.store.row("labels", "v1")["status"] == "pending"
    assert monai_loop.on_save("v2") is False          # no answers yet
    decision = SimpleNamespace(instance_id="v2", label_decisions={"ct": "{}"})
    assert monai_loop.on_adjudication(decision) is True
    assert monai_loop.on_adjudication(SimpleNamespace(instance_id="v2",
                                                      label_decisions={"other": 1})) is False


def test_the_hooks_are_inert_without_a_loop(monkeypatch):
    monkeypatch.setattr(monai_loop, "_LOOP", None)
    assert monai_loop.on_save("anything") is False
    assert monai_loop.on_adjudication(SimpleNamespace(instance_id="x", label_decisions={})) is False


# -- the CLI -----------------------------------------------------------------------

def test_the_cli_pushes_images_and_labels_and_trains(study, capsys):
    import yaml
    test_dir = study.config["task_dir"]
    with open(os.path.join(test_dir, "items.jsonl"), "w") as fh:
        fh.write('{"id": "v1", "text": "one", "volume": "scan.nii.gz"}\n')
    path = os.path.join(test_dir, "config.yaml")
    with open(path, "w") as fh:
        yaml.safe_dump({**study.config, "data_files": ["items.jsonl"], "annotation_task_name": "t",
                        "item_properties": {"id_key": "id", "text_key": "text"},
                        "output_annotation_dir": "out"}, fh)
    session = Session()
    assert monai_loop.main(["push-images", path], session=session) == 0
    assert [c.params for c in session.to("/datastore/image")] == [{"image": "v1"}]
    assert monai_loop.main(["push-images", path], session=session) == 0     # already sent
    assert len(session.to("/datastore/image")) == 1
    assert monai_loop.main(["push-labels", path], session=session) == 0
    assert "v1: waiting (0 of 1 annotators)" in capsys.readouterr().out
    assert monai_loop.main(["train", path], session=session) == 0
    assert session.to("/train/seg")[0].json == {"max_epochs": 3}
    assert monai_loop.main(["status", path], session=session) == 0
    status = json.loads(capsys.readouterr().out.split("Training started.\n")[-1])
    assert status["images"]["sent"] == 1 and status["training"]["last_trigger"]["trigger"] == "cli"


def test_the_cli_says_what_is_wrong_with_the_config(study, capsys):
    import yaml
    path = os.path.join(study.config["task_dir"], "bad.yaml")
    config = json.loads(json.dumps(study.config))
    config["monai_label"]["loop"]["server"] = "elsewhere"
    with open(path, "w") as fh:
        yaml.safe_dump({**config, "data_files": []}, fh)
    assert monai_loop.main(["status", path], session=Session()) == 2
    assert "'elsewhere' is not under monai_label.servers" in capsys.readouterr().err
