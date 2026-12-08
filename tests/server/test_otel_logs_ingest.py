"""
/api/traces/otel/v1/logs: GenAI message content sent as OTLP log records.

Some instrumentations record a chat span with no message content and send the
messages as log events (gen_ai.user.message, gen_ai.choice, or
gen_ai.client.inference.operation.details) in separate exports. The
conversation must come out the same whichever signal arrives first.
"""

import base64
import copy
import json

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_otel_genai_semconv import _attrs, _otlp, _span, _value

KEY = "otel-logs-key"
HEADERS = {"X-API-Key": KEY, "Content-Type": "application/json"}
NS = 1_700_000_000_000_000_000


@pytest.fixture(scope="module")
def server():
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["yes", "no"]}]
    extra = {"trace_ingestion": {"enabled": True, "api_key": KEY, "notify_annotators": False},
             "datasets": {"enabled": True}}
    with TestConfigManager("otel_logs", schemes, additional_config=extra,
                           admin_api_key="otel-logs-admin") as cfg:
        srv = FlaskTestServer(port=9077, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("Failed to start server")
        yield srv
        srv.stop()


def chat_span(trace_id, span_id="0000000000000c01"):
    """A chat span with no message content of its own."""
    span = _span(span_id, "chat gpt-5", {"gen_ai.operation.name": "chat",
                                         "gen_ai.request.model": "gpt-5"})
    span["traceId"] = trace_id
    return span


def record(trace_id, name, body, span_id="0000000000000c01", t=0, as_attribute=False):
    rec = {"timeUnixNano": str(NS + t), "traceId": trace_id, "spanId": span_id,
           "body": _value(body), "attributes": []}
    if as_attribute:  # SDKs before OTLP 1.5 name the event in an attribute
        rec["attributes"] = _attrs({"event.name": name})
    else:
        rec["eventName"] = name
    return rec


def logs(*records):
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": list(records)}]}]}


def conversation_logs(trace_id, **kw):
    return logs(
        record(trace_id, "gen_ai.user.message", {"content": "Where is my order 77?"}, t=1, **kw),
        record(trace_id, "gen_ai.choice", {"index": 0, "finish_reason": "stop",
                                           "message": {"role": "assistant",
                                                       "content": "Order 77 ships Tuesday."}}, t=2, **kw))


def item(trace_id):
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()
    return ism.get_item(trace_id).get_data() if ism.has_item(trace_id) else None


def texts(data):
    return [t.get("text") for t in data.get("conversation") or []]


def post_spans(server, trace_id):
    return requests.post(f"{server.base_url}/api/traces/otel/v1/traces", headers=HEADERS,
                         json=_otlp(chat_span(trace_id)))


def post_logs(server, payload):
    return requests.post(f"{server.base_url}/api/traces/otel/v1/logs", headers=HEADERS, json=payload)


def test_logs_after_spans_fill_in_the_conversation(server):
    tid = "aa" * 16
    assert post_spans(server, tid).status_code == 200
    assert not any("order 77" in (t or "").lower() for t in texts(item(tid)))
    r = post_logs(server, conversation_logs(tid))
    assert r.status_code == 200 and r.json()["trace_ids"] == [tid]
    assert texts(item(tid)) == ["Where is my order 77?", "Order 77 ships Tuesday."]


def test_logs_before_spans_wait_for_them(server):
    tid = "bb" * 16
    r = post_logs(server, conversation_logs(tid, as_attribute=True))
    assert r.status_code == 200 and r.json()["waiting_for_spans"] == [tid]
    assert item(tid) is None
    assert post_spans(server, tid).status_code == 200
    assert texts(item(tid)) == ["Where is my order 77?", "Order 77 ships Tuesday."]


def test_logs_sent_twice_do_not_repeat_turns(server):
    tid = "cc" * 16
    post_spans(server, tid)
    post_logs(server, conversation_logs(tid))
    post_logs(server, conversation_logs(tid))
    assert len(texts(item(tid))) == 2


def test_the_inference_details_event_as_a_log(server):
    tid = "dd" * 16
    post_spans(server, tid)
    details = {"timeUnixNano": str(NS), "traceId": tid, "spanId": "0000000000000c01",
               "eventName": "gen_ai.client.inference.operation.details",
               "attributes": _attrs({
                   "gen_ai.input.messages": json.dumps([{"role": "user", "parts": [
                       {"type": "text", "content": "hello"}]}]),
                   "gen_ai.output.messages": json.dumps([{"role": "assistant", "parts": [
                       {"type": "text", "content": "hi there"}]}])})}
    assert post_logs(server, logs(details)).status_code == 200
    assert texts(item(tid)) == ["hello", "hi there"]


def test_records_without_ids_or_not_genai_are_left_out(server):
    tid = "ee" * 16
    post_spans(server, tid)
    loose = record(tid, "gen_ai.user.message", {"content": "x"})
    loose.pop("spanId")
    other = record(tid, "http.request", {"content": "not a message"})
    r = post_logs(server, logs(loose, other))
    assert r.status_code == 200 and r.json()["skipped"] == 1 and r.json()["trace_ids"] == []
    assert "not a message" not in json.dumps(item(tid))


def test_protobuf_logs(server):
    pb = pytest.importorskip("opentelemetry.proto.collector.logs.v1.logs_service_pb2")
    from google.protobuf.json_format import ParseDict
    tid = "ff" * 16
    post_spans(server, tid)
    data = copy.deepcopy(conversation_logs(tid))
    for rec in data["resourceLogs"][0]["scopeLogs"][0]["logRecords"]:
        for key in ("traceId", "spanId"):
            rec[key] = base64.b64encode(bytes.fromhex(rec[key])).decode()
    body = ParseDict(data, pb.ExportLogsServiceRequest()).SerializeToString()
    r = requests.post(f"{server.base_url}/api/traces/otel/v1/logs", data=body,
                      headers={"X-API-Key": KEY, "Content-Type": "application/x-protobuf"})
    assert r.status_code == 200 and r.content == b""
    assert texts(item(tid)) == ["Where is my order 77?", "Order 77 ships Tuesday."]


def test_logs_need_the_key(server):
    r = requests.post(f"{server.base_url}/api/traces/otel/v1/logs", json=conversation_logs("11" * 16))
    assert r.status_code == 401


def test_an_otel_trace_says_where_it_came_from_and_can_be_curated(server):
    tid = "12" * 16
    post_spans(server, tid)
    meta = item(tid)["metadata"]
    assert meta["source"] == "otel" and meta["original_id"] == tid and meta["span_id"] == "0000000000000c01"
    r = requests.post(f"{server.base_url}/datasets/api/datasets/otel-traces/import_traces",
                      headers={"X-API-Key": "otel-logs-admin"}, json={"source": "otel"})
    assert r.status_code in (200, 201), r.text
    examples = requests.get(f"{server.base_url}/datasets/api/datasets/otel-traces/examples",
                            headers={"X-API-Key": "otel-logs-admin"}).json()
    ids = {e["id"] for e in (examples.get("examples") if isinstance(examples, dict) else examples)}
    assert tid in ids


def test_waiting_logs_do_not_make_another_items_id_ours(server):
    """Logs stored for an id that names a data-file item, before any span, must
    not let the spans that follow replace that item."""
    from potato.item_state_management import get_item_state_manager
    existing = next(i for i in get_item_state_manager().get_instance_ids()
                    if (item(i) or {}).get("metadata", {}).get("source") != "otel")
    before = json.dumps(item(existing), sort_keys=True)
    r = post_logs(server, conversation_logs(existing))
    assert r.status_code == 200
    post_spans(server, existing)
    assert json.dumps(item(existing), sort_keys=True) == before


@pytest.mark.parametrize("bad_time", [1.7e18, "not a time", None])
def test_an_odd_log_time_does_not_block_the_trace(server, bad_time):
    """A JSON-number time ("1.7e+18") used to be stored as a string int()
    could not read, and every later span batch for the trace then failed."""
    tid = {1.7e18: "13", "not a time": "14", None: "15"}[bad_time] * 16
    rec = record(tid, "gen_ai.user.message", {"content": "odd time"})
    rec["timeUnixNano"] = bad_time
    assert post_logs(server, logs(rec)).json()["waiting_for_spans"] == [tid]
    assert post_spans(server, tid).status_code == 200
    assert texts(item(tid)) == ["odd time"]
