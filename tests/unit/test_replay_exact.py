"""Replay matches a call exactly even when recordings are masked.

With trace_ingestion.pii_redaction on, a recording stores masked arguments,
so lookup(email=ann@...) and lookup(email=bob@...) were both stored as
lookup(email=[EMAIL]) and replayed the first one's answer for both. A keyed
digest of the arguments as made is stored with the call instead."""

import os
import stat

import pytest

from potato.experiments.models import Experiment, ExperimentResult
from potato.experiments.tools import ToolError, ToolSimulation, _replay_secret


class Experiments:
    def __init__(self, *exps):
        self.by_id = {e.id: e for e in exps}

    def get(self, eid):
        return self.by_id.get(eid)


def config(tmp_path, masking=True):
    cfg = {"output_annotation_dir": str(tmp_path)}
    if masking:
        cfg["trace_ingestion"] = {"pii_redaction": {"enabled": True}}
    return cfg


def record(tmp_path, masking=True):
    """Two lookups that differ only in the email address, answered differently."""
    sim = ToolSimulation("rec", {"tools": {"lookup": {"mode": "static", "responses": ["Ann's order", "Bob's order"]}}},
                         config(tmp_path, masking))
    session = sim.session("exp-1:e1:0", "e1")
    session.call("lookup", {"email": "ann@example.com"})
    session.call("lookup", {"email": "bob@example.com"})
    calls = session.logged_calls()
    exp = Experiment(id="exp-1", dataset_name="d", dataset_version="v", results=[
        ExperimentResult(example_id="e1", outputs={"tool_calls": calls})])
    return calls, exp


def replay(tmp_path, exp, masking=True):
    sim = ToolSimulation("rep", {"tools": {"lookup": {"mode": "replay", "experiment": "exp-1"}}},
                         config(tmp_path, masking), experiments=Experiments(exp))
    return sim.session("exp-2:e1:0", "e1")


def test_the_recording_is_masked_but_keeps_a_digest(tmp_path):
    calls, _ = record(tmp_path)
    assert calls[0]["arguments"] == calls[1]["arguments"] == {"email": "[EMAIL]"}
    assert calls[0]["args_key"].startswith("hmac:") and calls[0]["args_key"] != calls[1]["args_key"]
    assert "ann@example.com" not in repr(calls)


def test_each_call_gets_its_own_answer(tmp_path):
    _, exp = record(tmp_path)
    session = replay(tmp_path, exp)
    assert session.call("lookup", {"email": "bob@example.com"}) == "Bob's order"
    assert session.call("lookup", {"email": "ann@example.com"}) == "Ann's order"


def test_an_address_never_recorded_gets_no_answer(tmp_path):
    _, exp = record(tmp_path)
    with pytest.raises(ToolError):
        replay(tmp_path, exp).call("lookup", {"email": "carol@example.com"})


def test_a_recording_without_digests_still_replays_as_before(tmp_path):
    calls, exp = record(tmp_path)
    for call in calls:
        call.pop("args_key")
    # Matched on the masked arguments, as before: the first recorded answer.
    assert replay(tmp_path, exp).call("lookup", {"email": "bob@example.com"}) == "Ann's order"


def test_without_masking_nothing_changes(tmp_path):
    calls, exp = record(tmp_path, masking=False)
    assert "args_key" not in calls[0] and calls[1]["arguments"] == {"email": "bob@example.com"}
    assert replay(tmp_path, exp, masking=False).call("lookup", {"email": "bob@example.com"}) == "Bob's order"
    assert not os.path.exists(os.path.join(tmp_path, "eval_store", "replay_secret"))


def test_the_secret_is_private_and_kept(tmp_path):
    first = _replay_secret(config(tmp_path))
    path = os.path.join(tmp_path, "eval_store", "replay_secret")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert _replay_secret(config(tmp_path)) == first and len(first) == 64
