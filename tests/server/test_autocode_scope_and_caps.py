"""
Auto-coding and claim under the project's limits (review of batch C).

- With search-and-claim off, an annotator reads only their own items, so a
  preview must not report how many OTHER items match (that leaked whether a
  word occurs in text they may not read).
- The full-text index ranks the whole corpus; asking it for as many hits as
  the caller has items let other items fill the limit and hid theirs.
- Claim, and auto-coding's claim, must respect max_annotations_per_item.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"name": "codes", "description": "Codes", "annotation_type": "span",
            "codebook": True, "labels": ["A"]}]
FILLER = " ".join(f"word{i}" for i in range(200))


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _server(name, items, extra):
    test_dir = create_test_directory(name)
    data_file = create_test_data_file(test_dir, items)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"qda_mode": {"enabled": True}, **extra})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    return srv, test_dir


@pytest.fixture(scope="module")
def narrow():
    """Claim off; each annotator holds one item."""
    items = [{"id": "q1", "text": f"{FILLER} commute"}] + [
        {"id": f"o{i}", "text": "commute commute commute secret"} for i in range(4)]
    srv, test_dir = _server("autocode_scope", items,
                            {"max_annotations_per_user": 1,
                             "search": {"annotator_claim": False}})
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_out_of_reach_is_not_reported_to_an_annotator(narrow):
    s = _login(narrow, "alice")
    from potato.user_state_management import get_user_state_manager
    assert [str(i) for i in get_user_state_manager().get_user_state("alice")
            .get_assigned_instance_ids()] == ["q1"]
    for q in ("secret", "nothinglikethis"):
        body = s.get(f"{narrow.base_url}/api/codebook/autocode/preview",
                     params={"q": q, "code": "codes::A"}).json()
        assert body["out_of_reach"] == 0 and body["total"] == 0


def test_own_matches_are_found_when_other_items_rank_higher(narrow):
    s = _login(narrow, "bea")
    kwic = s.get(f"{narrow.base_url}/api/codebook/kwic", params={"q": "commute"}).json()
    assert kwic["total"] == 1 and kwic["lines"][0]["instance_id"] == "q1"
    run = s.post(f"{narrow.base_url}/api/codebook/autocode",
                 json={"q": "commute", "code": "codes::A"}).json()
    assert run["coded"] == 1


@pytest.fixture(scope="module")
def capped():
    """Claim on; one annotator per item."""
    items = [{"id": f"c{i}", "text": f"commute number {i}"} for i in range(3)]
    srv, test_dir = _server("autocode_item_cap", items,
                            {"max_annotations_per_item": 1,
                             "search": {"annotator_claim": True}})
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_claim_respects_the_per_item_cap(capped):
    alice = _login(capped, "alice")
    r = alice.post(f"{capped.base_url}/updateinstance", json={
        "instance_id": "c0", "annotations": {}, "span_annotations": [
            {"schema": "codes", "name": "A", "title": "A", "start": 0, "end": 7,
             "target_field": "", "value": "commute"}]})
    assert r.status_code == 200
    bob = _login(capped, "bob")
    claim = bob.post(f"{capped.base_url}/api/search/claim", json={"instance_id": "c0"})
    assert claim.status_code == 409 and "max_annotations_per_item" in claim.json()["error"]


def test_autocode_does_not_claim_a_full_item(capped):
    carol = _login(capped, "carol")
    run = carol.post(f"{capped.base_url}/api/codebook/autocode",
                     json={"q": "commute", "code": "codes::A"}).json()
    refused = {r["instance_id"] for r in run["refused"]}
    assert "c0" in refused
    from potato.user_state_management import get_user_state_manager
    held = {str(i) for i in get_user_state_manager().get_user_state("carol")
            .get_assigned_instance_ids()}
    assert "c0" not in held
