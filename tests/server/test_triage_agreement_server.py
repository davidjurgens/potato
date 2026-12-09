"""/admin/api/agreement on a triage scheme, through a real server.

A triage answer is stored as {Label(scheme, "decision"): "accept"}. The
agreement endpoint read the label name, so every annotator "chose" decision.
A skip packs to no answer, and the endpoint fell back to the label name when
the unpacked answer was empty (``packed or names``), so a skip still counted
as the category "decision". Expected values are hand-computed: on the three
items both answered, they split on one.
"""

import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

ANSWERS = {"a1": ["accept", "reject", "accept", "skip"],
           "a2": ["reject", "reject", "accept", "accept"]}


@pytest.fixture(scope="module")
def triage_server():
    schemes = [{"annotation_type": "triage", "name": "keep", "description": "Keep?"}]
    with TestConfigManager("triage_agreement", schemes, num_instances=4,
                           num_annotators_per_item=2) as cfg:
        server = FlaskTestServer(port=9049, config_file=cfg.config_path, debug=True)
        if not server.start():
            pytest.fail("Failed to start server")
        for annotator, decisions in ANSWERS.items():
            s = requests.Session()
            s.post(f"{server.base_url}/register",
                   data={"email": f"{annotator}@lab.org", "pass": "pw"})
            s.post(f"{server.base_url}/auth",
                   data={"email": f"{annotator}@lab.org", "pass": "pw"})
            s.get(f"{server.base_url}/annotate")
            for index, decision in enumerate(decisions):
                r = s.post(f"{server.base_url}/updateinstance", json={
                    "instance_id": str(index + 1),
                    "annotations": {"keep:::decision": decision}})
                assert r.status_code == 200, r.text
        time.sleep(0.2)
        yield server
        server.stop()


def test_triage_agreement_compares_accept_and_reject_and_drops_skips(triage_server):
    r = requests.get(f"{triage_server.base_url}/admin/api/agreement")
    assert r.status_code == 200, r.text
    keep = r.json()["by_schema"]["keep"]
    assert "error" not in keep, keep
    assert keep["items_evaluated"] == 3           # the skipped item is not an answer
    assert keep["total_annotations"] == 6
    assert keep["fleiss_kappa"]["n_categories"] == 2
    assert keep["cohen_kappa"]["mean_kappa"] == pytest.approx(0.4, abs=1e-4)
