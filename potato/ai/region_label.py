"""
A calibrated label chip for drawn regions, and a gate on the critique queue
(AI assistance wave 3, idea 13).

When an annotator draws or clicks out an object (a box, a polygon, a SAM
mask), a small classifier on the region's crop suggests its label, and the
label chip is preselected only when the classifier is at least ``confident``
sure. Otherwise there is no suggestion::

    region_labels:
      enabled: true
      schemes: [objects]          # image_annotation schemes
      confident: 0.9
      critique_below: 0.2
      min_labels: 100

**The classifier** is a logistic regression on CLIP image embeddings of the
crops of the study's own labelled regions, fitted when an admin asks
(``POST /admin/api/region_labels``) and temperature-scaled on held-out folds,
so 0.9 means 90%. It takes milliseconds a region; a vision-language model
takes seconds and its stated confidence cannot be used as a threshold. It
stays off until it was fitted on ``min_labels`` regions.

**The critique gate.** The VLM critique flags regions it thinks have the
wrong label. With the gate, a ``wrong_label`` flag reaches the review queue
only when the classifier also gives the drawn label under ``critique_below``;
other flags are kept as ``uncertain`` with the classifier's probability, so
nothing is lost and the queue holds fewer false alarms.

Preselecting anchors, so run the chip as an arm (surface ``region_label``).
Masks from SAM need no calibration; labels do.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "schemes": [], "confident": 0.9, "critique_below": 0.2,
            "min_labels": 100, "model": "clip-ViT-B-32", "context_ratio": 0.1}
FOLDS = 5
DIRECTORY = "region_labels"

_models: Dict[str, Any] = {}
_lock = threading.Lock()
_embedder = None


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (config or {}).get("region_labels") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = (config or {}).get("region_labels")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("region_labels must be a mapping")
    for key in ("confident", "critique_below"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"region_labels.{key} must be a number from 0 to 1")
    n = raw.get("min_labels", DEFAULTS["min_labels"])
    if isinstance(n, bool) or not isinstance(n, int) or n < 10:
        raise ValueError("region_labels.min_labels must be a whole number of at least 10")
    if not raw.get("enabled"):
        return
    known = {s.get("name"): s for s in config.get("annotation_schemes") or []
             if isinstance(s, dict)}
    schemes = raw.get("schemes")
    if not isinstance(schemes, list) or not schemes:
        raise ValueError("region_labels.schemes must list image_annotation schemes")
    for name in schemes:
        if (known.get(name) or {}).get("annotation_type") != "image_annotation":
            raise ValueError(f"region_labels.schemes: '{name}' is not an image_annotation "
                             f"scheme")


# -- crops and embeddings ------------------------------------------------------------

def crop(image, region, context_ratio: float = 0.1):
    """The region's bounding box with a little context, without an outline."""
    from potato.ai.critique_service import crop_window
    window = crop_window(region.bbox, image.width, image.height,
                         context_ratio=context_ratio, min_px=16)
    return image.crop((window.x0, window.y0, window.x1, window.y1)).convert("RGB")


def default_embedder(model_name: str) -> Callable[[Sequence[Any]], Any]:
    """CLIP image embeddings through sentence-transformers (loaded once)."""
    global _embedder
    with _lock:
        if _embedder is None or _embedder[0] != model_name:
            from sentence_transformers import SentenceTransformer
            _embedder = (model_name, SentenceTransformer(model_name))
        model = _embedder[1]
    return lambda images: model.encode(list(images), convert_to_numpy=True,
                                       normalize_embeddings=True)


# -- the classifier ------------------------------------------------------------------

def _path(config: Dict[str, Any], scheme: str, suffix: str) -> str:
    from potato.ai.study_files import study_file
    return study_file(config, DIRECTORY, scheme, suffix)


class LinearClassifier:
    """A fitted logistic regression kept as numbers, not a pickle.

    ``predict_proba`` computes what scikit-learn's LogisticRegression does:
    with two classes, a sigmoid of the one decision column; with more, a
    softmax over the multinomial scores. Saved as JSON beside the metadata,
    so loading a fit never runs code from a file.
    """

    def __init__(self, coef, intercept, classes):
        import numpy as np
        self.coef = np.asarray(coef, dtype=float)
        self.intercept = np.asarray(intercept, dtype=float)
        self.classes_ = [str(c) for c in classes]

    @classmethod
    def from_sklearn(cls, model) -> "LinearClassifier":
        return cls(model.coef_, model.intercept_, list(model.classes_))

    def to_dict(self) -> Dict[str, Any]:
        return {"coef": self.coef.tolist(), "intercept": self.intercept.tolist(),
                "classes": list(self.classes_)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LinearClassifier":
        model = cls(data["coef"], data["intercept"], data["classes"])
        if model.coef.ndim != 2 or len(model.intercept) != model.coef.shape[0] \
                or model.coef.shape[0] != (1 if len(model.classes_) == 2
                                           else len(model.classes_)):
            raise ValueError("the saved region classifier has inconsistent shapes")
        return model

    def predict_proba(self, X):
        import numpy as np
        scores = np.asarray(X, dtype=float) @ self.coef.T + self.intercept
        if len(self.classes_) == 2:
            p = 1.0 / (1.0 + np.exp(-scores[:, 0]))
            return np.column_stack([1.0 - p, p])
        scores = scores - scores.max(axis=1, keepdims=True)
        exp = np.exp(scores)
        return exp / exp.sum(axis=1, keepdims=True)


def fit_classifier(vectors, labels: List[str]) -> Dict[str, Any]:
    """Logistic regression plus a temperature fitted on out-of-fold
    probabilities. Returns ``{model, temperature, labels, n, cv_accuracy,
    ece_before, ece_after}``."""
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold, cross_val_predict
    from potato.ai.decision_calibration import (calibrate_distribution,
                                                expected_calibration_error, fit_question)
    X = np.asarray(vectors, dtype=float)
    y = np.asarray(labels)
    classes = sorted(set(labels))
    if len(classes) < 2:
        raise ValueError("the regions carry fewer than two labels")
    counts = {c: int((y == c).sum()) for c in classes}
    folds = max(2, min(FOLDS, min(counts.values())))
    model = LogisticRegression(max_iter=2000, C=1.0)
    proba = cross_val_predict(model, X, y, cv=StratifiedKFold(folds, shuffle=True,
                                                              random_state=0),
                              method="predict_proba")
    pairs = [({c: float(p) for c, p in zip(classes, row)}, gold) for row, gold in zip(proba, y)]
    entry = fit_question(pairs, classes)
    calibrated = [(calibrate_distribution(p, entry), g) for p, g in pairs]
    accuracy = sum(1 for p, g in calibrated if max(p, key=p.get) == g) / len(calibrated)
    model.fit(X, y)
    return {"model": LinearClassifier.from_sklearn(model), "temperature": entry, "labels": classes, "n": len(labels),
            "counts": counts, "cv_accuracy": round(accuracy, 4),
            "ece_before": round(expected_calibration_error(pairs), 4),
            "ece_after": round(expected_calibration_error(calibrated), 4)}


def labelled_regions(config: Dict[str, Any], user_states: Dict[str, Any], scheme_name: str,
                     image_for) -> List[tuple]:
    """``(image reference, region)`` for every saved region with a label.
    ``image_for(instance_id)`` returns the item's image reference."""
    from potato.ai.critique import regions_from_objects
    out = []
    for state in user_states.values():
        try:
            annotated = list(state.get_annotated_instance_ids())
        except Exception:  # noqa: BLE001
            continue
        for iid in annotated:
            labels = state.get_label_annotations(iid) or {}
            for label, value in labels.items():
                if getattr(label, "get_schema", lambda: None)() != scheme_name \
                        or label.get_name() != "_data":
                    continue
                try:
                    objects = json.loads(value) if isinstance(value, str) else value
                except (TypeError, ValueError):
                    continue
                if not isinstance(objects, list) or not objects:
                    continue
                reference = image_for(iid)
                out.append((reference, objects))
    return out


def fit(config: Dict[str, Any], scheme_name: str, user_states: Dict[str, Any], image_for,
        load_image, embedder=None) -> Dict[str, Any]:
    """Fit and save the scheme's classifier from the study's labelled regions."""
    from potato.ai.critique import regions_from_objects
    s = settings(config)
    embed = embedder or default_embedder(s["model"])
    crops, labels = [], []
    for reference, objects in labelled_regions(config, user_states, scheme_name, image_for):
        try:
            image = load_image(reference)
        except Exception as exc:  # noqa: BLE001
            logger.info("region_labels: could not load %s: %s", reference, exc)
            continue
        for region in regions_from_objects(objects, image.width, image.height):
            if region.label:
                crops.append(crop(image, region, float(s["context_ratio"])))
                labels.append(str(region.label))
    if len(labels) < int(s["min_labels"]):
        raise ValueError(f"{len(labels)} labelled regions; region_labels.min_labels is "
                         f"{s['min_labels']}")
    fitted = fit_classifier(embed(crops), labels)
    path = _path(config, scheme_name, "weights.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    meta = {k: v for k, v in fitted.items() if k != "model"}
    weights = {"temperature": fitted["temperature"], **fitted["model"].to_dict()}
    for target, payload in ((path, weights), (_path(config, scheme_name, "json"), meta)):
        with open(target + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1)
        os.replace(target + ".tmp", target)
    with _lock:
        _models.pop(path, None)
    return {"scheme": scheme_name, **meta}


def load(config: Dict[str, Any], scheme_name: str) -> Optional[Dict[str, Any]]:
    """The fitted classifier, or None. Read from JSON numbers only: a fit
    saved by an earlier version as a .joblib pickle is not loaded (fit again)."""
    try:
        path = _path(config, scheme_name, "weights.json")
    except ValueError:
        return None
    with _lock:
        if path in _models:
            return _models[path]
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        fitted = {"model": LinearClassifier.from_dict(data),
                  "temperature": data["temperature"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    with _lock:
        _models[path] = fitted
    return fitted


def status(config: Dict[str, Any], scheme_name: str) -> Dict[str, Any]:
    try:
        with open(_path(config, scheme_name, "json"), encoding="utf-8") as handle:
            meta = json.load(handle)
    except (OSError, ValueError):
        return {"ready": False, "n": 0, "reason": "no fit yet: POST /admin/api/region_labels"}
    if not os.path.isfile(_path(config, scheme_name, "weights.json")):
        # A fit from before the weights were kept as JSON (a .joblib pickle).
        return {"ready": False, **meta,
                "reason": "fitted by an earlier version; fit again: POST /admin/api/region_labels"}
    minimum = int(settings(config)["min_labels"])
    ready = int(meta.get("n", 0)) >= minimum
    return {"ready": ready, **meta,
            "reason": "" if ready else f"fitted on {meta.get('n')} regions; min_labels is "
                                       f"{minimum}"}


def predict(config: Dict[str, Any], scheme_name: str, image, region,
            embedder=None) -> Optional[Dict[str, float]]:
    """Calibrated ``{label: p}`` for one region, or None when there is no
    usable classifier."""
    from potato.ai.decision_calibration import calibrate_distribution
    if not status(config, scheme_name)["ready"]:
        return None
    fitted = load(config, scheme_name)
    if fitted is None:
        return None
    s = settings(config)
    embed = embedder or default_embedder(s["model"])
    vector = embed([crop(image, region, float(s["context_ratio"]))])
    row = fitted["model"].predict_proba(vector)[0]
    raw = {str(c): float(p) for c, p in zip(fitted["model"].classes_, row)}
    return calibrate_distribution(raw, fitted["temperature"])


#: Most shapes checked per item and annotator, and the shortest gap between
#: two checks by one annotator, in seconds. Each check crops the image and
#: runs CLIP on this server.
MAX_CHECKS_PER_ITEM = 20
MIN_INTERVAL = 0.5
_last_check: Dict[str, float] = {}


def saved_shape(user_state, instance_id: str, scheme_name: str, object_id: str
                ) -> Optional[Dict[str, Any]]:
    """The annotator's saved shape with this id on the item, or None. Only a
    saved drawing is checked: a shape the page merely sends would let anyone
    ask the classifier about any box with any label."""
    try:
        labels = user_state.get_label_annotations(instance_id) or {}
    except Exception:  # noqa: BLE001
        return None
    for label, value in labels.items():
        if getattr(label, "get_schema", lambda: None)() != scheme_name \
                or label.get_name() != "_data":
            continue
        try:
            objects = json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            return None
        for obj in objects if isinstance(objects, list) else []:
            if isinstance(obj, dict) and str(obj.get("id")) == str(object_id):
                return obj
    return None


def may_check(user_state, user_id: str, instance_id: str, object_id: str,
              drawn: str) -> Optional[str]:
    """None when a check may run, else why not (already checked, cap, too fast)."""
    import time
    from potato.ai.exposure import exposures
    records = exposures(user_state, instance_id, "region_label")
    if any(r.get("object_id") == str(object_id) and r.get("drawn") == drawn for r in records):
        return "already checked"
    if len(records) >= MAX_CHECKS_PER_ITEM:
        return "item check cap"
    now = time.monotonic()
    with _lock:
        if now - _last_check.get(str(user_id), 0.0) < MIN_INTERVAL:
            return "throttled"
        _last_check[str(user_id)] = now
    return None


def chip(config: Dict[str, Any], scheme_name: str, image, region,
         embedder=None) -> Optional[Dict[str, Any]]:
    """``{label, p}`` to preselect, or None below ``confident``."""
    probs = predict(config, scheme_name, image, region, embedder)
    if not probs:
        return None
    label = max(probs, key=probs.get)
    if probs[label] < float(settings(config)["confident"]):
        return None
    return {"label": label, "p": round(probs[label], 4)}


def gate_verdict(config: Dict[str, Any], scheme_name: str, image, region, verdict,
                 embedder=None):
    """Keep a ``wrong_label`` verdict only when the classifier agrees the drawn
    label is unlikely; otherwise demote it to ``uncertain`` with a note."""
    if getattr(verdict, "verdict", None) != "wrong_label":
        return verdict
    probs = predict(config, scheme_name, image, region, embedder)
    if not probs:
        return verdict
    p_drawn = float(probs.get(str(region.label), 0.0))
    if p_drawn >= float(settings(config)["critique_below"]):
        verdict.verdict = "uncertain"
        verdict.rationale = ((verdict.rationale or "") + f" (The study's region classifier "
                             f"gives the drawn label {p_drawn:.0%}, so this is not queued.)"
                             ).strip()
    return verdict
