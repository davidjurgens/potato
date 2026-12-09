"""
Decision models on the annotation page (AI assistance wave 1).

A decision model (in-process Laya, or OpenJev, laya-serve or hosted Jev over
``/v1/systemone``) returns a probability for every option of a question in
one forward pass: on an Apple-silicon laptop, Laya answers a ~300-token item
in about 80 ms on the GPU (MPS) and 270 ms on the CPU. That is fast enough to
run while the annotator works, and, once a study has fitted a calibration, its
probabilities mean what they say. The page-level features built on it (the
second look, conformal option sets, the reference monitor) use this module to
ask it about an item::

    decision_assist:
      enabled: true
      source:
        endpoint_type: systemone           # or laya
        base_url: http://localhost:3000
        model: openjev
        calibration: annotation_output/training/runs/<id>/artifacts/calibration.json
      min_calibration_labels: 100

**The calibration gate.** A feature that acts on a probability ("only when the
model is 0.9 sure") is off for a scheme until the calibration file covers every
question of the scheme with at least ``min_calibration_labels`` labelled items
(the ``n`` a ``decision-calibrate`` run records). An uncalibrated 0.9 is a
number, not a 90% chance. ``calibration_status`` says why a scheme is not
ready.

**Caching.** Answers are kept per (item, scheme, model, calibration), so a
calibration fitted mid-study is a new key and old answers are not reused.
``prefetch`` asks in the background when a page renders, so the check at a
click is a lookup.

Nothing here sends an answer to the browser: the routes that use it decide
what, if anything, the annotator sees, and when (rule R7 in
plans/ai-assistance-ideas.md).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

CONFIG_KEY = "decision_assist"
DECISION_ENDPOINT_TYPES = ("systemone", "laya")
DEFAULT_MIN_CALIBRATION_LABELS = 100
#: Answers kept in memory, across items and schemes.
CACHE_SIZE = 4096
#: Background requests at once (OpenJev and laya-serve batch well at 8).
PREFETCH_WORKERS = 4
_SOURCE_KEYS = ("endpoint_type", "base_url", "model", "calibration", "api_key_env",
                "timeout", "state_key", "device", "max_options")


class DecisionAssistError(Exception):
    """The decision model could not answer; the message says why."""


# -- configuration ------------------------------------------------------------

def block(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (config or {}).get(CONFIG_KEY)
    return raw if isinstance(raw, dict) else {}


def enabled(config: Dict[str, Any]) -> bool:
    return bool(block(config).get("enabled"))


def validate(config: Dict[str, Any]) -> None:
    """Raise ValueError naming the first problem in ``decision_assist``."""
    raw = (config or {}).get(CONFIG_KEY)
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist must be a mapping")
    if not raw.get("enabled"):
        return
    source = raw.get("source")
    if not isinstance(source, dict):
        raise ValueError("decision_assist.source is required: {endpoint_type: systemone or "
                         "laya, base_url, model, calibration}")
    unknown = sorted(set(source) - set(_SOURCE_KEYS))
    if unknown:
        raise ValueError(f"decision_assist.source has unknown keys {unknown}; valid: "
                         f"{', '.join(_SOURCE_KEYS)}")
    kind = source.get("endpoint_type")
    if kind not in DECISION_ENDPOINT_TYPES:
        raise ValueError(f"decision_assist.source.endpoint_type must be one of "
                         f"{', '.join(DECISION_ENDPOINT_TYPES)} (a decision model); "
                         f"got {kind!r}")
    if kind == "systemone" and not str(source.get("base_url") or "").startswith(("http://", "https://")):
        raise ValueError("decision_assist.source.base_url is required for systemone, e.g. "
                         "http://localhost:3000")
    if "api_key_env" in source and not (isinstance(source["api_key_env"], str)
                                        and source["api_key_env"].strip()):
        raise ValueError("decision_assist.source.api_key_env must name an environment variable")
    minimum = raw.get("min_calibration_labels", DEFAULT_MIN_CALIBRATION_LABELS)
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        raise ValueError("decision_assist.min_calibration_labels must be a whole number of at "
                         "least 1")
    schemes = raw.get("schemes")
    if schemes is not None:
        if not isinstance(schemes, list) or not all(isinstance(s, str) for s in schemes):
            raise ValueError("decision_assist.schemes must be a list of scheme names")
        known = {s.get("name"): s for s in (config.get("annotation_schemes") or [])
                 if isinstance(s, dict)}
        from potato.ai.decision_endpoint import UnsupportedSchemeError, questions_for_scheme
        for name in schemes:
            if name not in known:
                raise ValueError(f"decision_assist.schemes names '{name}', which is not an "
                                 f"annotation scheme")
            try:
                questions_for_scheme(known[name], "")
            except UnsupportedSchemeError as exc:
                raise ValueError(f"decision_assist.schemes: {exc}") from None
    from potato import reference_monitor
    from potato.ai import (candidate_ranking, code_fit, option_sets, rationale_check,
                           second_look, trace_locator, where_to_look)
    candidate_ranking.validate(config)
    trace_locator.validate(config)
    from potato.ai import decision_promotion, disagreement_explainer
    decision_promotion.validate(config)
    disagreement_explainer.validate(config)
    code_fit.validate(config)
    second_look.validate(config)
    rationale_check.validate(config)
    where_to_look.validate(config)
    option_sets.validate(config)
    reference_monitor.validate(config)


def source_ai_config(source: Dict[str, Any]) -> Dict[str, Any]:
    """The ``ai_config`` the endpoint is built with. An API key comes from the
    environment variable ``api_key_env`` names, never from the config file."""
    ai_config = {k: v for k, v in source.items()
                 if k not in ("endpoint_type", "api_key_env") and v is not None}
    env = source.get("api_key_env")
    if env and os.environ.get(env):
        ai_config["api_key"] = os.environ[env]
    return ai_config


# -- calibration ----------------------------------------------------------------

def file_hash(path: Optional[str]) -> str:
    if not path:
        return "none"
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()[:12]
    except OSError:
        return "missing"


def calibration_status(calibration: Optional[Dict[str, Any]], question_ids: Iterable[str],
                       minimum: int) -> Dict[str, Any]:
    """``{ready, n, reason, ece_before, ece_after}`` for one scheme's questions.

    Ready when every question has an entry fitted on at least ``minimum``
    labelled items. ``n`` is the smallest count over the questions.
    """
    ids = list(question_ids)
    if not calibration:
        return {"ready": False, "n": 0, "reason": "no calibration: run decision-calibrate on "
                "this scheme and name its calibration.json as decision_assist.source.calibration"}
    counts = calibration.get("n") or {}
    missing = [q for q in ids if q not in (calibration.get("questions") or {})]
    if missing:
        return {"ready": False, "n": 0,
                "reason": f"the calibration does not cover {', '.join(missing)}"}
    n = min(int(counts.get(q, 0) or 0) for q in ids) if ids else 0
    metrics = calibration.get("metrics") or {}
    status = {"n": n,
              "ece_before": metrics.get("val_ece_before", metrics.get("train_ece_before")),
              "ece_after": metrics.get("val_ece_after", metrics.get("train_ece_after"))}
    if n < minimum:
        return {**status, "ready": False,
                "reason": f"the calibration was fitted on {n} labelled items; "
                          f"decision_assist.min_calibration_labels is {minimum}"}
    return {**status, "ready": True, "reason": ""}


def reliability_curve(pairs: List[Tuple[Dict[str, float], str]], bins: int = 10
                      ) -> List[Dict[str, Any]]:
    """Per confidence bin of the top choice: items, mean confidence and
    accuracy. ``pairs`` are (calibrated distribution, the person's label)."""
    rows = [{"low": b / bins, "high": (b + 1) / bins, "n": 0, "confidence": 0.0,
             "accuracy": 0.0} for b in range(bins)]
    for probs, gold in pairs:
        if not probs:
            continue
        choice = max(probs, key=probs.get)
        p = float(probs[choice])
        row = rows[min(bins - 1, int(p * bins))]
        row["n"] += 1
        row["confidence"] += p
        row["accuracy"] += 1.0 if choice == gold else 0.0
    for row in rows:
        if row["n"]:
            row["confidence"] = round(row["confidence"] / row["n"], 4)
            row["accuracy"] = round(row["accuracy"] / row["n"], 4)
    return rows


# -- the model ------------------------------------------------------------------

class DecisionAssist:
    """One study's decision model, its calibration and its answer cache."""

    def __init__(self, config: Dict[str, Any], endpoint=None):
        self.config = config
        self.settings = block(config)
        # A promoted study-adapted model replaces the configured one
        # (decision_assist.adapt; potato/ai/decision_promotion.py).
        from potato.ai.decision_promotion import apply_pointer
        self.source = apply_pointer(config, dict(self.settings.get("source") or {}))
        self.minimum = int(self.settings.get("min_calibration_labels",
                                             DEFAULT_MIN_CALIBRATION_LABELS))
        self._endpoint = endpoint
        self._endpoint_lock = threading.Lock()
        self._cache: "OrderedDict[Tuple, Dict[str, Any]]" = OrderedDict()
        self._cache_lock = threading.Lock()
        self._inflight: Dict[Tuple, Any] = {}
        self._executor: Optional[ThreadPoolExecutor] = None
        self._questions: Dict[str, list] = {}
        self.calibration_path = self._resolve(self.source.get("calibration"))
        self.calibration = self._load_calibration()
        self.calibration_hash = file_hash(self.calibration_path)
        self.model_version = f"{self.source.get('endpoint_type')}:{self.source.get('model') or ''}"

    # -- setup -------------------------------------------------------------

    def _resolve(self, path: Optional[str]) -> Optional[str]:
        if not path:
            return None
        if os.path.isabs(path):
            return path
        return os.path.join(str(self.config.get("task_dir") or "."), path)

    def _load_calibration(self) -> Optional[Dict[str, Any]]:
        if not self.calibration_path:
            return None
        from potato.ai.decision_calibration import load_calibration
        try:
            return load_calibration(self.calibration_path)
        except (OSError, ValueError) as exc:
            logger.warning("decision_assist: calibration %s could not be read: %s",
                           self.calibration_path, exc)
            return None

    def endpoint(self):
        with self._endpoint_lock:
            if self._endpoint is None:
                from potato.ai.ai_endpoint import AIEndpointFactory
                ai_config = source_ai_config(self.source)
                if self.calibration_path:
                    ai_config["calibration"] = self.calibration_path
                endpoint = AIEndpointFactory.create_endpoint({"ai_support": {
                    "enabled": True, "endpoint_type": self.source.get("endpoint_type"),
                    "ai_config": ai_config}})
                if getattr(endpoint, "is_decision_model", False) is not True:
                    raise DecisionAssistError(
                        f"{self.source.get('endpoint_type')!r} is not a decision model")
                # assist_policy.redact_remote masks what a remote decision
                # model is sent, as it does for the page's other assistants.
                from potato.ai.assist_router import guard
                endpoint = guard(self.config, endpoint, self.source.get("endpoint_type"),
                                 ai_config)
                self._endpoint = endpoint
            return self._endpoint

    # -- schemes -----------------------------------------------------------

    def scheme(self, name: str) -> Optional[Dict[str, Any]]:
        for scheme in self.config.get("annotation_schemes") or []:
            if isinstance(scheme, dict) and scheme.get("name") == name:
                return scheme
        return None

    def questions(self, name: str) -> list:
        """The scheme's decision questions; [] when a model cannot answer it."""
        if name not in self._questions:
            from potato.ai.decision_endpoint import UnsupportedSchemeError, questions_for_scheme
            scheme = self.scheme(name)
            try:
                self._questions[name] = questions_for_scheme(scheme, "") if scheme else []
            except UnsupportedSchemeError:
                self._questions[name] = []
        return self._questions[name]

    def scheme_names(self) -> List[str]:
        """Schemes the model answers: ``decision_assist.schemes``, or every
        scheme it can answer."""
        named = self.settings.get("schemes")
        names = named if isinstance(named, list) else [
            s.get("name") for s in self.config.get("annotation_schemes") or []
            if isinstance(s, dict)]
        return [n for n in names if n and self.questions(n)]

    def status(self, name: str) -> Dict[str, Any]:
        """The calibration gate for one scheme (see the module notes)."""
        questions = self.questions(name)
        if not questions:
            return {"ready": False, "n": 0,
                    "reason": f"a decision model cannot answer scheme '{name}'"}
        return calibration_status(self.calibration, [q.id for q in questions], self.minimum)

    def ready(self, name: str) -> bool:
        return bool(self.status(name)["ready"])

    # -- answers -----------------------------------------------------------

    def _key(self, instance_id: str, scheme: str) -> Tuple:
        return (str(instance_id), scheme, self.model_version, self.calibration_hash)

    def cached(self, instance_id: str, scheme: str) -> Optional[Dict[str, Any]]:
        with self._cache_lock:
            found = self._cache.get(self._key(instance_id, scheme))
            if found is not None:
                self._cache.move_to_end(self._key(instance_id, scheme))
            return found

    def _store(self, key: Tuple, answers: Dict[str, Any]) -> None:
        with self._cache_lock:
            self._cache[key] = answers
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)

    def _text(self, instance_id: str) -> str:
        from potato.item_state_management import get_item_state_manager
        item = get_item_state_manager().get_item(str(instance_id))
        if item is None:
            raise DecisionAssistError(f"no item '{instance_id}'")
        return str(item.get_text() or "")

    def predict(self, instance_id: str, scheme: str, text: Optional[str] = None
                ) -> Dict[str, Any]:
        """``{question id: DecisionAnswer}`` for one item and scheme, cached."""
        key = self._key(instance_id, scheme)
        found = self.cached(instance_id, scheme)
        if found is not None:
            return found
        questions = self.questions(scheme)
        if not questions:
            raise DecisionAssistError(f"a decision model cannot answer scheme '{scheme}'")
        try:
            answers = self.endpoint().decide(text if text is not None else self._text(instance_id),
                                             questions)
        except DecisionAssistError:
            raise
        except Exception as exc:  # noqa: BLE001 - any endpoint failure
            raise DecisionAssistError(f"the decision model did not answer: "
                                      f"{type(exc).__name__}: {exc}") from None
        result = {a.id: a for a in answers}
        self._store(key, result)
        return result

    def predict_many(self, instance_ids: Iterable[str], scheme: str) -> Dict[str, Dict[str, Any]]:
        """Answers for many items (offline jobs), uncached ones in one batch."""
        ids = [str(i) for i in instance_ids]
        out = {i: self.cached(i, scheme) for i in ids}
        todo = [i for i in ids if out[i] is None]
        if todo:
            questions = self.questions(scheme)
            texts = [self._text(i) for i in todo]
            try:
                batches = self.endpoint().decide_batch(texts, questions)
            except Exception as exc:  # noqa: BLE001
                raise DecisionAssistError(f"the decision model did not answer: "
                                          f"{type(exc).__name__}: {exc}") from None
            for iid, answers in zip(todo, batches):
                result = {a.id: a for a in answers}
                self._store(self._key(iid, scheme), result)
                out[iid] = result
        return out

    def prefetch(self, instance_id: str, schemes: Optional[Iterable[str]] = None) -> None:
        """Ask in the background; failures are logged, not raised."""
        for scheme in list(schemes) if schemes is not None else self.scheme_names():
            key = self._key(instance_id, scheme)
            if self.cached(instance_id, scheme) is not None:
                continue
            with self._cache_lock:
                if key in self._inflight:
                    continue
                if self._executor is None:
                    self._executor = ThreadPoolExecutor(max_workers=PREFETCH_WORKERS,
                                                        thread_name_prefix="decision-assist")
                future = self._executor.submit(self._prefetch_one, instance_id, scheme, key)
                self._inflight[key] = future

    def _prefetch_one(self, instance_id: str, scheme: str, key: Tuple) -> None:
        try:
            self.predict(instance_id, scheme)
        except Exception as exc:  # noqa: BLE001
            logger.info("decision_assist prefetch for %s/%s failed: %s", instance_id, scheme, exc)
        finally:
            with self._cache_lock:
                self._inflight.pop(key, None)

    def wait(self, instance_id: str, scheme: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """The answers, waiting for a prefetch in flight; None on timeout."""
        found = self.cached(instance_id, scheme)
        if found is not None:
            return found
        with self._cache_lock:
            future = self._inflight.get(self._key(instance_id, scheme))
        if future is not None:
            try:
                future.result(timeout=timeout)
            except Exception:  # noqa: BLE001
                return None
            return self.cached(instance_id, scheme)
        return self.predict(instance_id, scheme)

    def describe(self) -> Dict[str, Any]:
        """For the admin page: the model, the calibration and each scheme's gate."""
        return {"model": self.model_version, "calibration": self.calibration_path,
                "calibration_hash": self.calibration_hash,
                "min_calibration_labels": self.minimum,
                "schemes": {name: self.status(name) for name in self.scheme_names()}}


# -- the study's instance -------------------------------------------------------

_instance: Optional[DecisionAssist] = None
_instance_lock = threading.Lock()


def get_decision_assist(config: Optional[Dict[str, Any]] = None) -> Optional[DecisionAssist]:
    """The study's DecisionAssist, or None when ``decision_assist`` is off."""
    global _instance
    if config is None:
        from potato.server_utils.config_module import config as task_config
        config = task_config
    if not enabled(config):
        return None
    with _instance_lock:
        if _instance is None or _instance.config is not config:
            _instance = DecisionAssist(config)
        return _instance


def reset() -> None:
    """Forget the study's instance (tests, a reloaded config)."""
    global _instance
    with _instance_lock:
        if _instance is not None and _instance._executor is not None:
            _instance._executor.shutdown(wait=False)
        _instance = None


def answer_distribution(answers: Dict[str, Any], scheme: Dict[str, Any]) -> Dict[str, Any]:
    """A scheme's answers as plain data: ``{label: p}`` for a choice or score
    question, ``{label: p(yes)}`` for a multiselect (one noul per label)."""
    from potato.ai.decision_endpoint import LABEL_SEPARATOR
    name = scheme.get("name")
    if scheme.get("annotation_type") == "multiselect":
        prefix = f"{name}{LABEL_SEPARATOR}"
        return {qid[len(prefix):]: float(a.probabilities.get("yes", 0.0))
                for qid, a in answers.items() if qid.startswith(prefix)}
    answer = answers.get(name)
    return dict(answer.probabilities) if answer is not None else {}


def json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


# -- the admin report ---------------------------------------------------------------

#: Most items the live reliability check asks the model about per scheme.
LIVE_LIMIT = 300


def unassisted_labels(config: Dict[str, Any], user_states: Dict[str, Any],
                      scheme: str) -> List[Tuple[str, str, str]]:
    """``(annotator, item, label)`` for answers given with no assistance: the
    study's hold-out pairs (quality-control items excluded: they are not
    study items). Second-look first answers are not included. Only
    single-label answers: the reliability check compares a top choice."""
    from potato.ai.second_look import saved_answer
    from potato.assist_holdout import is_held_out, is_quality_control_item
    spec = next((s for s in config.get("annotation_schemes") or []
                 if isinstance(s, dict) and s.get("name") == scheme), None)
    if spec is None:
        return []
    out = []
    for user_id, state in user_states.items():
        try:
            annotated = state.get_annotated_instance_ids()
        except Exception:  # noqa: BLE001
            continue
        for iid in annotated:
            if is_quality_control_item(iid) or not is_held_out(config, user_id, iid):
                continue
            answer = saved_answer(state, iid, spec)
            if isinstance(answer, str):
                out.append((str(user_id), str(iid), answer))
    return out


def admin_report(assist: DecisionAssist, user_states: Dict[str, Any],
                 live: bool = False) -> Dict[str, Any]:
    """The model, its calibration and each scheme's gate; with ``live``, the
    calibrated model checked against the study's unassisted labels (ECE and a
    reliability curve), asking it about at most LIVE_LIMIT items a scheme."""
    from potato.ai.decision_calibration import expected_calibration_error
    from potato.ai.option_sets import get_option_sets
    report = assist.describe()
    sets = get_option_sets(assist.config, assist)
    if sets is not None:
        try:
            report["option_sets"] = sets.describe(user_states)
        except Exception as exc:  # noqa: BLE001
            report["option_sets"] = {"error": str(exc)}
    if not live:
        return report
    for name, status in report["schemes"].items():
        questions = assist.questions(name)
        if len(questions) != 1 or questions[0].kind != "choice":
            status["live"] = {"note": "the live check covers single-choice schemes"}
            continue
        rows = unassisted_labels(assist.config, user_states, name)[:LIVE_LIMIT]
        if not rows:
            status["live"] = {"n": 0, "note": "no unassisted answers yet (hold-out pairs)"}
            continue
        try:
            answers = assist.predict_many(sorted({iid for _u, iid, _l in rows}), name)
        except DecisionAssistError as exc:
            status["live"] = {"error": str(exc)}
            continue
        pairs = [(answers[iid][name].probabilities, label) for _u, iid, label in rows
                 if answers.get(iid) and name in answers[iid]]
        status["live"] = {"n": len(pairs),
                          "ece": round(expected_calibration_error(pairs), 4),
                          "curve": reliability_curve(pairs)}
    return report
