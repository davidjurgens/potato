"""
active_pairs on a running server: the pool becomes round-1 pairs, a fully
judged round brings the next one, no pair is asked twice, the admin ranking
is fitted on the judgments, and a restart picks the rounds back up.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

POOL = [{"id": f"x{n}", "text": f"option {n}"} for n in range(6)]


def _config(test_dir):
    data_file = create_test_data_file(test_dir, POOL)
    return create_test_config(
        test_dir,
        [{"annotation_type": "pairwise", "name": "pref", "description": "Which is better?",
          "items_key": "text"}],
        data_files=[data_file],
        additional_config={"active_pairs": {"scheme": "pref", "pairs_per_round": 3,
                                            "max_rounds": 3, "seed": 1}},
    )


@pytest.fixture(scope="module")
def setup():
    test_dir = create_test_directory("active_pairs_server")
    config_file = _config(test_dir)
    srv = FlaskTestServer(port=9881, config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv, config_file
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    return s


def _judge_all(server, s):
    """Answer every pair this annotator is given, preferring the higher option
    number; returns the pair ids answered."""
    from potato.active_pairs import get_manager
    seen = []
    for _ in range(40):
        current = s.get(f"{server.base_url}/api/current_instance").json()
        iid = (current.get("data") or {}).get("id") or current.get("instance_id")
        if not iid or iid in seen or not str(iid).startswith("ap_"):
            break
        left, right = get_manager().pairs[iid]
        choice = "A" if int(left[1:]) > int(right[1:]) else "B"
        s.post(f"{server.base_url}/updateinstance",
               json={"instance_id": iid, "annotations": {"pref:::selection": choice},
                     "span_annotations": []})
        s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
        seen.append(iid)
    return seen


def test_rounds_follow_judgments_and_survive_a_restart(setup):
    from potato.active_pairs import get_manager
    server, config_file = setup
    manager = get_manager()
    assert manager.round == 1
    round1 = list(manager.round_pairs[1])
    assert len(round1) >= 3
    covered = {x for pid in round1 for x in manager.pairs[pid]}
    assert covered == {p["id"] for p in POOL}

    s = _session(server, "judge1")
    answered = _judge_all(server, s)
    assert set(round1) <= set(answered)
    assert manager.round >= 2, "a fully judged round did not bring the next one"
    keys = [tuple(sorted(manager.pairs[p])) for r in manager.round_pairs.values() for p in r]
    assert len(keys) == len(set(keys)), "a pair was asked twice"

    report = requests.get(f"{server.base_url}/admin/api/active_pairs",
                          headers={"X-API-Key": server.admin_api_key}).json()
    assert report["enabled"] and report["judgments"] == len(answered)
    # Every judgment preferred the higher number, so the ranking follows it.
    assert report["ranking"][0]["id"] == "x5"

    reached = manager.round
    before = dict(manager.pairs)
    server.stop()
    # A changed round size (or seed, or pool order) must not remap round 1:
    # the judgments already given name its pair ids.
    import yaml
    # The test server runs from its own copy of the config (server.config).
    with open(server.config) as handle:
        cfg = yaml.safe_load(handle)
    cfg["active_pairs"]["pairs_per_round"] = 5
    cfg["active_pairs"]["seed"] = 77
    with open(server.config, "w") as handle:
        yaml.safe_dump(cfg, handle)
    assert server.start(), "server did not restart"
    restored = get_manager()
    assert restored is not manager and restored.round == reached
    assert restored.pairs == before


@pytest.fixture(scope="module")
def fresh():
    test_dir = create_test_directory("active_pairs_server_wait")
    srv = FlaskTestServer(port=9883, config_file=_config(test_dir))
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_an_annotator_out_of_pairs_mid_round_waits(fresh):
    """An annotator whose pairs are all judged while another pair of the round
    is still open gets the wait page, not the completion page, and the round
    is not advanced."""
    from potato.active_pairs import get_manager
    manager = get_manager()
    # Another annotator's pair, still unjudged: the round cannot complete.
    manager.round_pairs[1].append("ap_r1_9999")
    manager.pairs["ap_r1_9999"] = ("x0", "x5")
    s = _session(fresh, "solo")
    answered = _judge_all(fresh, s)
    assert set(answered) == set(manager.round_pairs[1]) - {"ap_r1_9999"}
    page = s.get(f"{fresh.base_url}/annotate").text
    assert "The next round of pairs is not ready yet" in page
    assert "completed the annotation task" not in page
    assert manager.round == 1
