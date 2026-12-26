"""
A model trained on this study's labels (``potato/training``), as a source.

Two ways in:

- **Distilled**: ``artifact_dir`` names a model fitted by distillation
  (``labeling_engine/distill.py``), for one-of-n schemes. Usually created
  for you rather than written into the config.
- **A stored training run**: ``run_id`` alone names a finished run from the
  Training page or ``potato train``. Its ``spec.json`` says which trainer
  fitted it and on which schemes, so any scheme the run was trained on and
  the engine can score is supported: boxes, masks, cuboids, segments, spans,
  traces, numbers, multi-label answers. The model predicts on inputs built
  the way its training inputs were (``build_bundle(predict_only=True)``), and
  its answers are read by the reader a person's answer goes through
  (``Family.from_payload``).

The version includes the training run, so each retrain is a new labeler: the
cascade hash changes, contracts go stale, and the new tier is calibrated and
certified on the same human labels as any other.

Options: ``artifact_dir`` (the fitted model), ``trainer`` (default
sklearn-text, distilled only), ``run_id``, ``scheme`` (limit to one scheme).
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import tempfile
import threading
from typing import Any, Dict, List, Optional, Tuple

from ..model.records import Prediction
from ..schemes import SchemeSpec
from .base import Source, SourceError


class _Quiet:
    def status(self, *a, **k): pass
    def progress(self, *a, **k): pass
    def log(self, *a, **k): pass
    def metric(self, *a, **k): pass
    def should_stop(self): return False


class TrainedSource(Source):
    kind = "trained"
    CODE_VERSION = "1"

    def __init__(self, cfg, app_config=None, engine_cfg=None):
        super().__init__(cfg, app_config, engine_cfg)
        self._lock = threading.Lock()
        self._run_cache: Optional[Tuple[Any, Any, Optional[str]]] = None
        self._train_ids: Optional[set] = None
        #: The last batch's model output, every scheme: a run trained on
        #: several schemes answers all of them at once, and the engine asks
        #: one scheme at a time over the same items.
        self._memo: Optional[Tuple[Any, Dict[Tuple[str, str], List[Any]]]] = None

    def _opt(self, key, default=None):
        return (self.cfg.options or {}).get(key, default)

    # -- a stored run ------------------------------------------------------

    def _stored(self) -> bool:
        """A run from the training store, rather than a distilled model."""
        return not self._opt("artifact_dir") and bool(self._opt("run_id"))

    def _run(self):
        """``(spec, run, problem)`` for the stored run; spec is None when it
        cannot be used, and problem says why.

        Only a usable run, or one that failed for good, is remembered: the
        engine keeps its sources for the life of the server, and a run that
        was still training when first asked would otherwise stay "running"
        after it finished."""
        with self._lock:
            if self._run_cache is not None:
                return self._run_cache
            found = self._load_run()
            spec, run, _problem = found
            if spec is not None or (run is not None and run.status in ("error", "cancelled")):
                self._run_cache = found
            return found

    def _load_run(self):
        from potato.training import store
        from potato.training.base import TrainingSpec
        run_id = str(self._opt("run_id"))
        # An id, never a path: the run's folder is found from it.
        if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id \
                or run_id != run_id.strip():
            return None, None, f"{run_id!r} is not a training run id"
        run = store.load_run(self.app_config, run_id)
        root = os.path.abspath(store.training_root(self.app_config))
        if run is None:
            # The ledger is what says a run finished; a folder with a
            # spec.json and no ledger row is not a run Potato recorded.
            return None, None, (f"training run {run_id!r} is not in this project's "
                                f"training ledger ({root})")
        if run.status != "success":
            return None, run, f"training run {run_id!r} is {run.status}, not finished"
        path = os.path.join(store.run_dir(self.app_config, run_id), "spec.json")
        if not os.path.isfile(path):
            return None, run, f"training run {run_id!r} has no spec.json under {root}"
        try:
            spec = TrainingSpec.read(path)
        except (OSError, ValueError, KeyError, TypeError) as e:
            return None, run, f"training run {run_id!r}: spec.json is unreadable ({e})"
        art = run.artifact_dir or spec.workdir
        if not art or not os.path.isdir(art):
            return None, run, (f"training run {run_id!r} has no model on this machine "
                               "(trained on a remote backend, or its artifacts were "
                               "removed)")
        return spec, run, None

    def _stored_problem(self, scheme: SchemeSpec) -> Optional[str]:
        spec, _run, problem = self._run()
        if spec is None:
            return problem
        if scheme.name not in {s.name for s in spec.schemas}:
            return (f"training run {spec.run_id!r} was trained on "
                    f"{', '.join(s.name for s in spec.schemas)}, not {scheme.name!r}")
        from ..families import family_for
        if family_for(scheme).kind == "unsupported":
            return (f"the engine cannot score {scheme.annotation_type} scheme "
                    f"{scheme.name!r}")
        from potato.training.registry import kind_of_schema, trainer_info
        info = trainer_info(spec.trainer)
        kind = kind_of_schema(scheme.raw)
        if info is None:
            return f"trainer {spec.trainer!r} is not installed"
        if kind not in info.kinds:
            return (f"trainer {spec.trainer!r} does not predict {kind} answers "
                    f"(scheme {scheme.name!r})")
        return None

    # -- Source ------------------------------------------------------------

    def supports(self, scheme: SchemeSpec) -> bool:
        trained_for = self._opt("scheme")
        if trained_for is not None and trained_for != scheme.name:
            return False
        if self._stored():
            return self._stored_problem(scheme) is None
        return scheme.is_one_of_n

    def unsupported_reason(self, scheme: SchemeSpec) -> str:
        if self._stored() and self._opt("scheme") in (None, scheme.name):
            why = self._stored_problem(scheme)
            if why:
                return f"source {self.id!r} (trained): {why}"
        return super().unsupported_reason(scheme)

    def prompt_template(self, scheme: SchemeSpec) -> str:
        if self._stored():
            spec, run, _ = self._run()
            trainer = spec.trainer if spec is not None else ""
            model = (run.model_version or run.bundle_digest) if run is not None else ""
            return f"trained:{trainer}:{self._opt('run_id')}:{model}"
        return f"trained:{self._opt('trainer', 'sklearn-text')}:{self._opt('run_id')}"

    def predict_batch(self, items, scheme, ctx, sv) -> List[Prediction]:
        if self._stored():
            return self._predict_stored(items, scheme, ctx, sv)
        return self._predict_distilled(items, scheme, ctx, sv)

    # -- distilled (one-of-n) ----------------------------------------------

    def _predict_distilled(self, items, scheme, ctx, sv) -> List[Prediction]:
        from potato.training.base import PredictItem, SchemaSpec as TSchema, TrainingSpec
        from potato.training.registry import get_trainer
        art = self._opt("artifact_dir")
        if not art:
            raise SourceError(f"source {self.id!r}: no artifact_dir")
        trainer = get_trainer(self._opt("trainer", "sklearn-text"))
        spec = TrainingSpec(run_id=str(self._opt("run_id", "distilled")),
                            trainer=trainer.name,
                            schemas=(TSchema(name=scheme.name,
                                             annotation_type=scheme.annotation_type,
                                             kind="nominal", labels=tuple(scheme.labels)),),
                            bundle_dir=art, workdir=art)

        # An image tier reads each item's image file. An item whose image is
        # not stored locally gets no prediction (it abstains below): a blank
        # embedding would still produce a confident-looking label.
        image = self._opt("modality") == "image"
        if image:
            from .base import image_reference, local_image_file
            files = {i.item_id: local_image_file(
                self.app_config, image_reference(i, self._opt("image_field")), item=i)
                for i in items}
            asked = [PredictItem(instance_id=i.item_id, text=i.text,
                                 media=files[i.item_id])
                     for i in items if files[i.item_id]]
        else:
            asked = [PredictItem(instance_id=i.item_id, text=i.text) for i in items]

        def run_all(_prompt):
            recs = trainer.predict(spec, art, asked, _Quiet()) if asked else []
            return ({r.instance_id: [r.payload.get("label"), r.confidence] for r in recs},
                    None)

        # One logged call per batch: the model runs in-process and costs
        # nothing, but the call log still records that it was asked.
        res = ctx.call(sv, None, "\n".join(i.item_id for i in items),
                       schema_hash=scheme.schema_hash(), max_output_tokens=0,
                       invoke=run_all, cacheable=False)
        if not res.ok:
            return [Prediction(i.item_id, scheme.name, sv.version_id, None, status="error",
                               call_ids=[res.call_id], reasoning=res.error) for i in items]
        out = []
        for i in items:
            label, conf = (res.reply or {}).get(i.item_id, (None, None))
            if label is None or label not in scheme.labels:
                out.append(Prediction(i.item_id, scheme.name, sv.version_id, None,
                                      status="abstain", raw_conf=0.0, call_ids=[res.call_id]))
            else:
                out.append(Prediction(i.item_id, scheme.name, sv.version_id, label,
                                      raw_conf=float(conf if conf is not None else 0.5),
                                      call_ids=[res.call_id]))
        return out

    # -- a stored run, any family ------------------------------------------

    def _model_records(self, spec, art, items) -> Dict[Tuple[str, str], List[Any]]:
        """The model's output for *items*. The last batch is remembered, keyed
        on the items' ids and data (not the bytes of the files they name), so
        the next scheme's call on the same items reuses it."""
        from potato.labeling_engine.model.records import content_hash
        from potato.training.registry import get_trainer
        key = content_hash([[i.item_id, i.data] for i in items])
        with self._lock:
            if self._memo is not None and self._memo[0] == key:
                return self._memo[1]
        found = model_records(self.app_config, get_trainer(spec.trainer), spec, art, items)
        with self._lock:
            self._memo = (key, found)
        return found

    def _trained_on(self) -> set:
        """The items the run fitted on or chose its model with (train and
        val), from the run ledger: the items model promotion also treats as
        seen. A model is right about those for reasons that say nothing about
        new items, so a prediction there would pass a contract on borrowed
        evidence. A ledger that cannot be read stops the run rather than
        reading as "trained on nothing"; it is asked again next time."""
        with self._lock:
            if self._train_ids is not None:
                return self._train_ids
        from potato.training import store
        try:
            found = {str(i) for i in store.fitted_split_ids(
                self.app_config, ("train", "val"), run_id=str(self._opt("run_id")))}
        except Exception as e:
            raise SourceError(f"source {self.id!r}: could not read which items training "
                              f"run {self._opt('run_id')!r} was fitted on ({e}); "
                              "not labelling rather than labelling them") from e
        with self._lock:
            self._train_ids = found
        return found

    def _predict_stored(self, items, scheme, ctx, sv) -> List[Prediction]:
        why = self._stored_problem(scheme)
        if why:
            raise SourceError(f"source {self.id!r}: {why}")
        spec, run, _ = self._run()
        art = run.artifact_dir or spec.workdir
        trained_on = self._trained_on()
        asked = [i for i in items if i.item_id not in trained_on]
        own = [Prediction(i.item_id, scheme.name, sv.version_id, None, status="abstain",
                          raw_conf=0.0,
                          reasoning=f"training run {spec.run_id} was fitted on this item "
                                    "(its train or validation split)")
               for i in items if i.item_id in trained_on]
        if not asked:
            return own

        def run_all(_prompt):
            found = self._model_records(spec, art, asked)
            # Keyed by item id, as JSON: the call log hashes the reply.
            return ({iid: v for (iid, name), v in found.items() if name == scheme.name},
                    None)

        res = ctx.call(sv, None, "\n".join(i.item_id for i in asked),
                       schema_hash=scheme.schema_hash(), max_output_tokens=0,
                       invoke=run_all, cacheable=False)
        if not res.ok:
            return own + [Prediction(i.item_id, scheme.name, sv.version_id, None,
                                     status="error", call_ids=[res.call_id],
                                     reasoning=res.error) for i in asked]
        return own + predictions_from_replies(scheme, sv, asked, res.reply or {},
                                              res.call_id)


def model_records(app_config, trainer, spec, art, items,
                  prepare=None) -> Dict[Tuple[str, str], List[Any]]:
    """``{(item id, scheme): [payload, confidence]}`` from a trainer's model.

    The inputs are built by the training bundle builder in its
    ``predict_only`` mode, so a model trained on rendered planes, tiles or
    linked media predicts on the same kind of input. Tile predictions are
    merged back onto their image, as the training worker merges them.
    ``prepare(spec, bundle)`` runs first when given (a bridge checks its
    service there and writes the card its ``predict`` reads).
    """
    from types import SimpleNamespace
    from potato.training.dataset import build_bundle
    from potato.training.worker import _predict_items
    tmp = tempfile.mkdtemp(prefix="potato-trained-")
    try:
        context = SimpleNamespace(config=app_config, annotations=[],
                                  items={i.item_id: dict(i.data) for i in items})
        bundle, _stats, _ids = build_bundle(
            context, tmp, [s.name for s in spec.schemas],
            split_seed=0, predict_only=True,
            labels={s.name: list(s.labels) for s in spec.schemas})
        asked = _predict_items(bundle, ["unlabeled"])
        if not asked:
            return {}
        run_spec = dataclasses.replace(spec, bundle_dir=tmp)
        if prepare is not None:
            prepare(run_spec, bundle)
        path = os.path.join(tmp, "predictions.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for rec in trainer.predict(run_spec, art, asked, _Quiet()):
                fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
        if bundle.manifest.get("tiling"):
            from potato.training.tiling import stitch_file
            stitch_file(bundle, path)
        if bundle.manifest.get("sequences"):
            from potato.training.spatial import stitch_sequences
            stitch_sequences(bundle, path, [s.name for s in spec.schemas])
        out: Dict[Tuple[str, str], List[Any]] = {}
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    r = json.loads(line)
                    # Made from the annotators' own answer (a refiner given
                    # their boxes): never shown as a label.
                    if r.get("heldout_only"):
                        continue
                    out[(str(r.get("instance_id")), str(r.get("schema_name")))] = \
                        [r.get("payload"), r.get("confidence")]
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def predictions_from_replies(scheme: SchemeSpec, sv, items, replies: Dict[str, Any],
                             call_id) -> List[Prediction]:
    """One :class:`Prediction` per item from ``{item id: [payload, confidence]}``.

    The payload is read by ``Family.from_payload``, the reader a person's
    answer goes through. An item with no entry, a null payload, or one that
    does not read as an answer for the scheme abstains. The confidence is the
    record's when it is a probability, else the payload's own, else 0.5; per
    object scores go in ``conf`` (``boxes`` for image shapes, as a detector
    stores them).
    """
    from ..families import _conf, family_for
    fam = family_for(scheme)
    out = []
    for i in items:
        entry = replies.get(i.item_id)
        if not isinstance(entry, (list, tuple)) or len(entry) != 2 or entry[0] is None:
            out.append(Prediction(i.item_id, scheme.name, sv.version_id, None,
                                  status="abstain", raw_conf=0.0, call_ids=[call_id]))
            continue
        payload, record_conf = entry
        pred = fam.from_payload(payload)
        if pred.value is None:
            out.append(Prediction(
                i.item_id, scheme.name, sv.version_id, None, status="abstain",
                raw_conf=0.0, call_ids=[call_id],
                reasoning=pred.problem or "the model's answer is not readable "
                                          "for this scheme"))
            continue
        conf = _conf(record_conf)
        if conf is None:
            conf = pred.confidence
        extra: Dict[str, Any] = {}
        if pred.class_probs:
            extra.update(pred.class_probs)
        if any(c is not None for c in pred.object_confidences):
            extra["boxes" if fam.kind == "geometry" else "objects"] = \
                list(pred.object_confidences)
        out.append(Prediction(i.item_id, scheme.name, sv.version_id, pred.value,
                              raw_conf=float(conf) if conf is not None else 0.5,
                              conf=extra or None, call_ids=[call_id]))
    return out
