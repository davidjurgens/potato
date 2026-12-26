"""Calibrate a decision model (Jev, OpenJev, laya-serve, Laya) to this study.

Nothing is trained. The run asks one of the project's decision models
(``decision_assist.source``, a ``labeling_engine`` source with ``kind:
decision``, or a ``laya`` or ``systemone`` model in
``solo_mode.labeling_models``) the scheme's questions for each labelled item,
fits a calibration per question on the train split (see
``potato.ai.decision_calibration``), and scores the calibrated answers on val
and test. A multiselect scheme is one yes/no question per label, each fitted
and counted on its own. The result is ``calibration.json``; name it as
``decision_assist.source.calibration``, as ``calibration`` in the engine
source's ``options``, or on the solo-mode model, and every answer that model
gives in this project is calibrated.

It runs on the local backend only: it calls the model service the server
uses, with the server's credentials, which are passed to the run's process
in its environment and never written to the run's files. Every item it
scores is one request to that service, so ``max_items`` caps a run against
a hosted model's bill.
"""

from __future__ import annotations

import json
import os
from typing import Any, ClassVar, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from potato.training.base import (BundleRef, FitResult, PredictItem,
                                  PredictionRecord, ProgressReporter, Trainer,
                                  TrainerError, TrainingSpec)
from potato.ai.decision_endpoint import LABEL_SEPARATOR
from potato.training.trainers import _decision_common as dc

RAW_FILE = "raw_answers.jsonl"
CALIBRATION_FILE = "calibration.json"


def _make_endpoint(params: Dict[str, Any]):
    """The decision endpoint the run calls, uncalibrated."""
    from potato.ai.ai_endpoint import AIEndpointFactory

    endpoint = params.get("_endpoint")
    if not endpoint:
        raise TrainerError(
            "No decision model to calibrate. Configure one as "
            "decision_assist.source, as a labeling_engine source with "
            "kind: decision, or in solo_mode.labeling_models.")
    ai_config = {k: v for k, v in (endpoint.get("ai_config") or {}).items()
                 if k != "calibration"}
    key = os.environ.get(dc.API_KEY_ENV)
    if key:
        ai_config["api_key"] = key
    return AIEndpointFactory.create_endpoint({"ai_support": {
        "enabled": True, "endpoint_type": endpoint["endpoint_type"],
        "ai_config": ai_config}})


class DecisionCalibrateTrainer(Trainer):
    name: ClassVar[str] = "decision-calibrate"
    description: ClassVar[str] = (
        "Calibrates the project's decision model (Jev, OpenJev, laya-serve, "
        "Laya) to the annotators' labels. Trains nothing; writes a "
        "calibration file the endpoint applies.")
    kinds: ClassVar[Tuple[str, ...]] = ("nominal", "ordinal", "continuous",
                                        "multilabel")
    #: Every type the decision model answers on the annotation page
    #: (second_look.SCHEME_TYPES), so each can pass the calibration gate.
    annotation_types: ClassVar[Tuple[str, ...]] = ("radio", "select", "likert",
                                                   "slider", "triage",
                                                   "multiselect")
    modalities: ClassVar[Tuple[str, ...]] = ("text",)
    install_hint: ClassVar[str] = ""
    licence: ClassVar[str] = "BSD-3-Clause"
    commercial_use: ClassVar[Optional[bool]] = True
    local_only: ClassVar[bool] = True

    @classmethod
    def default_params(cls) -> Dict[str, Any]:
        return {"source": "auto", "method": "temperature", "l2": 0.01,
                "instructions": None, "batch_size": 16, "max_items": 2000,
                "min_instances": 20}

    @classmethod
    def params_schema(cls) -> Dict[str, Any]:
        from potato.ai.decision_calibration import METHODS
        return {"type": "object", "additionalProperties": False, "properties": {
            "source": {
                "type": "string", "default": "auto",
                "description": "Which decision model: decision_assist for "
                               "decision_assist.source, the id of a "
                               "labeling_engine source with kind: decision, "
                               "solo_mode for the first decision model in "
                               "solo_mode.labeling_models, or auto for the "
                               "first one found (decision_assist first)."},
            "method": {"type": "string", "enum": list(METHODS),
                       "default": "temperature",
                       "description": "temperature changes confidence only; "
                                      "temperature+bias can also shift which "
                                      "option is picked."},
            "l2": {"type": "number", "minimum": 0, "default": 0.01,
                   "description": "Penalty on the option offsets."},
            "instructions": {"type": ["string", "null"], "default": None,
                             "description": "Put before the scheme's "
                                            "description in the question; "
                                            "null uses the engine source's "
                                            "prompt, as the engine does, and "
                                            "nothing for decision_assist and "
                                            "solo mode."},
            "batch_size": {"type": "integer", "minimum": 1, "default": 16},
            "max_items": {"type": "integer", "minimum": 1, "default": 2000,
                          "description": "Most items asked in one run, train "
                                         "first: each is one request."},
            "min_instances": {"type": "integer", "minimum": 2, "default": 20},
        }}

    @classmethod
    def server_params(cls, config, schema_names, params) -> Dict[str, Any]:
        out: Dict[str, Any] = {"_schemes": dc.schemes_for(config, schema_names)}
        entry = dc.pick_endpoint(config, params.get("source"))
        if entry:
            out["_endpoint"] = dc.spec_endpoint(entry)
        return out

    @classmethod
    def config_problem(cls, config) -> Optional[str]:
        if not dc.decision_endpoints(config):
            return "no decision model is configured"
        return None

    @classmethod
    def run_environment(cls, config, params) -> Dict[str, str]:
        entry = dc.pick_endpoint(config, params.get("source"))
        return {dc.API_KEY_ENV: entry["api_key"]} if entry and entry["api_key"] else {}

    def _params(self, spec: TrainingSpec) -> Dict[str, Any]:
        return {**self.default_params(), **(spec.params or {})}

    def _questions(self, params, schema) -> list:
        """The scheme's questions, worded as the model's user asks them.

        A multiselect scheme is one yes/no question per label; every other
        type is one question.
        """
        scheme = (params.get("_schemes") or {}).get(schema.name)
        if not scheme:
            raise TrainerError("The run has no config for scheme %r"
                               % schema.name)
        endpoint = params.get("_endpoint") or {}
        instructions = params.get("instructions")
        if instructions is None:
            # The question text already holds the scheme's description. An
            # engine source puts its prompt before it, and solo mode its
            # current task prompt; the annotation page (decision_assist)
            # puts nothing.
            instructions = endpoint.get("prompt") or ""
        from potato.ai.decision_endpoint import questions_for_scheme
        try:
            return questions_for_scheme(scheme, str(instructions or ""))
        except ValueError as exc:
            raise TrainerError(str(exc))

    def validate(self, spec: TrainingSpec, bundle: BundleRef) -> List[str]:
        params = self._params(spec)
        schema = spec.primary_schema
        if schema is None:
            return ["No schema was selected for training."]
        problems = []
        if schema.kind not in self.kinds:
            problems.append("Schema %r is %s; a decision model answers "
                            "single-choice, multi-label and rating questions."
                            % (schema.name, schema.kind))
        problem = dc.question_problem(params, schema.name)
        if problem:
            problems.append(problem)
        if not params.get("_endpoint"):
            problems.append(
                "No decision model %s is configured. Set decision_assist.source, "
                "add a labeling_engine source with kind: decision, or add a laya "
                "or systemone model to solo_mode.labeling_models." % (
                    "named %r" % params["source"]
                    if params.get("source") not in (None, "auto") else ""))
        if bundle.split_size("train") < int(params["min_instances"]):
            problems.append(
                "Only %d items in the train split; calibration needs at least "
                "%d. Annotate more, or lower min_instances."
                % (bundle.split_size("train"), int(params["min_instances"])))
        return problems

    # ------------------------------------------------------------------

    def _ask(self, endpoint, questions, rows, params, report: ProgressReporter,
             what: str) -> List[Dict[str, Dict[str, float]]]:
        """Per row, each question's probabilities by question id."""
        size = max(1, int(params["batch_size"]))
        out: List[Dict[str, Dict[str, float]]] = []
        for start in range(0, len(rows), size):
            chunk = rows[start:start + size]
            try:
                answers = endpoint.decide_batch(
                    [str(r.get("text", "")) for r in chunk], list(questions))
            except Exception as exc:  # noqa: BLE001 - the service's own error
                raise TrainerError("The decision model failed on %s items: %s"
                                   % (what, exc))
            out.extend({a.id: a.probabilities for a in row} for row in answers)
            report.progress("ask " + what, start + len(chunk), len(rows))
            if report.should_stop():
                raise TrainerError("Cancelled while asking the model")
        return out

    def fit(self, spec: TrainingSpec, bundle: BundleRef,
            report: ProgressReporter) -> FitResult:
        from potato.ai.decision_calibration import (CALIBRATION_VERSION,
                                                    calibrate_distribution,
                                                    expected_calibration_error,
                                                    fit_question,
                                                    negative_log_likelihood)

        params = self._params(spec)
        schema = spec.primary_schema
        questions = self._questions(params, schema)
        endpoint = _make_endpoint(params)
        report.status("running", "asking %s" % type(endpoint).__name__)

        budget = int(params["max_items"])
        splits: Dict[str, List[Dict[str, Any]]] = {}
        for split in ("train", "val", "test"):
            rows = [r for r in bundle.read_split(split)
                    if _gold(questions[0], (r.get("targets") or {}).get(schema.name))
                    is not None]
            splits[split] = rows[:budget]
            budget -= len(splits[split])
        if not splits["train"]:
            raise TrainerError("No train items with an answer the questions "
                               "can use (%s)" % ", ".join(_options(questions[0])))

        os.makedirs(spec.workdir, exist_ok=True)
        # split -> question id -> [(probabilities, gold)]
        pairs: Dict[str, Dict[str, List[Tuple[Dict[str, float], str]]]] = {}
        with open(os.path.join(spec.workdir, RAW_FILE), "w", encoding="utf-8") as fh:
            for split, rows in splits.items():
                if not rows:
                    continue
                asked = self._ask(endpoint, questions, rows, params, report, split)
                pairs[split] = {q.id: [] for q in questions}
                for row, by_question in zip(rows, asked):
                    target = row["targets"][schema.name]
                    for q in questions:
                        pairs[split][q.id].append((by_question[q.id], _gold(q, target)))
                    fh.write(json.dumps({"instance_id": row["instance_id"],
                                         "answers": by_question}) + "\n")

        report.status("running", "fitting the calibration")
        entries: Dict[str, Dict[str, Any]] = {}
        for q in questions:
            entry = fit_question(pairs["train"][q.id], _options(q),
                                 str(params["method"]), float(params["l2"]))
            if not entry.get("fitted", True):
                report.log("warning", "Calibration not applied to %s: %s. The "
                                      "file keeps the model's own probabilities."
                           % (q.id, entry.get("note")))
            entries[q.id] = {"kind": q.kind, "options": _options(q), **entry}

        def calibrated(split_pairs):
            return [(calibrate_distribution(p, entries[qid]), g)
                    for qid, qp in split_pairs.items() for p, g in qp]

        def pooled(split_pairs):
            return [pg for qp in split_pairs.values() for pg in qp]

        def accuracy(scored):
            return sum(max(p, key=p.get) == g for p, g in scored) / len(scored)

        temperatures = [entries[q.id]["temperature"] for q in questions]
        metrics: Dict[str, float] = {
            "n_train": float(len(splits["train"])),
            "temperature": round(sum(temperatures) / len(temperatures), 6),
            "fitted": 1.0 if all(e.get("fitted") for e in entries.values()) else 0.0}
        for split, split_pairs in pairs.items():
            before, after = pooled(split_pairs), calibrated(split_pairs)
            for name, value in (
                    ("nll_before", negative_log_likelihood(before)),
                    ("nll_after", negative_log_likelihood(after)),
                    ("ece_before", expected_calibration_error(before)),
                    ("ece_after", expected_calibration_error(after)),
                    ("accuracy_before", accuracy(before)),
                    ("accuracy_after", accuracy(after))):
                metrics["%s_%s" % (split, name)] = round(value, 4)
        report.log("info", "Temperature %.3f; ECE on %s %.3f -> %.3f"
                   % (metrics["temperature"], "val" if "val" in pairs else "train",
                      metrics.get("val_ece_before", metrics["train_ece_before"]),
                      metrics.get("val_ece_after", metrics["train_ece_after"])))

        endpoint_cfg = params.get("_endpoint") or {}
        public = {k: v for k, v in (endpoint_cfg.get("ai_config") or {}).items()
                  if k in ("base_url", "model", "state_key", "device")}
        calibration = {
            "v": CALIBRATION_VERSION, "method": str(params["method"]),
            "questions": entries,
            "n": {q.id: len(pairs["train"][q.id]) for q in questions},
            "endpoint": {"source": endpoint_cfg.get("source"),
                         "endpoint_type": endpoint_cfg.get("endpoint_type"),
                         **public},
            "metrics": metrics, "run_id": spec.run_id}
        with open(os.path.join(spec.workdir, CALIBRATION_FILE), "w", encoding="utf-8") as fh:
            json.dump(calibration, fh, indent=2)
        label_order = (_labels(questions) if _is_multi(questions)
                       else list(questions[0].options))
        with open(os.path.join(spec.workdir, "model_card.json"), "w", encoding="utf-8") as fh:
            json.dump({"trainer": self.name, "schema": schema.name,
                       "kind": schema.kind,
                       "question": questions[0].id if len(questions) == 1 else None,
                       "questions": [q.id for q in questions],
                       "options": label_order,
                       "endpoint": calibration["endpoint"],
                       "bundle_digest": bundle.digest}, fh, indent=2)
        return FitResult(
            model_version="%s-%s-%s" % (self.name, schema.name, spec.run_id),
            artifact_paths=[CALIBRATION_FILE, RAW_FILE, "model_card.json"],
            metrics=metrics, label_order=label_order)

    def predict(self, spec: TrainingSpec, artifact_dir: str,
                items: Iterable[PredictItem],
                report: ProgressReporter) -> Iterator[PredictionRecord]:
        from potato.ai.decision_calibration import (calibrate_distribution,
                                                    load_calibration)

        params = self._params(spec)
        schema = spec.primary_schema
        calibration = load_calibration(os.path.join(artifact_dir,
                                                    CALIBRATION_FILE))
        entries = calibration["questions"]
        first = next(iter(entries))
        cached: Dict[str, Dict[str, Dict[str, float]]] = {}
        raw = os.path.join(artifact_dir, RAW_FILE)
        if os.path.isfile(raw):
            with open(raw, encoding="utf-8") as fh:
                for line in fh:
                    record = json.loads(line)
                    # Runs before multi-question support kept one question's
                    # probabilities as "probabilities".
                    answers = record.get("answers") or {first: record["probabilities"]}
                    cached[str(record["instance_id"])] = answers

        items = list(items)
        missing = [i for i in items if str(i.instance_id) not in cached]
        if missing:
            questions = self._questions(params, schema)
            endpoint = _make_endpoint(params)
            rows = [{"text": i.text} for i in missing]
            for item, answers in zip(missing, self._ask(
                    endpoint, questions, rows, params, report, "unlabelled")):
                cached[str(item.instance_id)] = answers

        multi = any(e.get("kind") == "noul" for e in entries.values())
        for item in items:
            answers = cached.get(str(item.instance_id))
            if not answers:
                continue
            if multi:
                chosen, sureness = [], []
                for qid, entry in entries.items():
                    if qid not in answers:
                        continue
                    p_yes = float(calibrate_distribution(answers[qid], entry)["yes"])
                    sureness.append(max(p_yes, 1 - p_yes))
                    if p_yes >= 0.5:
                        chosen.append({"label": qid.split(LABEL_SEPARATOR, 1)[1],
                                       "confidence": round(p_yes, 4)})
                if not sureness:
                    continue
                # How sure the model is of its least certain yes-or-no.
                confidence = round(min(sureness), 4)
                yield PredictionRecord(instance_id=item.instance_id,
                                       schema_name=schema.name, payload=chosen,
                                       confidence=confidence)
                continue
            probs = answers.get(first)
            if not probs:
                continue
            calibrated = calibrate_distribution(probs, entries[first])
            label = max(calibrated, key=calibrated.get)
            confidence = round(float(calibrated[label]), 4)
            yield PredictionRecord(instance_id=item.instance_id,
                                   schema_name=schema.name,
                                   payload={"label": label,
                                            "confidence": confidence},
                                   confidence=confidence)


def _is_multi(questions) -> bool:
    return any(q.kind == "noul" for q in questions)


def _labels(questions) -> List[str]:
    return [q.id.split(LABEL_SEPARATOR, 1)[1] for q in questions]


def _options(question) -> List[str]:
    """The answers a question's probabilities range over."""
    return ["yes", "no"] if question.kind == "noul" else list(question.options)


def _gold(question, target: Any) -> Optional[str]:
    """The annotators' answer to one question, or None when the item has
    none the question can use.

    A multiselect target is the list of labels ticked (possibly empty): each
    label's question is "yes" when it is in the list. A triage target is
    accept or reject; a skip is the annotator being unsure, not an answer.
    """
    if question.kind == "noul":
        if not isinstance(target, (list, tuple, set, frozenset)):
            return None
        label = question.id.split(LABEL_SEPARATOR, 1)[1]
        return "yes" if label in {str(t) for t in target} else "no"
    return dc.option_for(target, question.options)
