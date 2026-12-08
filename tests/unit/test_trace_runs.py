"""Run contexts register their trace id, so exported spans can be linked."""

from potato.experiments import agents


def test_a_run_context_registers_its_trace():
    ctx = agents.RunContext("exp-9", "e7", 2)
    assert agents.run_for_trace(ctx.trace_id) == {"experiment_id": "exp-9", "example_id": "e7",
                                                  "run_index": 2}
    assert agents.run_for_trace("0" * 32) is None


def test_the_index_is_bounded(monkeypatch):
    monkeypatch.setattr(agents, "_TRACE_RUNS_MAX", 3)
    contexts = [agents.RunContext("exp", f"e{i}", 0) for i in range(5)]
    assert agents.run_for_trace(contexts[0].trace_id) is None
    assert agents.run_for_trace(contexts[-1].trace_id)["example_id"] == "e4"
    assert len(agents._TRACE_RUNS) <= 3


def test_misses_read_the_saved_experiments_once(monkeypatch):
    """Most traces are not from experiment runs; a miss must not reread the store."""
    from potato.experiments.models import Experiment, ExperimentResult
    monkeypatch.setattr(agents, "_SAVED_INDEXED", False)
    monkeypatch.setattr(agents, "_TRACE_SAVED", {})

    class Store:
        calls = 0

        def list(self):
            Store.calls += 1
            return [Experiment(id="exp-1", dataset_name="d", dataset_version="v", results=[
                ExperimentResult(example_id="e1", trace_id="ab" * 16)])]
    store = Store()
    assert agents.run_for_trace("cd" * 16, store) is None
    assert agents.run_for_trace("ef" * 16, store) is None
    assert agents.run_for_trace("ab" * 16, store)["experiment_id"] == "exp-1"
    assert Store.calls == 1
