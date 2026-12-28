"""
RAG triad + reference-free judge metrics.

The three most-adopted reference-free RAG metrics (TruLens/Ragas/Phoenix), as
Potato evaluators:

- **Context relevance** — is the retrieved context relevant to the question?
- **Groundedness / faithfulness** — is the answer supported by the context (no
  hallucination)? Computed by **claim decomposition**: the answer is split into
  atomic claims and each is checked against the context, so the score is
  ``supported / total`` and every claim verdict is recorded — a natural
  human-in-the-loop adjudication target (a span-style task Potato excels at).
- **Answer relevance** — does the answer actually address the question?

All three are reference-free (no gold answer needed). They reuse
``AIEndpointFactory`` exactly like ``potato/ai/judge.py`` and accept an injected
``endpoint`` for testing.

Inputs convention: the question comes from ``inputs`` (or ``inputs[question_key]``
when ``inputs`` is a dict), the answer from ``outputs``, and the retrieved context
from the ``context=`` kwarg (or ``inputs[context_key]``).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

import contextvars
import functools

from potato.evaluators.base import Evaluator, EvaluationResult
from potato.evaluators.judge_calls import (
    JudgeClient, collects_judge_calls, parse_reply, read_bool, read_items, read_score,
)

logger = logging.getLogger(__name__)


#: Where the evaluation in progress found its context, for the result.
_CONTEXT_SOURCE: contextvars.ContextVar = contextvars.ContextVar("rag_context_source",
                                                                 default=None)


def _records_context_source(evaluate):
    """Add ``metadata["context_source"]``: trajectory, test_case or argument."""
    @functools.wraps(evaluate)
    def wrapper(self, *args, **kwargs):
        box: Dict[str, str] = {}
        token = _CONTEXT_SOURCE.set(box)
        try:
            result = evaluate(self, *args, **kwargs)
        finally:
            _CONTEXT_SOURCE.reset(token)
        if box.get("source") and hasattr(result, "metadata"):
            extra = {"context_source": box["source"]}
            if box.get("test_case_context_ignored"):
                extra["test_case_context_ignored"] = True
            result.metadata = {**(result.metadata or {}), **extra}
        return result
    return wrapper


def _final_answer(trace: Dict[str, Any]) -> Any:
    """The agent's answer in a trace: an ``output``/``answer`` field, else its last turn."""
    for key in ("output", "answer", "final_answer"):
        if trace.get(key) not in (None, ""):
            return trace[key]
    for turn in reversed(trace.get("conversation") or []):
        if isinstance(turn, dict) and turn.get("speaker") == "Agent":
            return turn.get("text", "")
    for step in reversed(trace.get("steps") or []):
        if isinstance(step, dict) and step.get("observation"):
            return step["observation"]
    return None


def _trace_context(trace: Any) -> Optional[str]:
    """What the agent retrieved, as text, or None when the trace shows no retrieval."""
    from potato.trace_converter.retrieval import retrieval_sets
    sets = retrieval_sets(trace)
    if not sets:
        return None
    available = [s for s in sets if s.get("status", "available") == "available"]
    if not available:
        return None
    lines = []
    for s in available:
        for item in s.get("items") or []:
            lines.append(f"[{item.get('id', '')}] {item.get('content', '')}".strip())
    return "\n".join(lines)


class _JudgeBacked(Evaluator):
    """Shared judge-endpoint plumbing for the reference-free metrics.

    Every subclass's ``evaluate`` collects its judge calls into
    ``metadata["judge_calls"]`` (see ``judge_calls.collects_judge_calls``).
    """

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        evaluate = cls.__dict__.get("evaluate")
        if evaluate is not None and not getattr(evaluate, "__collects_judge_calls__", False):
            cls.evaluate = collects_judge_calls(_records_context_source(evaluate))

    def __init__(self, config: Optional[Dict[str, Any]] = None, endpoint: Any = None,
                 question_key: str = "question", context_key: str = "context",
                 key: Optional[str] = None):
        self.config = config or {}
        self._judge = JudgeClient(self.config, endpoint, owner=type(self).__name__)
        self.question_key = question_key
        self.context_key = context_key
        if key:
            self.key = key

    def _get_endpoint(self):
        return self._judge.endpoint

    def _resolve(self, outputs, inputs, kwargs):
        """``(question, answer, context)``.

        The context is, in order: a ``context=`` argument; what the agent
        retrieved, when ``outputs`` is a trace that records it; the test
        case's ``inputs[context_key]``. The first is what the agent actually
        saw; the last is only what it was meant to see. Which one was used is
        recorded as ``metadata["context_source"]``.
        """
        question = inputs
        context = kwargs.get("context")
        source = "argument" if context is not None else None
        answer = outputs
        if isinstance(outputs, dict):
            answer = _final_answer(outputs)
            if context is None:
                retrieved = _trace_context(outputs)
                if retrieved is not None:
                    context, source = retrieved, "trajectory"
        ignored = False
        if isinstance(inputs, dict):
            question = inputs.get(self.question_key, inputs.get("text", ""))
            planned = inputs.get(self.context_key)
            if context is None and planned is not None:
                context, source = planned, "test_case"
            elif source == "trajectory" and planned not in (None, "") \
                    and str(planned).strip() != str(context).strip():
                ignored = True  # the dataset's context differs from what was retrieved
        box = _CONTEXT_SOURCE.get()
        if box is not None and source:
            box["source"] = source
            box["test_case_context_ignored"] = ignored
        return str(question or ""), str(answer or ""), str(context or "")

    def _query_json(self, prompt: str, model, usable: Callable[[Dict[str, Any]], bool],
                    prefix: str = "") -> Tuple[Optional[dict], str]:
        """``(reply, "")``, or ``(None, why)`` when the judge gave no verdict.
        ``usable`` is as in ``JudgeClient.query``."""
        response, call = self._judge.query(prompt, model, prefix=prefix, usable=usable,
                                           template=f"{self.key}@v{type(self).version}")
        if response is None:
            return None, call.failure
        return parse_reply(self._get_endpoint(), response), ""


class ContextRelevanceEvaluator(_JudgeBacked):
    key = "context_relevance"

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        question, _answer, context = self._resolve(outputs, inputs, kwargs)
        if not context:
            return EvaluationResult(key=self.key, score=None, comment="no context provided")
        prompt = (
            "Rate how RELEVANT the retrieved context is for answering the question.\n"
            "1.0 = fully relevant and sufficient; 0.0 = irrelevant.\n\n"
            f"Question:\n{question}\n\nRetrieved context:\n{context}\n\n"
            'Respond as JSON: {"score": <0.0-1.0>, "reasoning": "<one sentence>"}.'
        )
        return self._score_result(prompt)

    def _score_result(self, prompt):
        from pydantic import BaseModel

        class Verdict(BaseModel):
            score: float = 0.0
            reasoning: str = ""

        data, problem = self._query_json(
            prompt, Verdict, lambda d: read_score(d.get("score")) is not None)
        if data is None:
            return EvaluationResult(key=self.key, score=None, comment=problem)
        score = read_score(data["score"])
        return EvaluationResult(key=self.key, score=score, value=score,
                                comment=str(data.get("reasoning", "")))


class AnswerRelevanceEvaluator(_JudgeBacked):
    key = "answer_relevance"

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        question, answer, _context = self._resolve(outputs, inputs, kwargs)
        prompt = (
            "Rate how well the ANSWER addresses the question (regardless of factual\n"
            "correctness). 1.0 = directly and completely answers; 0.0 = off-topic.\n\n"
            f"Question:\n{question}\n\nAnswer:\n{answer}\n\n"
            'Respond as JSON: {"score": <0.0-1.0>, "reasoning": "<one sentence>"}.'
        )
        return ContextRelevanceEvaluator._score_result(self, prompt)


class GroundednessEvaluator(_JudgeBacked):
    """Faithfulness via claim decomposition: split the answer into atomic claims,
    verify each against the context. Score = supported / total."""

    key = "groundedness"

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        _question, answer, context = self._resolve(outputs, inputs, kwargs)
        if not answer:
            return EvaluationResult(key=self.key, score=None, comment="empty answer")
        if not context:
            return EvaluationResult(key=self.key, score=None, comment="no context provided")

        prompt = (
            "Decompose the ANSWER into atomic factual claims, then judge whether each\n"
            "claim is SUPPORTED by the context (true only if the context entails it).\n\n"
            f"Context:\n{context}\n\nAnswer:\n{answer}\n\n"
            'Respond as JSON: {"claims": [{"claim": "<text>", "supported": <true|false>}], '
            '"reasoning": "<one sentence>"}.'
        )
        from pydantic import BaseModel

        class Claim(BaseModel):
            claim: str = ""
            supported: bool = False

        class Verdict(BaseModel):
            claims: List[Claim] = []
            reasoning: str = ""

        data, problem = self._query_json(
            prompt, Verdict, lambda d: read_items(d.get("claims"), "supported") is not None)
        if data is None:
            return EvaluationResult(key=self.key, score=None, comment=problem)
        claims = data["claims"]
        if not claims:
            return EvaluationResult(key=self.key, score=None,
                                    comment="no claims extracted", metadata={"claims": []})
        supported = sum(read_items(claims, "supported"))
        total = len(claims)
        score = supported / total if total else None
        return EvaluationResult(
            key=self.key, score=score, value=f"{supported}/{total} claims supported",
            comment=str(data.get("reasoning", "")),
            metadata={"claims": [{**c, "supported": read_bool(c["supported"])} for c in claims],
                      "supported": supported, "total": total},
        )


def _expected_answer(reference: Any) -> str:
    if isinstance(reference, dict):
        for key in ("output", "answer", "expected_answer", "ground_truth"):
            if reference.get(key) not in (None, ""):
                return str(reference[key])
        return ""
    return "" if reference is None else str(reference)


class ContextualPrecisionEvaluator(_JudgeBacked):
    """Label-free retrieval precision: are the relevant items ranked first?

    The judge decides, item by item, whether each retrieved item helps produce
    the expected answer. With r_k that verdict at rank k,
    CP = sum(r_k * P@k) / sum(r_k), 0 when no item is relevant. Each ranked
    retrieval in the trace is scored and the mean reported. The question and
    expected answer are the shared prefix of every item's prompt.
    """

    key = "contextual_precision"

    def __init__(self, config: Optional[Dict[str, Any]] = None, endpoint: Any = None,
                 k: int = 10, **kw):
        """``k``: judge only the first k items of each ranking (one call each)."""
        super().__init__(config=config, endpoint=endpoint, **kw)
        self.k = int(k)

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        from potato.trace_converter.retrieval import retrieval_sets
        expected = _expected_answer(reference_outputs)
        if not expected:
            return EvaluationResult(key=self.key, score=None, comment="no expected answer")
        sets = retrieval_sets(outputs)
        if not sets:
            return EvaluationResult(key=self.key, score=None, comment="no retrieval in the trace")
        if any(x.get("status", "available") != "available" for x in sets):
            return EvaluationResult(key=self.key, score=None,
                                    comment="a retrieval's results were not recorded")
        ranked = [x for x in sets if x.get("ranked", True)]
        if not ranked:
            return EvaluationResult(key=self.key, score=None,
                                    comment="no ranked retrieval: order is not a ranking")
        question, _answer, _context = self._resolve(outputs, inputs, kwargs)
        from pydantic import BaseModel

        class Verdict(BaseModel):
            relevant: bool = False
            reasoning: str = ""

        prefix = (
            "Judge whether a retrieved item is RELEVANT: whether it contains "
            "information that helps produce the expected answer to the question.\n\n"
            f"Question:\n{question}\n\nExpected answer:\n{expected}\n\n"
        )
        per_set, verdicts = [], []
        for x in ranked:
            flags = []
            # Each document once, at its first rank (chunks can share an id).
            seen, items = set(), []
            for item in x.get("items") or []:
                if str(item.get("id", "")) not in seen:
                    seen.add(str(item.get("id", "")))
                    items.append(item)
            for item in items[:self.k]:
                data, problem = self._query_json(
                    f"Retrieved item [{item.get('id', '')}]:\n{item.get('content', '')}\n\n"
                    'Respond as JSON: {"relevant": <true|false>, "reasoning": "<one sentence>"}.',
                    Verdict, lambda d: read_bool(d.get("relevant")) is not None, prefix=prefix)
                if data is None:
                    return EvaluationResult(key=self.key, score=None, comment=problem,
                                            metadata={"verdicts": verdicts})
                flag = read_bool(data["relevant"])
                flags.append(flag)
                verdicts.append({"id": item.get("id", ""), "relevant": flag})
            hits, total = 0, 0.0
            for k, flag in enumerate(flags, 1):
                if flag:
                    hits += 1
                    total += hits / k
            per_set.append(total / hits if hits else 0.0)
        value = sum(per_set) / len(per_set)
        return EvaluationResult(key=self.key, score=value, value=round(value, 4),
                                metadata={"verdicts": verdicts, "rankings": len(per_set),
                                          "k": self.k})


class ContextualRecallEvaluator(_JudgeBacked):
    """Label-free retrieval recall: how much of the expected answer the context supports.

    The expected answer is split into claims (or ``reference_outputs["claims"]``
    is used as given), and the judge decides per claim whether the retrieved
    context states or directly implies it. Score = supported / claims. A trace
    whose retrieval found nothing supports no claim and scores 0 without a
    judge call. The context is the shared prefix of every claim's prompt.
    """

    key = "contextual_recall"

    def evaluate(self, *, outputs=None, reference_outputs=None, inputs=None, **kwargs):
        from pydantic import BaseModel
        claims = (reference_outputs or {}).get("claims") if isinstance(reference_outputs, dict) else None
        expected = _expected_answer(reference_outputs)
        if not claims and not expected:
            return EvaluationResult(key=self.key, score=None, comment="no expected answer")
        _question, _answer, context = self._resolve(outputs, inputs, kwargs)
        box = _CONTEXT_SOURCE.get() or {}
        if box.get("source") is None:
            return EvaluationResult(key=self.key, score=None, comment="no retrieved context")
        if not claims:
            class Claims(BaseModel):
                claims: List[str] = []

            data, problem = self._query_json(
                "Split the text into atomic factual claims, each one sentence that "
                f"can be checked on its own.\n\nText:\n{expected}\n\n"
                'Respond as JSON: {"claims": ["<claim>", ...]}.',
                Claims, lambda d: isinstance(d.get("claims"), list))
            if data is None:
                return EvaluationResult(key=self.key, score=None, comment=problem)
            claims = [str(c) for c in data["claims"] if str(c).strip()]
        claims = [c.get("text", "") if isinstance(c, dict) else str(c) for c in claims]
        if not claims:
            return EvaluationResult(key=self.key, score=None, comment="no claims in the expected answer")
        if not context.strip():
            return EvaluationResult(key=self.key, score=0.0, value=f"0/{len(claims)}",
                                    comment="the retrieval found nothing",
                                    metadata={"claims": [{"claim": c, "supported": False}
                                                         for c in claims]})

        class Verdict(BaseModel):
            supported: bool = False
            reasoning: str = ""

        prefix = ("Judge whether a claim is SUPPORTED by the context: the context states "
                  f"it or directly implies it.\n\nContext:\n{context}\n\n")
        results = []
        for claim in claims:
            data, problem = self._query_json(
                f"Claim:\n{claim}\n\n"
                'Respond as JSON: {"supported": <true|false>, "reasoning": "<one sentence>"}.',
                Verdict, lambda d: read_bool(d.get("supported")) is not None, prefix=prefix)
            if data is None:
                return EvaluationResult(key=self.key, score=None, comment=problem,
                                        metadata={"claims": results})
            results.append({"claim": claim, "supported": read_bool(data["supported"])})
        supported = sum(1 for r in results if r["supported"])
        return EvaluationResult(key=self.key, score=supported / len(results),
                                value=f"{supported}/{len(results)}",
                                metadata={"claims": results})


def rag_triad(config: Dict[str, Any], endpoint: Any = None, **opts):
    """Convenience: the three RAG-triad evaluators as a dict, sharing one config."""
    return {
        "context_relevance": ContextRelevanceEvaluator(config, endpoint=endpoint, **opts),
        "groundedness": GroundednessEvaluator(config, endpoint=endpoint, **opts),
        "answer_relevance": AnswerRelevanceEvaluator(config, endpoint=endpoint, **opts),
    }
