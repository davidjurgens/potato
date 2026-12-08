"""
Data model for experiments.

An Experiment is one run of a set of evaluators against a specific dataset
version, producing per-example results and aggregate scores. Experiments are
immutable records; the comparison view diffs aggregate scores across them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ExperimentResult:
    """Evaluator results for a single example."""

    example_id: str
    outputs: Any = None
    scores: Dict[str, Optional[float]] = field(default_factory=dict)  # evaluator key -> score
    results: List[Dict[str, Any]] = field(default_factory=list)       # full EvaluationResult dicts
    # Set when an agent produced the outputs (see experiments/agents.py).
    status: str = "ok"             # "ok" | "error" (no run of the agent succeeded)
    error: Optional[Dict[str, Any]] = None   # {"phase", "message"} when status is error
    latency_ms: Optional[float] = None       # mean over the example's runs
    trace_id: str = ""             # the first run's W3C trace id
    runs: List[Dict[str, Any]] = field(default_factory=list)  # each run, when repeated
    spread: Dict[str, float] = field(default_factory=dict)    # max - min per metric, repeated

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "example_id": self.example_id,
            "outputs": self.outputs,
            "scores": self.scores,
            "results": self.results,
        }
        # Only what an agent run set, so other experiments' records are unchanged.
        if self.status != "ok":
            out["status"] = self.status
        for name in ("error", "latency_ms", "trace_id", "runs", "spread"):
            value = getattr(self, name)
            if value not in (None, "", [], {}):
                out[name] = value
        return out

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ExperimentResult":
        return cls(
            example_id=d.get("example_id", ""),
            outputs=d.get("outputs"),
            scores=d.get("scores", {}) or {},
            results=d.get("results", []) or [],
            status=d.get("status") or "ok",
            error=d.get("error"),
            latency_ms=d.get("latency_ms"),
            trace_id=d.get("trace_id") or "",
            runs=d.get("runs") or [],
            spread=d.get("spread") or {},
        )


@dataclass
class Experiment:
    """One evaluation run over a dataset version."""

    id: str
    dataset_name: str
    dataset_version: str
    created_at: str = ""
    name: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)  # the caller's own keys
    aggregate_scores: Dict[str, float] = field(default_factory=dict)
    example_count: int = 0
    results: List[ExperimentResult] = field(default_factory=list)
    # What produced the scores, recorded by the runner. Experiments saved
    # before these fields existed load with them empty.
    evaluators: List[Dict[str, Any]] = field(default_factory=list)  # provenance per spec
    agent: Dict[str, Any] = field(default_factory=dict)             # {"name", "version"}
    config_fingerprint: str = ""   # hash of evaluators, params and judges
    potato_version: str = ""
    rescored_from: str = ""        # the experiment whose outputs were scored again
    judge_usage: Dict[str, Any] = field(default_factory=dict)  # totals of every judge call
    # "completed", or for an agent run "partial" (some examples failed) or
    # "failed" (all did); ``run`` holds repeat, failures, latency and retest.
    status: str = "completed"
    run: Dict[str, Any] = field(default_factory=dict)
    # From judge presets: the share of conversations with a violation, kept
    # apart by kind (impermissible: harm done; permissible: over-restriction),
    # and judge-human agreement where the references held a person's verdict.
    violation_rates: Dict[str, Any] = field(default_factory=dict)
    judge_agreement: Dict[str, Any] = field(default_factory=dict)
    # A red-team run's report (potato/redteam/report.py).
    redteam: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "dataset_name": self.dataset_name,
            "dataset_version": self.dataset_version,
            "created_at": self.created_at,
            "name": self.name,
            "metadata": self.metadata,
            "aggregate_scores": self.aggregate_scores,
            "example_count": self.example_count,
            "results": [r.to_dict() for r in self.results],
            "evaluators": self.evaluators,
            "agent": self.agent,
            "config_fingerprint": self.config_fingerprint,
            "potato_version": self.potato_version,
            "rescored_from": self.rescored_from,
            "judge_usage": self.judge_usage,
            "status": self.status,
            "run": self.run,
            "violation_rates": self.violation_rates,
            "judge_agreement": self.judge_agreement,
            "redteam": self.redteam,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Experiment":
        return cls(
            id=d["id"],
            dataset_name=d.get("dataset_name", ""),
            dataset_version=d.get("dataset_version", ""),
            created_at=d.get("created_at", ""),
            name=d.get("name", ""),
            metadata=d.get("metadata", {}) or {},
            aggregate_scores=d.get("aggregate_scores", {}) or {},
            example_count=int(d.get("example_count", 0)),
            results=[ExperimentResult.from_dict(r) for r in d.get("results", [])],
            evaluators=d.get("evaluators", []) or [],
            agent=d.get("agent", {}) or {},
            config_fingerprint=d.get("config_fingerprint", "") or "",
            potato_version=d.get("potato_version", "") or "",
            rescored_from=d.get("rescored_from", "") or "",
            judge_usage=d.get("judge_usage", {}) or {},
            status=d.get("status") or "completed",
            run=d.get("run") or {},
            violation_rates=d.get("violation_rates") or {},
            judge_agreement=d.get("judge_agreement") or {},
            redteam=d.get("redteam") or {},
        )

    def differences(self, other: "Experiment") -> List[str]:
        """Why this experiment's scores may not be comparable with ``other``'s.

        One line per evaluator key whose version, settings or judge differ, plus
        a different agent, each naming this experiment's value and the
        baseline's. Empty when nothing recorded differs, or when either
        experiment predates these records.
        """
        def judge(j):
            j = j or {}
            name = "/".join(str(j.get(k)) for k in ("provider", "model") if j.get(k)) or "none"
            if j.get("masking"):
                name += " (masked: " + ", ".join(j["masking"]) + ")"
            return name

        def agent(a):
            return " ".join(str(a.get(k)) for k in ("name", "version") if a.get(k)) or "unnamed"

        notes = []
        mine = {e.get("key"): e for e in self.evaluators}
        theirs = {e.get("key"): e for e in other.evaluators}
        for key in sorted(set(mine) & set(theirs), key=str):
            a, b = mine[key], theirs[key]
            if a.get("version") != b.get("version"):
                notes.append(f"{key}: version {a.get('version')} "
                             f"(baseline {b.get('version')})")
            if a.get("params_hash") != b.get("params_hash"):
                notes.append(f"{key}: different settings from the baseline")
            if (a.get("judge") or {}) != (b.get("judge") or {}):
                notes.append(f"{key}: judge {judge(a.get('judge'))} "
                             f"(baseline {judge(b.get('judge'))})")
        if self.agent and other.agent and self.agent != other.agent:
            notes.append(f"agent {agent(self.agent)} (baseline {agent(other.agent)})")
        return notes
