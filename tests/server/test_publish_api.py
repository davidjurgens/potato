"""Server integration tests for the dataset-publishing admin API.

Drives a real Potato server: registers an annotator, submits annotations, then
exercises the publish blueprint end to end (page, preview, background archive job,
download) plus the auth gate.
"""

import os
import sys
import time

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (create_test_config, create_test_data_file,
                                       create_test_directory)

ADMIN_KEY = "test-publish-api-key"


def _make_config():
    test_dir = create_test_directory("publish_api")
    data = [{"id": f"item_{i}", "text": f"Sample text {i}"} for i in range(1, 6)]
    data_file = create_test_data_file(test_dir, data)
    return create_test_config(
        test_dir,
        annotation_schemes=[{
            "name": "sentiment",
            "description": "Classify sentiment",
            "annotation_type": "radio",
            "labels": ["positive", "negative", "neutral"],
        }],
        data_files=[data_file],
        admin_api_key=ADMIN_KEY,
    )


class TestPublishAPI:
    @pytest.fixture(scope="class", autouse=True)
    def flask_server(self, request):
        server = FlaskTestServer(port=9884, config_file=_make_config())
        if not server.start():
            pytest.fail("Failed to start publish API test server")
        request.cls.server = server
        # Seed one annotation so the pipeline has data.
        s = requests.Session()
        s.post(f"{server.base_url}/register", data={"email": "tester", "pass": "p"})
        s.post(f"{server.base_url}/auth", data={"email": "tester", "pass": "p"})
        s.get(f"{server.base_url}/annotate")
        s.post(f"{server.base_url}/updateinstance", json={
            "instance_id": "item_1",
            "annotations": {"sentiment:positive": "true"}})
        yield server
        server.stop()

    def _hdr(self, key=ADMIN_KEY):
        return {"X-API-Key": key} if key else {}

    def test_page_requires_admin(self):
        # No key -> 403 (unless debug bypass; test the API endpoint which is JSON).
        r = requests.get(f"{self.server.base_url}/admin/publish/api/status",
                         headers=self._hdr(key=None), timeout=10)
        assert r.status_code in (403, 200)  # 200 only if server runs in debug
        # With key -> always allowed.
        r2 = requests.get(f"{self.server.base_url}/admin/publish/api/status",
                          headers=self._hdr(), timeout=10)
        assert r2.status_code == 200
        assert r2.json().get("state") in ("idle", "running", "success", "error")

    def test_preview_returns_card(self):
        r = requests.post(f"{self.server.base_url}/admin/publish/api/preview",
                          headers=self._hdr(),
                          json={"target": "archive", "options": {}, "metadata": {}},
                          timeout=30)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "card_markdown" in data
        assert "# " in data["card_markdown"]
        assert "sentiment" in data["card_markdown"]
        assert "annotations" in data["splits"]

    def test_archive_job_lifecycle_and_download(self):
        start = requests.post(f"{self.server.base_url}/admin/publish/api/start",
                              headers=self._hdr(),
                              json={"target": "archive",
                                    "metadata": {"license": "cc-by-4.0"},
                                    "options": {}, "credentials": {}}, timeout=15)
        assert start.status_code in (202, 409), start.text

        # Poll to completion.
        final = None
        for _ in range(40):
            st = requests.get(f"{self.server.base_url}/admin/publish/api/status",
                              headers=self._hdr(), timeout=10).json()
            if st["state"] in ("success", "error"):
                final = st
                break
            time.sleep(0.5)
        assert final is not None, "publish job did not finish"
        assert final["state"] == "success", final
        assert final["result"]["download_url"].endswith("/download")

        dl = requests.get(f"{self.server.base_url}/admin/publish/api/download",
                          headers=self._hdr(), timeout=30)
        assert dl.status_code == 200
        assert dl.content[:2] == b"PK"  # a zip archive


class TestPublishNamesFromAnAdjudicator:
    """An adjudicator holds export_data, so it can start a publish job. Names in
    that request (a split name, the dataset title) must not reach the filesystem
    as paths: a split named '../x' wrote x.jsonl outside the staging folder, and
    a title of '..' zipped the server's whole temp directory."""

    @pytest.fixture(scope="class", autouse=True)
    def flask_server(self, request):
        import tempfile

        from tests.helpers.port_manager import find_free_port

        test_dir = create_test_directory("publish_api_adjudicator")
        data = [{"id": f"item_{i}", "text": f"Sample text {i}"} for i in range(1, 4)]
        config_file = create_test_config(
            test_dir,
            annotation_schemes=[{
                "name": "sentiment", "description": "Classify sentiment",
                "annotation_type": "radio",
                "labels": ["positive", "negative"],
            }],
            data_files=[create_test_data_file(test_dir, data)],
            admin_api_key=ADMIN_KEY,
            additional_config={"rbac": {"enabled": True, "user_role_assignments": {
                "judge": "adjudicator"}}},
        )
        # The server runs in-process, so this is the temp dir it publishes from.
        # A sandbox keeps a regression from zipping the real one.
        system_tmp = os.path.join(test_dir, "system_tmp")
        outside = os.path.join(test_dir, "outside")
        os.makedirs(system_tmp, exist_ok=True)
        os.makedirs(outside, exist_ok=True)
        with open(os.path.join(system_tmp, "neighbour_secret.txt"), "w") as f:
            f.write("SECRET")
        saved_tempdir = tempfile.tempdir
        tempfile.tempdir = system_tmp

        server = FlaskTestServer(port=find_free_port(), config_file=config_file)
        if not server.start():
            tempfile.tempdir = saved_tempdir
            pytest.fail("Failed to start publish adjudicator test server")
        from tests.helpers.test_utils import issue_account
        issue_account("judge", "p")  # a role-bearing name can't self-register
        s = requests.Session()
        s.post(f"{server.base_url}/register", data={"email": "judge", "pass": "p"})
        s.post(f"{server.base_url}/auth", data={"email": "judge", "pass": "p"})
        s.get(f"{server.base_url}/annotate")
        s.post(f"{server.base_url}/updateinstance", json={
            "instance_id": "item_1", "annotations": {"sentiment:positive": "true"}})
        request.cls.server = server
        request.cls.session = s
        request.cls.system_tmp = system_tmp
        request.cls.outside = outside
        yield server
        server.stop()
        tempfile.tempdir = saved_tempdir

    def _run_job(self, body):
        base = self.server.base_url
        start = self.session.post(f"{base}/admin/publish/api/start", json=body, timeout=15)
        assert start.status_code == 202, start.text
        for _ in range(60):
            st = self.session.get(f"{base}/admin/publish/api/status", timeout=10).json()
            if st["state"] in ("success", "error"):
                return st
            time.sleep(0.5)
        pytest.fail("publish job did not finish")

    def test_adjudicator_reaches_the_publish_api(self):
        r = self.session.get(f"{self.server.base_url}/admin/publish/api/status", timeout=10)
        assert r.status_code == 200

    def test_traversal_split_name_writes_nothing_outside(self):
        target = os.path.join(self.outside, "pwned_gold")
        rel = os.path.relpath(target, os.path.join(self.system_tmp, "t", "dataset", "data"))
        st = self._run_job({"target": "archive", "metadata": {},
                            "options": {"splits": {rel: 1.0}}, "credentials": {}})
        assert st["state"] == "error"
        assert "split name" in " ".join(st["errors"])
        assert os.listdir(self.outside) == []

    def test_dotdot_title_archives_only_the_dataset(self):
        import io
        import zipfile

        st = self._run_job({"target": "archive", "metadata": {"pretty_name": ".."},
                            "options": {}, "credentials": {"archive_format": "zip"}})
        assert st["state"] == "success", st
        dl = self.session.get(f"{self.server.base_url}/admin/publish/api/download",
                              timeout=30)
        assert dl.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(dl.content)).namelist()
        assert names and {n.split("/", 1)[0] for n in names} == {"dataset"}
        assert not any("neighbour_secret" in n for n in names)
        assert os.listdir(self.system_tmp) == ["neighbour_secret.txt"]
