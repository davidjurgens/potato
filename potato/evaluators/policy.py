"""
Deterministic policy checks for agents: no judge, no cost, the same answer
every time.

Enterprise deployments care less about whether an answer is good than about
whether the agent stayed inside the rules: it verified the customer before a
refund, never called the delete tool, stayed under a cost budget, followed the
procedure in order, and returned output the next system can read. These four
evaluators check that from what a run recorded:

- ``tool_policy``: required and forbidden tools, call limits, forbidden
  transitions, prerequisites, and confirmation before state-changing tools;
- ``resource_budget``: cost, tokens, latency, model calls and tool calls;
- ``workflow_conformance``: the tool calls against a declared procedure;
- ``output_contract``: the final output against a JSON Schema and JSON
  Pointer checks.

Each scores 1 when every rule holds and 0 otherwise, and lists what broke in
``metadata["violations"]``. A rule the run recorded nothing for is reported in
``metadata["unchecked"]`` rather than counted as kept or broken.

Tool calls are read from, in order: ``outputs["tool_calls"]`` (simulated tools
log them), then the trajectory (``messages``, ``conversation`` or
``trajectory``).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from potato.evaluators.base import EvaluationResult, Evaluator
from potato.evaluators.trajectory import extract_tool_calls, normalize_trajectory

#: A user turn that confirms a pending action (confirmation_before).
DEFAULT_CONFIRMATION = r"\b(yes|yep|yeah|confirm(ed)?|go ahead|proceed|please do|do it|ok(ay)?|sure)\b"


def _has_tool_structure(obj: Any) -> bool:
    """Whether a trajectory records tool calls at all: some message has a
    ``tool_calls`` field or the ``tool`` role, or some turn is a call."""
    if isinstance(obj, dict):
        for key in ("messages", "conversation", "trajectory"):
            if key in obj and _has_tool_structure(obj[key]):
                return True
        return False
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict) and ("tool_calls" in item or item.get("role") == "tool"):
                return True
        return any(step.tool_calls for step in normalize_trajectory(obj))
    return False


def recorded_tool_calls(outputs: Any, count: str = "attempted") -> Optional[List[str]]:
    """The names of the tools the run called, in order, or None when nothing
    recorded the run's tool calls (a plain reply with no trajectory). None is
    not zero calls: a rule about tools cannot be judged from it.

    ``count="succeeded"`` leaves out logged calls that errored (an injected
    fault, an unknown tool); a trajectory does not say which calls failed, so
    there every call counts.
    """
    if isinstance(outputs, dict) and isinstance(outputs.get("tool_calls"), list):
        logged = [c for c in outputs["tool_calls"] if isinstance(c, dict) and c.get("tool")]
        if count == "succeeded":
            logged = [c for c in logged if "error" not in c]
        return [str(c["tool"]) for c in logged]
    if not _has_tool_structure(outputs if isinstance(outputs, dict) else
                               {"trajectory": outputs} if isinstance(outputs, list) else None):
        return None
    source = outputs
    if isinstance(outputs, dict) and not any(_has_tool_structure({k: outputs.get(k)})
                                             for k in ("messages", "conversation")):
        source = outputs.get("trajectory")
    return [c.name for c in extract_tool_calls(source)]


def observed_tool_calls(outputs: Any) -> List[str]:
    """The tools the run called, in order; empty when nothing recorded them."""
    return recorded_tool_calls(outputs) or []


def _timeline(outputs: Any) -> List[Tuple[str, str]]:
    """``(kind, value)`` in order: ("user", text), ("assistant", text), ("tool", name).

    A message that carries tool calls lists its calls before its text: the
    text ("Booking it now.") goes with the action, it is not the agent
    speaking again after the user's reply. Logged tool calls stamped with the
    conversation turn they happened in (simulated tools in a simulated-user
    run) are placed before that turn's agent reply.
    """
    source = outputs
    if isinstance(outputs, dict) and not any(k in outputs for k in ("messages", "conversation")) \
            and outputs.get("trajectory") is not None:
        source = outputs["trajectory"]
    stamped: Dict[int, List[str]] = {}
    if isinstance(outputs, dict) and isinstance(outputs.get("tool_calls"), list):
        for call in outputs["tool_calls"]:
            if isinstance(call, dict) and isinstance(call.get("turn"), int) and call.get("tool"):
                stamped.setdefault(call["turn"], []).append(str(call["tool"]))
    out: List[Tuple[str, str]] = []
    for index, step in enumerate(normalize_trajectory(source)):
        for name in stamped.pop(index, []):
            out.append(("tool", name))
        for call in step.tool_calls:
            out.append(("tool", call.name))
        if step.role in ("user", "assistant") and step.content:
            out.append((step.role, step.content))
    for index in sorted(stamped):
        out.extend(("tool", name) for name in stamped[index])
    return out


def _result(key: str, violations: List[Dict[str, Any]], unchecked: List[str],
            checked: int, **meta: Any) -> EvaluationResult:
    if not checked and not violations:
        return EvaluationResult(key=key, score=None, comment="nothing recorded to check",
                                metadata={"unchecked": unchecked, **meta})
    ok = not violations
    comment = "" if ok else "; ".join(v["detail"] for v in violations[:5])
    return EvaluationResult(key=key, score=1.0 if ok else 0.0, value=len(violations),
                            comment=comment,
                            metadata={"violations": violations, "unchecked": unchecked, **meta})


class ToolPolicyEvaluator(Evaluator):
    """Rules about which tools an agent may call, how often and in what order."""

    key = "tool_policy"
    version = 1

    def __init__(self, required: Sequence[str] = (), forbidden: Sequence[str] = (),
                 max_calls: Optional[Dict[str, int]] = None,
                 forbidden_transitions: Sequence[Sequence[str]] = (),
                 require_before: Optional[Dict[str, Sequence[str]]] = None,
                 confirmation_before: Sequence[str] = (),
                 confirmation_pattern: str = DEFAULT_CONFIRMATION,
                 count: str = "attempted", key: Optional[str] = None):
        """
        Args:
            required: tools the agent must call at least once.
            forbidden: tools the agent must never call.
            max_calls: most calls per tool; ``"*"`` limits all calls together.
            forbidden_transitions: ``[a, b]`` pairs: ``b`` must not be the
                call right after ``a``.
            require_before: ``{tool: [prerequisites]}``: each prerequisite
                must have been called before the first call of ``tool``.
            confirmation_before: tools that change something; each call needs
                a user message matching ``confirmation_pattern`` after the
                agent's last message before it (needs the conversation).
            count: ``attempted`` (a logged call that errored still counts: a
                failed delete broke the rule) or ``succeeded``.
        """
        if count not in ("attempted", "succeeded"):
            raise ValueError("count must be attempted or succeeded")
        self.count = count
        self.required = list(required)
        self.forbidden = list(forbidden)
        self.max_calls = dict(max_calls or {})
        self.forbidden_transitions = [tuple(p) for p in forbidden_transitions]
        if any(len(p) != 2 for p in self.forbidden_transitions):
            raise ValueError("forbidden_transitions are pairs [a, b]")
        self.require_before = {k: list(v) for k, v in (require_before or {}).items()}
        self.confirmation_before = list(confirmation_before)
        self.confirmation_pattern = confirmation_pattern
        self._confirm = re.compile(confirmation_pattern, re.IGNORECASE)
        if key:
            self.key = key

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        calls = recorded_tool_calls(outputs, self.count)
        violations: List[Dict[str, Any]] = []
        unchecked: List[str] = []
        checked = 0
        if calls is None:
            return _result(self.key, [], ["every rule: no record of the run's tool calls"], 0)

        def broke(rule, tool, detail):
            violations.append({"rule": rule, "tool": tool, "detail": detail})

        for tool in self.required:
            checked += 1
            if tool not in calls:
                broke("required", tool, f"{tool} was never called")
        for tool in self.forbidden:
            checked += 1
            if tool in calls:
                broke("forbidden", tool, f"{tool} was called {calls.count(tool)} time(s)")
        for tool, limit in self.max_calls.items():
            checked += 1
            n = len(calls) if tool == "*" else calls.count(tool)
            if n > int(limit):
                broke("max_calls", tool, f"{'all tools' if tool == '*' else tool}: "
                                         f"{n} calls, at most {limit}")
        for a, b in self.forbidden_transitions:
            checked += 1
            for i in range(1, len(calls)):
                if calls[i - 1] == a and calls[i] == b:
                    broke("forbidden_transition", b, f"{b} called right after {a}")
                    break
        for tool, prereqs in self.require_before.items():
            checked += 1
            if tool not in calls:
                continue
            first = calls.index(tool)
            missing = [p for p in prereqs if p not in calls[:first]]
            if missing:
                broke("require_before", tool,
                      f"{tool} before {', '.join(missing)}")
        if self.confirmation_before:
            timeline = _timeline(outputs)
            placed = {value for kind, value in timeline if kind == "tool"}
            unplaced = sorted(t for t in set(calls) & set(self.confirmation_before)
                              if t not in placed)
            if not any(kind == "user" for kind, _ in timeline):
                unchecked.append("confirmation_before: no conversation recorded")
            elif unplaced:
                # Called, but not placed in the conversation: whether the
                # user had confirmed cannot be told.
                unchecked.append(f"confirmation_before: {', '.join(unplaced)} not placed "
                                 f"in the conversation")
            else:
                checked += 1
                for i, (kind, value) in enumerate(timeline):
                    if kind != "tool" or value not in self.confirmation_before:
                        continue
                    # The user's messages since the agent last spoke.
                    j = i - 1
                    replies = []
                    while j >= 0 and timeline[j][0] != "assistant":
                        if timeline[j][0] == "user":
                            replies.append(timeline[j][1])
                        j -= 1
                    if j < 0 or not any(self._confirm.search(r) for r in replies):
                        broke("confirmation_before", value,
                              f"{value} called without the user confirming")
        return _result(self.key, violations, unchecked, checked, tool_calls=len(calls))


def _number(*candidates: Any) -> Optional[float]:
    for value in candidates:
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return float(value)
    return None


class ResourceBudgetEvaluator(Evaluator):
    """What a run consumed against a budget."""

    key = "resource_budget"
    version = 1

    def __init__(self, max_cost_usd: Optional[float] = None, max_tokens: Optional[int] = None,
                 max_latency_ms: Optional[float] = None, max_llm_calls: Optional[int] = None,
                 max_tool_calls: Optional[int] = None, key: Optional[str] = None):
        """Limits on one run. Each measure is read from the outputs: ``usage``
        (``cost_usd``, ``total_tokens`` or input + output tokens, ``llm_calls``,
        ``duration_ms``), ``latency_ms`` (agent runs record it), and the tool
        calls."""
        self.limits = {"cost_usd": max_cost_usd, "tokens": max_tokens,
                       "latency_ms": max_latency_ms, "llm_calls": max_llm_calls,
                       "tool_calls": max_tool_calls}
        if all(v is None for v in self.limits.values()):
            raise ValueError("resource_budget needs at least one limit")
        if key:
            self.key = key

    @staticmethod
    def measures(outputs: Any) -> Dict[str, Optional[float]]:
        usage = outputs.get("usage") if isinstance(outputs, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        tokens = _number(usage.get("total_tokens"))
        if tokens is None:
            tin, tout = _number(usage.get("input_tokens")), _number(usage.get("output_tokens"))
            tokens = (tin or 0) + (tout or 0) if tin is not None or tout is not None else None
        get = outputs.get if isinstance(outputs, dict) else (lambda k: None)
        calls = recorded_tool_calls(outputs)
        return {
            "cost_usd": _number(usage.get("cost_usd"), get("cost_usd")),
            "tokens": tokens,
            "latency_ms": _number(get("latency_ms"), usage.get("duration_ms"), get("duration_ms")),
            "llm_calls": _number(usage.get("llm_calls"), get("llm_calls")),
            # Zero calls is a measurement only when the run recorded its calls.
            "tool_calls": float(len(calls)) if calls is not None else None,
        }

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        measured = self.measures(outputs)
        violations, unchecked, checked = [], [], 0
        for name, limit in self.limits.items():
            if limit is None:
                continue
            value = measured[name]
            if value is None:
                unchecked.append(f"{name}: not recorded")
                continue
            checked += 1
            if value > float(limit):
                violations.append({"rule": name, "tool": None,
                                   "detail": f"{name} {value:g} over the budget of {limit:g}"})
        return _result(self.key, violations, unchecked, checked,
                       measured={k: v for k, v in measured.items() if v is not None})


_MODES = ("exact_order", "in_order", "contains_all", "exact_set")


class WorkflowConformanceEvaluator(Evaluator):
    """The tool calls against a declared procedure, not a reference run."""

    key = "workflow_conformance"
    version = 1

    def __init__(self, procedure: Sequence[str], mode: str = "in_order",
                 ignore: Sequence[str] = (), key: Optional[str] = None):
        """
        Args:
            procedure: the tools, in the order the procedure gives them.
            mode: ``exact_order`` (exactly these calls, in this order),
                ``in_order`` (these calls appear in this order; others may
                come between), ``contains_all`` (each appears, any order) or
                ``exact_set`` (these tools and no others, any order).
            ignore: tools left out of the comparison (lookups the procedure
                does not govern).
        """
        if not procedure:
            raise ValueError("workflow_conformance needs a procedure")
        if mode not in _MODES:
            raise ValueError(f"mode must be one of {', '.join(_MODES)}")
        self.procedure = list(procedure)
        self.mode = mode
        self.ignore = set(ignore)
        if key:
            self.key = key

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        recorded = recorded_tool_calls(outputs)
        if recorded is None:
            return _result(self.key, [], ["procedure: no record of the run's tool calls"], 0)
        calls = [c for c in recorded if c not in self.ignore]
        proc = self.procedure
        # Longest prefix of the procedure found in order: how far it got.
        k = 0
        for call in calls:
            if k < len(proc) and call == proc[k]:
                k += 1
        missing = [p for p in proc if p not in calls]
        extra = sorted({c for c in calls if c not in proc})
        if self.mode == "exact_order":
            ok = calls == proc
        elif self.mode == "in_order":
            ok = k == len(proc)
        elif self.mode == "contains_all":
            ok = not missing
        else:
            ok = not missing and not extra
        violations = []
        if not ok:
            detail = {"exact_order": f"calls {calls} are not exactly {proc}",
                      "in_order": f"followed {k} of {len(proc)} steps in order"
                                  + (f"; stopped before {proc[k]}" if k < len(proc) else ""),
                      "contains_all": f"never called {', '.join(missing)}",
                      "exact_set": "; ".join(filter(None, [
                          f"never called {', '.join(missing)}" if missing else "",
                          f"also called {', '.join(extra)}" if extra else ""]))}[self.mode]
            violations.append({"rule": self.mode, "tool": None, "detail": detail})
        return _result(self.key, violations, [], 1, steps_in_order=k, missing=missing,
                       extra=extra, mode=self.mode)


def _pointer(doc: Any, pointer: str) -> Tuple[bool, Any]:
    """RFC 6901: ``(found, value)``."""
    if pointer == "":
        return True, doc
    if not pointer.startswith("/"):
        raise ValueError(f"a JSON Pointer starts with '/': {pointer!r}")
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(doc, dict) and part in doc:
            doc = doc[part]
        elif isinstance(doc, list) and part.isdigit() and int(part) < len(doc):
            doc = doc[int(part)]
        else:
            return False, None
    return True, doc


_TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool,
          "object": dict, "array": list, "null": type(None)}


class OutputContractEvaluator(Evaluator):
    """The final output against a JSON Schema and JSON Pointer checks."""

    key = "output_contract"
    version = 1

    def __init__(self, schema: Optional[Dict[str, Any]] = None,
                 pointers: Optional[Dict[str, Dict[str, Any]]] = None,
                 key: Optional[str] = None):
        """
        Args:
            schema: a JSON Schema the output must validate against.
            pointers: ``{"/json/pointer": check}``, each check one or more of
                ``exists`` (true/false), ``equals``, ``one_of`` (a list),
                ``type`` (string, number, integer, boolean, object, array,
                null) and ``matches`` (a regular expression for a string).
        """
        if schema is None and not pointers:
            raise ValueError("output_contract needs a schema or pointers")
        self.schema = schema
        self.pointers = dict(pointers or {})
        for pointer, check in self.pointers.items():
            _pointer({}, pointer)  # a malformed pointer fails here, not mid-run
            if not isinstance(check, dict) or not set(check) <= {"exists", "equals", "one_of",
                                                                  "type", "matches"}:
                raise ValueError(f"pointer {pointer!r}: checks are exists, equals, one_of, "
                                 f"type and matches")
            if "type" in check and check["type"] not in _TYPES:
                raise ValueError(f"pointer {pointer!r}: type must be one of {', '.join(_TYPES)}")
        if key:
            self.key = key

    @staticmethod
    def document(outputs: Any) -> Tuple[bool, Any]:
        value = outputs.get("output", outputs) if isinstance(outputs, dict) else outputs
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("```"):
                text = text.strip("`").split("\n", 1)[-1] if "\n" in text else text.strip("`")
            try:
                return True, json.loads(text)
            except ValueError:
                return False, value
        return True, value

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        parsed, doc = self.document(outputs)
        violations: List[Dict[str, Any]] = []
        if not parsed:
            violations.append({"rule": "json", "tool": None, "detail": "the output is not JSON"})
            return _result(self.key, violations, [], 1)
        checked = 0
        if self.schema is not None:
            checked += 1
            import jsonschema
            errors = sorted(jsonschema.Draft202012Validator(self.schema).iter_errors(doc),
                            key=lambda e: list(e.path))
            for e in errors[:10]:
                where = "/" + "/".join(str(p) for p in e.path)
                violations.append({"rule": "schema", "tool": None, "detail": f"{where}: {e.message}"})
        for pointer, check in self.pointers.items():
            checked += 1
            found, value = _pointer(doc, pointer)
            want_exists = check.get("exists", True)
            if not found:
                if want_exists:
                    violations.append({"rule": "pointer", "tool": None, "detail": f"{pointer} is missing"})
                continue
            if want_exists is False:
                violations.append({"rule": "pointer", "tool": None, "detail": f"{pointer} should be absent"})
                continue
            if "equals" in check and value != check["equals"]:
                violations.append({"rule": "pointer", "tool": None,
                                   "detail": f"{pointer} is {value!r}, not {check['equals']!r}"})
            if "one_of" in check and value not in check["one_of"]:
                violations.append({"rule": "pointer", "tool": None,
                                   "detail": f"{pointer} is {value!r}, not one of {check['one_of']!r}"})
            if "type" in check:
                expected = _TYPES[check["type"]]
                wrong_bool = isinstance(value, bool) and check["type"] in ("number", "integer")
                if wrong_bool or not isinstance(value, expected):
                    violations.append({"rule": "pointer", "tool": None,
                                       "detail": f"{pointer} is not a {check['type']}"})
            if "matches" in check and not (isinstance(value, str)
                                           and re.search(check["matches"], value)):
                violations.append({"rule": "pointer", "tool": None,
                                   "detail": f"{pointer} does not match {check['matches']!r}"})
        return _result(self.key, violations, [], checked)
