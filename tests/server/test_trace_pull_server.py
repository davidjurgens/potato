"""POST /api/traces/pull: fetch traces from Phoenix or Logfire into the queue."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_platform_converters import LOGFIRE_ROWS, PHOENIX

KEY = "pull-admin-key"


class Service:
    """Phoenix (two pages) and Logfire on one fake host; records requests."""

    def __init__(self):
        self.requests = []
        svc = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, code, body):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                url = urlparse(self.path)
                query = parse_qs(url.query)
                svc.requests.append(("GET", url.path, query, dict(self.headers)))
                if self.headers.get("Authorization") != "Bearer phx-key":
                    return self._reply(401, {"detail": "no"})
                if url.path != "/v1/projects/support%20bot/spans":
                    return self._reply(404, {})
                if "cursor" not in query:
                    return self._reply(200, {"data": PHOENIX["data"][:1], "next_cursor": "page2"})
                return self._reply(200, {"data": PHOENIX["data"][1:], "next_cursor": None})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                svc.requests.append(("POST", self.path, body, dict(self.headers)))
                if self.path != "/v2/query":
                    return self._reply(404, {})
                return self._reply(200, {"data": LOGFIRE_ROWS})

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture(scope="module")
def server():
    import os
    service = Service()
    os.environ["PHOENIX_API_KEY"] = "phx-key"
    os.environ["LOGFIRE_READ_TOKEN"] = "lf-token"
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["y", "n"]}]
    extra = {"trace_ingestion": {"enabled": True, "api_key": "ingest", "notify_annotators": False,
                                 "pull": {"phoenix": {"url": service.url}, "logfire": {"url": service.url}}}}
    with TestConfigManager("trace_pull", schemes, additional_config=extra, admin_api_key=KEY) as cfg:
        srv = FlaskTestServer(port=find_free_port(preferred_port=9451), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.service = service
        yield srv
        srv.stop()
        service.server.shutdown()


def post(server, body, key=KEY):
    return requests.post(f"{server.base_url}/api/traces/pull", json=body,
                         headers={"X-API-Key": key} if key else {})


def test_phoenix_pages_are_followed_and_the_trace_added(server):
    from potato.item_state_management import get_item_state_manager
    r = post(server, {"source": "phoenix", "project": "support bot",
                      "start_time": "2026-11-01T00:00:00Z", "end_time": "2026-11-02T00:00:00Z"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["spans"] == 2 and body["added"] == ["phoenix_4bf92f3577b34da6a3ce929d0e0e4736"]
    gets = [q for m, p, q, h in server.service.requests if m == "GET"]
    assert gets[0]["start_time"] == ["2026-11-01T00:00:00Z"] and gets[1]["cursor"] == ["page2"]
    data = get_item_state_manager().get_item(body["added"][0]).get_data()
    assert data["metadata"]["source"] == "phoenix"
    assert data["metadata"]["original_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert data["metadata"]["pull_window"] == {"start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"}
    assert body["partial"] == []
    # Pulling the same window again keeps the item (and its annotations).
    again = post(server, {"source": "phoenix", "project": "support bot"}).json()
    assert again["added"] == [] and again["already_present"] == body["added"]


def test_logfire_spans_only_with_the_token(server):
    r = post(server, {"source": "logfire", "start_time": "2026-11-01T00:00:00Z"})
    assert r.status_code == 200, r.text
    assert r.json()["added"] == ["logfire_019b38289f5dfbf64cd7de68d37c6a04"]
    method, path, body, headers = [x for x in server.service.requests if x[0] == "POST"][-1]
    assert headers["Authorization"] == "Bearer lf-token"
    assert "kind = 'span'" in body["sql"] and body["min_timestamp"] == "2026-11-01T00:00:00Z"


def test_refused_credentials_and_bad_requests(server):
    import os
    os.environ["PHOENIX_API_KEY"] = "wrong"
    try:
        r = post(server, {"source": "phoenix", "project": "support bot"})
        assert r.status_code == 502 and "refused the credentials" in r.json()["error"]
    finally:
        os.environ["PHOENIX_API_KEY"] = "phx-key"
    for body, fragment in (({"source": "langsmith"}, "source must be"),
                           ({"source": "phoenix"}, "project must"),
                           ({"source": "phoenix", "project": 3}, "project must be a string"),
                           ([], "must be an object")):
        r = post(server, body)
        assert r.status_code == 400 and fragment in r.json()["error"], (body, r.text)
    assert post(server, {"source": "phoenix", "project": "nope"}).status_code == 502


def test_pulling_needs_the_admin_key(server):
    assert post(server, {"source": "phoenix", "project": "support bot"}, key=None).status_code in (401, 403)


def test_the_url_comes_only_from_the_config():
    from potato.trace_ingestion.pull import PullProblem, settings
    with pytest.raises(PullProblem, match="not configured"):
        settings({"trace_ingestion": {}}, "phoenix")
    with pytest.raises(PullProblem, match="http"):
        settings({"trace_ingestion": {"pull": {"logfire": {"url": "file:///etc"}}}}, "logfire")


def test_times_are_checked_before_anything_is_fetched(server):
    """Garbage, a whitespace start_time and a start after the end were sent
    on, and the service's refusal came back as a bare 'HTTP 4xx'."""
    for body, fragment in (
            ({"source": "logfire", "start_time": "   "}, "needs start_time"),
            ({"source": "logfire", "start_time": "yesterday"}, "ISO 8601"),
            ({"source": "logfire", "start_time": "2026-12-02T00:00:00Z",
              "end_time": "2026-12-01T00:00:00Z"}, "before end_time")):
        r = post(server, body)
        assert r.status_code == 400 and fragment in r.json()["error"], (body, r.text)
