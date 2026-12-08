"""Experiments that call a named agent for each example (datasets.agents).

Covered: the agent settings check, how an example becomes the messages
sent, outputs and response_fields, trace headers, retries (transient only),
repeats with their spread and retest figures, a failure confined to its
example, the run's status, and background runs through the manager.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from potato.eval_datasets.models import Example
from potato.experiments.agents import (
    AgentCallError, AgentTarget, RunContext, build_agent, call_with_retries,
    current_run, settings_problem,
)


# ----- python agents, importable by "module:callable" -----------------------

CALLS = []


def square(inputs):
    return {"output": str(int(inputs["n"]) ** 2)}


def slow_square(inputs):
    """For the browser test: slow enough that progress is visible."""
    time.sleep(0.3)
    return square(inputs)


def plain_string(inputs):
    return f"echo {inputs['question']}"


def remembers_run(inputs):
    run = current_run()
    CALLS.append(run)
    return {"output": "ok", "trace_id": run.trace_id, "run_id": run.run_id}


def fails_on_three(inputs):
    if inputs["n"] == 3:
        raise ValueError("cannot do three")
    return {"output": str(inputs["n"])}


_FLAKY = {"count": 0}


def flaky_timeout(inputs):
    _FLAKY["count"] += 1
    if _FLAKY["count"] < 3:
        raise TimeoutError("slow")
    return {"output": "finally"}


def alternating(inputs):
    """Right on even calls, wrong on odd: a run-to-run inconsistent agent."""
    _FLAKY["count"] += 1
    return {"output": "4" if _FLAKY["count"] % 2 else "5"}


def py(fn, **extra):
    return {"type": "python", "function": f"{__name__}:{fn}", **extra}


def no_sleep(_seconds):
    pass


@pytest.fixture(autouse=True)
def reset():
    CALLS.clear()
    _FLAKY["count"] = 0


# ----- settings --------------------------------------------------------------

class TestSettings:
    @pytest.mark.parametrize("block, fragment", [
        ({"type": "carrier-pigeon"}, "type must be one of"),
        ({"type": "http"}, "needs a url"),
        ({"type": "python", "function": "no_colon"}, "module:callable"),
        ({"type": "echo", "concurrency": 0}, "concurrency"),
        ({"type": "echo", "concurrency": 99}, "concurrency"),
        ({"type": "echo", "retries": True}, "retries"),
        ({"type": "echo", "timeout_seconds": 0}, "timeout_seconds"),
        ({"type": "echo", "input_key": "q", "input_template": "{q}"}, "not both"),
        ({"type": "echo", "response_fields": {"trajectory": ""}}, "response_fields"),
        ("not a mapping", "mapping"),
    ])
    def test_bad_settings_are_named(self, block, fragment):
        assert fragment in settings_problem("bot", block)

    def test_good_settings_pass(self):
        assert settings_problem("bot", {"type": "http", "url": "http://x", "retries": 0,
                                        "concurrency": 8, "timeout_seconds": 1.5}) is None

    def test_startup_validation_reads_the_block(self):
        from potato.server_utils.config_module import (
            ConfigValidationError, validate_dataset_agents_config)
        validate_dataset_agents_config({"datasets": {"agents": {"a": {"type": "echo"}}}})
        with pytest.raises(ConfigValidationError, match="needs a url"):
            validate_dataset_agents_config({"datasets": {"agents": {"a": {"type": "http"}}}})
        with pytest.raises(ConfigValidationError, match="map agent names"):
            validate_dataset_agents_config({"datasets": {"agents": ["a"]}})

    def test_an_unknown_name_is_a_key_error(self):
        with pytest.raises(KeyError, match="Unknown agent 'nope'"):
            build_agent("nope", {"datasets": {"agents": {"a": {"type": "echo"}}}})


# ----- what is sent ------------------------------------------------------------

class TestMessages:
    def target(self, **block):
        return AgentTarget("t", {"type": "echo", **block})

    def test_the_first_familiar_field_is_the_message(self):
        assert self.target().messages({"id": 1, "question": "Q?", "text": "T"}) == ["Q?"]

    def test_input_key_and_template(self):
        assert self.target(input_key="text").messages({"text": "T", "question": "Q"}) == ["T"]
        assert self.target(input_template="{a} and {b}").messages({"a": 1, "b": 2}) == ["1 and 2"]

    def test_turns_are_sent_in_order(self):
        t = self.target(turns_key="turns")
        assert t.messages({"turns": ["hi", {"content": "book it"}]}) == ["hi", "book it"]

    @pytest.mark.parametrize("block, inputs", [
        ({}, {"id": 1}),
        ({"input_key": "q"}, {"x": 1}),
        ({"input_template": "{missing}"}, {"x": 1}),
        ({"turns_key": "turns"}, {"turns": []}),
    ])
    def test_an_example_with_no_message_is_a_call_error(self, block, inputs):
        with pytest.raises(AgentCallError):
            self.target(**block).messages(inputs)

    def test_echo_runs_the_turns_through_one_session(self):
        t = AgentTarget("t", {"type": "echo", "turns_key": "turns", "responses": ["a", "b"]})
        out = t.call({"turns": ["one", "two"]}, RunContext("e", "x", 0))
        assert out["output"] == "b"
        assert [m["content"] for m in out["messages"]] == ["one", "a", "two", "b"]


# ----- calls and retries -------------------------------------------------------

class TestCalls:
    def test_a_python_agent_receives_its_run(self):
        t = AgentTarget("t", py("remembers_run"))
        out = t.call({"q": 1}, RunContext("exp-1", "ex-9", 2))
        assert out["run_id"] == "exp-1:ex-9:2" and len(out["trace_id"]) == 32
        assert current_run() is None  # reset after the call

    def test_a_plain_return_becomes_the_output(self):
        assert AgentTarget("t", py("plain_string")).call({"question": "q"}, RunContext("e", "x", 0)) \
            == {"output": "echo q"}

    def test_transient_failures_are_retried(self):
        t = AgentTarget("t", py("flaky_timeout", retries=2))
        run = call_with_retries(t, {}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "ok" and run["attempts"] == 3

    def test_retries_run_out(self):
        t = AgentTarget("t", py("flaky_timeout", retries=1))
        run = call_with_retries(t, {}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and run["attempts"] == 2
        assert run["error"]["phase"] == "agent_call" and "TimeoutError" in run["error"]["message"]

    def test_other_failures_are_not_retried(self):
        t = AgentTarget("t", py("fails_on_three", retries=5))
        run = call_with_retries(t, {"n": 3}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["attempts"] == 1 and "cannot do three" in run["error"]["message"]

    def test_traceparent_is_w3c_shaped(self):
        h = RunContext("e", "x", 0).headers()
        version, trace, span, flags = h["traceparent"].split("-")
        assert (version, len(trace), len(span), flags) == ("00", 32, 16, "01")
        assert h["X-Potato-Run-Id"] == "e:x:0"


class _Agent(BaseHTTPRequestHandler):
    """A tiny HTTP agent: records requests; replies per the server's script."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append({"headers": dict(self.headers), "body": body})
        status = self.server.script.pop(0) if self.server.script else 200
        reply = self.server.raw.get(body["message"]) or json.dumps(
            {"answer": f"re: {body['message']}",
             "steps": [{"tool": "search"}], "meta": {"docs": ["d1"]}})
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(reply.encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def http_agent():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Agent)
    server.seen, server.script, server.raw = [], [], {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()


class TestHttpAgent:
    def block(self, server, **extra):
        return {"type": "http", "url": f"http://127.0.0.1:{server.server_port}/chat",
                "response_key": "answer", "headers": {"Authorization": "Bearer ${RUN_AGENT_TOKEN}"},
                "response_fields": {"trajectory": "steps", "docs": "meta.docs"}, **extra}

    def test_outputs_headers_and_fields(self, http_agent, monkeypatch):
        monkeypatch.setenv("RUN_AGENT_TOKEN", "s3cret")
        t = AgentTarget("bot", self.block(http_agent))
        ctx = RunContext("exp-7", "ex-1", 0)
        out = t.call({"question": "warranty?"}, ctx)
        assert out["output"] == "re: warranty?"
        assert out["trajectory"] == [{"tool": "search"}] and out["docs"] == ["d1"]
        seen = http_agent.seen[0]["headers"]
        assert seen["Authorization"] == "Bearer s3cret"
        assert seen["traceparent"] == ctx.headers()["traceparent"]
        assert seen["X-Potato-Run-Id"] == "exp-7:ex-1:0"

    def test_a_503_is_retried_and_a_400_is_not(self, http_agent):
        t = AgentTarget("bot", self.block(http_agent, retries=2))
        http_agent.script = [503, 200]
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "ok" and run["attempts"] == 2
        http_agent.script = [400]
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 1), sleep=no_sleep)
        assert run["status"] == "error" and run["attempts"] == 1
        assert "HTTP 400" in run["error"]["message"]


# ----- experiments -------------------------------------------------------------

class _Store:
    """The two calls run_experiment makes on a dataset store."""

    def __init__(self, examples):
        self.examples = examples

    def resolve_version(self, name, as_of):
        return "v0001"

    def list_examples(self, name, as_of="latest", splits=None):
        return self.examples


def run(examples, agent, **kw):
    from potato.experiments.runner import run_experiment
    return run_experiment(_Store(examples), "ds", [{"name": "exact_match"}],
                          experiment_id="exp-1", agent_target=agent, **kw)


EXAMPLES = [Example(id=str(n), inputs={"n": n}, reference_outputs={"output": str(n * n)})
            for n in (1, 2, 3)]


class TestRuns:
    def test_a_failing_example_is_confined_and_the_run_is_partial(self):
        agent = AgentTarget("t", py("fails_on_three", retries=0))
        exp = run(EXAMPLES, agent)
        by_id = {r.example_id: r for r in exp.results}
        assert by_id["3"].status == "error" and by_id["3"].scores == {}
        assert by_id["3"].error["phase"] == "agent_call"
        # 1 -> "1" == "1"; 2 -> "2" != "4"; the failed example is not averaged in.
        assert exp.aggregate_scores["exact_match"] == pytest.approx(0.5)
        assert exp.status == "partial" and exp.run["failed_examples"] == 1
        assert exp.agent == {"name": "t"}

    def test_all_failing_is_failed(self):
        agent = AgentTarget("t", py("fails_on_three", retries=0))
        exp = run(EXAMPLES[2:], agent)
        assert exp.status == "failed" and exp.aggregate_scores == {}

    def test_repeats_record_each_run_and_how_much_they_agree(self):
        examples = [Example(id="a", inputs={}, reference_outputs={"output": "4"})]
        exp = run(examples, AgentTarget("t", py("alternating", concurrency=1)), repeat=4)
        result = exp.results[0]
        assert [r["run_index"] for r in result.runs] == [0, 1, 2, 3]
        assert result.scores["exact_match"] == pytest.approx(0.5)
        assert result.spread == {"exact_match": 1.0}
        assert exp.run["retest"]["exact_match"] == {"examples": 1, "agreement": 0.0,
                                                    "mean_spread": 1.0, "pass_hat_k": 0.0,
                                                    "errored_runs": 0}

    def test_a_consistent_agent_agrees_with_itself(self):
        exp = run(EXAMPLES, AgentTarget("t", py("square")), repeat=3)
        assert exp.status == "completed"
        assert exp.aggregate_scores["exact_match"] == 1.0
        assert exp.run["retest"]["exact_match"]["agreement"] == 1.0

    def test_runs_go_through_the_pool_and_report_progress(self):
        seen = []
        exp = run(EXAMPLES, AgentTarget("t", py("square", concurrency=3)),
                  on_progress=lambda phase, done, total: seen.append((phase, done, total)))
        assert ("agent", 3, 3) in seen and ("score", 3, 3) in seen
        assert all(r.trace_id for r in exp.results)

    def test_records_load_back_and_old_records_load_as_before(self):
        from potato.experiments.models import Experiment, ExperimentResult
        exp = run(EXAMPLES, AgentTarget("t", py("fails_on_three", retries=0)), repeat=2)
        again = Experiment.from_dict(json.loads(json.dumps(exp.to_dict())))
        assert again.status == "partial" and again.results[2].status == "error"
        assert len(again.results[0].runs) == 2
        old = ExperimentResult.from_dict({"example_id": "a", "outputs": 1, "scores": {}})
        assert old.status == "ok" and "status" not in old.to_dict()

    def test_a_raising_target_callable_no_longer_aborts_the_run(self):
        from potato.experiments.runner import run_experiment

        def target(inputs):
            if inputs["n"] == 2:
                raise RuntimeError("boom")
            return str(inputs["n"] ** 2)
        exp = run_experiment(_Store(EXAMPLES), "ds", [{"name": "exact_match"}],
                             experiment_id="exp-1", target=target)
        assert [r.status for r in exp.results] == ["ok", "error", "ok"]


class TestBackgroundRuns:
    @pytest.fixture
    def manager(self, tmp_path):
        from potato.eval_datasets.manager import DatasetsManager
        config = {"output_annotation_dir": str(tmp_path),
                  "datasets": {"enabled": True, "agents": {
                      "sq": py("square"), "slow": py("square", concurrency=1)}}}
        mgr = DatasetsManager(config)
        mgr.store.create_dataset("ds")
        mgr.store.add_examples("ds", EXAMPLES, note="seed")
        return mgr

    def wait(self, mgr, job_id):
        for _ in range(200):
            job = mgr.job(job_id)
            if job["status"] != "running":
                return job
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    def test_a_job_runs_and_saves_its_experiment(self, manager):
        job = manager.start_agent_run("ds", [{"name": "exact_match"}], "sq", repeat=2)
        done = self.wait(manager, job["id"])
        assert done["status"] == "completed" and done["phase"] == "done"
        exp = manager.experiments.get(job["experiment_id"])
        assert exp.agent == {"name": "sq"} and exp.run["repeat"] == 2

    def test_two_jobs_get_different_experiment_ids(self, manager):
        a = manager.start_agent_run("ds", [{"name": "exact_match"}], "sq")
        b = manager.start_agent_run("ds", [{"name": "exact_match"}], "slow")
        assert a["experiment_id"] != b["experiment_id"]
        self.wait(manager, a["id"]), self.wait(manager, b["id"])
        assert {e.id for e in manager.experiments.list()} == {a["experiment_id"], b["experiment_id"]}

    @pytest.mark.parametrize("args, error", [
        (("ds", [{"name": "exact_match"}], "nope"), KeyError),
        (("nope", [{"name": "exact_match"}], "sq"), KeyError),
        (("ds", [{"name": "no_such_evaluator"}], "sq"), KeyError),
    ])
    def test_a_bad_request_fails_before_the_thread(self, manager, args, error):
        with pytest.raises(error):
            manager.start_agent_run(*args)
        assert manager._jobs == {} and manager._reserved == set()


class TestAutomationAction:
    @pytest.fixture
    def manager(self, tmp_path):
        from potato.eval_datasets.manager import clear_datasets_manager, init_datasets_manager
        mgr = init_datasets_manager({"output_annotation_dir": str(tmp_path),
                                     "datasets": {"enabled": True, "agents": {"sq": py("square")}}})
        mgr.store.create_dataset("ds")
        mgr.store.add_examples("ds", EXAMPLES, note="seed")
        yield mgr
        clear_datasets_manager()

    ACTION = {"type": "run_experiment", "dataset": "ds", "agent": "sq",
              "evaluators": [{"name": "exact_match"}]}

    def test_it_is_a_heavy_action_that_starts_a_run(self, manager):
        from potato.automation.actions import execute_action, is_heavy
        assert is_heavy(self.ACTION)
        outcome = execute_action(self.ACTION, {"rule": "new-version", "item_id": "i"})
        assert outcome["status"] == "ok" and "exp-0001" in outcome["detail"]
        job = TestBackgroundRuns().wait(manager, "job-exp-0001")
        assert job["status"] == "completed"
        assert manager.experiments.get("exp-0001").metadata == {"automation_rule": "new-version"}

    def test_a_run_already_going_is_not_started_again(self, manager):
        from potato.automation.actions import execute_action
        manager._jobs["job-x"] = {"id": "job-x", "status": "running", "dataset": "ds", "agent": "sq"}
        outcome = execute_action(self.ACTION, {"rule": "r", "item_id": "i"})
        assert outcome["status"] == "skipped" and "in progress" in outcome["detail"]

    def test_missing_settings_are_an_error_outcome(self, manager):
        from potato.automation.actions import execute_action
        outcome = execute_action({"type": "run_experiment", "dataset": "ds"}, {"item_id": "i"})
        assert outcome["status"] == "error"


class TestReviewFixes:
    def test_a_bare_json_string_reply_is_the_answer(self, http_agent):
        """An agent replying "text" (a JSON string, not an object) made the
        proxy call .get() on a str and abort the whole job."""
        http_agent.raw = {"q2": json.dumps("plain string reply"), "q3": json.dumps(["a", 1])}
        t = AgentTarget("bot", TestHttpAgent().block(http_agent))
        examples = [Example(id=str(n), inputs={"question": f"q{n}"}) for n in (1, 2, 3)]
        exp = run(examples, t)
        outs = {r.example_id: (r.outputs or {}).get("output") for r in exp.results}
        assert outs == {"1": "re: q1", "2": "plain string reply", "3": '["a", 1]'}
        assert exp.status == "completed"

    def test_any_exception_from_a_target_is_confined_to_its_example(self):
        class Breaks:
            name, version, concurrency, retries = "b", "", 2, 3

            def describe(self):
                return {"name": "b"}

            def call(self, inputs, ctx):
                if inputs["n"] == 2:
                    raise ValueError("not an AgentCallError")
                return {"output": str(inputs["n"] ** 2)}
        exp = run(EXAMPLES, Breaks())
        by_id = {r.example_id: r for r in exp.results}
        assert by_id["2"].status == "error" and "ValueError" in by_id["2"].error["message"]
        assert by_id["1"].status == by_id["3"].status == "ok"
        assert exp.status == "partial"

    def test_each_repeat_is_scored_as_its_own_judge_run(self, monkeypatch):
        from potato.evaluators.base import EvaluationResult, Evaluator
        from potato.evaluators import judge_calls
        import potato.experiments.runner as runner

        class RunIndex(Evaluator):
            key = "run_index"

            def evaluate(self, **kw):
                return EvaluationResult(key=self.key, score=float(judge_calls._RUN.get()))
        monkeypatch.setattr(runner, "build_evaluator", lambda *a, **k: RunIndex())
        exp = run(EXAMPLES[:1], AgentTarget("t", py("square")), repeat=3)
        assert [r["scores"]["run_index"] for r in exp.results[0].runs] == [0.0, 1.0, 2.0]
        assert judge_calls._RUN.get() == 0

    def test_two_triggers_at_once_start_one_run(self, tmp_path):
        from potato.eval_datasets.manager import DatasetsManager
        mgr = DatasetsManager({"output_annotation_dir": str(tmp_path),
                               "datasets": {"enabled": True, "agents": {"sq": py("square")}}})
        mgr.store.create_dataset("ds")
        mgr.store.add_examples("ds", EXAMPLES, note="seed")
        barrier = threading.Barrier(4)
        jobs = []

        def trigger():
            barrier.wait()
            jobs.append(mgr.start_agent_run("ds", [{"name": "exact_match"}], "sq",
                                            if_not_running=True))
        # Hold every job in "running" until all triggers have fired.
        gate = threading.Event()
        original = mgr.run
        monkey = lambda *a, **k: (gate.wait(5), original(*a, **k))[1]
        mgr.run = monkey
        threads = [threading.Thread(target=trigger) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        gate.set()
        started = [j for j in jobs if not j.get("already_running")]
        assert len(started) == 1 and len(jobs) == 4
        TestBackgroundRuns().wait(mgr, started[0]["id"])

    def test_a_rescore_records_which_run_it_used(self, tmp_path):
        from potato.eval_datasets.manager import DatasetsManager
        mgr = DatasetsManager({"output_annotation_dir": str(tmp_path),
                               "datasets": {"enabled": True, "agents": {"sq": py("square")}}})
        mgr.store.create_dataset("ds")
        mgr.store.add_examples("ds", EXAMPLES, note="seed")
        exp = mgr.run("ds", [{"name": "exact_match"}], agent_name="sq", repeat=2)
        again = mgr.rescore(exp.id)
        assert again.metadata["run_index_used"] == {"1": 0, "2": 0, "3": 0}
        single = mgr.run("ds", [{"name": "exact_match"}], agent_name="sq")
        assert "run_index_used" not in mgr.rescore(single.id).metadata
