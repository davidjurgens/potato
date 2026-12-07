"""
Experiments record what produced their scores, can be scored again without
the agent, and the compare page says when two were scored differently.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager


@pytest.fixture(scope="class", autouse=True)
def flask_server(request):
    schemes = [{"annotation_type": "radio", "name": "ok",
                "description": "ok?", "labels": ["yes", "no"]}]
    extra = {"datasets": {"enabled": True, "storage": "file"}}
    with TestConfigManager("experiment_versioning", schemes, additional_config=extra,
                           admin_api_key="test-admin-api-key") as cfg:
        server = FlaskTestServer(port=9086, config_file=cfg.config_path)
        if not server.start():
            pytest.fail("Failed to start server")
        request.cls.server = server
        yield server
        server.stop()


class TestExperimentVersioning:
    def _session(self):
        s = requests.Session()
        base = self.server.base_url
        s.post(f"{base}/register", data={"email": "admin@test.com", "pass": "pw"})
        s.post(f"{base}/auth", data={"email": "admin@test.com", "pass": "pw"})
        s.headers.update({"X-API-Key": self.server.admin_api_key})
        return s, base

    def _dataset(self, s, base, name):
        r = s.post(f"{base}/datasets/api/datasets", json={"name": name})
        assert r.status_code == 201, r.text
        r = s.post(f"{base}/datasets/api/datasets/{name}/examples", json={"examples": [
            {"id": "a", "inputs": {"q": "1+1"}, "reference_outputs": {"output": "2"},
             "metadata": {"outputs": "2"}},
            {"id": "b", "inputs": {"q": "2+2"}, "reference_outputs": {"output": "4"},
             "metadata": {"outputs": "5"}},
        ]})
        assert r.status_code == 201, r.text

    def test_a_run_records_its_evaluators_and_agent(self):
        s, base = self._session()
        self._dataset(s, base, "vds1")
        r = s.post(f"{base}/datasets/api/experiments/run", json={
            "dataset": "vds1", "evaluators": [{"name": "exact_match"}],
            "agent": {"name": "support-bot", "version": "2026-12-01", "token": "dropped"}})
        assert r.status_code == 201, r.text
        exp = r.json()
        assert exp["agent"] == {"name": "support-bot", "version": "2026-12-01"}
        assert exp["evaluators"][0]["name"] == "exact_match"
        assert exp["evaluators"][0]["version"] == 1
        assert len(exp["config_fingerprint"]) == 16 and exp["potato_version"]
        provenance = exp["results"][0]["results"][0]["metadata"]["provenance"]
        assert provenance["evaluator"] == "exact_match"

    def test_rescore_uses_the_stored_outputs(self):
        s, base = self._session()
        self._dataset(s, base, "vds2")
        r = s.post(f"{base}/datasets/api/experiments/run", json={
            "dataset": "vds2", "evaluators": [{"name": "exact_match"}],
            "outputs_map": {"a": "2", "b": "4"}})
        source = r.json()
        assert source["aggregate_scores"]["exact_match"] == pytest.approx(1.0)

        r = s.post(f"{base}/datasets/api/experiments/{source['id']}/rescore", json={})
        assert r.status_code == 201, r.text
        again = r.json()
        assert again["rescored_from"] == source["id"]
        # The dataset's own outputs would score 0.5.
        assert again["aggregate_scores"]["exact_match"] == pytest.approx(1.0)

        r = s.post(f"{base}/datasets/api/experiments/exp-9999/rescore", json={})
        assert r.status_code == 404

    def test_rescore_needs_the_admin(self):
        r = requests.post(f"{self.server.base_url}/datasets/api/experiments/exp-0001/rescore",
                          json={})
        assert r.status_code in (302, 401, 403)

    def test_the_compare_page_names_a_scoring_difference(self):
        s, base = self._session()
        self._dataset(s, base, "vds3")
        ids = []
        for substring in ("2", "4"):
            r = s.post(f"{base}/datasets/api/experiments/run", json={
                "dataset": "vds3",
                "evaluators": [{"name": "contains", "params": {"substring": substring}}]})
            assert r.status_code == 201, r.text
            ids.append(r.json()["id"])
        page = s.get(f"{base}/datasets/experiments/compare", params={"ids": ",".join(ids)})
        assert page.status_code == 200
        assert "scored differently from the baseline" in page.text
        assert "contains: different settings from the baseline" in page.text

        same = []
        for _ in range(2):
            r = s.post(f"{base}/datasets/api/experiments/run", json={
                "dataset": "vds3", "evaluators": [{"name": "exact_match"}]})
            same.append(r.json()["id"])
        page = s.get(f"{base}/datasets/experiments/compare", params={"ids": ",".join(same)})
        assert "scored differently from the baseline" not in page.text
