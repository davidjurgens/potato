"""Spans an agent exports during an experiment run link back to that run."""

import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_otel_genai_semconv import _otlp, _span

KEY = "link-admin-key"
INGEST = "link-ingest-key"
TRACES = []


def traced_agent(inputs):
    """Answers, and notes the trace id its run sent (as an instrumented agent
    would put on its spans)."""
    from potato.experiments.agents import current_run
    TRACES.append(current_run().trace_id)
    return {"output": "ok"}


@pytest.fixture(scope="module")
def server():
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["y", "n"]}]
    extra = {"trace_ingestion": {"enabled": True, "api_key": INGEST, "notify_annotators": False},
             "datasets": {"enabled": True, "agents": {"bot": {
                 "type": "python", "function": f"{__name__}:traced_agent"}}}}
    with TestConfigManager("otel_link", schemes, additional_config=extra, admin_api_key=KEY) as cfg:
        srv = FlaskTestServer(port=find_free_port(preferred_port=9441), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        yield srv
        srv.stop()


@pytest.fixture(scope="module")
def ran(server):
    """One experiment run of the agent: (the job, the trace id it sent)."""
    from potato.eval_datasets.manager import get_datasets_manager
    from potato.eval_datasets.models import Example
    mgr = get_datasets_manager()
    mgr.store.create_dataset("qs")
    mgr.store.add_examples("qs", [Example(id="q1", inputs={"message": "hi"})])
    api = {"X-API-Key": KEY}
    r = requests.post(f"{server.base_url}/datasets/api/experiments/run", headers=api,
                      json={"dataset": "qs", "run_agent": "bot", "evaluators": [
                          {"name": "contains", "params": {"substring": "ok"}}]})
    assert r.status_code in (200, 202), r.text
    job = r.json().get("job") or r.json()
    for _ in range(200):
        state = requests.get(f"{server.base_url}/datasets/api/experiments/jobs/{job['id']}", headers=api).json()
        if state["status"] != "running":
            break
        time.sleep(0.02)
    return job, TRACES[-1]


def test_an_exported_trace_names_its_run_and_the_run_names_its_trace(server, ran):
    job, trace_id = ran
    api = {"X-API-Key": KEY}
    span = _span("00000000000000a1", "chat gpt-5", {"gen_ai.operation.name": "chat",
                                                    "gen_ai.input.messages": '[{"role": "user", "parts": [{"type": "text", "content": "hi"}]}]'})
    span["traceId"] = trace_id
    r = requests.post(f"{server.base_url}/api/traces/otel/v1/traces", json=_otlp(span),
                      headers={"X-API-Key": INGEST})
    assert r.status_code == 200, r.text
    from potato.item_state_management import get_item_state_manager
    meta = get_item_state_manager().get_item(trace_id).get_data()["metadata"]
    assert meta["experiment_run"] == {"experiment_id": job["experiment_id"], "example_id": "q1",
                                      "run_index": 0}
    exp = requests.get(f"{server.base_url}/datasets/api/experiments/{job['experiment_id']}",
                       headers=api).json()
    assert exp["results"][0]["trace_item"] == trace_id


def test_a_saved_run_is_found_after_the_in_memory_index_is_gone(server, ran):
    from potato.eval_datasets.manager import get_datasets_manager
    from potato.experiments import agents
    _job, trace_id = ran
    with agents._TRACE_LOCK:
        agents._TRACE_RUNS.clear()
        agents._TRACE_SAVED.clear()
        agents._SAVED_INDEXED = False
    found = agents.run_for_trace(trace_id, get_datasets_manager().experiments)
    assert found and found["example_id"] == "q1"
    assert agents.run_for_trace("f" * 32, get_datasets_manager().experiments) is None
