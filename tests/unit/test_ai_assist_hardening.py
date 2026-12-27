"""
Findings from probing the AI-assistance features before 2.16.0, one test
each: what the annotator can read, what an annotator can compute, and what a
page can make the server do.
"""

import os
import shutil
import stat
from unittest.mock import patch

import pytest

from potato import assist_holdout as ah
from potato.ai import exposure as ex
from tests.helpers.test_utils import create_test_directory


@pytest.fixture
def task_dir():
    path = create_test_directory("ai_assist_hardening")
    shutil.rmtree(os.path.join(path, ".potato"), ignore_errors=True)
    ah._secrets.clear()
    yield path
    ah._secrets.clear()


class State:
    def __init__(self):
        self.instance_id_to_behavioral_data = {}


# -- 1. the annotator's copy of the behavioural record -----------------------------

def test_the_annotators_copy_has_no_exposure_records():
    state = State()
    ex.log_exposure(state, "i1", "sentiment", "second_look", "after_answer",
                    model_distribution={"sentiment": {"negative": 0.97, "positive": 0.03}})
    full = state.instance_id_to_behavioral_data["i1"].to_dict()
    assert any(e.get("exposure") for e in full["ai_usage"])
    view = ex.annotator_view(full)
    assert "model_distribution" not in repr(view)
    assert not any(e.get("exposure") for e in view["ai_usage"])


def test_exposure_records_are_capped_per_item_and_surface():
    state = State()
    for n in range(ex.MAX_EXPOSURES_PER_SURFACE + 30):
        ex.log_exposure(state, "i1", "x", "candidate_ranking", "before_answer", top=[str(n)])
    ex.log_exposure(state, "i1", "x", "second_look", "after_answer")
    assert len(ex.exposures(state, "i1", "candidate_ranking")) == ex.MAX_EXPOSURES_PER_SURFACE
    assert len(ex.exposures(state, "i1", "second_look")) == 1


# -- 2. quality-control items among other withheld items ---------------------------

QC = {"attention_checks": {"enabled": True}}


def _arms(task_dir, unit, arms):
    return {"task_dir": task_dir, **QC,
            "assist_experiment": {"unit": unit, "salt": "s", "arms": arms}}


@pytest.mark.parametrize("unit, arms", [
    ("pair", [{"name": "look", "surfaces": ["second_look"]}, {"name": "shown"}]),
    ("annotator", [{"name": "none"}, {"name": "shown"}]),
])
def test_checks_are_not_the_only_withheld_items(task_dir, unit, arms):
    """security probe P1: with no none arm, or for an annotator drawn into
    another arm, the checks were the only items in none."""
    config = _arms(task_dir, unit, arms)
    with patch.object(ah, "is_quality_control_item", lambda iid: str(iid).startswith("attn")):
        users = [f"u{n}" for n in range(40)]
        if unit == "annotator":
            users = [u for u in users if ah.assigned_arm(config, u, "w0") != "none"
                     or ah.assigned_arm(config, u, "w1") != "none"][:10]
        withheld = [ah.assigned_arm(config, u, f"w{i}") == "none"
                    for u in users for i in range(200)]
    share = sum(withheld) / len(withheld)
    assert 0.05 < share < 0.2, share


def test_without_quality_control_the_arms_are_as_drawn(task_dir):
    config = {"task_dir": task_dir, "assist_experiment": {"unit": "pair", "salt": "s", "arms": [
        {"name": "look", "surfaces": ["second_look"]}, {"name": "shown"}]}}
    assert not any(ah.assigned_arm(config, "u", f"w{i}") == "none" for i in range(300))


# -- 5. draws an annotator cannot compute ---------------------------------------------

def test_the_study_secret_is_private_kept_and_per_study(task_dir):
    config = {"task_dir": task_dir}
    first = ah.study_secret(config)
    path = os.path.join(task_dir, ".potato", ah.SECRET_FILE)
    assert len(first) >= 32 and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    ah._secrets.clear()
    assert ah.study_secret(config) == first            # read back after a restart
    other = create_test_directory("ai_assist_hardening_other")
    shutil.rmtree(os.path.join(other, ".potato"), ignore_errors=True)
    assert ah.study_secret({"task_dir": other}) != first


@pytest.mark.parametrize("no_link", [
    OSError(38, "Function not implemented"),   # Pyodide's filesystem
    PermissionError(1, "Operation not permitted"),  # FAT and some network mounts
    None,                                        # a build with no os.link at all
])
def test_the_secret_is_made_where_hard_links_do_not_work(task_dir, monkeypatch, no_link):
    """The in-browser runner (Pyodide) has no hard links, and creating the
    secret with os.link failed attention-check setup with a 500 there."""
    if no_link is None:
        monkeypatch.delattr(ah.os, "link")
    else:
        def refuse(src, dst):
            raise no_link
        monkeypatch.setattr(ah.os, "link", refuse)
    folder = os.path.join(task_dir, ".potato")
    first = ah.study_secret({"task_dir": task_dir})
    path = os.path.join(folder, ah.SECRET_FILE)
    assert len(first) >= 32 and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert os.listdir(folder) == [ah.SECRET_FILE]       # no temporary file left
    ah._secrets.clear()
    assert ah.study_secret({"task_dir": task_dir}) == first


def test_a_failed_in_place_write_leaves_no_short_secret(task_dir, monkeypatch):
    """potato-skill: a write that fails after the file exists (disk full)
    must not leave a short secret that refuses every later boot."""
    def refuse(src, dst):
        raise OSError(38, "Function not implemented")
    monkeypatch.setattr(ah.os, "link", refuse)
    real_fsync, calls = ah.os.fsync, []

    def fsync(fd):                      # the temporary file syncs; the final one fails
        calls.append(fd)
        if len(calls) > 1:
            raise OSError(28, "No space left on device")
        real_fsync(fd)
    monkeypatch.setattr(ah.os, "fsync", fsync)
    with pytest.raises(OSError, match="No space"):
        ah.study_secret({"task_dir": task_dir})
    assert os.listdir(os.path.join(task_dir, ".potato")) == []


def test_arms_and_placebo_draws_depend_on_the_secret(task_dir, monkeypatch):
    """security probe P5: the placebo draw was a hash of a constant, the
    username and the item id, so an annotator could tell real notes."""
    config = _arms(task_dir, "pair", [{"name": "none"}, {"name": "shown"}])
    del config["attention_checks"]
    before = [ah.assigned_arm(config, "u", f"w{i}") for i in range(200)]
    plain = [("none" if ah.holdout_draw("s", "u", f"w{i}") < 0.5 else "shown")
             for i in range(200)]
    assert before != plain

    # Which items get a placebo note changes with the study's secret.
    from tests.unit import test_second_look as tsl
    from potato.ai import second_look as sl
    assist = tsl.Assist({"pos": 0.95, "neg": 0.03, "neutral": 0.02})

    def placebos(secret):
        monkeypatch.setattr(ah, "study_secret", lambda c: secret)
        out = []
        with patch.object(sl, "_prompted_share", lambda s: 0.0), \
                patch("potato.assist_holdout.assist_withheld", lambda c, u, i: False):
            for n in range(300):
                state = tsl.State({f"i{n}": {("sentiment", "pos"): "pos"}})
                out.append(sl.check(tsl._config(placebo_rate=0.2), state, "u1", f"i{n}",
                                    assist)["prompt"])
        return out

    first, second = placebos("secret-one"), placebos("secret-two")
    assert 20 < sum(first) < 100 and first != second


def test_an_explicit_holdout_keeps_its_2_15_draw(task_dir):
    """A running 2.15 study with ai_support.holdout must keep its groups."""
    config = {"task_dir": task_dir, "ai_support": {"holdout": {"fraction": 0.3, "salt": "k"}}}
    with patch.object(ah, "is_quality_control_item", lambda iid: False):
        got = [ah.is_held_out(config, "u", f"w{i}") for i in range(200)]
    assert got == [ah.holdout_draw("k", "u", f"w{i}") < 0.3 for i in range(200)]


def test_a_changed_secret_after_answers_refuses_to_start(task_dir):
    config = _arms(task_dir, "pair", [{"name": "none"}, {"name": "shown"}])
    ah.check_experiment_record(config, answers_exist=lambda: True)
    with open(os.path.join(task_dir, ".potato", ah.SECRET_FILE), "w") as handle:
        handle.write("another-secret-value-0123456789")
    ah._secrets.clear()
    with pytest.raises(RuntimeError, match="assist_secret"):
        ah.check_experiment_record(config, answers_exist=lambda: True)


# -- 4. per-class adaptive help before the answer ------------------------------------

def test_per_class_help_is_not_decided_before_an_answer(task_dir, monkeypatch):
    """security probe P4: whether an after-answer route answered at all
    followed the model's predicted class, before the annotator answered."""
    from potato import assist_adaptive as aa
    config = {"task_dir": task_dir, "assist_experiment": {
        "unit": "pair", "salt": "s", "arms": [{"name": "none"}, {"name": "shown"}],
        "adaptive": {"enabled": True, "surfaces": ["second_look"], "explore": 0.0,
                     "per_class": {"enabled": True, "min_answers": 1}}}}
    monkeypatch.setattr(aa, "exploring", lambda c, u, i: False)
    asked = []
    monkeypatch.setattr(aa, "predicted_class", lambda c, i: asked.append(i) or "negative")
    monkeypatch.setattr(aa, "_has_answered", lambda u, i: False)
    assert aa.decide(config, "u", "i1", "second_look") is None
    assert asked == []


# -- 6. candidate ranking ----------------------------------------------------------------

LABELS = {"positive", "negative", "neutral"}


def test_reworded_labels_are_refused_as_candidates():
    from potato.ai.candidate_ranking import _names_labels
    assert _names_labels([{"text": "positive review"}, {"text": "negative review"}], LABELS)
    assert not _names_labels([{"text": "Barack Obama"}, {"text": "Michelle Obama"}], LABELS)
    assert not _names_labels([{"text": "Positive feedback"}, {"text": "Feedback (biology)"}],
                             LABELS)


def test_rankings_are_throttled_and_capped_per_item(monkeypatch):
    from potato.ai import candidate_ranking as cr
    cr._last_call.clear()
    cr._per_item.clear()
    assert cr._allowed("u", "i1") and not cr._allowed("u", "i1")      # too soon
    monkeypatch.setattr(cr, "MIN_INTERVAL", 0.0)
    allowed = sum(cr._allowed("u", "i2") for _ in range(cr.MAX_PER_ITEM + 20))
    assert allowed == cr.MAX_PER_ITEM


def test_oversized_candidates_are_refused():
    from potato.ai import candidate_ranking as cr
    big = [{"id": "x" * (cr.MAX_ID_CHARS + 1), "text": "a"}, {"id": "b", "text": "b"}]
    assert cr.verify({}, State(), "i1", "ontology", "", big, None, None) == \
        "a candidate is too long"


# -- 7. segment label sets ----------------------------------------------------------------

def test_a_segments_distribution_is_asked_once():
    from potato.ai import segment_labels as sl
    from potato.ai.decision_endpoint import DecisionAnswer
    sl._dist_cache.clear()
    calls = []

    class Endpoint:
        def decide(self, text, questions):
            calls.append(text)
            q = questions[0]
            return [DecisionAnswer(q.id, q.options[0], 0.9, {o: 0.5 for o in q.options})]

    class Assist:
        model_version = "m1"

        def endpoint(self):
            return Endpoint()

    scheme = {"name": "turns", "labels": ["host", "guest"]}
    for _ in range(5):
        sl.distribution(Assist(), scheme, "welcome back")
    assert calls == ["welcome back"]


# -- 8. redact_remote and the decision model ----------------------------------------------

def test_redact_remote_masks_what_a_decision_model_is_sent():
    from potato.ai.assist_router import mask_endpoint
    sent = []

    class Endpoint:
        is_decision_model = True

        def _decide_raw(self, state, questions):
            sent.append(state)
            return {}

    endpoint = mask_endpoint(Endpoint())
    endpoint._decide_raw("Contact jane.doe@example.com or +1 734 555 0100", [])
    assert "jane.doe@example.com" not in sent[0] and "555 0100" not in sent[0]


def test_a_remote_decision_source_is_masked_under_redact_remote(monkeypatch):
    """security probe P8: DecisionAssist built its endpoint without the
    policy guard, so a hosted decision model got item text unmasked."""
    from potato.ai import decision_assist as da
    from potato.ai.ai_endpoint import AIEndpointFactory
    sent = []

    class Remote:
        is_decision_model = True

        def _decide_raw(self, state, questions):
            sent.append(state)
            return {}

    monkeypatch.setattr(AIEndpointFactory, "create_endpoint", staticmethod(lambda cfg: Remote()))
    config = {"assist_policy": {"data_locality": "redact_remote"},
              "decision_assist": {"enabled": True, "source": {
                  "endpoint_type": "systemone", "base_url": "https://api.typesafe.ai",
                  "model": "jev-latest"}}}
    assist = da.DecisionAssist(config)
    assist.endpoint()._decide_raw("Contact jane.doe@example.com today", [])
    assert sent and "jane.doe@example.com" not in sent[0]


def test_an_empty_or_short_secret_file_is_refused_not_used(task_dir):
    """potato-skill: an empty assist_secret (a crash between create and
    write) was read as "", which is the predictable 2.15 draw, for good."""
    folder = os.path.join(task_dir, ".potato")
    os.makedirs(folder, exist_ok=True)
    for content in ("", "abc"):
        with open(os.path.join(folder, ah.SECRET_FILE), "w") as handle:
            handle.write(content)
        ah._secrets.clear()
        with pytest.raises(RuntimeError, match="empty or too short"):
            ah.study_secret({"task_dir": task_dir})


def test_the_secret_appears_whole_and_one_value_wins(task_dir):
    """Created under a temporary name and linked into place: no stray
    temporary files, and two creators agree on one value."""
    import threading
    values = []

    def make():
        values.append(ah.study_secret({"task_dir": task_dir}))

    threads = [threading.Thread(target=make) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(values)) == 1 and len(values[0]) >= ah.MIN_SECRET_CHARS
    assert os.listdir(os.path.join(task_dir, ".potato")) == [ah.SECRET_FILE]
    ah._secrets.clear()                       # another worker reads the same value
    assert ah.study_secret({"task_dir": task_dir}) == values[0]


def test_a_secret_another_worker_linked_first_is_the_one_used(task_dir, monkeypatch):
    path = os.path.join(task_dir, ".potato", ah.SECRET_FILE)
    theirs = "b" * 32
    real_link = os.link

    def raced(src, dst):
        with open(dst, "w") as handle:        # the other worker gets there first
            handle.write(theirs)
        raise FileExistsError(dst)

    monkeypatch.setattr(ah.os, "link", raced)
    assert ah.study_secret({"task_dir": task_dir}) == theirs
    monkeypatch.setattr(ah.os, "link", real_link)
    assert open(path).read() == theirs
