"""Segment proposals for audio and video (AI assistance wave 3, idea 17)."""

import os
import shutil
from unittest.mock import patch

import pytest

from potato.ai import segment_proposals as sp
from potato.ai.exposure import exposures
from tests.helpers.test_utils import create_test_directory

SCHEME = {"name": "utts", "annotation_type": "audio_annotation"}


@pytest.fixture
def config():
    task_dir = create_test_directory("segment_proposals_unit")
    shutil.rmtree(os.path.join(task_dir, ".potato"), ignore_errors=True)
    os.makedirs(os.path.join(task_dir, "audio"), exist_ok=True)
    with open(os.path.join(task_dir, "audio", "a.wav"), "wb") as handle:
        handle.write(b"RIFF....")
    cfg = {"task_dir": task_dir, "annotation_schemes": [SCHEME],
           "item_properties": {"text_key": "audio"},
           "segment_proposals": {"enabled": True, "schemes": ["utts"]}}
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: i == "held"):
        yield cfg


class State:
    def __init__(self):
        self.instance_id_to_behavioral_data = {}


def vad(calls):
    def compute(path, source):
        calls.append((os.path.basename(path), source))
        return [{"start": 0.0, "end": 1.2}, {"start": 1.5, "end": 1.7}, {"start": 2.0, "end": 4.0}]
    return compute


def test_short_segments_are_dropped_and_proposals_are_cached(config):
    calls = []
    state = State()
    first = sp.offer(config, state, "u1", "i1", "utts", {"audio": "audio/a.wav"}, vad(calls))
    again = sp.offer(config, state, "u1", "i1", "utts", {"audio": "audio/a.wav"}, vad(calls))
    assert [s["start"] for s in first["segments"]] == [0.0, 2.0]
    assert again["segments"] == first["segments"] and calls == [("a.wav", "vad")]
    [record] = exposures(state, "i1", "segment_proposals")
    assert record["offered"] == 2 and record["timing"] == "before_answer"


@pytest.mark.parametrize("value", ["https://example.org/a.wav", "../../etc/passwd",
                                   "audio/missing.wav"])
def test_remote_outside_or_missing_media_gets_nothing(config, value):
    calls = []
    result = sp.offer(config, State(), "u1", "i1", "utts", {"audio": value}, vad(calls))
    assert result["segments"] == [] and calls == []


def test_held_out_pairs_get_nothing(config):
    calls = []
    assert sp.offer(config, State(), "u1", "held", "utts", {"audio": "audio/a.wav"},
                    vad(calls))["segments"] == []
    assert calls == []


@pytest.mark.parametrize("block, match", [
    ({"enabled": True, "schemes": ["nope"]}, "audio_annotation"),
    ({"enabled": True, "schemes": ["boxes"]}, "audio_annotation or video_annotation"),
    ({"source": "whisper"}, "source"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        sp.validate({"annotation_schemes": [SCHEME, {"name": "boxes",
                                                      "annotation_type": "image_annotation"}],
                     "segment_proposals": block})


def test_video_schemes_are_accepted():
    sp.validate({"annotation_schemes": [{"name": "clip", "annotation_type": "video_annotation"}],
                 "segment_proposals": {"enabled": True, "schemes": ["clip"]}})


def test_a_slow_file_does_not_block_another(config):
    """potato-skill: proposals() held the module lock while computing, so one
    long diarization held up every annotator's request."""
    import threading
    import time
    with open(os.path.join(config["task_dir"], "audio", "b.wav"), "wb") as handle:
        handle.write(b"RIFF....b")
    started = threading.Event()

    def slow(path, source):
        started.set()
        time.sleep(1.0)
        return [{"start": 0.0, "end": 2.0}]

    t = threading.Thread(target=sp.proposals,
                         args=(config, os.path.join(config["task_dir"], "audio", "a.wav"), slow))
    t.start()
    started.wait(2)
    begin = time.monotonic()
    fast = sp.proposals(config, os.path.join(config["task_dir"], "audio", "b.wav"),
                        lambda p, s: [{"start": 0.0, "end": 1.0}])
    waited = time.monotonic() - begin
    t.join()
    assert fast == [{"start": 0.0, "end": 1.0}] and waited < 0.5


def test_a_video_with_no_soundtrack_gets_no_proposals_and_is_not_decoded(config):
    """faster-whisper raised IndexError decoding a silent video's soundtrack."""
    calls = []
    with patch.object(sp, "has_audio", lambda path: False):
        assert sp.proposals(config, os.path.join(config["task_dir"], "audio", "a.wav"),
                            vad(calls)) == []
    assert calls == []


def test_has_audio_reads_the_streams():
    # Without PyAV has_audio answers True for everything by design (the
    # decoder reports a missing track); CI installs no PyAV.
    pytest.importorskip("av")
    silent = "examples/video/video-annotation/data/files/1.mp4"
    voiced = "examples/audio/segment-questions/media/interview1.wav"
    if not (os.path.exists(silent) and os.path.exists(voiced)):
        pytest.skip("example media not present")
    assert sp.has_audio(silent) is False and sp.has_audio(voiced) is True
