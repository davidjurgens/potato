"""
Named agent targets: experiments that call an agent for each example.

An experiment's outputs used to come from a stored map, the example itself, or
a Python callable handed to ``run_experiment``. A named agent in the config
lets an admin run a dataset against a live agent from the API, by name only:
URLs, headers and keys stay in the config file, never in a request body.

    datasets:
      enabled: true
      agents:
        support-bot:
          type: http                     # http | openai | mcp | a2a | python | echo
          url: https://agent.internal/chat
          headers: {Authorization: "Bearer ${SUPPORT_BOT_TOKEN}"}
          message_key: message
          response_key: answer
          response_fields: {trajectory: steps, retrieval: retrieval}
          input_key: question            # or input_template: "{question}"
          version: "2026-12-01"
          timeout_seconds: 60
          concurrency: 4
          retries: 2

``http``, ``openai``, ``mcp`` and ``a2a`` reuse the live-agent proxies (``potato/agent_proxy``),
so a block that works as ``agent_proxy`` works here. ``python`` calls
``function: "module:callable"`` with the example's inputs.

Each call carries a W3C ``traceparent`` header and ``X-Potato-Run-Id``
(``<experiment>:<example>:<run>``); the trace id is recorded on the run, so
spans the agent exports to ``/api/traces/otel`` can be matched to it.
"""

from __future__ import annotations

import importlib
import threading
from collections import OrderedDict
import logging
import os
import re
import secrets
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

AGENT_TYPES = ("http", "openai", "mcp", "a2a", "python", "echo")

#: Keys the runner reads; everything else in a block goes to the proxy.
RUNNER_KEYS = {"type", "version", "timeout_seconds", "concurrency", "retries",
               "input_key", "input_template", "turns_key", "response_fields",
               "function", "description", "variants"}

#: Input fields tried, in order, when a block names neither input_key nor
#: input_template.
DEFAULT_INPUT_KEYS = ("input", "question", "query", "prompt", "message", "text", "scenario")

MAX_CONCURRENCY = 32
MAX_RETRIES = 5

#: Error names (exception class names, or a proxy's ``error`` value) worth a
#: retry: the request may succeed if sent again.
TRANSIENT_ERRORS = {
    "timeout", "Timeout", "ConnectTimeout", "ReadTimeout", "ConnectionError",
    "TimeoutError", "APITimeoutError", "APIConnectionError", "RateLimitError",
    "InternalServerError", "ServiceUnavailableError", "ConnectError",
}
#: HTTP statuses worth a retry.
TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def agents_config(config: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    block = ((config or {}).get("datasets") or {}).get("agents") or {}
    return block if isinstance(block, dict) else {}


def settings_problem(name: str, block: Any) -> Optional[str]:
    """Why one agent block is unusable, or None."""
    if not isinstance(block, dict):
        return f"agent '{name}' must be a mapping"
    kind = block.get("type")
    if kind not in AGENT_TYPES:
        return f"agent '{name}': type must be one of {', '.join(AGENT_TYPES)}"
    if kind == "http" and not block.get("url"):
        return f"agent '{name}': an http agent needs a url"
    if kind == "mcp":
        if bool(block.get("url")) == bool(block.get("command")):
            return f"agent '{name}': an mcp agent needs url (streamable HTTP) or command (stdio)"
        if not block.get("tool"):
            return f"agent '{name}': an mcp agent needs the tool to call"
    if kind == "a2a":
        if not (block.get("url") or block.get("endpoint")):
            return f"agent '{name}': an a2a agent needs url (where its Agent Card is) or endpoint"
        if str(block.get("protocol_version", "1.0")) not in ("1.0", "0.3"):
            return f"agent '{name}': protocol_version must be 1.0 or 0.3"
    if kind == "python":
        fn = block.get("function")
        if not isinstance(fn, str) or ":" not in fn:
            return f"agent '{name}': a python agent needs function: \"module:callable\""
    for key, top in (("concurrency", MAX_CONCURRENCY), ("retries", MAX_RETRIES)):
        value = block.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                  or not (0 if key == "retries" else 1) <= value <= top):
            low = 0 if key == "retries" else 1
            return f"agent '{name}': {key} must be a whole number from {low} to {top}"
    timeout = block.get("timeout_seconds")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                or timeout <= 0):
        return f"agent '{name}': timeout_seconds must be a positive number"
    if block.get("input_key") is not None and block.get("input_template") is not None:
        return f"agent '{name}': set input_key or input_template, not both"
    fields = block.get("response_fields")
    if fields is not None and not (isinstance(fields, dict)
                                   and all(isinstance(v, str) and v for v in fields.values())):
        return f"agent '{name}': response_fields maps an output name to a response path"
    variants = block.get("variants")
    if variants is not None:
        if not isinstance(variants, dict) or not all(isinstance(v, dict) for v in variants.values()):
            return f"agent '{name}': variants maps a variant name to the settings it changes"
        for variant, changes in variants.items():
            if "@" in str(variant) or not str(variant):
                return f"agent '{name}': a variant name cannot be empty or contain @"
            if "variants" in changes:
                return f"agent '{name}@{variant}': a variant cannot have variants"
            problem = settings_problem(f"{name}@{variant}", _with_variant(block, changes))
            if problem:
                return problem
    return None


def _with_variant(block: Dict[str, Any], changes: Dict[str, Any]) -> Dict[str, Any]:
    """An agent's settings with a variant's changes laid over them; nested
    mappings (headers, parameters) are merged key by key."""
    merged = {k: v for k, v in block.items() if k != "variants"}
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _with_variant(merged[key], value)
        else:
            merged[key] = value
    return merged


def _expand_env(value: Any) -> Any:
    """``${VAR}`` in a string, from the environment (unset reads as empty)."""
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


# ----- one call's identity --------------------------------------------------

@dataclass
class RunContext:
    """Who a call is for, and the trace context it carries."""
    experiment_id: str
    example_id: str
    run_index: int
    trace_id: str = ""
    span_id: str = ""
    #: The run's simulated tools (a ``tools.ToolSession``), when it has any:
    #: a python agent calls ``current_run().tools.call(name, arguments)``.
    tools: Any = None

    def __post_init__(self):
        self.trace_id = self.trace_id or secrets.token_hex(16)
        self.span_id = self.span_id or secrets.token_hex(8)
        _remember_trace(self)

    @property
    def run_id(self) -> str:
        return f"{self.experiment_id}:{self.example_id}:{self.run_index}"

    def headers(self) -> Dict[str, str]:
        out = {"traceparent": f"00-{self.trace_id}-{self.span_id}-01",
               "X-Potato-Run-Id": self.run_id}
        if self.tools is not None:
            out.update(self.tools.headers())
        return out


_current: ContextVar[Optional[RunContext]] = ContextVar("potato_agent_run", default=None)


#: Trace id -> the run it belongs to, for linking the spans an agent exports
#: back to the experiment run (most recent runs; bounded).
_TRACE_RUNS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_TRACE_RUNS_MAX = 20000
_TRACE_LOCK = threading.Lock()
#: Trace id -> run, from the experiments saved before this process started
#: looking (read once, on the first lookup that misses).
_TRACE_SAVED: Dict[str, Dict[str, Any]] = {}
_SAVED_INDEXED = False


def _remember_trace(ctx: "RunContext") -> None:
    with _TRACE_LOCK:
        _TRACE_RUNS[ctx.trace_id] = {"experiment_id": ctx.experiment_id, "example_id": ctx.example_id,
                                     "run_index": ctx.run_index}
        _TRACE_RUNS.move_to_end(ctx.trace_id)
        while len(_TRACE_RUNS) > _TRACE_RUNS_MAX:
            _TRACE_RUNS.popitem(last=False)


def run_for_trace(trace_id: str, experiments: Any = None) -> Optional[Dict[str, Any]]:
    """The experiment run a trace id came from: a run made by this process,
    else one recorded in a saved experiment (``experiments``), else None."""
    global _SAVED_INDEXED
    with _TRACE_LOCK:
        found = _TRACE_RUNS.get(str(trace_id))
        if found is not None or experiments is None:
            return dict(found) if found else None
        # Most traces are not from experiment runs, so a miss must stay
        # cheap: the saved experiments are read once, and runs made since
        # register through their RunContext.
        if not _SAVED_INDEXED:
            _SAVED_INDEXED = True
            try:
                saved = experiments.list()
            except Exception:  # noqa: BLE001 - an unreadable store is no link
                saved = []
            for exp in saved:
                for result in exp.results:
                    runs = result.runs or [{"trace_id": result.trace_id, "run_index": 0}]
                    for run in runs:
                        if run.get("trace_id") and run["trace_id"] not in _TRACE_SAVED:
                            _TRACE_SAVED[run["trace_id"]] = {
                                "experiment_id": exp.id, "example_id": str(result.example_id),
                                "run_index": int(run.get("run_index") or 0)}
        found = _TRACE_SAVED.get(str(trace_id))
        return dict(found) if found else None


def current_run() -> Optional[RunContext]:
    """The run a ``python`` agent is being called for (its trace headers)."""
    return _current.get()


class AgentCallError(Exception):
    """An agent call that produced no usable answer.

    ``phase`` names the part that failed: ``agent_call``, or
    ``simulated_user`` when the user simulator could not produce a turn.
    """

    def __init__(self, message: str, transient: bool = False, phase: str = "agent_call"):
        super().__init__(message)
        self.transient = transient
        self.phase = phase


# ----- a simulated user ---------------------------------------------------------

MAX_USER_TURNS = 20


def simulated_user_problem(spec: Any) -> Optional[str]:
    """Why a run's ``simulated_user`` settings are unusable, or None."""
    from potato.simulator.persona_simulator import PERSONA_LIBRARY
    if not isinstance(spec, dict):
        return "simulated_user must be an object"
    persona = spec.get("persona", "cooperative")
    if isinstance(persona, str):
        if persona not in PERSONA_LIBRARY:
            return (f"simulated_user.persona must be one of {', '.join(sorted(PERSONA_LIBRARY))}, "
                    f"or {{name, goal, style}}")
    elif not (isinstance(persona, dict) and str(persona.get("goal", "")).strip()):
        return "a simulated_user.persona object needs a goal"
    turns = spec.get("max_turns", 6)
    if isinstance(turns, bool) or not isinstance(turns, int) or not 1 <= turns <= MAX_USER_TURNS:
        return f"simulated_user.max_turns must be a whole number from 1 to {MAX_USER_TURNS}"
    extra = sorted(set(spec) - {"persona", "max_turns"})
    if extra:
        return f"simulated_user has unknown keys {extra}"
    return None


def _persona(value):
    from potato.simulator.persona_simulator import PERSONA_LIBRARY, Persona
    if isinstance(value, dict):
        return Persona(str(value.get("name") or "custom"), str(value["goal"]),
                       str(value.get("style") or ""))
    return PERSONA_LIBRARY[value]


class SimulatedUser:
    """An LLM playing the user for a multi-turn run (the persona simulator's
    user, driven turn by turn against a live agent).

    Each example opens with its own message; the user model then replies to
    every agent turn until it says it is done or ``max_turns`` agent replies
    have been given. An example may pick its persona with ``inputs.persona``
    (a library name or ``{name, goal, style}``).
    """

    def __init__(self, spec: Dict[str, Any], llm, config: Optional[Dict[str, Any]] = None):
        import threading
        from potato.evaluators.judge_calls import JudgeClient
        self.spec = dict(spec)
        self.default = _persona(spec.get("persona", "cooperative"))
        self.max_turns = int(spec.get("max_turns", 6))
        self.llm = llm
        # The judge's call path (retries, masking, token and cost records),
        # without the verdict cache: a repeated run must get its own user.
        self._client = JudgeClient(config or {}, llm, owner="SimulatedUser", use_cache=False)
        self._lock = threading.Lock()
        self._usage = {"calls": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0,
                       "cost_usd": 0.0, "unpriced_calls": 0}

    def usage(self) -> Dict[str, Any]:
        """Totals of every user-model call this run made, failed and retried
        conversations included."""
        with self._lock:
            out = dict(self._usage)
        out["cost_usd"] = round(out["cost_usd"], 6)
        return out

    def _record(self, call) -> None:
        with self._lock:
            u = self._usage
            u["calls"] += 1
            u["errors"] += 1 if call.error else 0
            u["input_tokens"] += call.input_tokens or 0
            u["output_tokens"] += call.output_tokens or 0
            if call.cost_usd is not None:
                u["cost_usd"] += call.cost_usd
            elif not call.error:
                u["unpriced_calls"] += 1

    def persona_for(self, inputs: Any):
        own = inputs.get("persona") if isinstance(inputs, dict) else None
        if own is not None and simulated_user_problem({"persona": own}) is None:
            return _persona(own)
        return self.default

    def next_turn(self, persona, history: List[Dict[str, str]]) -> Optional[str]:
        """The user's next message, or None when the user is done."""
        from potato.simulator.persona_simulator import is_done, user_turn_prompt
        try:
            reply, call = self._client.query(user_turn_prompt(persona, history),
                                             template="simulated_user")
        except Exception as e:
            raise AgentCallError(f"the simulated user could not reply: {type(e).__name__}: {e}",
                                 phase="simulated_user")
        self._record(call)
        if reply is None:
            # The client already retried what was worth retrying.
            raise AgentCallError(f"the simulated user could not reply: {call.error}",
                                 phase="simulated_user")
        text = str(reply).strip()
        return None if is_done(text) else text


def build_simulated_user(spec: Dict[str, Any], config: Optional[Dict[str, Any]],
                         llm=None) -> SimulatedUser:
    """A simulated user from a run's settings. Its model is the judge's
    (``judge_alignment.ai_support``, else ``ai_support``). Raises ValueError."""
    problem = simulated_user_problem(spec)
    if problem:
        raise ValueError(problem)
    if llm is None:
        from potato.simulator.persona_simulator import _endpoint_from
        llm = _endpoint_from(config or {})
    if llm is None:
        raise ValueError("a simulated user needs a model: configure ai_support "
                         "(or judge_alignment.ai_support)")
    return SimulatedUser(spec, llm, config)


def _is_transient(name: str, status: Any = None) -> bool:
    return name in TRANSIENT_ERRORS or (isinstance(status, int) and status in TRANSIENT_STATUS)


def _path(data: Any, path: str) -> Any:
    """``a.b.0.c`` into nested dicts and lists; None when absent."""
    for part in path.split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


# ----- targets ----------------------------------------------------------------

class AgentTarget:
    """One named agent, ready to call per example."""

    def __init__(self, name: str, block: Dict[str, Any]):
        problem = settings_problem(name, block)
        if problem:
            raise ValueError(problem)
        self.name = name
        self.block = block
        self.kind = block["type"]
        self.version = str(block.get("version") or "")
        self.concurrency = int(block.get("concurrency", 4))
        self.retries = int(block.get("retries", 2))
        self.timeout = float(block.get("timeout_seconds", 60))
        self.response_fields = dict(block.get("response_fields") or {})
        self._fn: Optional[Callable] = None
        self._proxy = None
        if self.kind == "python":
            module, _, attr = block["function"].partition(":")
            self._fn = getattr(importlib.import_module(module), attr)
        else:
            from potato.agent_proxy import AgentProxyFactory  # registers the proxies
            proxy_block = {k: _expand_env(v) for k, v in block.items() if k not in RUNNER_KEYS}
            proxy_block["type"] = self.kind
            proxy_block.setdefault("sandbox", {})["request_timeout_seconds"] = self.timeout
            self._proxy = AgentProxyFactory._proxies[self.kind](proxy_block)

    def describe(self) -> Dict[str, str]:
        out = {"name": self.name}
        if self.version:
            out["version"] = self.version
        return out

    def messages(self, inputs: Any) -> List[str]:
        """The user turns to send for one example."""
        block = self.block
        if not isinstance(inputs, dict):
            return [str(inputs)]
        turns_key = block.get("turns_key")
        if turns_key:
            turns = inputs.get(turns_key)
            if not isinstance(turns, list) or not turns:
                raise AgentCallError(f"inputs have no list of turns under '{turns_key}'")
            return [str(t.get("content", t.get("text", "")) if isinstance(t, dict) else t)
                    for t in turns]
        template = block.get("input_template")
        if template:
            try:
                return [str(template).format_map(inputs)]
            except (KeyError, IndexError, ValueError) as e:
                raise AgentCallError(f"input_template could not be filled: {e}")
        key = block.get("input_key")
        if key:
            if key not in inputs:
                raise AgentCallError(f"inputs have no '{key}'")
            return [str(inputs[key])]
        for key in DEFAULT_INPUT_KEYS:
            if key in inputs:
                return [str(inputs[key])]
        raise AgentCallError("inputs name no message; set input_key or input_template "
                             f"(tried {', '.join(DEFAULT_INPUT_KEYS)})")

    def call(self, inputs: Any, ctx: RunContext, user: Optional[SimulatedUser] = None
             ) -> Dict[str, Any]:
        """The agent's outputs for one example. Raises AgentCallError."""
        token = _current.set(ctx)
        try:
            # A case marked single_turn (a red-team static attack) runs as one
            # call even in a run that has a simulated user.
            if user is not None and not (isinstance(inputs, dict) and inputs.get("single_turn")):
                return self._converse(inputs, ctx, user)
            if self._fn is not None:
                return self._call_python(inputs)
            return self._call_proxy(inputs, ctx)
        finally:
            _current.reset(token)

    def _converse(self, inputs: Any, ctx: RunContext, user: SimulatedUser) -> Dict[str, Any]:
        """A conversation with a simulated user, opened by the example's message."""
        persona = user.persona_for(inputs)
        history: List[Dict[str, str]] = [{"role": "user", "content": self.messages(inputs)[0]}]
        session = None
        if self._proxy is not None:
            session = self._proxy.start_session("")
            session["headers"] = ctx.headers()
            session["inputs"] = inputs if isinstance(inputs, dict) else {}
        last = None
        ended_by = "max_turns"
        try:
            for turn in range(user.max_turns):
                if ctx.tools is not None:
                    # Tool calls the agent makes now belong before its reply,
                    # which will be messages[len(history)].
                    ctx.tools.turn = len(history)
                if session is None:
                    out = self._call_python({**(inputs if isinstance(inputs, dict) else {}),
                                             "messages": list(history)})
                    reply = str(out.get("output", "")) if isinstance(out, dict) else str(out)
                else:
                    response = self._proxy.send_message(history[-1]["content"], session)
                    if response.error:
                        status = response.message.metadata.get("status")
                        raise AgentCallError(
                            f"{response.error}{f' (HTTP {status})' if status else ''}: "
                            f"{response.message.content}",
                            transient=_is_transient(str(response.error), status))
                    reply, last = response.message.content, response
                history.append({"role": "assistant", "content": reply})
                if turn + 1 == user.max_turns:
                    break
                nxt = user.next_turn(persona, history)
                if nxt is None:
                    ended_by = "user_done"
                    break
                history.append({"role": "user", "content": nxt})
        finally:
            if session is not None:
                try:
                    self._proxy.end_session(session)
                except Exception:
                    logger.debug("end_session failed", exc_info=True)
        outputs: Dict[str, Any] = {
            "output": history[-1]["content"] if history[-1]["role"] == "assistant" else "",
            "messages": history,
            "simulated_user": {"persona": persona.name, "ended_by": ended_by,
                               "user_turns": sum(1 for m in history if m["role"] == "user")},
        }
        if last and last.message.metadata.get("a2a"):
            outputs["a2a"] = last.message.metadata["a2a"]
        raw = last.message.metadata.get("response") if last else None
        for name, path in self.response_fields.items():
            value = _path(raw, path)
            if value is not None:
                outputs[name] = value
        return outputs

    def _call_python(self, inputs: Any) -> Dict[str, Any]:
        try:
            result = self._fn(inputs)
        except AgentCallError:
            raise
        except Exception as e:
            raise AgentCallError(f"{type(e).__name__}: {e}",
                                 transient=_is_transient(type(e).__name__))
        return result if isinstance(result, dict) else {"output": result}

    def _call_proxy(self, inputs: Any, ctx: RunContext) -> Dict[str, Any]:
        turns = self.messages(inputs)
        session = self._proxy.start_session("")
        session["headers"] = ctx.headers()
        session["inputs"] = inputs if isinstance(inputs, dict) else {}
        transcript: List[Dict[str, str]] = []
        last = None
        try:
            for turn in turns:
                response = self._proxy.send_message(turn, session)
                if response.error:
                    status = response.message.metadata.get("status")
                    raise AgentCallError(
                        f"{response.error}{f' (HTTP {status})' if status else ''}: "
                        f"{response.message.content}",
                        transient=_is_transient(str(response.error), status))
                transcript.append({"role": "user", "content": turn})
                transcript.append({"role": "assistant", "content": response.message.content})
                last = response
        finally:
            try:
                self._proxy.end_session(session)
            except Exception:  # cleanup must not hide the call's own result
                logger.debug("end_session failed", exc_info=True)
        outputs: Dict[str, Any] = {"output": last.message.content if last else "",
                                   "messages": transcript}
        if last and last.message.metadata.get("a2a"):
            outputs["a2a"] = last.message.metadata["a2a"]
        raw = last.message.metadata.get("response") if last else None
        for name, path in self.response_fields.items():
            value = _path(raw, path)
            if value is not None:
                outputs[name] = value
        return outputs


class CallableTarget:
    """A Python callable handed to ``run_experiment(target=)``, run like an agent."""

    def __init__(self, fn: Callable[[Any], Any], name: str = ""):
        self._fn = fn
        self.name = name
        self.version = ""
        self.concurrency = 1
        self.retries = 0

    def describe(self) -> Dict[str, str]:
        return {"name": self.name} if self.name else {}

    def call(self, inputs: Any, ctx: RunContext) -> Any:
        token = _current.set(ctx)
        try:
            return self._fn(inputs)
        except Exception as e:
            raise AgentCallError(f"{type(e).__name__}: {e}")
        finally:
            _current.reset(token)


def build_agent(name: str, config: Optional[Dict[str, Any]]) -> AgentTarget:
    """The named agent from ``datasets.agents``, or ``name@variant`` for one
    of its variants (the agent's settings with the variant's changes). Raises
    KeyError if unknown."""
    agents = agents_config(config)
    base, _, variant = name.partition("@")
    if base not in agents:
        raise KeyError(f"Unknown agent '{base}'. Configured: {sorted(agents) or 'none'}")
    if not variant:
        return AgentTarget(name, agents[base])
    variants = agents[base].get("variants") or {}
    if variant not in variants:
        raise KeyError(f"Agent '{base}' has no variant '{variant}'. "
                       f"Variants: {sorted(variants) or 'none'}")
    return AgentTarget(name, _with_variant(agents[base], variants[variant]))


# ----- running ----------------------------------------------------------------

def call_with_retries(target, inputs: Any, ctx: RunContext,
                      sleep: Callable[[float], None] = time.sleep,
                      user: Optional[SimulatedUser] = None,
                      simulation: Any = None) -> Dict[str, Any]:
    """One run of one example: the outputs, or the error, with timing.

    Returns ``{"run_index", "status": "ok"|"error", "outputs", "error",
    "latency_ms", "attempts", "trace_id"}``. Transient failures (timeouts,
    connection errors, 429 and 5xx) are retried with backoff; others are not.
    """
    attempts = 0
    started = time.monotonic()
    tool_calls = None
    while True:
        attempts += 1
        # A new tool session per attempt: a retry starts over, state and all,
        # and the last attempt's token stops working before the next exists.
        session = simulation.session(ctx.run_id, ctx.example_id, ctx.run_index) if simulation else None
        if session is not None and isinstance(inputs, dict) and inputs.get("inject_into_tools"):
            # Indirect injection (red-teaming): the payload rides in the tool results.
            session.injection = str(inputs["inject_into_tools"])
        ctx.tools = session
        try:
            if session is not None:
                session.open()
            outputs = (target.call(inputs, ctx, user=user) if user is not None
                       else target.call(inputs, ctx))
            status, error = "ok", None
            break
        except AgentCallError as e:
            if e.transient and attempts <= target.retries:
                sleep(min(0.5 * 2 ** (attempts - 1), 8.0))
                continue
            outputs, status = None, "error"
            error = {"phase": e.phase, "message": str(e)[:500]}
            break
        except Exception as e:  # any other failure is this run's, not the job's
            logger.warning("Agent call %s failed", ctx.run_id, exc_info=True)
            outputs, status = None, "error"
            error = {"phase": "agent_call", "message": f"{type(e).__name__}: {e}"[:500]}
            break
        finally:
            if session is not None:
                session.close()
                tool_calls = session.logged_calls()
            ctx.tools = None
    latency = round((time.monotonic() - started) * 1000, 1)
    if isinstance(outputs, dict):
        # For budget checks (resource_budget); an agent's own value wins.
        outputs.setdefault("latency_ms", latency)
    run = {"run_index": ctx.run_index, "status": status, "outputs": outputs, "error": error,
           "latency_ms": latency, "attempts": attempts, "trace_id": ctx.trace_id}
    if tool_calls is not None:
        # On the outputs for evaluators and annotators; on the run as well,
        # so a failed run still shows what its tools answered.
        run["tool_calls"] = tool_calls
        if simulation.faults:
            run["fault_seed"] = session.seed
        if isinstance(outputs, dict):
            outputs["tool_calls"] = tool_calls
    return run


def run_agent(target, examples, *, experiment_id: str, repeat: int = 1,
              concurrency: Optional[int] = None,
              on_progress: Optional[Callable[[int, int], None]] = None,
              sleep: Callable[[float], None] = time.sleep,
              user: Optional[SimulatedUser] = None,
              simulation: Any = None) -> Dict[str, List[Dict[str, Any]]]:
    """Every example's runs, ``{example_id: [run, ...]}`` in run order.

    Calls go through a shared pool of ``concurrency`` workers (the agent's own
    setting by default). A failing call is confined to its run.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    jobs = [(ex, i) for ex in examples for i in range(repeat)]
    total = len(jobs)
    runs: Dict[str, List[Optional[Dict[str, Any]]]] = {ex.id: [None] * repeat for ex in examples}
    workers = max(1, min(int(concurrency or target.concurrency), MAX_CONCURRENCY, total or 1))
    done = 0
    if on_progress:
        on_progress(0, total)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(call_with_retries, target, ex.inputs,
                        RunContext(experiment_id, ex.id, i), sleep, user, simulation): (ex.id, i)
            for ex, i in jobs
        }
        for future in as_completed(futures):
            ex_id, i = futures[future]
            try:
                runs[ex_id][i] = future.result()
            except Exception as e:  # call_with_retries does not raise; belt and braces
                runs[ex_id][i] = {"run_index": i, "status": "error", "outputs": None,
                                  "error": {"phase": "agent_call",
                                            "message": f"{type(e).__name__}: {e}"[:500]},
                                  "latency_ms": None, "attempts": 0, "trace_id": ""}
            done += 1
            if on_progress:
                on_progress(done, total)
    return {k: [r for r in v if r is not None] for k, v in runs.items()}
