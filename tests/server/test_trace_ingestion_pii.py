"""
trace_ingestion.pii_redaction masks personal data before a trace is stored.

The test is differential: the same seeded email, phone and card number are
checked in everything ingestion writes (the trace file, the OTel span store,
the item, the restart journal), and must be absent from all of it, while the
ids and times that link a trace together survive.
"""

import glob
import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_otel_genai_semconv import _otlp, _span

KEY = "pii-test-key"
SECRETS = ("jane.doe@example.com", "555-123-4567", "4111 1111 1111 1111")


@pytest.fixture(scope="class", autouse=True)
def flask_server(request):
    schemes = [{"annotation_type": "radio", "name": "ok",
                "description": "ok?", "labels": ["yes", "no"]}]
    extra = {"trace_ingestion": {"enabled": True, "api_key": KEY, "notify_annotators": False,
                                 "pii_redaction": {"enabled": True}}}
    with TestConfigManager("trace_pii", schemes, additional_config=extra) as cfg:
        server = FlaskTestServer(port=9085, config_file=cfg.config_path)
        if not server.start():
            pytest.fail("Failed to start server")
        request.cls.server = server
        request.cls.task_dir = cfg.test_dir
        yield server
        server.stop()


def _written(task_dir):
    """Every file ingestion may have written, as one string."""
    paths = glob.glob(os.path.join(task_dir, "ingested_traces", "**", "*.json"), recursive=True)
    paths += glob.glob(os.path.join(task_dir, "**", "runtime_items.jsonl"), recursive=True)
    assert paths
    return "\n".join(open(p, encoding="utf-8").read() for p in paths)


def _message_trace(trace_id):
    user = {"role": "user", "parts": [{"type": "text", "content":
            "Email jane.doe@example.com or call 555-123-4567; card 4111 1111 1111 1111"}]}
    reply = {"role": "assistant", "parts": [{"type": "text", "content": "Noted."}]}
    data = _otlp(
        _span("1111111111111111", "chat", {
            "gen_ai.operation.name": "chat",
            "gen_ai.input.messages": json.dumps([user]),
            "gen_ai.output.messages": json.dumps([reply])}, start=0),
        _span("2222222222222222", "chat", {
            "gen_ai.operation.name": "chat",
            "gen_ai.input.messages": json.dumps([user, reply, user]),
            "gen_ai.output.messages": json.dumps([reply])}, start=2),
    )
    for span in data["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        span["traceId"] = trace_id
        # Ids an application chose are where a login or email ends up.
        span["attributes"] += [
            {"key": "enduser.id", "value": {"stringValue": "jane.doe@example.com"}},
            {"key": "session.id", "value": {"stringValue": "4111 1111 1111 1111"}},
        ]
    return data


class TestTraceIngestionPii:
    def test_otel_trace_is_masked_everywhere_it_is_stored(self):
        tid = "5555555555554444aaaaaaaaaaaaaaaa"
        r = requests.post(f"{self.server.base_url}/api/traces/otel/v1/traces",
                          json=_message_trace(tid), headers={"X-API-Key": KEY})
        assert r.status_code == 200 and r.json()["ingested"] == 1, r.text

        written = _written(self.task_dir)
        for secret in SECRETS:
            assert secret not in written
        assert "[EMAIL]" in written and "[PHONE]" in written and "[CARD]" in written

        from potato.item_state_management import get_item_state_manager
        data = get_item_state_manager().get_item(tid).get_data()
        text = json.dumps(data)
        for secret in SECRETS:
            assert secret not in text
        # The id is digits a card pattern would match; it is not personal data.
        assert data["id"] == tid
        assert data["pii_redaction"]["categories"] == {"email": 2, "phone": 2, "card": 2}
        # Both chat spans repeat the masked message, and it still shows once
        # per time the user sent it.
        users = [t["text"] for t in data["conversation"] if t["speaker"] == "User"]
        assert len(users) == 2 and all("[EMAIL]" in u for u in users)

    def test_a_webhook_trace_is_masked_too(self):
        r = requests.post(f"{self.server.base_url}/api/traces/webhook", json={
            "id": "webhook_pii_1", "task_description": "Reply to jane.doe@example.com",
            "steps": [{"action_type": "type", "thought": "call 555-123-4567"}]},
            headers={"X-API-Key": KEY})
        assert r.status_code == 200, r.text
        from potato.item_state_management import get_item_state_manager
        text = json.dumps(get_item_state_manager().get_item("webhook_webhook_pii_1").get_data())
        assert "jane.doe@example.com" not in text and "555-123-4567" not in text
