"""
Reference-free LLM-as-judge trajectory evaluator.

Scores the *quality* of an agent trajectory (was the path sensible, were tools
used appropriately, did it reach a good answer) without requiring a gold
reference -- addressing the reality that many valid agent paths exist. A
reference may optionally be supplied and is included in the prompt when present.

Reuses ``AIEndpointFactory`` exactly like ``potato/ai/judge.py`` so it honors the
same provider config (openai/anthropic/ollama/vllm/...). An ``endpoint`` may be
injected for testing.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from potato.evaluators.base import Evaluator, EvaluationResult
from potato.evaluators.judge_calls import (
    JudgeClient, collects_judge_calls, parse_reply, read_bool, read_score,
)
from potato.evaluators.trajectory import normalize_trajectory

logger = logging.getLogger(__name__)

DEFAULT_TRAJECTORY_PROMPT = (
    "You are an expert evaluator judging the quality of an AI agent's trajectory.\n"
    "Consider whether the agent took sensible steps, used tools appropriately,\n"
    "avoided unnecessary or erroneous actions, and reached a correct, complete\n"
    "final answer for the task.\n"
)


def _passed(data: Dict[str, Any]) -> Optional[bool]:
    """The verdict under ``pass``, or ``pass_`` as the reply format names it."""
    return read_bool(data.get("pass", data.get("pass_")))


def _render_trajectory(obj: Any) -> str:
    lines = []
    for step in normalize_trajectory(obj):
        if step.tool_calls:
            for tc in step.tool_calls:
                lines.append(f"[{step.role}] TOOL {tc.name}({json.dumps(tc.args, ensure_ascii=False)})")
        if step.content:
            lines.append(f"[{step.role}] {step.content}")
    return "\n".join(lines)


class LLMTrajectoryJudge(Evaluator):
    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        prompt: str = DEFAULT_TRAJECTORY_PROMPT,
        continuous: bool = False,
        endpoint: Any = None,
        key: str = "trajectory_accuracy",
    ):
        """
        Args:
            config: task config dict carrying ``ai_support`` (or
                ``judge_alignment.ai_support``), as ``AIEndpointFactory`` expects.
            prompt: rubric / instructions prepended to the rendered trajectory.
            continuous: if True ask for a 0.0-1.0 score; else a pass/fail boolean.
            endpoint: pre-built endpoint (bypasses factory; used in tests).
        """
        self.config = config or {}
        self.prompt = prompt
        self.continuous = continuous
        self._judge = JudgeClient(self.config, endpoint, owner="LLMTrajectoryJudge")
        self.key = key

    def _get_endpoint(self):
        return self._judge.endpoint

    def _build_prompt(self, outputs: Any, reference_outputs: Any, inputs: Any) -> str:
        parts = [self.prompt, ""]
        if inputs:
            parts.append(f"Task / input:\n{inputs}\n")
        parts.append("Agent trajectory:\n" + _render_trajectory(outputs))
        if reference_outputs:
            parts.append("\nReference trajectory (for comparison):\n" + _render_trajectory(reference_outputs))
        if self.continuous:
            parts.append(
                '\nRespond as JSON: {"score": <0.0-1.0>, "reasoning": <one sentence>}.'
            )
        else:
            parts.append(
                '\nRespond as JSON: {"pass": <true|false>, "reasoning": <one sentence>}.'
            )
        return "\n".join(parts)

    @collects_judge_calls
    def evaluate(
        self,
        *,
        outputs: Any = None,
        reference_outputs: Any = None,
        inputs: Any = None,
        **kwargs: Any,
    ) -> EvaluationResult:
        endpoint = self._get_endpoint()
        if endpoint is None:
            return EvaluationResult(key=self.key, score=None, comment="no judge endpoint configured")

        prompt = self._build_prompt(outputs, reference_outputs, inputs)
        try:
            from pydantic import BaseModel

            if self.continuous:
                class Verdict(BaseModel):
                    score: float = 0.0
                    reasoning: str = ""
            else:
                class Verdict(BaseModel):
                    pass_: bool = False
                    reasoning: str = ""

            read = (lambda d: read_score(d.get("score"))) if self.continuous else _passed
            response, call = self._judge.query(
                prompt, Verdict, template=f"{self.key}@v{type(self).version}",
                usable=lambda d: read(d) is not None)
            if response is None:
                return EvaluationResult(key=self.key, score=None,
                                        comment=f"judge error: {call.error}")
            data = parse_reply(endpoint, response)
        except Exception as e:
            logger.error(f"LLMTrajectoryJudge: query/parse failed: {e}")
            return EvaluationResult(key=self.key, score=None, comment=f"judge error: {e}")

        reasoning = str(data.get("reasoning", ""))
        if self.continuous:
            score = read(data)
            return EvaluationResult(key=self.key, score=score, value=score, comment=reasoning)

        passed = read(data)
        return EvaluationResult(
            key=self.key, score=1.0 if passed else 0.0, value=passed, comment=reasoning,
        )
