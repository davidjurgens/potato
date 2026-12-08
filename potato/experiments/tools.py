"""
Simulated tools for agent experiments.

An agent under evaluation usually calls tools: a flight search, a database, a
payment API. Running it against the real ones is slow, costly, nondeterministic
and sometimes unsafe, and it cannot test how the agent copes with a tool that
fails. Potato can answer the agent's tool calls itself:

    datasets:
      tool_simulations:
        travel:
          tools:
            search_flights:
              mode: llm                        # the judge's model invents a plausible answer
              description: "Flights between two airports on a date"
              output_schema: {type: array, items: {type: object}}
            get_weather: {mode: static, response: {temp_c: 21, sky: clear}}
            book_flight: {mode: replay, experiment: exp-0004, on_miss: fail}
            currency:    {mode: passthrough, url: https://fx.internal/convert}

A run request names one (``simulated_tools: travel``). Each run of each example
gets its own *tool session*: a call log, a ``state`` dict shared by that run's
tools (``llm`` mode reads and updates it, so a booking made by one tool shows
up in another), and per-tool call counts. Nothing is shared between examples.

How the agent reaches the tools:

- a ``python`` agent calls ``current_run().tools.call(name, arguments)``;
- a remote agent receives ``X-Potato-Tools-Url`` and ``X-Potato-Tools-Token``
  with every request and POSTs ``{"arguments": {...}}`` to
  ``<url>/<tool>`` with ``Authorization: Bearer <token>``. The token belongs
  to one run of one example, is valid only while that run is going, reaches
  only the simulation's tools, and is never stored. The URL is
  ``datasets.tools_url`` or this server's own host and port.

Every call is logged and put on the run's outputs as ``tool_calls``
(``tool``, ``arguments``, ``mode``, ``result`` or ``error``), so evaluators and
annotators see what the agent was told.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MODES = ("static", "llm", "replay", "passthrough")
MAX_CALLS_PER_RUN = 500
#: Most characters of one call's arguments or result kept in the record.
MAX_STORED_CHARS = 65536


class ToolError(Exception):
    """A tool call that produced no result (the agent is told it failed)."""

    def __init__(self, message: str, status: int = 500):
        super().__init__(message)
        self.status = status


def simulations_config(config: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    block = ((config or {}).get("datasets") or {}).get("tool_simulations") or {}
    return block if isinstance(block, dict) else {}


def settings_problem(name: str, block: Any) -> Optional[str]:
    """Why one tool simulation is unusable, or None."""
    if not isinstance(block, dict) or not isinstance(block.get("tools"), dict) or not block["tools"]:
        return f"tool simulation '{name}' needs tools: a mapping of tool names to settings"
    for tool, spec in block["tools"].items():
        where = f"tool simulation '{name}', tool '{tool}'"
        if not isinstance(spec, dict):
            return f"{where} must be a mapping"
        mode = spec.get("mode")
        if mode not in MODES:
            return f"{where}: mode must be one of {', '.join(MODES)}"
        if mode == "static" and "response" not in spec and not isinstance(spec.get("responses"), list):
            return f"{where}: a static tool needs response (or a list of responses)"
        if mode == "replay":
            if not spec.get("experiment"):
                return f"{where}: a replay tool needs the experiment to replay"
            if spec.get("on_miss", "fail") not in ("fail", "passthrough"):
                return f"{where}: on_miss must be fail or passthrough"
            if spec.get("on_miss") == "passthrough" and not spec.get("url"):
                return f"{where}: on_miss: passthrough needs a url"
        if mode == "passthrough" and not spec.get("url"):
            return f"{where}: a passthrough tool needs a url"
    return None


def _canonical(arguments: Any) -> str:
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


# ----- sessions -------------------------------------------------------------

_SESSIONS: Dict[str, "ToolSession"] = {}
_SESSIONS_LOCK = threading.Lock()


def session_for_token(token: str) -> Optional["ToolSession"]:
    """The open tool session a remote agent's bearer token names, if any.

    Compared in constant time; the token is the only thing that says which
    example run a callback belongs to.
    """
    if not token:
        return None
    with _SESSIONS_LOCK:
        for known, session in _SESSIONS.items():
            if hmac.compare_digest(known.encode(), token.encode()):
                return session
    return None


def tools_url_for(config: Optional[Dict[str, Any]]) -> str:
    """Where remote agents send tool calls: ``datasets.tools_url``, else this
    server's own address from ``host`` and ``port``. Never the Host header of
    whatever request started the run, which the client chose. Empty when
    neither is known."""
    config = config or {}
    explicit = ((config.get("datasets") or {}).get("tools_url") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    port = config.get("port")
    if not port:
        return ""
    host = str(config.get("host") or "localhost")
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{port}/datasets/api/tools"


class ToolSession:
    """One example run's tools: its call log, shared state and call counts.

    Scoped to one run of one example (a retry gets a new one), so examples
    running at the same time neither share state nor see each other's
    calls, and the token stops working when the run ends.
    """

    def __init__(self, simulation: "ToolSimulation", run_id: str, example_id: str = ""):
        self.simulation = simulation
        self.run_id = run_id
        self.example_id = example_id
        self.token = secrets.token_urlsafe(24)
        self.state: Dict[str, Any] = {}
        self.calls: List[Dict[str, Any]] = []
        self.counts: Dict[str, int] = {}
        self.same_calls: Dict[tuple, int] = {}   # (tool, replay key) -> calls so far
        self._lock = threading.Lock()

    # Registered for the HTTP endpoint only while the run is going.
    def open(self) -> "ToolSession":
        with _SESSIONS_LOCK:
            _SESSIONS[self.token] = self
        return self

    def close(self) -> None:
        with _SESSIONS_LOCK:
            _SESSIONS.pop(self.token, None)

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()
        return False

    def headers(self) -> Dict[str, str]:
        out = {"X-Potato-Tools-Token": self.token}
        if self.simulation.tools_url:
            out["X-Potato-Tools-Url"] = self.simulation.tools_url
        return out

    def call(self, tool: str, arguments: Any = None) -> Any:
        """Answer one tool call. Raises ToolError if the tool fails."""
        arguments = {} if arguments is None else arguments
        spec = self.simulation.tools.get(tool)
        replay_key = self.simulation.replay_key(arguments)
        # Counted under the lock at the start of the call, so two calls the
        # agent makes at once get different numbers (and replay answers).
        with self._lock:
            if sum(self.counts.values()) >= MAX_CALLS_PER_RUN:
                raise ToolError(f"more than {MAX_CALLS_PER_RUN} tool calls in one run", 429)
            self.counts[tool] = self.counts.get(tool, 0) + 1
            index = self.counts[tool]
            same = self.same_calls.get((tool, replay_key), 0)
            self.same_calls[(tool, replay_key)] = same + 1
        entry: Dict[str, Any] = {"tool": tool, "arguments": arguments, "call": index,
                                 "mode": (spec or {}).get("mode", "unknown")}
        started = time.monotonic()
        try:
            if spec is None:
                raise ToolError(f"no tool named {tool!r} in this simulation", 404)
            result = self.simulation.answer(self, tool, spec, arguments,
                                            call_index=index, same=same, key=replay_key)
            entry["result"] = result
            return result
        except ToolError as e:
            entry["error"] = {"status": e.status, "message": str(e)}
            raise
        finally:
            entry["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
            with self._lock:
                self.calls.append(entry)

    def snapshot_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def set_state(self, state: Dict[str, Any]) -> None:
        with self._lock:
            self.state = dict(state)

    def logged_calls(self) -> List[Dict[str, Any]]:
        """The call log as stored: arguments and results (passthrough results
        are real data) masked when ``trace_ingestion.pii_redaction`` is on,
        the same pass ingested traces get."""
        with self._lock:
            calls = [dict(c) for c in self.calls]
        categories = self.simulation.masking()
        if categories is not False:
            from potato.labeling_engine.governance.redact import redact_value
            calls, _counts = redact_value(calls, categories)
        for call in calls:
            for field in ("arguments", "result"):
                if field in call:
                    text = json.dumps(call[field], ensure_ascii=False, default=str)
                    if len(text) > MAX_STORED_CHARS:
                        call[field] = text[:MAX_STORED_CHARS]
                        call[f"{field}_truncated"] = len(text)
        return calls


class ToolSimulation:
    """A configured set of simulated tools, shared by every run of an experiment."""

    def __init__(self, name: str, block: Dict[str, Any], config: Optional[Dict[str, Any]],
                 *, tools_url: str = "", llm: Any = None, experiments: Any = None):
        problem = settings_problem(name, block)
        if problem:
            raise ValueError(problem)
        self.name = name
        self.tools: Dict[str, Dict[str, Any]] = dict(block["tools"])
        self.config = config or {}
        self.tools_url = tools_url.rstrip("/") if tools_url else ""
        self._llm = llm
        self._client = None
        self._replays: Dict[str, Dict[str, List[Any]]] = {}
        self._usage = {"calls": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0,
                       "cost_usd": 0.0, "unpriced_calls": 0}
        self._lock = threading.Lock()
        for tool, spec in self.tools.items():
            if spec["mode"] == "replay":
                self._replays[tool] = self._load_replay(tool, spec, experiments)
        if any(spec["mode"] == "llm" for spec in self.tools.values()):
            from potato.evaluators.judge_calls import JudgeClient
            self._client = JudgeClient(self.config, llm, owner="SimulatedTool", use_cache=False)
            if self._client.endpoint is None:
                raise ValueError("an llm tool needs a model: configure ai_support "
                                 "(or judge_alignment.ai_support)")

    def session(self, run_id: str, example_id: str = "") -> ToolSession:
        return ToolSession(self, run_id, example_id)

    def masking(self):
        """The masking categories (None = all) when ``trace_ingestion.pii_redaction``
        is on, else False."""
        settings = (self.config.get("trace_ingestion") or {}).get("pii_redaction") or {}
        return settings.get("categories") if settings.get("enabled") else False

    def replay_key(self, arguments: Any) -> str:
        """The arguments as replay matches them. Recordings store masked
        arguments when masking is on, so live ones are masked the same way."""
        categories = self.masking()
        if categories is not False:
            from potato.labeling_engine.governance.redact import redact_value
            arguments, _counts = redact_value(arguments, categories)
        return _canonical(arguments)

    def usage(self) -> Dict[str, Any]:
        with self._lock:
            out = dict(self._usage)
        out["cost_usd"] = round(out["cost_usd"], 6)
        return out

    # ----- answering -----

    def answer(self, session: ToolSession, tool: str, spec: Dict[str, Any], arguments: Any,
               *, call_index: int = 1, same: int = 0, key: str = "") -> Any:
        mode = spec["mode"]
        if mode == "static":
            if "response" in spec:
                return spec["response"]
            responses = spec["responses"]
            return responses[(call_index - 1) % len(responses)]
        if mode == "replay":
            key = key or self.replay_key(arguments)
            # The same example's recording first: a stateful tool answers the
            # same arguments differently for different examples.
            recorded = (self._replays[tool].get((session.example_id, key))
                        or self._replays[tool].get(("", key)))
            if recorded:
                # The Nth identical call gets the Nth recorded answer (the last one after that).
                return recorded[min(same, len(recorded) - 1)]
            if spec.get("on_miss", "fail") == "passthrough":
                return self._passthrough(spec, arguments)
            raise ToolError(f"no recorded answer for {tool} with these arguments", 404)
        if mode == "passthrough":
            return self._passthrough(spec, arguments)
        return self._llm_answer(session, tool, spec, arguments)

    def _passthrough(self, spec, arguments):
        import requests
        try:
            resp = requests.post(spec["url"], json=arguments, headers=dict(spec.get("headers") or {}),
                                 timeout=float(spec.get("timeout_seconds", 30)),
                                 allow_redirects=False)
        except requests.RequestException as e:
            raise ToolError(f"the real tool could not be reached ({type(e).__name__})", 502)
        if 300 <= resp.status_code < 400:
            raise ToolError("the real tool redirected; redirects are not followed", 502)
        if resp.status_code >= 400:
            # 502, not the tool's own status: a 401 from the real tool must
            # not read as Potato refusing the agent's token.
            raise ToolError(f"the real tool answered HTTP {resp.status_code}", 502)
        try:
            return resp.json()
        except ValueError:
            return resp.text

    def _llm_answer(self, session, tool, spec, arguments):
        prompt = (
            f"You are simulating the tool `{tool}` for a test of an AI agent. "
            "Answer as the real tool would: realistic, specific and consistent with "
            "the shared state (what earlier tool calls established).\n\n"
            f"Tool description: {spec.get('description') or '(none)'}\n"
            f"Output schema: {json.dumps(spec.get('output_schema') or {})}\n"
            f"Shared state: {json.dumps(session.snapshot_state(), default=str)}\n"
            f"Arguments: {json.dumps(arguments, default=str)}\n\n"
            'Respond as JSON: {"result": <the tool\'s output>, '
            '"state": <the shared state after this call>}.'
        )
        reply, call = self._client.query(prompt, template=f"simulated_tool:{tool}")
        self._record(call)
        if reply is None:
            raise ToolError(f"the simulated tool could not answer ({call.error})", 503)
        try:
            data = json.loads(str(reply).strip().strip("`").removeprefix("json").strip()) \
                if not isinstance(reply, dict) else reply
        except ValueError:
            raise ToolError("the simulated tool's answer was not JSON", 502)
        if not isinstance(data, dict) or "result" not in data:
            raise ToolError("the simulated tool's answer had no result", 502)
        if isinstance(data.get("state"), dict):
            session.set_state(data["state"])
        return data["result"]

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

    # ----- replay -----

    def _load_replay(self, tool, spec, experiments) -> Dict[tuple, List[Any]]:
        """Recorded answers of ``tool`` in the named experiment, in call order,
        keyed ``(example_id, arguments)`` and ``("", arguments)`` for any example."""
        if experiments is None:
            raise ValueError(f"replaying {tool} needs the experiment store")
        source = experiments.get(spec["experiment"])
        if source is None:
            raise ValueError(f"replay source experiment '{spec['experiment']}' not found")
        answers: Dict[tuple, List[Any]] = {}
        for result in source.results:
            # The first successful run of a repeated example is its recording.
            runs = [r for r in result.runs if r.get("status") == "ok"][:1] if result.runs \
                else [{"outputs": result.outputs}]
            for run in runs:
                outputs = run.get("outputs")
                for call in (outputs.get("tool_calls") or [] if isinstance(outputs, dict) else []):
                    if call.get("tool") == tool and "result" in call:
                        key = _canonical(call.get("arguments"))
                        answers.setdefault((str(result.example_id), key), []).append(call["result"])
                        answers.setdefault(("", key), []).append(call["result"])
        return answers


def build_simulation(name: str, config: Optional[Dict[str, Any]], *, tools_url: str = "",
                     llm: Any = None, experiments: Any = None) -> ToolSimulation:
    """The named simulation from ``datasets.tool_simulations``. KeyError if unknown."""
    sims = simulations_config(config)
    if name not in sims:
        raise KeyError(f"Unknown tool simulation '{name}'. Configured: {sorted(sims) or 'none'}")
    return ToolSimulation(name, sims[name], config, tools_url=tools_url, llm=llm,
                          experiments=experiments)
