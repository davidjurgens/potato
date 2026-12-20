"""A tool-use coding agent that has finished goes on when told to.

The loop thread of the Anthropic, OpenAI and Ollama backends exits when the
agent stops calling tools, and the runner's event reader exits with it. The
Send box stays live after that, and replay works on a finished session, but
both only queued an instruction for a loop that no longer existed while the
runner reported "running". An instruction sent while the agent wrote its
final reply was lost the same way.

These tests run the real loop on its thread against a stub model (the stubs
of test_coding_agent_rollback_mid_turn) and wait for what it does.
"""
import threading
import time
from types import SimpleNamespace

import pytest

from potato.coding_agent_backend import CodingAgentEventType
from potato.coding_agent_runner import (CodingAgentConfig, CodingAgentRunner,
                                        CodingAgentState)
from tests.unit.test_coding_agent_rollback_mid_turn import (BACKENDS, INITIAL,
                                                            _tool_call_ids)

NAMES = sorted(BACKENDS)


def _wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class Model:
    """Answers each request with the next tool list of ``script``; an empty
    list is a final reply. ``hooks[i]`` runs inside request ``i``."""

    def __init__(self, script, hooks=None):
        self.script = list(script)
        self.hooks = hooks or {}
        self.requests = 0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            i = self.requests
            self.requests += 1
        if i in self.hooks:
            self.hooks[i]()
        return self.script[i] if i < len(self.script) else []


def _backend(monkeypatch, name, model, max_turns=10):
    mod, backend = BACKENDS[name](monkeypatch, model)
    monkeypatch.setattr(mod, "execute_tool",
                        lambda tool, inp, sandbox: "out-" + inp["command"])
    backend._max_turns = max_turns
    backend.set_sandbox(object())
    return backend


def _run(backend):
    """What start() does after building the opening messages."""
    backend._state = "running"
    threading.Thread(target=backend._run_loop, daemon=True).start()


def _finished(backend):
    return _wait_for(lambda: backend.get_state() in ("completed", "error"))


def _completes(backend):
    return [e for e in backend._events
            if e.event_type == CodingAgentEventType.COMPLETE]


def _user_texts(backend):
    return [m["content"] for m in backend._messages
            if m["role"] == "user" and isinstance(m["content"], str)]


# --- the backend ---------------------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_an_instruction_after_the_agent_finished_is_answered(monkeypatch, name):
    model = Model([["t0"], [], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    assert _finished(backend) and model.requests == 2

    backend.inject_instruction("now add a test")

    assert _wait_for(lambda: model.requests == 3), "the model was never asked"
    assert _finished(backend)
    assert backend.get_state() == "completed"
    msgs = backend._messages
    n = INITIAL[name]
    # turn 0 (call + result), the final reply, then the instruction and its answer
    assert len(msgs) == n + 5
    assert msgs[n + 2]["role"] == "assistant" and not _tool_call_ids(msgs[n + 2])
    assert msgs[n + 3] == {"role": "user", "content": "now add a test"}
    assert msgs[n + 4]["role"] == "assistant"
    assert len(_completes(backend)) == 2
    ends = [e.data["turn_index"] for e in backend._events
            if e.event_type == CodingAgentEventType.TURN_END]
    assert ends == [0, 1, 2]


@pytest.mark.parametrize("name", NAMES)
def test_an_instruction_sent_during_the_final_reply_is_not_dropped(monkeypatch,
                                                                   name):
    holder = {}
    # Request 1 is the agent's final reply; the instruction lands while the
    # model is still writing it.
    model = Model([["t0"], [], []], hooks={
        1: lambda: holder["backend"].inject_instruction("one more thing")})
    backend = _backend(monkeypatch, name, model)
    holder["backend"] = backend
    _run(backend)

    assert _finished(backend)
    assert model.requests == 3
    assert _user_texts(backend)[-1] == "one more thing"
    assert backend._messages[-1]["role"] == "assistant"
    assert not backend._instruction_queue
    # One loop, one COMPLETE: it took the instruction instead of ending.
    assert len(_completes(backend)) == 1


@pytest.mark.parametrize("name", NAMES)
def test_resuming_after_a_rollback_of_a_finished_session_goes_on(monkeypatch,
                                                                 name):
    model = Model([["t0"], ["t1"], [], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    assert _finished(backend) and model.requests == 3

    # rollback_to_step(0) on the finished session, then Resume
    backend.pause()
    backend.truncate_history(1)
    assert backend._messages[-1]["role"] != "assistant"
    restarted = backend.resume()

    assert _wait_for(lambda: model.requests == 4), "the model was never asked"
    assert restarted is True  # the runner follows the new loop on this
    assert _finished(backend)
    n = INITIAL[name]
    # turn 0 kept, then the model's new answer from there
    assert len(backend._messages) == n + 3
    assert "out-t1" not in str(backend._messages)


@pytest.mark.parametrize("name", NAMES)
def test_replay_with_instructions_on_a_finished_session(monkeypatch, name):
    """The runner's replay: pause, cut, inject, resume. The instruction is
    queued while paused and the loop restarts on resume, once."""
    model = Model([["t0"], [], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    assert _finished(backend)

    backend.pause()
    backend.truncate_history(1)
    restarted = [backend.inject_instruction("try another way")]
    time.sleep(0.2)
    assert model.requests == 2, "a paused session must wait for resume"
    restarted.append(backend.resume())

    assert _wait_for(lambda: model.requests == 3), "the model was never asked"
    assert restarted == [False, True]
    assert _finished(backend)
    n = INITIAL[name]
    assert backend._messages[n + 2] == {"role": "user", "content": "try another way"}
    assert len(backend._messages) == n + 4


@pytest.mark.parametrize("name", NAMES)
def test_resume_with_nothing_to_answer_leaves_it_finished(monkeypatch, name):
    model = Model([["t0"], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    assert _finished(backend)

    assert backend.resume() is False
    time.sleep(0.2)
    assert model.requests == 2
    assert backend.get_state() == "completed"


@pytest.mark.parametrize("name", NAMES)
def test_a_stopped_session_refuses_instructions(monkeypatch, name):
    model = Model([["t0"], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    assert _finished(backend)
    backend.stop()

    assert backend.accepts_instructions() is False
    with pytest.raises(RuntimeError, match="stopped"):
        backend.inject_instruction("more")
    assert backend.resume() is False
    time.sleep(0.2)
    assert model.requests == 2


@pytest.mark.parametrize("name", NAMES)
def test_a_session_out_of_turns_refuses_instructions(monkeypatch, name):
    model = Model([["t0"], ["t1"]])
    backend = _backend(monkeypatch, name, model, max_turns=2)
    _run(backend)
    assert _finished(backend) and len(backend._turn_starts) == 2

    with pytest.raises(RuntimeError, match="max_turns"):
        backend.inject_instruction("more")
    assert not backend._instruction_queue


# --- the runner ----------------------------------------------------------------

def _runner(backend):
    """A runner on ``backend``, past what start() does with the sandbox."""
    runner = CodingAgentRunner("s1", CodingAgentConfig())
    runner._backend = backend
    seen = []
    runner.add_listener(lambda et, data: seen.append((et, data)))
    runner._set_state(CodingAgentState.RUNNING)
    runner._event_thread = threading.Thread(target=runner._consume_events,
                                            daemon=True)
    runner._event_thread.start()
    return runner, seen


def _settled(runner, state):
    return _wait_for(lambda: runner.state == state
                     and not runner._event_thread.is_alive())


@pytest.mark.parametrize("name", NAMES)
def test_the_runner_follows_a_loop_an_instruction_restarted(monkeypatch, name):
    model = Model([["t0"], [], ["t2"], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    runner, seen = _runner(backend)
    assert _settled(runner, CodingAgentState.COMPLETED)
    assert len(runner.get_structured_turns()) == 2

    runner.inject_instruction("now add a test")

    assert _settled(runner, CodingAgentState.COMPLETED)
    assert model.requests == 4
    turns = runner.get_structured_turns()
    assert len(turns) == 4
    assert [tc["input"]["command"] for tc in turns[2]["tool_calls"]] == ["t2"]
    names = [et for et, _ in seen]
    assert names.count("complete") == 2
    # It went back to running between the two.
    states = [d["new_state"] for et, d in seen if et == "state_change"]
    assert states[-3:] == ["completed", "running", "completed"]
    assert [d["turn_index"] for et, d in seen if et == "turn_end"] == [0, 1, 2, 3]


@pytest.mark.parametrize("name", NAMES)
def test_runner_resume_with_nothing_to_do_stays_completed(monkeypatch, name):
    model = Model([["t0"], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    runner, _ = _runner(backend)
    assert _settled(runner, CodingAgentState.COMPLETED)

    runner.resume()

    assert runner.state == CodingAgentState.COMPLETED
    time.sleep(0.2)
    assert runner.state == CodingAgentState.COMPLETED
    assert model.requests == 2


@pytest.mark.parametrize("name", NAMES)
def test_runner_replay_on_a_finished_session_runs_the_new_branch(monkeypatch,
                                                                 name):
    model = Model([["t0"], [], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    runner, seen = _runner(backend)
    assert _settled(runner, CodingAgentState.COMPLETED)

    runner._branch_mgr = SimpleNamespace(
        active_branch_id="main",
        create_branch=lambda parent, step, **kw: SimpleNamespace(
            branch_id="b1", turns=runner.get_structured_turns()[:step + 1]))
    assert runner.replay_from_step(0, instructions="try another way") == "b1"

    assert _settled(runner, CodingAgentState.COMPLETED)
    assert model.requests == 3
    assert len(runner.get_structured_turns()) == 2
    assert {"role": "user", "content": "try another way"} in backend._messages
    assert [et for et, _ in seen].count("complete") == 2


# --- Stop while a step is in flight ----------------------------------------------

def _read_all(backend, out):
    t = threading.Thread(target=lambda: out.extend(backend.get_events()),
                         daemon=True)
    t.start()
    return t


def _stop_once_the_reader_is_idle(backend):
    """Stop with nothing left to read, then give the reader time to poll:
    the window where it used to see "completed" and return."""
    assert _wait_for(lambda: backend._event_idx == len(backend._events))
    backend.stop()
    time.sleep(0.3)


@pytest.mark.parametrize("name", NAMES)
def test_stop_during_a_tool_call_still_delivers_the_rest_of_the_turn(
        monkeypatch, name):
    model = Model([["t0"], []])
    backend = _backend(monkeypatch, name, model)
    mod = __import__(type(backend).__module__, fromlist=["execute_tool"])

    def tool(tool, inp, sandbox):
        _stop_once_the_reader_is_idle(backend)
        return "out-" + inp["command"]

    monkeypatch.setattr(mod, "execute_tool", tool)
    _run(backend)
    seen = []
    reader = _read_all(backend, seen)
    reader.join(5)

    assert not reader.is_alive()
    types = [e.event_type for e in seen]
    # The runner checkpoints on TOOL_CALL_END: without it the tool's file
    # changes are never recorded.
    assert CodingAgentEventType.TOOL_CALL_END in types
    assert CodingAgentEventType.TURN_END in types
    assert types[-1] == CodingAgentEventType.COMPLETE
    assert model.requests == 1  # stopped: no further turn
    assert backend.get_state() == "completed"


@pytest.mark.parametrize("name", NAMES)
def test_stop_during_the_final_reply_still_delivers_it(monkeypatch, name):
    holder = {}
    model = Model([["t0"], []], hooks={
        1: lambda: _stop_once_the_reader_is_idle(holder["backend"])})
    backend = _backend(monkeypatch, name, model)
    holder["backend"] = backend
    _run(backend)
    seen = []
    reader = _read_all(backend, seen)
    reader.join(5)

    assert not reader.is_alive()
    turn_ends = [e.data["turn_index"] for e in seen
                 if e.event_type == CodingAgentEventType.TURN_END]
    assert turn_ends == [0, 1]
    assert seen[-1].event_type == CodingAgentEventType.COMPLETE


@pytest.mark.parametrize("name", NAMES)
def test_stop_reports_completed_at_once_when_no_loop_runs(monkeypatch, name):
    model = Model([["t0"], []])
    backend = _backend(monkeypatch, name, model)
    _run(backend)
    assert _finished(backend)
    backend.pause()
    assert backend.get_state() == "paused"
    backend.stop()
    assert backend.get_state() == "completed"
    events = list(backend.get_events())  # returns: the loop has ended
    assert events[-1].event_type == CodingAgentEventType.COMPLETE
