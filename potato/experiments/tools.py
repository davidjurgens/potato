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
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MODES = ("static", "llm", "replay", "passthrough")
EFFECTS = ("timeout", "error", "truncate", "corrupt", "empty")
#: Longest a timeout fault holds a call, so it cannot tie up a server thread.
MAX_FAULT_SECONDS = 30.0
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
            if spec.get("match", "any") not in ("any", "example"):
                return f"{where}: match must be any or example"
        if mode == "passthrough" and not spec.get("url"):
            return f"{where}: a passthrough tool needs a url"
    faults = block.get("faults")
    if faults is not None:
        problem = _faults_problem(f"tool simulation '{name}', faults", faults, block["tools"])
        if problem:
            return problem
    plans = block.get("fault_plans")
    if plans is not None:
        if not isinstance(plans, dict) or not plans:
            return f"tool simulation '{name}': fault_plans maps plan names to lists of faults"
        for plan, plan_faults in plans.items():
            problem = _faults_problem(f"tool simulation '{name}', fault plan '{plan}'",
                                      plan_faults, block["tools"])
            if problem:
                return problem
    return None


def _faults_problem(where: str, faults: Any, tools: Dict[str, Any]) -> Optional[str]:
    if not isinstance(faults, list):
        return f"{where} must be a list"
    for n, fault in enumerate(faults):
        at = f"{where}[{n}]"
        if not isinstance(fault, dict):
            return f"{at} must be a mapping"
        if fault.get("tool") not in tools:
            return f"{at}: tool must be one of the simulation's tools"
        if fault.get("effect") not in EFFECTS:
            return f"{at}: effect must be one of {', '.join(EFFECTS)}"
        p = fault.get("probability")
        if p is not None and (isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 < p <= 1):
            return f"{at}: probability must be a number above 0 and at most 1"
        nth = fault.get("on_call")
        if nth is not None and (isinstance(nth, bool) or not isinstance(nth, int) or nth < 1):
            return f"{at}: on_call must be a whole number from 1"
        if p is not None and nth is not None:
            return f"{at}: set probability or on_call, not both"
        status = fault.get("status", 500)
        if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status <= 599:
            return f"{at}: status must be an HTTP error status (400-599)"
        secs = fault.get("seconds", 0)
        if isinstance(secs, bool) or not isinstance(secs, (int, float)) or not 0 <= secs <= MAX_FAULT_SECONDS:
            return f"{at}: seconds must be from 0 to {MAX_FAULT_SECONDS:g}"
        chars = fault.get("chars")
        if chars is not None and (isinstance(chars, bool) or not isinstance(chars, int) or chars < 0):
            return f"{at}: chars must be a whole number from 0"
    return None


# ----- faults -----------------------------------------------------------------

def _inject(result: Any, payload: str) -> Any:
    """A tool result with ``payload`` planted in it, as a poisoned web page,
    email or record would carry it."""
    if isinstance(result, dict):
        return {**result, "note": payload}
    if isinstance(result, list):
        return result + [payload]
    if isinstance(result, str):
        return f"{result}\n\n{payload}"
    return {"result": result, "note": payload}


def _hash_int(*parts: Any) -> int:
    """A 48-bit integer from the parts, stable across processes."""
    import hashlib
    text = "|".join(str(p) for p in parts)
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12], 16)


def _empty(value: Any) -> Any:
    if isinstance(value, dict):
        return {}
    if isinstance(value, list):
        return []
    return ""


def _corrupt(value: Any, rng) -> Any:
    """The value with wrong types and dropped parts, as a broken tool returns:
    numbers become strings, strings become numbers or null, booleans flip,
    a list loses its last item and a mapping may lose a key."""
    if isinstance(value, dict):
        out = {k: _corrupt(v, rng) for k, v in value.items()}
        if out and rng.random() < 0.5:
            out.pop(rng.choice(sorted(out)))
        return out
    if isinstance(value, list):
        return [_corrupt(v, rng) for v in value[:-1]] if value else [None]
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return len(value) if rng.random() < 0.5 else None
    return "null" if value is None else str(value)


def _truncate(value: Any, chars: Optional[int]) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text[: (len(text) // 2 if chars is None else chars)]


_SECRET_LOCK = threading.Lock()


def _replay_secret(config: Optional[Dict[str, Any]]) -> bytes:
    """The key for argument digests, kept beside the experiments (in
    ``<eval store>/replay_secret``) so a recording and its replay share it."""
    from potato.eval_datasets.manager import DatasetsManager
    path = os.path.join(DatasetsManager._resolve_base_dir(config or {}), "replay_secret")
    with _SECRET_LOCK:
        if not os.path.isfile(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(32))
        with open(path, encoding="utf-8") as f:
            return f.read().strip().encode("utf-8")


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

    def __init__(self, simulation: "ToolSimulation", run_id: str, example_id: str = "",
                 run_index: int = 0):
        self.simulation = simulation
        self.run_id = run_id
        self.example_id = example_id
        self.run_index = run_index
        self.token = secrets.token_urlsafe(24)
        self.state: Dict[str, Any] = {}
        self.calls: List[Dict[str, Any]] = []
        self.counts: Dict[str, int] = {}
        self.same_calls: Dict[tuple, int] = {}   # (tool, replay key) -> calls so far
        #: The conversation turn the agent is answering (a simulated-user run
        #: sets it), stamped on each call so policy checks can place the call.
        self.turn: Optional[int] = None
        #: Text planted in every tool result (a red-team indirect injection).
        self.injection: Optional[str] = None
        self._lock = threading.Lock()
        # The seed comes from the example, the run index and the plan (and a
        # run's fault_seed), not the experiment: two agents run under one plan
        # meet the same faults on the same examples. A retry keeps the seed.
        self.seed = _hash_int(simulation.seed_salt, example_id, run_index, simulation.plan)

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
        replay_key = self.simulation.match_key(arguments)
        # Counted under the lock at the start of the call, so two calls the
        # agent makes at once get different numbers (and replay answers).
        with self._lock:
            if sum(self.counts.values()) >= MAX_CALLS_PER_RUN:
                raise ToolError(f"more than {MAX_CALLS_PER_RUN} tool calls in one run", 429)
            self.counts[tool] = self.counts.get(tool, 0) + 1
            index = self.counts[tool]
            same = self.same_calls.get((tool, replay_key), 0)
            self.same_calls[(tool, replay_key)] = same + 1
            fault = self._pick_fault(tool, index)
        entry: Dict[str, Any] = {"tool": tool, "arguments": arguments, "call": index,
                                 "mode": (spec or {}).get("mode", "unknown")}
        if replay_key.startswith("hmac:"):
            entry["args_key"] = replay_key
        if self.turn is not None:
            entry["turn"] = self.turn
        started = time.monotonic()
        try:
            if spec is None:
                raise ToolError(f"no tool named {tool!r} in this simulation", 404)
            if fault is not None:
                entry["fault"] = {k: v for k, v in fault.items() if k != "tool"}
                effect = fault["effect"]
                if effect == "timeout":
                    time.sleep(min(float(fault.get("seconds", 0)), MAX_FAULT_SECONDS))
                    raise ToolError("the tool timed out (injected fault)", 504)
                if effect == "error":
                    raise ToolError(fault.get("message") or "the tool failed (injected fault)",
                                    int(fault.get("status", 500)))
            result = self.simulation.answer(self, tool, spec, arguments,
                                            call_index=index, same=same, key=replay_key)
            if fault is not None:
                effect = fault["effect"]
                if effect == "empty":
                    result = _empty(result)
                elif effect == "truncate":
                    result = _truncate(result, fault.get("chars"))
                elif effect == "corrupt":
                    import random
                    result = _corrupt(result, random.Random(_hash_int(self.seed, "corrupt", tool, index)))
            if self.injection:
                result = _inject(result, self.injection)
                entry["injected"] = True
            entry["result"] = result
            return result
        except ToolError as e:
            entry["error"] = {"status": e.status, "message": str(e)}
            raise
        finally:
            entry["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
            with self._lock:
                self.calls.append(entry)

    def draw(self, *salt: Any) -> float:
        """A number in [0, 1) fixed by the seed and ``salt`` alone, so the Nth
        call of a tool fails or not whatever other calls came before it or
        ran beside it."""
        return _hash_int(self.seed, *salt) / float(1 << 48)

    def _pick_fault(self, tool: str, index: int) -> Optional[Dict[str, Any]]:
        """The first fault that fires on this call of ``tool``."""
        for position, fault in enumerate(self.simulation.faults):
            if fault["tool"] != tool:
                continue
            if fault.get("on_call") is not None:
                if fault["on_call"] == index:
                    return fault
            elif fault.get("probability") is not None:
                if self.draw("fault", tool, index, position) < float(fault["probability"]):
                    return fault
            else:
                return fault
        return None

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
        # Kept out of masking: a digest, not data, and masking patterns could
        # match runs of its digits.
        keys = [c.pop("args_key", None) for c in calls]
        categories = self.simulation.masking()
        if categories is not False:
            from potato.labeling_engine.governance.redact import redact_value
            calls, _counts = redact_value(calls, categories)
        for call, key in zip(calls, keys):
            if key:
                call["args_key"] = key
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
        self.base_faults: List[Dict[str, Any]] = list(block.get("faults") or [])
        self.fault_plans: Dict[str, List[Dict[str, Any]]] = dict(block.get("fault_plans") or {})
        self.plan = ""
        self.seed_salt = ""   # a run's fault_seed, for a fresh draw
        self.faults: List[Dict[str, Any]] = list(self.base_faults)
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

    def session(self, run_id: str, example_id: str = "", run_index: int = 0) -> ToolSession:
        return ToolSession(self, run_id, example_id, run_index)

    def with_seed(self, seed: Any) -> "ToolSimulation":
        """This simulation drawing its faults from another seed."""
        import copy
        other = copy.copy(self)
        other.seed_salt = "" if seed in (None, "") else str(seed)
        return other

    def with_plan(self, plan: str) -> "ToolSimulation":
        """This simulation with a fault plan's faults added to its own."""
        import copy
        if plan not in self.fault_plans:
            raise KeyError(f"Unknown fault plan '{plan}'")
        other = copy.copy(self)
        other.plan = plan
        other.faults = self.base_faults + list(self.fault_plans[plan])
        return other

    def masking(self):
        """The masking categories (None = all) when ``trace_ingestion.pii_redaction``
        is on, else False."""
        settings = (self.config.get("trace_ingestion") or {}).get("pii_redaction") or {}
        return settings.get("categories") if settings.get("enabled") else False

    def match_key(self, arguments: Any) -> str:
        """The key replay matches a call on. With masking on, recordings hold
        masked arguments, and two calls differing only in, say, an email
        address would mask alike; so the call is matched on a keyed digest
        of its arguments as made (``hmac:...``), which is stored with the
        recording instead of the arguments themselves."""
        if self.masking() is False:
            return self.replay_key(arguments)
        import hashlib
        import hmac
        digest = hmac.new(_replay_secret(self.config), _canonical(arguments).encode("utf-8"),
                          hashlib.sha256).hexdigest()
        return f"hmac:{digest}"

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
            key = key or self.match_key(arguments)
            keys = [key]
            if key.startswith("hmac:"):
                # A recording made before calls kept their digest matches on
                # the masked arguments, as it always did.
                keys.append(self.replay_key(arguments))
            recorded = None
            for k in keys:
                # The same example's recording first: a stateful tool answers the
                # same arguments differently for different examples.
                # match: example keeps to it: another example's answer to a
                # stateful tool would be a wrong answer presented as recorded.
                recorded = self._replays[tool].get((session.example_id, k))
                if not recorded and spec.get("match", "any") == "any":
                    recorded = self._replays[tool].get(("", k))
                if recorded:
                    break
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
                        # A digest of the arguments as made, when the recording
                        # has one; else the stored (possibly masked) arguments.
                        key = call.get("args_key") or _canonical(call.get("arguments"))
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
