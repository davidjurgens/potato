"""Simulated tools for agent runs (datasets.tool_simulations).

Python agents call them through current_run().tools; remote agents through
the run's token (the HTTP side is in tests/server/test_simulated_tools_server.py).
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from potato.eval_datasets.models import Example
from potato.experiments.agents import AgentTarget, current_run
from potato.experiments.models import Experiment, ExperimentResult
from potato.experiments.tools import (
    ToolError, ToolSimulation, session_for_token, settings_problem, tools_url_for,
)


#: Where a masking simulation keeps its replay key: a test folder, not the
#: directory the tests run from.
_OUTPUT = os.path.join(os.path.dirname(__file__), "..", "output", "simulated_tools")


def sim(tools, config=None, **kw):
    return ToolSimulation("t", {"tools": tools},
                          {"output_annotation_dir": _OUTPUT, **(config or {})}, **kw)


class TestSettings:
    @pytest.mark.parametrize("block, fragment", [
        ({}, "needs tools"),
        ({"tools": {"a": {"mode": "magic"}}}, "mode must be one of"),
        ({"tools": {"a": {"mode": "static"}}}, "needs response"),
        ({"tools": {"a": {"mode": "replay"}}}, "experiment to replay"),
        ({"tools": {"a": {"mode": "replay", "experiment": "e", "on_miss": "llm"}}}, "on_miss"),
        ({"tools": {"a": {"mode": "replay", "experiment": "e", "on_miss": "passthrough"}}}, "needs a url"),
        ({"tools": {"a": {"mode": "passthrough"}}}, "needs a url"),
    ])
    def test_bad_settings_are_named(self, block, fragment):
        assert fragment in settings_problem("t", block)

    def test_startup_validation(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_tool_simulations_config)
        validate_tool_simulations_config({"datasets": {"tool_simulations": {
            "t": {"tools": {"a": {"mode": "static", "response": 1}}}}}})
        with pytest.raises(ConfigValidationError, match="mode must be"):
            validate_tool_simulations_config({"datasets": {"tool_simulations": {
                "t": {"tools": {"a": {"mode": "x"}}}}}})
        with pytest.raises(ConfigValidationError, match="tools_url"):
            validate_tool_simulations_config({"datasets": {"tools_url": "ftp://x"}})

    @pytest.mark.parametrize("config, url", [
        ({"datasets": {"tools_url": "https://potato.example/datasets/api/tools/"}},
         "https://potato.example/datasets/api/tools"),
        ({"host": "0.0.0.0", "port": 8000}, "http://127.0.0.1:8000/datasets/api/tools"),
        ({"host": "annot.lab", "port": 9001}, "http://annot.lab:9001/datasets/api/tools"),
        ({}, ""),
    ])
    def test_the_tools_url_comes_from_config_never_a_request(self, config, url):
        assert tools_url_for(config) == url


class TestModes:
    def test_static_response_and_cycled_responses(self):
        s = sim({"w": {"mode": "static", "response": {"sky": "clear"}},
                 "n": {"mode": "static", "responses": [1, 2]}}).session("e:x:0")
        assert s.call("w", {}) == {"sky": "clear"}
        assert [s.call("n", {}) for _ in range(3)] == [1, 2, 1]

    def test_an_unknown_tool_is_a_404(self):
        s = sim({"w": {"mode": "static", "response": 1}}).session("e:x:0")
        with pytest.raises(ToolError) as err:
            s.call("rm_rf", {})
        assert err.value.status == 404
        assert s.calls[0]["error"]["status"] == 404

    def test_llm_mode_answers_and_keeps_state_within_the_run(self):
        class Model:
            prompts = []

            def query(self, prompt, output_format=None):
                self.prompts.append(prompt)
                if "`book`" in prompt:
                    return json.dumps({"result": {"ok": True}, "state": {"booked": "UA12"}})
                return json.dumps({"result": {"booking": "?"}, "state": {"booked": "UA12"}})
        model = Model()
        simulation = sim({"book": {"mode": "llm", "description": "book a flight"},
                          "status": {"mode": "llm", "description": "booking status"}}, llm=model)
        run = simulation.session("e:x:0")
        assert run.call("book", {"flight": "UA12"}) == {"ok": True}
        run.call("status", {})
        assert '"booked": "UA12"' in model.prompts[1]  # the second tool saw the first's state
        other = simulation.session("e:y:0")
        other.call("status", {})
        assert '"booked"' not in model.prompts[2]  # another example starts empty
        assert simulation.usage()["calls"] == 3

    def test_an_llm_tool_without_a_model_is_refused(self):
        with pytest.raises(ValueError, match="needs a model"):
            sim({"a": {"mode": "llm"}})


class _Experiments:
    def __init__(self, *experiments):
        self.by_id = {e.id: e for e in experiments}

    def get(self, experiment_id):
        return self.by_id.get(experiment_id)


def recorded(example_id, *calls, runs=None):
    outputs = {"output": "", "tool_calls": [{"tool": t, "arguments": a, "result": r}
                                            for t, a, r in calls]}
    return ExperimentResult(example_id=example_id, outputs=outputs, runs=runs or [])


class TestReplay:
    SOURCE = Experiment(id="exp-old", dataset_name="d", dataset_version="v1", results=[
        recorded("a", ("balance", {"acct": 1}, 100), ("balance", {"acct": 1}, 80)),
        recorded("b", ("balance", {"acct": 1}, 5)),
    ])

    def replay(self, on_miss="fail", **extra):
        return sim({"balance": {"mode": "replay", "experiment": "exp-old", "on_miss": on_miss,
                                **extra}}, experiments=_Experiments(self.SOURCE))

    def test_the_same_example_is_preferred_and_answers_come_in_order(self):
        s = self.replay().session("e:a:0", "a")
        assert [s.call("balance", {"acct": 1}) for _ in range(3)] == [100, 80, 80]
        assert self.replay().session("e:b:0", "b").call("balance", {"acct": 1}) == 5

    def test_another_example_gets_any_recording(self):
        assert self.replay().session("e:z:0", "z").call("balance", {"acct": 1}) == 100

    def test_a_miss_fails(self):
        with pytest.raises(ToolError) as err:
            self.replay().session("e:a:0", "a").call("balance", {"acct": 2})
        assert err.value.status == 404

    def test_a_missing_source_is_refused_up_front(self):
        with pytest.raises(ValueError, match="not found"):
            sim({"b": {"mode": "replay", "experiment": "nope"}}, experiments=_Experiments())


class _RealTool(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/denied":
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/big":
            raw = json.dumps({"blob": "x" * 100_000}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "http://localhost:1/stolen")
            self.end_headers()
            return
        raw = json.dumps({"rate": 1.1, "echo": body, "contact": "ops@bank.example"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


@pytest.fixture
def real_tool():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RealTool)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


class TestPassthrough:
    def test_the_real_tool_answers(self, real_tool):
        s = sim({"fx": {"mode": "passthrough", "url": real_tool + "/fx"}}).session("e:x:0")
        assert s.call("fx", {"from": "USD"})["echo"] == {"from": "USD"}

    def test_a_redirect_is_not_followed(self, real_tool):
        s = sim({"fx": {"mode": "passthrough", "url": real_tool + "/redirect"}}).session("e:x:0")
        with pytest.raises(ToolError, match="redirect"):
            s.call("fx", {})

    def test_a_replay_miss_can_pass_through(self, real_tool):
        s = sim({"fx": {"mode": "replay", "experiment": "exp-old", "on_miss": "passthrough",
                        "url": real_tool + "/fx"}},
                experiments=_Experiments(TestReplay.SOURCE)).session("e:x:0")
        assert s.call("fx", {"from": "EUR"})["rate"] == 1.1

    def test_logged_calls_are_masked_like_traces(self, real_tool):
        config = {"trace_ingestion": {"pii_redaction": {"enabled": True}}}
        s = sim({"fx": {"mode": "passthrough", "url": real_tool + "/fx"}}, config).session("e:x:0")
        s.call("fx", {"customer": "jane@example.com"})
        logged = json.dumps(s.logged_calls())
        assert "jane@example.com" not in logged and "ops@bank.example" not in logged


class TestReviewFixes:
    MASKING = {"trace_ingestion": {"pii_redaction": {"enabled": True}}}

    def test_replay_matches_masked_recordings_when_masking_is_on(self, real_tool):
        recorder = sim({"lookup": {"mode": "passthrough", "url": real_tool + "/fx"}}, self.MASKING)
        session = recorder.session("e:a:0", "a")
        session.call("lookup", {"email": "ann@example.com"})
        source = Experiment(id="exp-rec", dataset_name="d", dataset_version="v1", results=[
            ExperimentResult(example_id="a", outputs={"tool_calls": session.logged_calls()})])
        assert "ann@example.com" not in json.dumps(source.to_dict())
        replayer = sim({"lookup": {"mode": "replay", "experiment": "exp-rec"}}, self.MASKING,
                       experiments=_Experiments(source))
        result = replayer.session("e:a:0", "a").call("lookup", {"email": "ann@example.com"})
        assert result["echo"] != {"email": "ann@example.com"}  # the masked recording
        assert "ops@bank.example" not in json.dumps(result)

    def test_a_real_tools_401_is_a_502_to_the_agent(self, real_tool):
        s = sim({"fx": {"mode": "passthrough", "url": real_tool + "/denied"}}).session("e:x:0")
        with pytest.raises(ToolError) as err:
            s.call("fx", {})
        assert err.value.status == 502 and "401" in str(err.value)

    def test_a_huge_result_is_cut_in_the_record(self, real_tool):
        s = sim({"fx": {"mode": "passthrough", "url": real_tool + "/big"}}).session("e:x:0")
        assert len(s.call("fx", {})["blob"]) == 100_000  # the agent gets all of it
        logged = s.logged_calls()[0]
        assert len(logged["result"]) == 65536 and logged["result_truncated"] > 100_000

    def test_identical_calls_at_once_get_different_recordings(self):
        import threading
        s = TestReplay().replay().session("e:a:0", "a")
        barrier, results = threading.Barrier(2), []

        def call():
            barrier.wait()
            results.append(s.call("balance", {"acct": 1}))
        threads = [threading.Thread(target=call) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sorted(results) == [80, 100]


class TestTokens:
    def test_a_token_works_only_while_its_run_is_open(self):
        s = sim({"w": {"mode": "static", "response": 1}}).session("e:x:0")
        assert session_for_token(s.token) is None
        with s:
            assert session_for_token(s.token) is s
            # A different last character (replacing it with a fixed "x" matched
            # the real token whenever it already ended in "x", 1 time in 64).
            forged = s.token[:-1] + ("y" if s.token[-1] == "x" else "x")
            assert session_for_token(forged) is None
            assert session_for_token("") is None
        assert session_for_token(s.token) is None


# ----- agents calling tools ------------------------------------------------------

def uses_tools(inputs):
    """A python agent that checks the weather, then books."""
    tools = current_run().tools
    sky = tools.call("weather", {"city": inputs["city"]})
    booking = tools.call("book", {"city": inputs["city"]})
    return {"output": f"{sky['sky']}; {booking}"}


def books_then_fails(inputs):
    current_run().tools.call("book", {"city": inputs["city"]})
    raise RuntimeError("agent crashed after booking")


class _Store:
    def __init__(self, examples):
        self.examples = examples

    def resolve_version(self, name, as_of):
        return "v1"

    def list_examples(self, name, as_of="latest", splits=None):
        return self.examples


TOOLS = {"weather": {"mode": "static", "response": {"sky": "clear"}},
         "book": {"mode": "static", "responses": ["B1", "B2", "B3"]}}


def run(fn, examples, **kw):
    from potato.experiments.runner import run_experiment
    return run_experiment(_Store(examples), "ds", [{"name": "exact_match"}],
                          experiment_id="exp-1",
                          agent_target=AgentTarget("a", {"type": "python",
                                                         "function": f"{__name__}:{fn}"}),
                          simulated_tools=sim(TOOLS), **kw)


class TestAgentRuns:
    def test_a_python_agent_calls_its_tools_and_the_calls_are_logged(self):
        exp = run("uses_tools", [Example(id="x", inputs={"city": "Oslo"},
                                         reference_outputs={"output": "clear; B1"})])
        r = exp.results[0]
        assert r.scores["exact_match"] == 1.0
        assert [(c["tool"], c.get("result")) for c in r.outputs["tool_calls"]] == \
            [("weather", {"sky": "clear"}), ("book", "B1")]
        assert exp.run["simulated_tools"]["name"] == "t"

    def test_each_example_run_has_its_own_tools(self):
        examples = [Example(id=str(i), inputs={"city": c}, reference_outputs={"output": ""})
                    for i, c in enumerate(["Oslo", "Lima", "Rome"])]
        exp = run("uses_tools", examples, concurrency=3, repeat=2)
        for result in exp.results:
            for r in result.runs:
                # Every run's own first booking: counts are not shared.
                assert r["outputs"]["tool_calls"][1]["result"] == "B1"
                assert {c["arguments"]["city"] for c in r["outputs"]["tool_calls"]} == \
                    {result.example_id and examples[int(result.example_id)].inputs["city"]}

    def test_a_failed_run_keeps_its_tool_calls(self):
        exp = run("books_then_fails", [Example(id="x", inputs={"city": "Oslo"})])
        r = exp.results[0]
        assert r.status == "error"
        assert r.runs[0]["tool_calls"][0]["tool"] == "book"

    def test_the_token_is_not_stored(self):
        exp = run("uses_tools", [Example(id="x", inputs={"city": "Oslo"})])
        assert "Tools-Token" not in json.dumps(exp.to_dict())

    def test_tools_need_an_agent(self):
        from potato.experiments.runner import run_experiment
        with pytest.raises(ValueError, match="need an agent"):
            run_experiment(_Store([]), "ds", [], experiment_id="e", simulated_tools=sim(TOOLS))
