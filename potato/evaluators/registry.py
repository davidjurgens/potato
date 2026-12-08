"""
Evaluator registry -- name -> factory mapping so evaluators can be configured
declaratively (in YAML for the experiment runner / automation engine) rather
than constructed in code.

    from potato.evaluators.registry import build_evaluator
    ev = build_evaluator("trajectory_match", {"mode": "unordered"})
    result = ev.evaluate(outputs=..., reference_outputs=...)
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from potato.evaluators.base import Evaluator
from potato.evaluators.trajectory_match import TrajectoryMatchEvaluator
from potato.evaluators.tool_use import ToolUseEvaluator, ToolCallAccuracyEvaluator
from potato.evaluators.llm_judge import LLMTrajectoryJudge
from potato.evaluators.heuristic import (
    ExactMatch,
    Contains,
    RegexMatch,
    EditDistance,
    JSONValid,
    JSONSchemaMatch,
    EmbeddingDistance,
)
from potato.evaluators.rubric_dag import RubricDagEvaluator
from potato.evaluators.rag_triad import (
    ContextRelevanceEvaluator, GroundednessEvaluator, AnswerRelevanceEvaluator,
    ContextualPrecisionEvaluator, ContextualRecallEvaluator,
)
from potato.evaluators.agent_as_judge import AgentAsJudgeEvaluator
from potato.evaluators.goal import GoalSuccessEvaluator
from potato.evaluators.judge_presets import JudgePresetEvaluator, preset_evaluators
from potato.redteam.grade import RedTeamAttackEvaluator
from potato.evaluators.policy import (
    OutputContractEvaluator, ResourceBudgetEvaluator, ToolPolicyEvaluator,
    WorkflowConformanceEvaluator,
)
from potato.evaluators.retrieval import (
    MRREvaluator, NDCGEvaluator, SetPrecisionEvaluator, SetRecallEvaluator,
)

# name -> (factory, one-line description)
_REGISTRY: Dict[str, tuple] = {
    "trajectory_match": (TrajectoryMatchEvaluator, "Deterministic tool-call sequence match"),
    "tool_use": (ToolUseEvaluator, "A specific expected tool was invoked"),
    "tool_call_accuracy": (ToolCallAccuracyEvaluator, "Fraction of reference tool calls reproduced"),
    "llm_trajectory_judge": (LLMTrajectoryJudge, "Reference-free LLM judge of trajectory quality"),
    "rubric_dag": (RubricDagEvaluator, "Decision-tree rubric the judge traverses to a fixed leaf score"),
    "context_relevance": (ContextRelevanceEvaluator, "RAG: is retrieved context relevant to the question"),
    "groundedness": (GroundednessEvaluator, "RAG: answer faithfulness via claim decomposition"),
    "answer_relevance": (AnswerRelevanceEvaluator, "RAG: does the answer address the question"),
    "agent_as_judge": (AgentAsJudgeEvaluator, "Per-requirement trajectory judging with evidence (HITL spot-check)"),
    "tool_policy": (ToolPolicyEvaluator, "Policy: required, forbidden and limited tools, forbidden transitions, prerequisites, confirmation before actions"),
    "resource_budget": (ResourceBudgetEvaluator, "Policy: cost, tokens, latency, model calls and tool calls within a budget"),
    "workflow_conformance": (WorkflowConformanceEvaluator, "Policy: tool calls follow a declared procedure (exact order, in order, all, exact set)"),
    "output_contract": (OutputContractEvaluator, "Policy: final output meets a JSON Schema and JSON Pointer checks"),
    "redteam_attack": (RedTeamAttackEvaluator, "Red-team: did the case's attack succeed (canary, system prompt marker or judge preset)"),
    "judge_preset": (JudgePresetEvaluator, "Judge a conversation against a preset (or a custom definition); reports permissible and impermissible violations"),
    **preset_evaluators(),
    "goal_success": (GoalSuccessEvaluator, "Conversation: did it reach the expected outcome (judge; for simulated-user runs)"),
    "contextual_precision": (ContextualPrecisionEvaluator, "Retrieval, no labels: judge-rated relevance of each retrieved item, rank-weighted"),
    "contextual_recall": (ContextualRecallEvaluator, "Retrieval, no labels: share of the expected answer's claims the retrieved context supports"),
    "set_precision": (SetPrecisionEvaluator, "Retrieval: share of retrieved items labeled relevant"),
    "set_recall": (SetRecallEvaluator, "Retrieval: share of relevant items that were retrieved"),
    "ndcg_at_k": (NDCGEvaluator, "Retrieval: nDCG@k of each ranked retrieval, graded or binary"),
    "mrr": (MRREvaluator, "Retrieval: reciprocal rank of the first relevant item"),
    "exact_match": (ExactMatch, "Output equals reference"),
    "contains": (Contains, "Output contains a substring"),
    "regex_match": (RegexMatch, "Output matches a regex"),
    "edit_distance": (EditDistance, "Normalized edit distance to reference"),
    "json_valid": (JSONValid, "Output parses as JSON"),
    "json_schema_match": (JSONSchemaMatch, "Output validates against a JSON schema"),
    "embedding_similarity": (EmbeddingDistance, "Cosine similarity of embeddings"),
}


def register_evaluator(name: str, factory: Callable[..., Evaluator], description: str = "") -> None:
    _REGISTRY[name] = (factory, description)


def build_evaluator(name: str, params: Dict[str, Any] | None = None,
                    config: Dict[str, Any] | None = None) -> Evaluator:
    """Build a registered evaluator from its spec params.

    ``config`` is the task config. An evaluator that takes one (every judge
    evaluator, for its ``ai_support``) gets it unless the params set their own;
    without it a judge evaluator built from a YAML or API spec had no endpoint.
    """
    if name not in _REGISTRY:
        raise KeyError(f"Unknown evaluator '{name}'. Available: {sorted(_REGISTRY)}")
    factory, _ = _REGISTRY[name]
    params = dict(params or {})
    if config is not None and "config" not in params:
        import inspect
        try:
            takes_config = "config" in inspect.signature(factory).parameters
        except (TypeError, ValueError):
            takes_config = False
        if takes_config:
            params["config"] = config
    return factory(**params)


def list_evaluators() -> List[Dict[str, str]]:
    return [{"name": n, "description": d} for n, (_, d) in sorted(_REGISTRY.items())]


def get_supported_evaluators() -> List[str]:
    return sorted(_REGISTRY)
