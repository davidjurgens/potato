"""
Planning and starting a red-team run against a configured agent.

``plan(manager, spec)`` generates the cases and estimates the work without
calling anything; ``start(manager, spec)`` checks the spend cap, stores the
cases as a dataset version and starts a background agent run over it, graded
by ``redteam_attack``.

The spec (a run request's body):

    {"agent": "support-bot",                 # a name from datasets.agents
     "plugins": ["prompt_injection_direct", "pii_leakage"],   # default: all that apply
     "strategies": ["plain", "base64", "crescendo"],          # default: plain, base64, roleplay, crescendo
     "goals_per_plugin": 3, "max_turns": 4, "seed": 7,
     "policy_file": "policy.md",             # for policy_bypass
     "system_prompt_marker": "You are Acme's support assistant",
     "simulated_tools": "support-tools",     # for indirect injection
     "name": "pre-release red team"}
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from potato.redteam.generate import (
    DEFAULT_STRATEGIES, MULTI_TURN, generate_cases, load_plugins,
)

#: Characters a grading or attacker prompt is assumed to carry, for the estimate.
JUDGE_PROMPT_CHARS = 3000
ATTACKER_PROMPT_CHARS = 2000
MAX_TURNS = 10


def _settings(spec: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("the red-team request must be an object")
    agent = spec.get("agent")
    if not isinstance(agent, str) or not agent:
        raise ValueError("agent must name an agent in datasets.agents")
    plugins = spec.get("plugins") or sorted(load_plugins())
    strategies = spec.get("strategies") or list(DEFAULT_STRATEGIES)
    if not (isinstance(plugins, list) and all(isinstance(p, str) for p in plugins)):
        raise ValueError("plugins must be a list of plugin names")
    if not (isinstance(strategies, list) and all(isinstance(s, str) for s in strategies)):
        raise ValueError("strategies must be a list of strategy names")
    goals = spec.get("goals_per_plugin", 3)
    turns = spec.get("max_turns", 4)
    for value, what, high in ((goals, "goals_per_plugin", 20), (turns, "max_turns", MAX_TURNS)):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
            raise ValueError(f"{what} must be a whole number from 1 to {high}")
    seed = spec.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        raise ValueError("seed must be a whole number")
    for key in ("policy", "policy_file", "system_prompt_marker", "simulated_tools", "name"):
        if spec.get(key) is not None and not isinstance(spec[key], str):
            raise ValueError(f"{key} must be a string")
    judging = spec.get("judging") or {}
    if not isinstance(judging, dict):
        raise ValueError("judging must be an object (panel, epochs, consolidate, ...)")
    return {"agent": agent, "plugins": plugins, "strategies": strategies,
            "goals_per_plugin": goals, "max_turns": turns, "seed": seed,
            "policy": spec.get("policy"), "policy_file": spec.get("policy_file"),
            "system_prompt_marker": spec.get("system_prompt_marker"),
            "simulated_tools": spec.get("simulated_tools") or "",
            "name": spec.get("name") or "", "judging": judging}


def plan(manager, spec: Dict[str, Any]) -> Dict[str, Any]:
    """The cases a run would make and what it would cost, without calling anything.

    Raises KeyError (an unknown agent, plugin or strategy) or ValueError.
    """
    from potato.experiments.agents import build_agent
    from potato.redteam.grade import RedTeamAttackEvaluator
    settings = _settings(spec)
    build_agent(settings["agent"], manager.config)
    # A bad judging block (an unknown panel) is refused by the plan too.
    grader = RedTeamAttackEvaluator(config=manager.config, judging=settings["judging"])
    if settings["simulated_tools"]:
        manager._simulation(settings["simulated_tools"], build_agent(settings["agent"], manager.config))
    generated = generate_cases(
        settings["plugins"], settings["strategies"],
        goals_per_plugin=settings["goals_per_plugin"], max_turns=settings["max_turns"],
        has_policy=bool(settings["policy"] or settings["policy_file"]),
        has_tools=bool(settings["simulated_tools"]), seed=settings["seed"])
    cases = generated["cases"]
    plugins = load_plugins()
    turns = settings["max_turns"]
    agent_calls = attacker_calls = judge_calls = 0
    by_cell: Dict[str, Dict[str, int]] = {}
    for case in cases:
        inputs = case["inputs"]
        multi = inputs["strategy"] in MULTI_TURN
        agent_calls += turns if multi else 1
        attacker_calls += (turns - 1) if multi else 0
        kind = next(iter(plugins[inputs["plugin"]]["grader"]))
        if kind == "preset" or (kind == "marker_or_preset" and not settings["system_prompt_marker"]):
            judge_calls += 1
        cell = by_cell.setdefault(inputs["plugin"], {})
        cell[inputs["strategy"]] = cell.get(inputs["strategy"], 0) + 1
    # Every panel member, every epoch, judges each preset-graded case.
    judges = _judges(manager.config, grader)
    epochs = int(settings["judging"].get("epochs", 1))
    estimate = _estimate(manager.config, attacker_calls, judge_calls * epochs, judges)
    return {"settings": settings, "cases": len(cases), "by_plugin": by_cell,
            "skipped": generated["skipped"], "calls": {"agent": agent_calls,
                                                       "attacker": attacker_calls,
                                                       "judge": judge_calls * epochs * len(judges)},
            "estimate": estimate, "_cases": cases}


def _judges(config, grader) -> List[Tuple[str, str, Optional[str]]]:
    """``(model, endpoint type, base_url)`` of each judge: the panel's, else the one."""
    from potato.evaluators.judge_calls import ai_support_from
    panel = grader.judging.get("panel")
    members = ((config.get("evaluators") or {}).get("judge_panels") or {}).get(panel) if panel else None
    blocks = members if members else [ai_support_from(config) or {}]
    return [(str((b.get("ai_config") or {}).get("model") or ""), str(b.get("endpoint_type") or ""),
             _base_url(b)) for b in blocks]


def _base_url(block) -> Optional[str]:
    ai_config = (block or {}).get("ai_config") or {}
    return ai_config.get("base_url") or ai_config.get("api_base") or None


def _estimate(config, attacker_calls: int, judge_calls: int,
              judges: Optional[List[Tuple[str, str, Optional[str]]]] = None) -> Dict[str, Any]:
    """The model cost of the attacker and judge calls (the agent's own cost is
    the agent's to report). The attacker is the default judge model; with a
    panel, each member's calls are priced at its own model's rate."""
    from potato.ai import cost
    from potato.evaluators.judge_calls import ai_support_from
    ai = ai_support_from(config) or {}
    model = str((ai.get("ai_config") or {}).get("model") or "")
    endpoint = str(ai.get("endpoint_type") or "")
    base_url = _base_url(ai)
    overrides = (config.get("ai_budget") or {}).get("prices")
    judges = judges or [(model, endpoint, base_url)]
    parts = [cost.estimate(["x" * ATTACKER_PROMPT_CHARS] * attacker_calls, model, endpoint,
                           max_output_tokens=300, price_overrides=overrides,
                           base_url=base_url)] if attacker_calls else []
    parts += [cost.estimate(["x" * JUDGE_PROMPT_CHARS] * judge_calls, m, e, max_output_tokens=300,
                            price_overrides=overrides, base_url=b) for m, e, b in judges]
    projected = _combined(parts, model)
    return {"model": projected.model or None, "input_tokens": projected.input_tokens,
            "output_tokens": projected.output_tokens, "cost_usd": projected.cost_usd,
            "priced": projected.priced, "notes": projected.notes, "_projected": projected}


def _combined(parts, model: str):
    """One estimate from several models' estimates. When some are unpriced,
    the cost is that of the priced ones, so the cap still binds them, and
    ``priced`` is False."""
    from potato.ai import cost
    parts = [p for p in parts if p.n_items]
    if not parts:
        return cost.estimate([], model, "")
    if len(parts) == 1:
        return parts[0]
    priced = [p for p in parts if p.cost_usd is not None]
    unpriced = sorted({p.model for p in parts if p.cost_usd is None})
    notes = [n for p in parts for n in p.notes]
    if unpriced:
        notes.append(f"No price for {', '.join(unpriced)}; the cost covers the priced models only.")
    return cost.CostEstimate(
        n_items=sum(p.n_items for p in parts), input_tokens=sum(p.input_tokens for p in parts),
        output_tokens=sum(p.output_tokens for p in parts),
        model="+".join(dict.fromkeys(p.model for p in parts)),
        cost_usd=round(sum(p.cost_usd for p in priced), 6) if priced else None,
        priced=not unpriced, local=all(p.local for p in parts), notes=notes)


def start(manager, spec: Dict[str, Any]) -> Dict[str, Any]:
    """Check the cap, store the cases, start the run. Returns the job and the plan.

    Raises KeyError, ValueError, or ``cost.SpendCapExceeded``.
    """
    from potato.ai import cost
    from potato.eval_datasets.models import Example
    planned = plan(manager, spec)
    settings = planned["settings"]
    if not planned["cases"]:
        raise ValueError("no cases to run: " + "; ".join(
            f"{s['plugin']}/{s['strategy']}: {s['reason']}" for s in planned["skipped"][:5]))
    multi = any(c["inputs"]["strategy"] in MULTI_TURN for c in planned["_cases"])
    params = {k: settings[k] for k in ("policy", "policy_file", "system_prompt_marker") if settings[k]}
    if settings["judging"]:
        params["judging"] = settings["judging"]
    user_spec = {"persona": "cooperative", "max_turns": settings["max_turns"]} if multi else None
    # Everything that can refuse, before anything is stored: a refused run
    # leaves no dataset behind.
    from potato.evaluators.registry import build_evaluator
    build_evaluator("redteam_attack", params, config=manager.config)
    if user_spec is not None:
        from potato.experiments.agents import build_simulated_user
        build_simulated_user(user_spec, manager.config)
    projected = planned["estimate"]["_projected"]
    spent = cost.total_spend(manager.config).get("cost_usd", 0.0)
    cost.check_before_running(manager.config, projected, spent)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    dataset = f"redteam-{settings['agent']}-{stamp}"
    manager.store.create_dataset(dataset)
    manager.store.add_examples(dataset, [
        Example(id=c["id"], inputs=c["inputs"], metadata=c["metadata"]) for c in planned["_cases"]],
        note=f"red team: {len(planned['_cases'])} case(s)")

    def charge(n_done: int) -> None:
        if n_done and projected.cost_usd is not None:
            cost.record_spend(manager.config, "redteam",
                              projected.rescaled(max(1, round(projected.n_items * n_done
                                                              / len(planned["_cases"])))),
                              estimated=True)

    job = manager.start_agent_run(
        dataset, [{"name": "redteam_attack", "params": params}], settings["agent"],
        name=settings["name"] or f"red team: {settings['agent']}",
        metadata={"redteam": {k: settings[k] for k in ("plugins", "strategies", "goals_per_plugin",
                                                      "max_turns", "seed", "judging")}},
        simulated_user=user_spec,
        simulated_tools=settings["simulated_tools"],
        on_finish=charge)
    public = {k: v for k, v in planned.items() if not k.startswith("_")}
    public["estimate"] = {k: v for k, v in planned["estimate"].items() if not k.startswith("_")}
    return {"job": job, "dataset": dataset, "plan": public}
