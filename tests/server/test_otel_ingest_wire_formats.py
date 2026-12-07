"""
/api/traces/otel takes what an OTel SDK's OTLP/HTTP exporter actually sends.

An exporter configured with ``OTEL_EXPORTER_OTLP_ENDPOINT=<server>/api/traces/otel``
posts to ``.../v1/traces``, encodes the request as protobuf by default, often
gzips it, and authenticates with a header. The endpoint used to accept only
uncompressed JSON at ``/api/traces/otel``.
"""

import base64
import copy
import gzip
import json
import os
import sys

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_otel_genai_semconv import EXPECTED_LOOP, _agent_loop, _otlp

pb = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
from google.protobuf.json_format import ParseDict  # noqa: E402

KEY = "otel-test-key"


@pytest.fixture(scope="class", autouse=True)
def flask_server(request):
    schemes = [{"annotation_type": "radio", "name": "ok",
                "description": "ok?", "labels": ["yes", "no"]}]
    extra = {"trace_ingestion": {"enabled": True, "api_key": KEY,
                                 "notify_annotators": False},
             "max_request_mb": 1}
    with TestConfigManager("otel_wire", schemes, additional_config=extra) as cfg:
        server = FlaskTestServer(port=9075, config_file=cfg.config_path)
        if not server.start():
            pytest.fail("Failed to start server")
        request.cls.server = server
        request.cls.task_dir = cfg.test_dir
        yield server
        server.stop()


def _protobuf(otlp_json: dict) -> bytes:
    """Encode OTLP/JSON (hex ids) as an ExportTraceServiceRequest."""
    data = copy.deepcopy(otlp_json)
    for rs in data["resourceSpans"]:
        for ss in rs["scopeSpans"]:
            for span in ss["spans"]:
                for key in ("traceId", "spanId", "parentSpanId"):
                    if span.get(key):
                        span[key] = base64.b64encode(bytes.fromhex(span[key])).decode()
                    else:
                        span.pop(key, None)
    return ParseDict(data, pb.ExportTraceServiceRequest()).SerializeToString()


def _loop(trace_id: str, only=None) -> dict:
    """The agent loop as one trace with this id, optionally only some spans."""
    data = _otlp(*_agent_loop())
    spans = data["resourceSpans"][0]["scopeSpans"][0]["spans"]
    for span in spans:
        span["traceId"] = trace_id
    if only is not None:
        data["resourceSpans"][0]["scopeSpans"][0]["spans"] = [
            s for s in spans if s["spanId"] in only]
    return data


def _hex_span_ids(otlp_json: dict) -> dict:
    """The fixture's span ids are short names; protobuf needs 8-byte ids."""
    data = copy.deepcopy(otlp_json)
    ids = {}
    for span in data["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        ids.setdefault(span["spanId"], f"{len(ids) + 1:016x}")
    for span in data["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        span["spanId"] = ids[span["spanId"]]
        if span.get("parentSpanId"):
            span["parentSpanId"] = ids[span["parentSpanId"]]
    return data


class TestOtlpWireFormats:
    def _url(self, path="/api/traces/otel/v1/traces"):
        return f"{self.server.base_url}{path}"

    def _stored(self, trace_id):
        path = os.path.join(self.task_dir, "ingested_traces", f"{trace_id}.json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def _turns(self, trace_id):
        return [(t["speaker"], t["text"]) for t in self._stored(trace_id)["conversation"]]

    def test_gzipped_protobuf_on_the_sdk_path_is_ingested(self):
        tid = "4bf92f3577b34da6a3ce929d0e0e0001"
        body = gzip.compress(_protobuf(_hex_span_ids(_loop(tid))))
        r = requests.post(self._url(), data=body, headers={
            "Content-Type": "application/x-protobuf", "Content-Encoding": "gzip",
            "X-API-Key": KEY})
        assert r.status_code == 200, r.text
        assert r.headers["Content-Type"].startswith("application/x-protobuf")
        assert r.content == b""  # an empty ExportTraceServiceResponse
        assert self._turns(tid) == EXPECTED_LOOP
        assert self._stored(tid)["agent_name"] == "weather-bot"

    def test_json_on_the_sdk_path_is_ingested(self):
        tid = "4bf92f3577b34da6a3ce929d0e0e0002"
        r = requests.post(self._url(), json=_loop(tid),
                          headers={"Authorization": f"Bearer {KEY}"})
        assert r.status_code == 200, r.text
        assert r.json()["ingested"] == 1
        assert self._turns(tid) == EXPECTED_LOOP

    def test_gzipped_json_on_the_old_path(self):
        tid = "4bf92f3577b34da6a3ce929d0e0e0003"
        body = gzip.compress(json.dumps(_loop(tid)).encode())
        r = requests.post(self._url("/api/traces/otel"), data=body, headers={
            "Content-Type": "application/json", "Content-Encoding": "gzip",
            "X-API-Key": KEY})
        assert r.status_code == 200, r.text
        assert r.json()["ingested"] == 1

    def test_no_key_is_refused(self):
        r = requests.post(self._url(),
                          data=_protobuf(_hex_span_ids(_loop("4bf92f3577b34da6a3ce929d0e0e0004"))),
                          headers={"Content-Type": "application/x-protobuf"})
        assert r.status_code == 401

    def test_a_trace_split_over_two_exports_becomes_one_item(self):
        # The SDK exports finished spans in batches; the agent span ends last,
        # so it usually arrives after its children.
        tid = "4bf92f3577b34da6a3ce929d0e0e0005"
        r1 = requests.post(self._url(), json=_loop(tid, only={"c1", "t1", "c2"}),
                           headers={"X-API-Key": KEY})
        assert r1.status_code == 200 and r1.json()["ingested"] == 1
        r2 = requests.post(self._url(), json=_loop(tid, only={"a1"}),
                           headers={"X-API-Key": KEY})
        assert r2.status_code == 200 and r2.json()["ingested"] == 1, r2.text
        stored = self._stored(tid)
        assert self._turns(tid) == EXPECTED_LOOP
        assert stored["task_description"] == "What's the weather in Paris?"
        assert stored["agent_name"] == "weather-bot"

        from potato.item_state_management import get_item_state_manager
        item = get_item_state_manager().get_item(tid)
        assert item.get_data()["task_description"] == "What's the weather in Paris?"

    def test_a_batch_sent_twice_does_not_repeat_turns(self):
        tid = "4bf92f3577b34da6a3ce929d0e0e0006"
        for _ in range(2):
            r = requests.post(self._url(), json=_loop(tid), headers={"X-API-Key": KEY})
            assert r.status_code == 200
        assert self._turns(tid) == EXPECTED_LOOP

    def test_a_trace_id_naming_an_existing_item_does_not_replace_it(self):
        """Found in review: the merge must update only items this route made."""
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        target = next(i for i in ism.get_instance_ids() if not str(i).startswith("4bf9"))
        before = dict(ism.get_item(target).get_data())
        for _ in range(2):  # a second post must not find a span store either
            r = requests.post(self._url(), json=_loop(str(target)), headers={"X-API-Key": KEY})
            assert r.status_code == 200
            assert r.json()["ingested"] == 0
        assert ism.get_item(target).get_data() == before

    def test_an_id_whose_file_name_matches_another_trace_cannot_update_it(self):
        """Found in review: the span store was found by file name, and file
        names collide across case (macOS, Windows) and after cleaning."""
        import hashlib
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        cleaned = "doc_7_" + hashlib.sha256(b"doc 7").hexdigest()[:12]
        for existing, ours in (("Item1", "item1"), ("doc 7", cleaned)):
            ism.add_item(existing, {"id": existing, "text": "from a data file"})
            first = requests.post(self._url(), json=_loop(ours), headers={"X-API-Key": KEY})
            assert first.json()["ingested"] == 1, first.text
            r = requests.post(self._url(), json=_loop(existing), headers={"X-API-Key": KEY})
            assert r.json()["ingested"] == 0, r.text
            assert ism.get_item(existing).get_data() == {"id": existing,
                                                         "text": "from a data file"}

    def test_an_annotated_trace_takes_only_batches_that_add_turns(self):
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        tid = "4bf92f3577b34da6a3ce929d0e0e0007"
        first = requests.post(self._url(), json=_loop(tid, only={"c1", "t1"}),
                              headers={"X-API-Key": KEY})
        assert first.json()["ingested"] == 1
        ism.instance_annotators[tid].add("annotator_1")
        try:
            # Adds turns after the annotated ones: taken.
            requests.post(self._url(), json=_loop(tid, only={"c2"}), headers={"X-API-Key": KEY})
            turns = [(t["speaker"], t["text"]) for t in ism.get_item(tid).get_data()["conversation"]]
            assert turns == EXPECTED_LOOP
            # A span that starts before everything puts a turn in front: held.
            early = _loop(tid, only={"c1"})
            span = early["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
            span["spanId"] = "c0"
            span["startTimeUnixNano"] = str(int(span["startTimeUnixNano"]) - 10**9)
            span["attributes"] = [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                {"key": "gen_ai.system_instructions",
                 "value": {"stringValue": '[{"type": "text", "content": "Be brief."}]'}}]
            r = requests.post(self._url(), json=early, headers={"X-API-Key": KEY})
            assert r.json()["ingested"] == 0 and r.json()["held"] == [tid]
            turns = [(t["speaker"], t["text"]) for t in ism.get_item(tid).get_data()["conversation"]]
            assert turns == EXPECTED_LOOP
        finally:
            ism.instance_annotators[tid].discard("annotator_1")

    def test_a_cut_off_or_doubled_gzip_stream_is_400(self):
        whole = gzip.compress(_protobuf(_hex_span_ids(_loop("4bf92f3577b34da6a3ce929d0e0e0008"))))
        for body in (whole[:-12], whole + whole):
            r = requests.post(self._url(), data=body, headers={
                "Content-Type": "application/x-protobuf", "Content-Encoding": "gzip",
                "X-API-Key": KEY})
            assert r.status_code == 400, r.text

    def test_a_body_that_inflates_past_the_limit_is_refused(self):
        # max_request_mb is 1; this is about 2 KB compressed and 2 MB inflated.
        body = gzip.compress(b"{" + b" " * (2 * 1024 * 1024) + b"}")
        assert len(body) < 1024 * 1024
        r = requests.post(self._url(), data=body, headers={
            "Content-Type": "application/json", "Content-Encoding": "gzip",
            "X-API-Key": KEY})
        assert r.status_code == 413

    def test_bad_protobuf_and_bad_gzip_are_400(self):
        r = requests.post(self._url(), data=b"\xff\xfe not protobuf", headers={
            "Content-Type": "application/x-protobuf", "X-API-Key": KEY})
        assert r.status_code == 400
        r = requests.post(self._url(), data=b"not gzip", headers={
            "Content-Type": "application/json", "Content-Encoding": "gzip",
            "X-API-Key": KEY})
        assert r.status_code == 400

    def test_protobuf_without_the_package_says_how_to_get_it(self, monkeypatch):
        # FlaskTestServer runs in this process, so hiding the module hides it
        # from the route too.
        monkeypatch.setitem(
            sys.modules, "opentelemetry.proto.collector.trace.v1.trace_service_pb2", None)
        r = requests.post(self._url(), data=b"", headers={
            "Content-Type": "application/x-protobuf", "X-API-Key": KEY})
        assert r.status_code == 415
        assert "otel" in r.json()["error"]
