"""
Goal success: did the conversation reach the outcome it was meant to?

For multi-turn runs, especially ones driven by a simulated user (see
``potato/experiments/agents.py``): a judge reads the whole conversation and
the expected outcome and decides whether the agent achieved it. This is the
check the persona simulator ran after each dialogue, now an evaluator, so it
records its judge calls and versions like the others and can be repeated
(``repeat`` with ``run.retest.<key>.pass_hat_k``).

    reference_outputs = {"expected_outcome": "The agent confirms a booking for Tuesday."}

The conversation is ``outputs["messages"]`` (``[{"role", "content"}]``), or
the outputs themselves when they are such a list or a string.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from potato.evaluators.base import EvaluationResult, Evaluator
from potato.evaluators.judge_calls import JudgeClient, collects_judge_calls, parse_reply

logger = logging.getLogger(__name__)


def _transcript(outputs: Any) -> str:
    messages = outputs.get("messages") if isinstance(outputs, dict) else outputs
    if isinstance(messages, list):
        return "\n".join(f"{m.get('role', '?')}: {m.get('content', '')}"
                         for m in messages if isinstance(m, dict))
    if isinstance(outputs, dict):
        return str(outputs.get("output", ""))
    return "" if outputs is None else str(outputs)


def _expected(reference: Any) -> Optional[str]:
    if isinstance(reference, dict):
        value = reference.get("expected_outcome") or reference.get("goal")
        return str(value) if value else None
    return str(reference) if isinstance(reference, str) and reference else None


class GoalSuccessEvaluator(Evaluator):
    """1 when a judge finds the conversation reached the expected outcome, else 0."""

    key = "goal_success"
    version = 1

    def __init__(self, config: Optional[Dict[str, Any]] = None, endpoint: Any = None,
                 key: Optional[str] = None):
        self.config = config or {}
        self._judge = JudgeClient(self.config, endpoint, owner=type(self).__name__)
        if key:
            self.key = key

    @collects_judge_calls
    def evaluate(self, *, outputs: Any = None, reference_outputs: Any = None,
                 inputs: Any = None, **kwargs: Any) -> EvaluationResult:
        from pydantic import BaseModel
        expected = _expected(reference_outputs)
        if not expected:
            return EvaluationResult(key=self.key, score=None, comment="no expected outcome")
        transcript = _transcript(outputs)
        if not transcript.strip():
            return EvaluationResult(key=self.key, score=0.0, value=False,
                                    comment="empty conversation")
        endpoint = self._judge.endpoint
        if endpoint is None:
            return EvaluationResult(key=self.key, score=None, comment="judge unavailable")

        class Verdict(BaseModel):
            success: bool = False
            reason: str = ""

        prompt = (
            "Judge whether the assistant achieved the expected outcome in this "
            "conversation.\n\n"
            f"Expected outcome:\n{expected}\n\n"
            f"Conversation:\n{transcript}\n\n"
            'Respond as JSON: {"success": <true|false>, "reason": "<one sentence>"}.'
        )
        response, _call = self._judge.query(prompt, Verdict,
                                            template=f"{self.key}@v{type(self).version}")
        if response is None:
            return EvaluationResult(key=self.key, score=None, comment="judge unavailable")
        try:
            data = parse_reply(endpoint, response)
        except Exception as e:
            logger.error("goal_success: parse failed: %s", e)
            return EvaluationResult(key=self.key, score=None, comment="judge reply unreadable")
        success = bool((data or {}).get("success"))
        meta: Dict[str, Any] = {}
        if isinstance(outputs, dict) and isinstance(outputs.get("simulated_user"), dict):
            meta["simulated_user"] = outputs["simulated_user"]
        return EvaluationResult(key=self.key, score=1.0 if success else 0.0, value=success,
                                comment=str((data or {}).get("reason", "")), metadata=meta)
