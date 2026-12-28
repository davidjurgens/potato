"""
Agent-as-a-Judge: per-requirement trajectory evaluation with a human spot-check loop.

Where a flat LLM judge emits one holistic score for a final answer, an
**agent-as-judge** inspects the *intermediate steps* and judges the trajectory
against each acceptance **requirement** separately, citing evidence. This aligns
far better with human judgment on complex agent tasks (Zhuge et al. 2024,
"Agent-as-a-Judge": ~90% human alignment per-requirement vs ~70% for a flat judge).

Every per-requirement verdict is a discrete, evidence-backed claim — the natural
unit for a **human spot-check**: an annotator confirms or overrides each verdict,
and those corrections feed the judge↔human alignment corpus (see
``potato/server_utils/judge_alignment.py``).

Reuses the shared judge-endpoint plumbing and the trajectory renderer.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from potato.evaluators.base import EvaluationResult
from potato.evaluators.judge_calls import read_bool, read_items
from potato.evaluators.rag_triad import _JudgeBacked
from potato.evaluators.llm_judge import _render_trajectory

logger = logging.getLogger(__name__)


def _read_id(value: Any) -> Optional[int]:
    """A requirement number: an integer, a whole-number float (1.0), or
    text such as "3", "#3" or "3."; None for anything else. A boolean is not
    a number here."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip().lstrip("#").rstrip(".").strip()
        # isdigit() alone accepts "²", which int() rejects.
        if text.isascii() and text.isdigit() and len(text) <= 9:
            return int(text)
    return None


def read_ids(verdicts: List[Any], count: int) -> Optional[List[int]]:
    """The requirement number of each verdict, or None unless the verdicts
    answer 1 to ``count`` exactly once each."""
    ids = []
    for verdict in verdicts:
        number = _read_id(verdict.get("id") if isinstance(verdict, dict) else None)
        if number is None:
            return None
        ids.append(number)
    return ids if sorted(ids) == list(range(1, count + 1)) else None


class AgentAsJudgeEvaluator(_JudgeBacked):
    """Judge an agent trajectory against a checklist of requirements.

    Requirements come from the ``requirements`` param, or from
    ``inputs[requirements_key]`` when inputs is a dict. The task/goal comes from
    ``inputs`` (or ``inputs[question_key]``); the trajectory from ``outputs``.
    Score = fraction of requirements satisfied.

    The judge answers each requirement by its number, and a reply is read
    only when it answers every number exactly once: a skipped, repeated or
    unknown number leaves the result ungraded. Each verdict is filed under
    the requirement's own text, not the judge's copy of it, which a judge
    may reword.
    """

    key = "agent_as_judge"
    #: 2: verdicts carry the requirement's number (``id``), not its text.
    version = 2

    def __init__(self, config=None, endpoint=None, requirements: Optional[List[str]] = None,
                 requirements_key: str = "requirements", **kw):
        super().__init__(config=config, endpoint=endpoint, **kw)
        self.requirements = requirements
        self.requirements_key = requirements_key

    def _resolve_requirements(self, inputs, kwargs) -> List[str]:
        reqs = kwargs.get("requirements") or self.requirements
        if not reqs and isinstance(inputs, dict):
            reqs = inputs.get(self.requirements_key)
        if isinstance(reqs, str):
            reqs = [reqs]
        return [str(r) for r in (reqs or []) if str(r).strip()]

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        requirements = self._resolve_requirements(inputs, kwargs)
        if not requirements:
            return EvaluationResult(key=self.key, score=None,
                                    comment="no requirements provided")
        task = inputs.get(self.question_key, inputs.get("text", "")) if isinstance(inputs, dict) else inputs
        trajectory = _render_trajectory(outputs)
        # One line each: a line break inside a requirement would start a line
        # that reads as another numbered requirement.
        numbered = "\n".join(f"{i+1}. {' '.join(r.split())}"
                              for i, r in enumerate(requirements))
        prompt = (
            "You are an expert evaluator acting as an AGENT-AS-JUDGE. Inspect the "
            "agent's full trajectory (its intermediate steps, tool calls, and final "
            "answer) and judge whether it satisfies EACH requirement below. Cite the "
            "evidence (which step) for each verdict.\n\n"
            f"Task / goal:\n{task}\n\n"
            f"Agent trajectory:\n{trajectory}\n\n"
            f"Requirements:\n{numbered}\n\n"
            "Give one verdict per requirement, with the requirement's number "
            "as its id.\n"
            'Respond as JSON: {"verdicts": [{"id": <requirement number>, '
            '"satisfied": <true|false>, "evidence": "<step / why>"}], '
            '"reasoning": "<one sentence overall>"}.'
        )
        from pydantic import BaseModel

        class Verdict(BaseModel):
            id: int = 0
            satisfied: bool = False
            evidence: str = ""

        class Report(BaseModel):
            verdicts: List[Verdict] = []
            reasoning: str = ""

        def usable(reply):
            verdicts = reply.get("verdicts")
            if read_items(verdicts, "satisfied") is None:
                return False
            # An empty list has its own comment below.
            return not verdicts or read_ids(verdicts, len(requirements)) is not None

        data, problem = self._query_json(prompt, Report, usable)
        if data is None:
            return EvaluationResult(key=self.key, score=None, comment=problem)
        verdicts = data["verdicts"]
        if not verdicts:
            return EvaluationResult(key=self.key, score=None,
                                    comment="judge returned no verdicts",
                                    metadata={"requirements": requirements})

        by_id = dict(zip(read_ids(verdicts, len(requirements)), verdicts))
        norm = [{"id": i, "requirement": requirement,
                 "satisfied": read_bool(by_id[i]["satisfied"]),
                 "evidence": by_id[i].get("evidence", "")}
                for i, requirement in enumerate(requirements, start=1)]
        satisfied = sum(1 for v in norm if v["satisfied"])
        total = len(norm)
        score = satisfied / total if total else None
        return EvaluationResult(
            key=self.key, score=score,
            value=f"{satisfied}/{total} requirements satisfied",
            comment=str(data.get("reasoning", "")),
            metadata={"verdicts": norm, "satisfied": satisfied, "total": total,
                      # each verdict is a discrete human spot-check unit
                      "spot_check_units": total},
        )
