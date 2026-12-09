"""Label sets for proposed segments: transcripts cached per file, the
conformal fit on the study's labelled segments, sets smaller than every
label, and the gates."""

import json
import os
import shutil

import pytest

from potato.ai import segment_labels as sl
from potato.ai.decision_endpoint import DecisionAnswer
from tests.helpers.test_utils import create_test_directory

SCHEME = {"name": "turns", "annotation_type": "audio_annotation", "description": "Who is speaking?",
          "labels": [{"name": "host"}, {"name": "guest"}, {"name": "ad"}]}


def words(path):
    """A transcript: the host says 'welcome', the guest says 'thanks', an ad
    says 'buy'."""
    return [{"start": float(n), "end": float(n) + 1, "text": w}
            for n, w in enumerate(["welcome back", "thanks for having me", "buy now",
                                   "welcome", "thanks", "buy"] * 10)]


class Endpoint:
    def decide(self, text, questions):
        q = questions[0]
        word = {"welcome": "host", "thanks": "guest", "buy": "ad"}
        top = next((lab for w, lab in word.items() if w in text), "host")
        probs = {o: (0.8 if o == top else 0.1) for o in q.options}
        return [DecisionAnswer(q.id, top, probs[top], probs)]


class Assist:
    model_version = "laya:test"

    def endpoint(self):
        return Endpoint()


class Label:
    def get_schema(self):
        return "turns"

    def get_name(self):
        return "_data"


class State:
    def __init__(self, segments):
        self.segments = segments

    def get_annotated_instance_ids(self):
        return ["v1"]

    def get_label_annotations(self, iid):
        return {Label(): json.dumps({"segments": self.segments})}


@pytest.fixture
def config():
    task_dir = create_test_directory("segment_labels_unit")
    shutil.rmtree(os.path.join(task_dir, ".potato"), ignore_errors=True)
    media = os.path.join(task_dir, "talk.wav")
    with open(media, "wb") as handle:
        handle.write(b"RIFF")
    return {"task_dir": task_dir, "annotation_schemes": [SCHEME],
            "decision_assist": {"enabled": True, "source": {"endpoint_type": "laya", "model": "x"}},
            "segment_proposals": {"enabled": True, "schemes": ["turns"],
                                  "label_sets": {"enabled": True, "min_labels": 10,
                                                 "coverage": 0.9}}}, media


def labelled(n_wrong=3):
    """Saved segments, one per transcript line; a few labelled against the words."""
    truth = ["host", "guest", "ad"]
    out = [{"start_time": float(n), "end_time": n + 1.0, "label": truth[n % 3]} for n in range(60)]
    for k in range(n_wrong):
        out[k * 7]["label"] = "guest" if out[k * 7]["label"] != "guest" else "host"
    return out


def test_transcripts_are_cached_per_file(config):
    cfg, media = config
    calls = []
    first = sl.transcript(cfg, media, lambda p: calls.append(p) or words(p))
    again = sl.transcript(cfg, media, lambda p: calls.append(p) or words(p))
    assert first == again and len(calls) == 1


def test_the_fit_and_the_sets(config, monkeypatch):
    cfg, media = config
    monkeypatch.setattr("potato.ai.segment_proposals.has_audio", lambda p: True)
    state = State(labelled())
    status = sl.fit(cfg, "turns", {"u": state}, Assist(), lambda iid: media, transcribe=words)
    assert status["ready"] and status["n"] == 60 and status["qhat"] is not None
    assert status["empirical_coverage"] >= 0.9
    proposals = [{"start": 0.0, "end": 1.0}, {"start": 2.0, "end": 3.0}]
    out = sl.label_sets(cfg, Assist(), SCHEME, media, proposals, transcribe=words)
    assert out[0]["labels"] == ["host"] and out[1]["labels"] == ["ad"]


def test_no_sets_before_a_fit_with_enough_segments(config, monkeypatch):
    cfg, media = config
    monkeypatch.setattr("potato.ai.segment_proposals.has_audio", lambda p: True)
    proposals = [{"start": 0.0, "end": 1.0}]
    assert sl.label_sets(cfg, Assist(), SCHEME, media, proposals, transcribe=words) == proposals
    with pytest.raises(ValueError, match="min_labels"):
        sl.fit(cfg, "turns", {"u": State(labelled()[:5])}, Assist(), lambda iid: media,
               transcribe=words)


def test_a_segment_with_no_words_gets_no_set(config, monkeypatch):
    cfg, media = config
    monkeypatch.setattr("potato.ai.segment_proposals.has_audio", lambda p: True)
    sl.fit(cfg, "turns", {"u": State(labelled())}, Assist(), lambda iid: media, transcribe=words)
    out = sl.label_sets(cfg, Assist(), SCHEME, media, [{"start": 500.0, "end": 501.0}],
                        transcribe=words)
    assert "labels" not in out[0]


@pytest.mark.parametrize("block, extra, match", [
    ({"enabled": True}, {"decision_assist": {}}, "needs decision_assist"),
    ({"enabled": True}, {"decision_assist": {"enabled": True, "source": {
        "endpoint_type": "systemone", "base_url": "https://api.typesafe.ai"}}}, "on this server"),
    ({"coverage": 1.0}, {}, "coverage"),
])
def test_validation(block, extra, match):
    cfg = {"annotation_schemes": [SCHEME], "segment_proposals": {"label_sets": block}, **extra}
    with pytest.raises(ValueError, match=match):
        sl.validate(cfg)


def test_a_page_never_waits_for_a_transcript_and_failures_are_cached(config, monkeypatch):
    """potato-skill: Whisper ran inside the first annotator's request, others
    queued on the file lock, and a failure was retried on every request."""
    import threading
    import time
    cfg, media = config
    monkeypatch.setattr("potato.ai.segment_proposals.has_audio", lambda p: True)
    release = threading.Event()

    def slow(path):
        release.wait(2)
        return words(path)

    begin = time.monotonic()
    assert sl.transcript(cfg, media, slow, block=False) is None
    assert time.monotonic() - begin < 0.5
    release.set()
    for _ in range(50):
        if sl.transcript(cfg, media, slow, block=False):
            break
        time.sleep(0.05)
    assert sl.transcript(cfg, media, slow, block=False)[0]["text"] == "welcome back"

    calls = []
    cfg2 = {**cfg, "segment_proposals": {**cfg["segment_proposals"],
                                         "label_sets": {**cfg["segment_proposals"]["label_sets"],
                                                        "asr_model": "broken"}}}

    def boom(path):
        calls.append(path)
        raise RuntimeError("no model")

    assert sl.transcript(cfg2, media, boom) is None
    assert sl.transcript(cfg2, media, boom) is None
    assert len(calls) == 1


def test_the_transcript_cache_is_keyed_by_language(config):
    cfg, media = config
    other = {**cfg, "segment_proposals": {**cfg["segment_proposals"],
                                          "label_sets": {**cfg["segment_proposals"]["label_sets"],
                                                         "language": "de"}}}
    assert sl._transcript_path(cfg, media, "base", None) != sl._transcript_path(other, media, "base", "de")


def test_label_sets_get_their_own_record_the_first_time_they_are_shown(config, monkeypatch):
    """potato-skill: the proposals record was written on the first offer, so a
    first offer without sets left the item looking as if none were shown."""
    from unittest.mock import patch
    from potato.ai import segment_proposals as sp
    from potato.ai.exposure import exposures
    cfg, media = config
    monkeypatch.setattr("potato.ai.segment_proposals.has_audio", lambda p: True)
    cfg["annotation_schemes"] = [SCHEME]
    cfg["item_properties"] = {"text_key": "audio"}

    class St:
        instance_id_to_behavioral_data = {}

    state = St()
    item = {"audio": "talk.wav"}
    compute = lambda p, s: [{"start": 0.0, "end": 1.0}, {"start": 2.0, "end": 3.0}]  # noqa: E731
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: False), \
            patch("potato.ai.decision_assist.get_decision_assist", lambda c: Assist()):
        sp.offer(cfg, state, "u", "v1", "turns", item, compute)          # no fit yet: no sets
        assert exposures(state, "v1", "segment_label_sets") == []
        sl.fit(cfg, "turns", {"u": State(labelled())}, Assist(), lambda iid: media, transcribe=words)
        result = sp.offer(cfg, state, "u", "v1", "turns", item, compute)
    assert [seg.get("labels") for seg in result["segments"]] == [["host"], ["ad"]]
    [record] = exposures(state, "v1", "segment_label_sets")
    assert record["with_label_sets"] == 2 and [s[2] for s in record["sets"]] == [["host"], ["ad"]]
    assert len(exposures(state, "v1", "segment_proposals")) == 1
