"""
Counterfactual replay: the same sessions again, with one change.

A baseline agent experiment is run again on the same examples, with a
different agent (another configured agent, or a variant of the same one: a
different model or system prompt, declared as ``name@variant``). Everything
else is held to what the baseline saw:

- **Tools** answer with the baseline's recorded answers for the same example
  (replay, matched on the tool and its arguments). A call the baseline never
  made in that example gets an error, recorded with the run, rather than an
  answer recorded for another example. The answers are the recorded ones: masked
  when ``trace_ingestion.pii_redaction`` was on, and cut at the 64 KB a
  recording keeps; ``metadata.counterfactual`` says how many were.
- **The user**, in a multi-turn baseline, says what the baseline's user said,
  turn by turn (``user: "replay"``), and stops where it stopped; or a
  simulated user plays again (``user: "simulate"``), which keeps the persona
  but not the words.

When the run finishes, it is compared with the baseline example by example
(:mod:`potato.experiments.regression_gate`) and the report is stored with it
in ``metadata.counterfactual``, so the question "what did that one change
do?" has its answer next to the run.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

USER_MODES = ("replay", "simulate")


@dataclass
class _Recorded:
    name: str = "recorded"


class RecordedUser:
    """The baseline's user turns, said again in order.

    Looks the example up through the run being made (``current_run()``), so
    two examples that open alike keep their own scripts. When the script runs
    out the user is done.
    """

    def __init__(self, baseline):
        self.baseline_id = baseline.id
        self.scripts: Dict[str, List[str]] = {}
        longest = 1
        for result in baseline.results:
            runs = [r for r in (result.runs or []) if r.get("status") == "ok"][:1] \
                or [{"outputs": result.outputs}]
            outputs = runs[0].get("outputs")
            messages = outputs.get("messages") if isinstance(outputs, dict) else None
            if not isinstance(messages, list):
                continue
            users = [str(m.get("content", "")) for m in messages
                     if isinstance(m, dict) and m.get("role") == "user"]
            agent_turns = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "assistant")
            # The first user message is the example's own; the rest are the script.
            self.scripts[str(result.example_id)] = users[1:]
            longest = max(longest, agent_turns)
        self.max_turns = longest
        # What the run records as its simulated user's settings.
        self.spec = {"replay": baseline.id, "max_turns": longest}

    def usage(self) -> Dict[str, Any]:
        return {"calls": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0,
                "cost_usd": 0.0, "unpriced_calls": 0}

    def persona_for(self, inputs: Any):
        return _Recorded()

    def next_turn(self, persona, history: List[Dict[str, str]]) -> Optional[str]:
        from potato.experiments.agents import current_run
        run = current_run()
        script = self.scripts.get(str(run.example_id)) if run is not None else None
        said = sum(1 for m in history if m.get("role") == "user") - 1
        if not script or said >= len(script):
            return None
        return script[said]


def recording_limits(baseline) -> Dict[str, Any]:
    """How far the recorded tool answers differ from what the baseline's agent
    received: answers cut to the stored size, and whether masking was on."""
    cut = masked = 0
    for result in baseline.results:
        for run in (result.runs or [{"outputs": result.outputs}]):
            outputs = run.get("outputs")
            for call in (outputs.get("tool_calls") or [] if isinstance(outputs, dict) else []):
                if isinstance(call, dict):
                    cut += 1 if call.get("result_truncated") else 0
                    masked += 1 if re.search(r"\[(EMAIL|URL|IP|CARD|SSN|PHONE|HANDLE)\]",
                                             json.dumps(call.get("result"), default=str)) else 0
    return {"answers_cut": cut, "answers_with_masked_data": masked}


def recorded_tools(baseline) -> List[str]:
    """The tools the baseline's runs called."""
    tools: Dict[str, None] = {}
    for result in baseline.results:
        for run in (result.runs or [{"outputs": result.outputs}]):
            outputs = run.get("outputs")
            for call in (outputs.get("tool_calls") or [] if isinstance(outputs, dict) else []):
                if isinstance(call, dict) and call.get("tool"):
                    tools.setdefault(str(call["tool"]), None)
    return list(tools)


def replay_simulation(manager, baseline, agent_target):
    """Every tool the baseline called, answering with its recorded answers."""
    from potato.experiments.tools import ToolSimulation, tools_url_for
    tools = recorded_tools(baseline)
    if not tools:
        return None
    url = tools_url_for(manager.config)
    if getattr(agent_target, "kind", "python") != "python" and not url:
        raise ValueError("a remote agent reaches replayed tools over HTTP: set "
                         "datasets.tools_url (or the server's host and port)")
    block = {"tools": {t: {"mode": "replay", "experiment": baseline.id, "on_miss": "fail",
                           "match": "example"} for t in tools}}
    return ToolSimulation(f"replay:{baseline.id}", block, manager.config, tools_url=url,
                          experiments=manager.experiments)


def start(manager, baseline_id: str, agent: str, *, user: str = "replay",
          evaluators: Optional[List[Dict[str, Any]]] = None, name: str = "",
          alpha: float = 0.05, min_pairs: int = 20) -> Dict[str, Any]:
    """Start the counterfactual run in the background. Returns the job.

    Raises KeyError (an unknown experiment or agent) or ValueError.
    """
    from potato.experiments.agents import build_agent
    from potato.experiments.regression_gate import gate
    baseline = manager.experiments.get(baseline_id)
    if baseline is None:
        raise KeyError(f"Unknown experiment '{baseline_id}'")
    if not (baseline.agent or {}).get("name"):
        raise ValueError(f"Experiment '{baseline_id}' was not an agent run: there is no "
                         f"session to replay")
    if user not in USER_MODES:
        raise ValueError(f"user must be one of {', '.join(USER_MODES)}")
    if not 0 < float(alpha) < 1 or int(min_pairs) < 2:
        raise ValueError("alpha must be between 0 and 1 and min_pairs at least 2")
    target = build_agent(agent, manager.config)
    specs = evaluators or manager.recorded_evaluators(baseline)
    simulation = replay_simulation(manager, baseline, target)
    conversational = any(isinstance(r.outputs, dict) and r.outputs.get("simulated_user")
                         for r in baseline.results)
    simulated_user: Any = None
    if conversational:
        if user == "replay":
            simulated_user = RecordedUser(baseline)
        else:
            recorded = (baseline.run or {}).get("simulated_user")
            if not isinstance(recorded, dict) or "replay" in recorded:
                raise ValueError(f"Experiment '{baseline_id}' did not record a simulated "
                                 f"user's settings; use user: replay")
            simulated_user = {k: v for k, v in recorded.items() if k != "usage"}
    change = {"baseline": baseline.id, "baseline_agent": baseline.agent.get("name"),
              "agent": agent, "user": user if conversational else None,
              "tools_replayed": sorted(simulation.tools) if simulation else [],
              "recording": recording_limits(baseline)}

    def compare(exp) -> None:
        report = gate(exp, baseline, alpha=alpha, min_pairs=min_pairs)
        exp.metadata = {**(exp.metadata or {}), "counterfactual": {**change, "comparison": report}}
        manager.experiments.save(exp)

    return manager.start_agent_run(
        baseline.dataset_name, specs, agent,
        name=name or f"{baseline.name or baseline.id} with {agent}",
        as_of=baseline.dataset_version,
        repeat=int((baseline.run or {}).get("repeat") or 1),
        metadata={"counterfactual": change},
        simulated_user=simulated_user, simulated_tools=simulation or "",
        on_experiment=compare)
