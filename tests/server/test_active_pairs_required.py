"""
active_pairs: the last pair of a round cannot be left with a required answer
missing.

One autosaved answer makes a pair count as annotated. On the last pair of the
round, /annotate showed the "next round is not ready" wait page before the
Next handler checked the required questions, so a reload left the required
judgment behind. The same hole as the last item of an ordinary task (see
test_last_item_required.py), on a third completion path. Found by potato-skill.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

POOL = [{"id": f"x{n}", "text": f"option {n}"} for n in range(6)]
WAIT_HEADLINE = "The next round of pairs is not ready yet"


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("active_pairs_required")
    data_file = create_test_data_file(test_dir, POOL)
    config_file = create_test_config(
        test_dir,
        [{"annotation_type": "pairwise", "name": "pref", "description": "Which is better?",
          "items_key": "text", "required": True},
         {"annotation_type": "radio", "name": "conf", "description": "How sure?",
          "labels": ["sure", "unsure"], "required": True}],
        data_files=[data_file],
        additional_config={"active_pairs": {"scheme": "pref", "pairs_per_round": 3,
                                            "max_rounds": 3, "seed": 1}},
    )
    srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_last_pair_with_only_the_radio_answered_is_not_left(server):
    from potato.active_pairs import get_manager
    from potato.user_state_management import get_user_state_manager

    user = "pair_judge"
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    state = get_user_state_manager().get_user_state(user)
    manager = get_manager()

    def current():
        data = s.get(f"{server.base_url}/api/current_instance").json()
        return (data.get("data") or {}).get("id") or data.get("instance_id")

    def save(iid, pref=True):
        annotations = {"conf:::sure": "sure"}
        if pref:
            annotations["pref:::selection"] = "A"
        r = s.post(f"{server.base_url}/updateinstance",
                   json={"instance_id": iid, "annotations": annotations,
                         "span_annotations": []})
        assert r.status_code == 200, r.text

    last = None
    for _ in range(10):
        iid = current()
        assert iid, "no pair on screen"
        # Pairs are handed out one at a time; the last of the round is the one
        # whose round-mates are all judged.
        round_pairs = set(manager.round_pairs[manager.round])
        if round_pairs - state.get_annotated_instance_ids() == {iid}:
            last = iid
            break
        save(iid)
        assert s.post(f"{server.base_url}/annotate",
                      json={"action": "next_instance"}).status_code == 200
    assert last, "never reached the last pair of the round"

    # Only the radio: the pair now counts as annotated, the judgment is missing.
    save(last, pref=False)
    page = s.get(f"{server.base_url}/annotate")
    assert WAIT_HEADLINE not in page.text
    assert current() == last

    refused = s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
    assert refused.status_code == 400
    assert refused.json()["unsatisfied_schemas"] == ["pref"]
