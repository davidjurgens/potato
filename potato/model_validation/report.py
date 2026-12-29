"""The model-validation report: a run against people, people against each other."""

from __future__ import annotations

import itertools
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Fewer items than this get no interval: a bootstrap over a handful of
#: items describes the handful, not the model.
MIN_ITEMS_FOR_CI = 10
MIN_POINTS_FOR_CALIBRATION = 10


# --------------------------------------------------------------------------
# People
# --------------------------------------------------------------------------

def _people(usm, item_ids: Sequence[str], span_schemes: Sequence[str] = (),
            only_question: bool = False,
            nothing_schemes: Sequence[str] = ()) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """``{item: {user: {scheme: stored values}}}`` for people (never machine
    raters), on the given items. ``span_schemes`` are read from the span
    store, which holds no labels: a person who only marked spans, or said
    there was nothing to mark, still answered (``span_answers``).
    ``nothing_schemes``: multiselects with ``nothing_option``, where a ticked
    "None of these apply" and no label is the empty answer ``{}``."""
    from potato.annotator_origin import is_machine
    from potato.server_utils.annotation_values import span_answers, user_values
    wanted = set(item_ids)
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for ustate in usm.get_all_users():
        try:
            if is_machine(ustate):
                continue
        except Exception:
            # An origin that cannot be read is not evidence of a person.
            logger.warning("model validation: could not read %r's origin; left out",
                           getattr(ustate, "user_id", "?"))
            continue
        uid = str(getattr(ustate, "user_id", ""))
        try:
            annotated = ustate.get_annotated_instance_ids()
        except Exception:
            annotated = wanted
        for iid in set(map(str, annotated)) & wanted:
            grouped = user_values(ustate, iid) if ustate.get_label_annotations(iid) else {}
            grouped.update(span_answers(ustate, iid, span_schemes, only_question))
            if nothing_schemes and hasattr(ustate, "get_nothing_schemas"):
                for name in set(nothing_schemes) & set(ustate.get_nothing_schemas(iid)):
                    grouped.setdefault(name, {})
            if grouped:
                out.setdefault(iid, {})[uid] = grouped
    return out


def _is_qc(item_id: str) -> bool:
    from potato.labeling_engine.integration.hooks import is_quality_control_item
    return is_quality_control_item(item_id)


def _answer(fam, scheme, grouped) -> Any:
    values = grouped.get(scheme.name)
    if values is None:
        return None
    value = fam.human_value(values)
    if value is None or value == "" or (isinstance(value, list) and not value and scheme.is_one_of_n):
        return None
    return value


# --------------------------------------------------------------------------
# Per-item records
# --------------------------------------------------------------------------

def _span_text(config, ism):
    """``(item id, field or None) -> the text span offsets index``, or None
    when it cannot be read. Offsets are code points, as Python counts them."""
    text_key = (config.get("item_properties") or {}).get("text_key", "text")

    def text_of(iid, fld):
        try:
            data = ism.get_item(iid).get_data() or {}
        except Exception:
            return None
        text = data.get(fld or text_key)
        return text if isinstance(text, str) else None
    return text_of


def _past_the_text(spans, iid, text_of) -> Optional[str]:
    for sp in spans or []:
        text = text_of(iid, sp.get("field")) if text_of else None
        ends = [sp["end"]] + [b for _a, b in sp.get("parts") or []]
        if text is not None and max(ends) > len(text):
            return (f"a span ends at character {max(ends)}, past the end of the "
                    f"{len(text)}-character text")
    return None


def _records(fam, scheme, run, people, items, text_of=None) -> List[Dict[str, Any]]:
    """One record per item the run made a prediction for. A prediction that
    is null, or that does not read as a value the scheme can hold, is the
    model abstaining or answering outside the scheme: it is kept and counts
    as wrong against every person, as a wrong label would. Items the run has
    no entry for at all are not its predictions; ``_coverage`` counts them."""
    out = []
    for iid in items:
        key = (iid, scheme.name)
        if key not in run.payloads:
            continue
        payload = run.payloads[key]
        pred = fam.from_payload(payload)
        unresolved = None
        if payload is None:
            unresolved = "abstained (null)"
        elif pred.value is None:
            unresolved = pred.problem or "not readable as an answer for this scheme"
        else:
            coerced, why = fam.coerce(pred.value)
            if coerced is None:
                unresolved = why or "not a value the scheme can hold"
                pred.value = None
            else:
                pred.value = coerced
                past = _past_the_text(coerced, iid, text_of) if fam.kind == "span" else None
                if past:
                    unresolved, pred.value = past, None
        if pred.confidence is None and key in run.confidences:
            pred.confidence = run.confidences[key]
        humans = {}
        for uid, grouped in (people.get(iid) or {}).items():
            value = _answer(fam, scheme, grouped)
            if value is not None:
                humans[uid] = value
        rec = {"id": iid, "pred": pred, "humans": humans, "model": [], "pairs": [],
               "unresolved": unresolved}
        for uid, value in humans.items():
            ok = pred.value is not None and fam.correct(pred.value, value)
            loss = fam.loss(pred.value, value) if pred.value is not None else 1.0
            rec["model"].append({"user": uid, "loss": float(loss), "correct": bool(ok)})
        for (u1, v1), (u2, v2) in itertools.combinations(sorted(humans.items()), 2):
            rec["pairs"].append({"users": [u1, u2], "loss": float(fam.loss(v1, v2)),
                                 "correct": bool(fam.correct(v1, v2))})
        out.append(rec)
    return out


def _coverage(fam, scheme, run, people, items) -> Dict[str, Any]:
    """How many items people answered that the run made no prediction for.
    Accuracy is over the predicted ones only, so a run that predicts only
    the easy items is visible here rather than flattered."""
    answered = [iid for iid in items
                if any(_answer(fam, scheme, g) is not None for g in (people.get(iid) or {}).values())]
    predicted = [iid for iid in answered if (iid, scheme.name) in run.payloads]
    return {"items_people_answered": len(answered), "of_them_predicted": len(predicted),
            "coverage": (len(predicted) / len(answered)) if answered else None}


def _mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def _item_stats(r) -> Dict[str, Optional[float]]:
    """An item's comparisons averaged, so the item counts once."""
    return {"m_acc": _mean(c["correct"] for c in r["model"]),
            "m_agr": (1 - _mean(c["loss"] for c in r["model"])) if r["model"] else None,
            "c_acc": _mean(c["correct"] for c in r["pairs"]),
            "c_agr": (1 - _mean(c["loss"] for c in r["pairs"])) if r["pairs"] else None}


def _summary(records) -> Dict[str, Any]:
    """Headline numbers over a set of item records: each item counts once,
    its comparisons averaged. The model's numbers are over the items one or
    more people answered; the ceiling's, and the gap, over those two or more
    people answered."""
    stats = [_item_stats(r) for r in records]
    model = [x for x in stats if x["m_acc"] is not None]
    ceil = [x for x in stats if x["c_acc"] is not None]
    both = [x for x in model if x["c_acc"] is not None]
    return {"n_items": len(records), "n_items_with_people": len(model),
            "n_items_with_two_people": len(ceil),
            "n_unresolved_predictions": sum(1 for r in records if r.get("unresolved")),
            "model_accuracy": _mean(x["m_acc"] for x in model),
            "model_agreement": _mean(x["m_agr"] for x in model),
            "ceiling_accuracy": _mean(x["c_acc"] for x in ceil),
            "ceiling_agreement": _mean(x["c_agr"] for x in ceil),
            "accuracy_gap_to_ceiling": _mean(x["m_acc"] - x["c_acc"] for x in both) if both else None}


def _bootstrap(records, n_boot: int, seed: int) -> Dict[str, Any]:
    """95% percentile intervals over items. Each statistic is resampled over
    the items it is computed on, and gets an interval only when there are at
    least ``MIN_ITEMS_FOR_CI`` of them."""
    if n_boot <= 0:
        return {}
    import numpy as np
    stats = [_item_stats(r) for r in records]
    columns = {
        "model_accuracy": [x["m_acc"] for x in stats if x["m_acc"] is not None],
        "model_agreement": [x["m_agr"] for x in stats if x["m_agr"] is not None],
        "ceiling_accuracy": [x["c_acc"] for x in stats if x["c_acc"] is not None],
        "accuracy_gap_to_ceiling": [x["m_acc"] - x["c_acc"] for x in stats
                                    if x["m_acc"] is not None and x["c_acc"] is not None],
    }
    rng = np.random.default_rng(seed)
    out = {}
    for key, values in columns.items():
        if len(values) < MIN_ITEMS_FOR_CI:
            continue
        arr = np.asarray(values, dtype=float)
        means = arr[rng.integers(0, len(arr), (n_boot, len(arr)))].mean(axis=1)
        lo, hi = np.quantile(means, [0.025, 0.975])
        out[key] = [float(lo), float(hi)]
    return out


# --------------------------------------------------------------------------
# Family detail
# --------------------------------------------------------------------------

def _per_class(confusion: Dict[str, Dict[str, float]], classes: Sequence[str]) -> Dict[str, Any]:
    """Precision, recall and F1 per class from a weighted confusion matrix
    ``{predicted: {human: weight}}``."""
    rows = {}
    f1s = []
    for c in classes:
        tp = confusion.get(c, {}).get(c, 0.0)
        pred_c = sum(confusion.get(c, {}).values())
        true_c = sum(confusion.get(p, {}).get(c, 0.0) for p in confusion)
        p = tp / pred_c if pred_c else None
        r = tp / true_c if true_c else None
        f1 = 2 * p * r / (p + r) if p is not None and r is not None and p + r else (
            0.0 if (pred_c or true_c) else None)
        rows[c] = {"precision": p, "recall": r, "f1": f1, "support": round(true_c, 6)}
        if f1 is not None and true_c:
            f1s.append(f1)
    return {"per_class": rows, "macro_f1": _mean(f1s)}


def _detail(fam, scheme, records, seed: int = 0) -> Dict[str, Any]:
    kind = fam.kind
    if kind in ("nominal", "ordinal"):
        classes = list(scheme.labels)
        confusion: Dict[str, Dict[str, float]] = {}
        steps = []
        for r in records:
            k = len(r["humans"])
            for uid, human in r["humans"].items():
                pred = r["pred"].value
                p = str(pred) if pred is not None else "(none)"
                confusion.setdefault(p, {})
                confusion[p][str(human)] = confusion[p].get(str(human), 0.0) + 1.0 / k
                if kind == "ordinal" and pred is not None:
                    try:
                        steps.append((abs(classes.index(str(pred)) - classes.index(str(human))), 1.0 / k))
                    except ValueError:
                        pass
        out = {"confusion": {p: {h: round(w, 6) for h, w in row.items()} for p, row in confusion.items()},
               **_per_class(confusion, classes or sorted({h for row in confusion.values() for h in row}))}
        if kind == "ordinal" and steps:
            out["mean_absolute_error_steps"] = sum(s * w for s, w in steps) / sum(w for _, w in steps)
        return out
    if kind == "multilabel":
        counts: Dict[str, Dict[str, float]] = {}
        for r in records:
            k = len(r["humans"])
            pred = set(r["pred"].value or [])
            for human in r["humans"].values():
                human = set(human or [])
                for label in pred | human:
                    row = counts.setdefault(label, {"tp": 0.0, "fp": 0.0, "fn": 0.0})
                    if label in pred and label in human:
                        row["tp"] += 1.0 / k
                    elif label in pred:
                        row["fp"] += 1.0 / k
                    else:
                        row["fn"] += 1.0 / k
        per = {}
        for label, c in sorted(counts.items()):
            p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
            rr = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
            f1 = 2 * p * rr / (p + rr) if p and rr else 0.0
            per[label] = {"precision": p, "recall": rr, "f1": f1,
                          **{k: round(v, 6) for k, v in c.items()}}
        return {"per_label": per, "macro_f1": _mean(v["f1"] for v in per.values())}
    if kind == "continuous":
        errs = []
        for r in records:
            k = len(r["humans"])
            for human in r["humans"].values():
                try:
                    errs.append((abs(float(r["pred"].value) - float(human)), 1.0 / k))
                except (TypeError, ValueError):
                    pass
        if not errs:
            return {}
        return {"mean_absolute_error": sum(e * w for e, w in errs) / sum(w for _, w in errs),
                "tolerance": fam.tolerance}
    if kind == "span":
        return _spans(records)
    if kind == "geometry" and scheme.annotation_type == "image_annotation":
        return _average_precision(records, seed)
    if scheme.annotation_type == "spatial_annotation":
        return _nuscenes(records, seed)
    if scheme.annotation_type == "tiered_annotation":
        return _music(scheme, records)
    if kind == "gene_model":
        return _gene_levels(records)
    return {}


def _gene_levels(records) -> Dict[str, Any]:
    """gffcompare's levels, pooled over items: the model against each person
    (the person is the reference: sensitivity is the share of the person's
    exons, introns, ... the model found), and people against each other
    (F1, neither side being the reference). Each item weighs the same,
    whatever its number of people: a pair's counts are weighted 1/k over the
    item's k pairs, as the other families weigh people. ``gene_presence`` is
    how often the model and a person agree on whether there is a gene."""
    from potato.genomics.gene_structure import compare
    from potato.server_utils.iaa.gene_models import LEVELS

    def pool(pairs):
        counts = {level: [0.0, 0.0, 0.0, 0.0] for level in LEVELS}
        for ref, qry, w in pairs:
            if not ref and not qry:
                continue
            out = compare(ref, qry)
            for level in LEVELS:
                c = counts[level]
                c[0] += w * out[level]["matched_reference"]
                c[1] += w * out[level]["n_reference"]
                c[2] += w * out[level]["matched_query"]
                c[3] += w * out[level]["n_query"]
        res = {}
        for level, (mr, nr, mq, nq) in counts.items():
            sn = mr / nr if nr else None
            pr = mq / nq if nq else None
            f1 = 2 * sn * pr / (sn + pr) if sn and pr else (0.0 if sn is not None and pr is not None
                                                             else None)
            res[level] = {"sensitivity": sn, "precision": pr, "f1": f1,
                          "n_reference": round(nr, 6), "n_predicted": round(nq, 6)}
        return res

    model_pairs, people_pairs, presence = [], [], []
    for r in records:
        pred = r["pred"].value
        k = len(r["humans"])
        for human in r["humans"].values():
            if pred is not None:
                model_pairs.append((human, pred, 1.0 / k))
                presence.append((1.0 if bool(pred) == bool(human) else 0.0, 1.0 / k))
        pairs = list(itertools.combinations(sorted(r["humans"].items()), 2))
        for (_u1, h1), (_u2, h2) in pairs:
            people_pairs.append((h1, h2, 1.0 / len(pairs)))
    weight = sum(w for _p, w in presence)
    return {"levels": pool(model_pairs), "people_levels": pool(people_pairs),
            "gene_presence": sum(p * w for p, w in presence) / weight if weight else None}


def _prf(tp: float, n_pred: float, n_ref: float) -> Dict[str, Any]:
    p = tp / n_pred if n_pred else None
    r = tp / n_ref if n_ref else None
    f1 = 2 * tp / (n_pred + n_ref) if n_pred + n_ref else None
    return {"precision": p, "recall": r, "f1": f1}


def _spans(records) -> Dict[str, Any]:
    """Span precision, recall and F1, micro-averaged over spans, model
    against people and people against each other.

    Each item's comparisons carry weight 1/k (k people, or k pairs), as the
    headline does, so an item labelled by five people counts once. Exact
    needs the same characters and label; overlap pairs spans one-to-one
    that share a character and a label (the agreement report's partial
    F1). Per label is exact."""
    from potato.labeling_engine.families import span_matches

    def tally(pairs):
        """pairs: [(estimate, reference, weight)]"""
        t = {"exact": [0.0, 0.0, 0.0], "overlap": [0.0, 0.0, 0.0]}
        labels: Dict[str, list] = {}
        for est, ref, w in pairs:
            est, ref = est or [], ref or []
            for mode in ("exact", "overlap"):
                t[mode][0] += w * span_matches(est, ref, overlap=(mode == "overlap"))
                t[mode][1] += w * len(est)
                t[mode][2] += w * len(ref)
            for label in {s["label"] for s in est} | {s["label"] for s in ref}:
                e = [s for s in est if s["label"] == label]
                r = [s for s in ref if s["label"] == label]
                row = labels.setdefault(label, [0.0, 0.0, 0.0])
                row[0] += w * span_matches(e, r)
                row[1] += w * len(e)
                row[2] += w * len(r)
        return t, labels

    model_pairs, people_pairs = [], []
    for r in records:
        k = len(r["humans"])
        for human in r["humans"].values():
            model_pairs.append((r["pred"].value, human, 1.0 / k))
        if r["pairs"]:
            humans = sorted(r["humans"].items())
            n = len(r["pairs"])
            for i in range(len(humans)):
                for j in range(i + 1, len(humans)):
                    people_pairs.append((humans[i][1], humans[j][1], 1.0 / n))
    if not model_pairs:
        return {}
    model, labels = tally(model_pairs)
    people, _ = tally(people_pairs)
    per = {}
    for label, (tp, n_pred, n_ref) in sorted(labels.items()):
        per[label] = {**_prf(tp, n_pred, n_ref), "support": round(n_ref, 6),
                      "predicted": round(n_pred, 6)}
    # A label only the model used has F1 0 and counts, as a missed one does.
    f1s = [v["f1"] for v in per.values() if v["f1"] is not None]
    out = {}
    if not model["exact"][1] and not model["exact"][2]:
        out["note"] = ("neither the model nor anyone marked a span on these items, so every "
                       "item matches and there is no span to compute F1 over")
    return {**out, "span_f1": {mode: {"model_vs_people": _prf(*model[mode]),
                               # F1 only: which of two people is the reference
                               # is arbitrary, and so would precision be.
                               "people_vs_people": ({"f1": _prf(*people[mode])["f1"]}
                                                    if people_pairs else None)}
                        for mode in ("exact", "overlap")},
            "per_label": per, "macro_f1": _mean(f1s)}


#: How many times each item's reference person is redrawn for AP.
AP_DRAWS = 50


def _average_precision(records, seed: int = 0) -> Dict[str, Any]:
    """COCO-style AP of the model's scored boxes against one person per item.

    AP needs one ground truth per item. Pooling every person's answer would
    count an item with k people k times, and a person who drew nothing would
    turn the model's boxes into k false positives. So each item's reference
    is one of its people, drawn at random (seeded), and the AP is averaged
    over ``AP_DRAWS`` draws; with one person per item there is one draw.
    People give no scores, so there is no AP ceiling: compare the model's
    accuracy with the ceiling instead."""
    import random
    from potato.server_utils.iaa.detection_ap import mean_average_precision
    preds, scored, people = {}, 0, {}
    for r in records:
        if not r["humans"]:
            continue
        objs = []
        confs = r["pred"].object_confidences or []
        for i, obj in enumerate(r["pred"].value or []):
            o = dict(obj)
            if i < len(confs) and confs[i] is not None:
                o["score"] = confs[i]
                scored += 1
            objs.append(o)
        preds[r["id"]] = objs
        people[r["id"]] = sorted(r["humans"].items())
    if not people:
        return {}
    draws = AP_DRAWS if any(len(p) > 1 for p in people.values()) else 1
    rng = random.Random(seed)
    results = []
    for _ in range(draws):
        truth = {iid: list(rng.choice(p)[1] or []) for iid, p in people.items()}
        results.append(mean_average_precision(preds, truth))

    def avg(key):
        vals = [x.get(key) for x in results if x.get(key) is not None]
        return _mean(vals)
    classes = sorted({c for x in results for c in (x.get("per_class") or {})})
    maps = [x["mAP_50"] for x in results if x.get("mAP_50") is not None]
    sd = None
    if len(maps) > 1:
        m = sum(maps) / len(maps)
        sd = (sum((v - m) ** 2 for v in maps) / (len(maps) - 1)) ** 0.5
    out = {"mAP_50": avg("mAP_50"), "mAP_50_95": avg("mAP_50_95"), "mAP_50_draw_sd": sd,
           "n_predictions": results[0].get("n_predictions"), "reference_draws": draws,
           "per_class_ap_50": {c: _mean(v for x in results
                                         for v in [((x.get("per_class") or {}).get(c) or {}).get("0.5")]
                                         if v is not None) for c in classes}}
    if not scored and any(preds.values()):
        out["note"] = "no box carries a score, so every box ranks equally and AP is approximate"
    return out


def _nuscenes(records, seed: int = 0) -> Dict[str, Any]:
    """nuScenes-style centre-distance AP and true-positive errors for 3D
    boxes (iaa/nuscenes_metrics), against one person per item as the image
    AP is, averaged over draws; a sequence is scored frame by frame."""
    import random
    from potato.server_utils.iaa.nuscenes_metrics import (boxes_by_frame, detection_measures,
                                                          tracking_measures)
    preds, people, pred_shape = {}, {}, {}
    for r in records:
        if not r["humans"]:
            continue
        frames = boxes_by_frame(r["pred"].value or [], r["pred"].object_confidences or [])
        for frame, boxes in frames.items():
            preds[(r["id"], frame)] = boxes
        if r["pred"].value:
            pred_shape[r["id"]] = None in frames
        people[r["id"]] = sorted(r["humans"].items())
    if not people:
        return {}
    draws = AP_DRAWS if any(len(p) > 1 for p in people.values()) else 1
    rng = random.Random(seed)
    results = []
    mismatched = set()
    tracking = []
    seq_preds = {k: v for k, v in preds.items() if k[1] is not None}
    for _ in range(draws):
        truth = {}
        for iid, p in people.items():
            frames = boxes_by_frame(rng.choice(p)[1] or [])
            for frame, boxes in frames.items():
                truth[(iid, frame)] = boxes
            # A single-cloud answer (frame None) never meets a sequence's
            # frames: those items' boxes are all misses.
            if iid in pred_shape and any(b for b in frames.values()) \
                    and pred_shape[iid] != (None in frames):
                mismatched.add(iid)
        results.append(detection_measures(preds, truth))
        seq_truth = {k: v for k, v in truth.items() if k[1] is not None}
        if seq_truth:
            # Tracks are scored on sequences only: a single cloud has none.
            tracking.append(tracking_measures(seq_preds, seq_truth))

    def avg(key):
        return _mean(x[key] for x in results if x.get(key) is not None)
    classes = sorted({c for x in results for c in x["per_class"]})
    return {"nuscenes": {
        "mAP": avg("mAP"), "ate": avg("ate"), "ase": avg("ase"), "aoe": avg("aoe"),
        "nds_subset": avg("nds_subset"), "thresholds_m": results[0]["thresholds_m"],
        "reference_draws": draws,
        "per_class_ap": {c: _mean(x["per_class"][c]["mean_ap"] for x in results
                                  if c in x["per_class"]) for c in classes},
        **({"amota": _mean(t["amota"] for t in tracking if t["amota"] is not None)}
           if tracking else {}),
        **({"note": "%d item(s) pair a single-cloud answer with a sequence, so their boxes "
                    "cannot match" % len(mismatched)} if mismatched else {})}}


def _music(scheme, records) -> Dict[str, Any]:
    """The music measures (potato.music.metrics) for a tiered scheme with
    music tiers: the model against each person, and people against each
    other, averaged per tier and measure."""
    from potato.music.formats import music_tiers
    from potato.music.metrics import compare
    if not music_tiers(scheme.raw):
        return {}
    sums: Dict[str, Dict[str, Dict[str, List[float]]]] = {}

    def add(kind, ref, est):
        for tier, scores in compare(scheme.raw, ref, est).items():
            if not scores.get("n_reference") or (kind == "human_vs_human" and not scores.get("n_estimate")):
                continue
            for metric, value in scores.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool) \
                        and not metric.startswith("n_"):
                    sums.setdefault(tier, {}).setdefault(kind, {}).setdefault(metric, []).append(value)

    for r in records:
        raw_pred = r.get("raw_pred")
        raw_humans = r.get("raw_humans") or {}
        if raw_pred is not None:
            for uid, human in raw_humans.items():
                add("model_vs_human", human, raw_pred)
        for (u1, h1), (u2, h2) in itertools.combinations(sorted(raw_humans.items()), 2):
            add("human_vs_human", h1, h2)
    return {"music": {tier: {kind: {m: _mean(v) for m, v in metrics.items()}
                             for kind, metrics in kinds.items()}
                      for tier, kinds in sums.items()}}


# --------------------------------------------------------------------------
# Calibration
# --------------------------------------------------------------------------

def _calibration(records, n_boot: int = 0, seed: int = 0) -> Dict[str, Any]:
    """Reliability of the item confidence: ECE over 10 equal-width bins
    ([0, 0.1), [0.1, 0.2), ..., [0.9, 1.0], as labeling_engine.calibrate
    bins them), the Brier score, and the bins. "Correct" is the share of
    the item's people the model agrees with."""
    points = [(r["pred"].confidence, _mean(c["correct"] for c in r["model"]))
              for r in records if r["model"]]
    with_conf = [(c, ok) for c, ok in points if c is not None]
    out: Dict[str, Any] = {"coverage": (len(with_conf) / len(points)) if points else None,
                           "n": len(with_conf)}
    if len(with_conf) < MIN_POINTS_FOR_CALIBRATION:
        if points:
            out["note"] = (f"{len(with_conf)} item(s) have a confidence; calibration needs "
                           f"{MIN_POINTS_FOR_CALIBRATION}")
        return out
    from potato.labeling_engine.calibrate.metrics import (
        brier_score, ece_bootstrap_ci, expected_calibration_error, reliability_bins)
    conf = [c for c, _ in with_conf]
    correct = [ok for _, ok in with_conf]
    out.update({"ece": expected_calibration_error(conf, correct),
                "brier": brier_score(conf, correct),
                "bins": reliability_bins(conf, correct)})
    if n_boot > 0:
        ci = ece_bootstrap_ci(conf, correct, n_boot=n_boot, level=0.95, seed=seed)
        if ci:
            out["ece_ci"] = list(ci)
    return out


# --------------------------------------------------------------------------
# Slices and comparison
# --------------------------------------------------------------------------

def _number(value: Any) -> Optional[float]:
    """A finite number from a number or numeric text; None for anything else,
    NaN and bools included."""
    import math
    if isinstance(value, bool) or value is None:
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _slice_key(value: Any, cuts: Optional[List[float]]) -> str:
    if cuts is not None:
        x = _number(value)
        if x is None:
            return "(missing)"
        lo = None
        for cut in cuts:
            if x <= cut:
                return f"<= {cut:g}" if lo is None else f"{lo:g} to {cut:g}"
            lo = cut
        return f"> {cuts[-1]:g}"
    if value is None or value == "" or (isinstance(value, float) and value != value):
        return "(missing)"
    return str(value)


def _slices(records, ism, field: str) -> Dict[str, Any]:
    """The headline numbers per value of an item field. A field whose values
    are numbers (or numeric text) with more than 8 distinct values is split
    at its quartiles; NaN and blanks are "(missing)"."""
    from .runs import _item_data
    values = {r["id"]: _item_data(ism, r["id"]).get(field) for r in records}
    numbers = [_number(v) for v in values.values()]
    present = [v for v in values.values()
               if v not in (None, "") and not (isinstance(v, float) and v != v)]
    cuts = None
    finite = [x for x in numbers if x is not None]
    # Mostly numbers (at least 80% of the values given) with more than 8
    # distinct ones: quartiles, and the rest go to "(other)".
    if present and len(finite) >= 0.8 * len(present) and len(set(finite)) > 8:
        import numpy as np
        cuts = sorted({float(q) for q in np.quantile(finite, [0.25, 0.5, 0.75])})
    groups: Dict[str, List[dict]] = {}
    for r in records:
        v = values[r["id"]]
        key = _slice_key(v, cuts)
        if cuts is not None and key == "(missing)" and v not in (None, "") \
                and not (isinstance(v, float) and v != v):
            key = "(other)"
        groups.setdefault(key, []).append(r)
    out = {"field": field, "quartiles": cuts is not None,
           "slices": {k: _summary(v) for k, v in sorted(groups.items())}}
    if "(other)" in groups:
        out["note"] = (f"{len(groups['(other)'])} item(s) have a {field} that is not a number "
                       f"and are grouped as (other)")
    return out


def _compare(records_a, records_b, n_boot, seed) -> Dict[str, Any]:
    """Accuracy of two runs on the items both have and people answered, with
    a paired bootstrap interval on the difference (b minus a)."""
    a = {r["id"]: _mean(c["correct"] for c in r["model"]) for r in records_a if r["model"]}
    b = {r["id"]: _mean(c["correct"] for c in r["model"]) for r in records_b if r["model"]}
    common = sorted(set(a) & set(b))
    if not common:
        return {"n_items": 0, "note": "the two runs have no item in common that people answered"}
    diff = [b[i] - a[i] for i in common]
    out = {"n_items": len(common), "accuracy_a": _mean(a[i] for i in common),
           "accuracy_b": _mean(b[i] for i in common), "difference": _mean(diff)}
    if len(common) >= MIN_ITEMS_FOR_CI and n_boot > 0:
        import numpy as np
        rng = np.random.default_rng(seed)
        arr = np.asarray(diff)
        means = [float(arr[rng.integers(0, len(arr), len(arr))].mean()) for _ in range(n_boot)]
        out["difference_ci"] = [float(x) for x in np.quantile(means, [0.025, 0.975])]
    return out


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

def _scheme_specs(config, run, schemes):
    from potato.labeling_engine.schemes import SchemeSpec
    covered = {s for _, s in run.payloads}
    out = []
    for raw in config.get("annotation_schemes") or []:
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        if raw["name"] not in covered or (schemes and raw["name"] not in schemes):
            continue
        try:
            out.append(SchemeSpec.from_scheme(raw))
        except Exception as exc:  # a scheme the engine cannot read is reported, not fatal
            logger.warning("model validation: scheme %r skipped: %s", raw.get("name"), exc)
    return out


def _served_info(ism, iid) -> Optional[Dict[str, Any]]:
    try:
        data = ism.get_item(iid).get_data() or {}
    except Exception:
        return None
    info = data.get("_served")
    if not isinstance(info, dict):
        return None
    try:
        prob = float(info.get("inclusion_prob"))
    except (TypeError, ValueError):
        return None
    if not 0.0 < prob <= 1.0:
        return None
    return {"prob": prob, "stratum": str(info.get("stratum") or ""),
            "revision": str(info.get("revision") or "")}


def _served(records, ism) -> Optional[Dict[str, Any]]:
    """Accuracy on the traffic a served model saw, from the requests
    ``potato serve-model`` kept.

    Every kept request carries the probability it had of being kept: the
    audit rate for a random draw, 1 for a low-confidence answer. Weighting
    each labelled item by one over that probability (the Hajek ratio
    estimator) estimates accuracy over all requests, where the plain mean
    would be pulled down by the doubtful answers that were kept every time.
    Grouped by model revision, since a redeployed model is another model."""
    by_rev: Dict[str, List[Tuple[float, float, str]]] = {}
    for r in records:
        if not r["model"]:
            continue
        info = _served_info(ism, r["id"])
        if info is None:
            continue
        acc = _mean(c["correct"] for c in r["model"])
        by_rev.setdefault(info["revision"], []).append((1.0 / info["prob"], acc,
                                                        info["stratum"]))
    if not by_rev:
        return None
    out = {}
    for rev, rows in sorted(by_rev.items()):
        weight = sum(w for w, _a, _s in rows)
        audit = [a for _w, a, s in rows if s == "audit"]
        strata: Dict[str, int] = {}
        for _w, _a, s in rows:
            strata[s] = strata.get(s, 0) + 1
        out[rev or "unknown"] = {
            "n_items": len(rows), "by_stratum": strata,
            "estimated_requests": round(weight, 1),
            "weighted_accuracy": sum(w * a for w, a, _s in rows) / weight,
            "audit_accuracy": _mean(audit),
            "unweighted_accuracy": _mean(a for _w, a, _s in rows)}
    return out


def _scheme_report(config, ism, scheme, run, people, items, *, slice_field, n_boot, seed):
    from potato.labeling_engine.families import family_for
    fam = family_for(scheme)
    if fam.kind == "unsupported":
        return {"family": "unsupported",
                "note": f"{scheme.annotation_type} has no agreement measure to score a model with"}
    records = _records(fam, scheme, run, people, items, _span_text(config, ism))
    if scheme.annotation_type == "tiered_annotation":
        from potato.export.textgrid_exporter import tiered_payload
        for r in records:
            r["raw_pred"] = tiered_payload(run.payloads.get((r["id"], scheme.name)))
            r["raw_humans"] = {uid: tiered_payload((people[r["id"]][uid] or {}).get(scheme.name))
                               for uid in r["humans"]}
    out = {"family": fam.kind, "tolerance": fam.tolerance, **_summary(records),
           "coverage": _coverage(fam, scheme, run, people, items),
           "intervals": _bootstrap(records, n_boot, seed),
           "detail": _detail(fam, scheme, records, seed),
           "calibration": _calibration(records, n_boot, seed)}
    notes = []
    if fam.kind == "span":
        notes.append("An item counts as a match when the model marked exactly the spans the "
                     "person did, with the same labels; span F1 below gives partial credit")
    unresolved = [r for r in records if r.get("unresolved")]
    if unresolved:
        reasons: Dict[str, int] = {}
        for r in unresolved:
            reasons[r["unresolved"]] = reasons.get(r["unresolved"], 0) + 1
        # A reason can name the span or value that failed, so they can all
        # differ: the commonest few, and how many more.
        top = sorted(reasons.items(), key=lambda kv: -kv[1])
        shown = "; ".join(f"{n} {why}" for why, n in top[:3])
        if len(top) > 3:
            shown += f"; and {sum(n for _w, n in top[3:])} more"
        notes.append(f"{len(unresolved)} prediction(s) did not read as an answer for this scheme "
                     f"and count as wrong: " + shown)
    if notes:
        out["notes"] = notes
    if slice_field:
        out["by_slice"] = _slices(records, ism, slice_field)
    served = _served(records, ism)
    if served:
        out["served"] = served
    out["_records"] = records
    return out


def build_report(config: Dict[str, Any], usm, ism, run_key: str, *,
                 schemes: Optional[Sequence[str]] = None, slice_field: Optional[str] = None,
                 compare_key: Optional[str] = None, n_boot: int = 1000,
                 seed: int = 0, per_item: bool = False) -> Dict[str, Any]:
    """The validation report for one model run, scheme by scheme.

    ``n_boot`` 0 skips the intervals. ``per_item`` keeps each item's model
    answer, people's answers and losses in the result (for the CSV export).
    A scheme whose scoring fails is reported with the error, and the others
    are still scored."""
    from .runs import load_run
    run = load_run(config, ism, run_key)
    # Every item people could have answered: the run's own predictions are
    # scored, and coverage counts the answered items it did not predict.
    items = [str(i) for i in ism.get_instance_ids()
             if str(i) not in run.excluded and not _is_qc(str(i))]
    from potato.labeling_engine.families import SPAN_TYPES
    all_schemes = [s for s in config.get("annotation_schemes") or [] if isinstance(s, dict)]
    from potato.server_utils.schemas.nothing_option import opt_in_nothing_names
    people = _people(usm, items, [str(s.get("name")) for s in all_schemes
                                  if s.get("annotation_type") in SPAN_TYPES],
                     only_question=len(all_schemes) == 1,
                     nothing_schemes=opt_in_nothing_names(all_schemes))
    other = load_run(config, ism, compare_key) if compare_key else None
    report: Dict[str, Any] = {"run": run.card(), "schemes": {}}
    # The run's predictions that can be scored: not on QC items, not on its
    # own training items.
    report["run"]["n_predictions"] = sum(
        1 for (iid, _s) in run.payloads if iid not in run.excluded and not _is_qc(iid))
    if other is not None:
        report["compare_with"] = other.card()
    for scheme in _scheme_specs(config, run, schemes):
        try:
            entry = _scheme_report(config, ism, scheme, run, people, items,
                                   slice_field=slice_field, n_boot=n_boot, seed=seed)
            records = entry.pop("_records", [])
            if other is not None and entry.get("family") != "unsupported":
                from potato.labeling_engine.families import family_for
                other_items = [i for i in items if i not in other.excluded]
                other_records = _records(family_for(scheme), scheme, other, people, other_items,
                                         _span_text(config, ism))
                entry["comparison"] = _compare(records, other_records, n_boot, seed)
        except Exception as exc:
            logger.exception("model validation: scoring %r failed", scheme.name)
            report["schemes"][scheme.name] = {"family": "error",
                                              "note": f"scoring failed: {type(exc).__name__}: {exc}"}
            continue
        if per_item:
            entry["per_item"] = [{
                "instance_id": r["id"],
                "prediction": r["pred"].value, "confidence": r["pred"].confidence,
                "unresolved": r.get("unresolved"), "people": r["humans"],
                "model_vs_people": r["model"], "people_vs_people": r["pairs"]} for r in records]
        report["schemes"][scheme.name] = entry
    if not report["schemes"]:
        report["note"] = ("the run has no predictions for any scheme in this config"
                          + (f" among {list(schemes)}" if schemes else ""))
    return report
