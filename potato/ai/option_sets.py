"""
Conformal option sets on the annotation page (decision_assist.option_sets).

For a single-choice scheme (radio, select) with at least ``min_options``
options, the page outlines a set of options that holds the annotator's answer
with probability ``coverage``, after their first answer by default
(``show: after_answer``) or from the start (``show: before``). The set comes
from the study's decision model and a threshold fitted on the study's own
unassisted answers (potato/ai/conformal.py), so it is off until
``min_coverage_labels`` of them exist, and off again if coverage on later
answers drops below the target.

Refitting: the threshold is fitted when first needed and again each time the
unassisted answers grow by REFIT_GROWTH. Before each refit, the previous
threshold is scored on the answers that arrived since it was fitted: those
are the out-of-sample checks the coverage monitor runs on.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional

from potato.ai import conformal

logger = logging.getLogger(__name__)

SCHEME_TYPES = ("radio", "select")
SHOWS = ("after_answer", "before")
DEFAULTS = {"enabled": False, "schemes": None, "coverage": 0.9, "min_options": 4,
            "show": "after_answer", "score": "lac", "min_coverage_labels": 100}
#: Refit once the unassisted answers have grown by this share.
REFIT_GROWTH = 0.25
#: A fit is reused this long before the answers are counted again: counting
#: reads every annotator's state.
RECHECK_SECONDS = 60.0


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("option_sets") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("option_sets")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.option_sets must be a mapping")
    coverage = raw.get("coverage", DEFAULTS["coverage"])
    if isinstance(coverage, bool) or not isinstance(coverage, (int, float)) \
            or not 0.5 <= coverage <= 0.99:
        raise ValueError("decision_assist.option_sets.coverage must be from 0.5 to 0.99")
    for key in ("min_options", "min_coverage_labels"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, int) or value < 2:
            raise ValueError(f"decision_assist.option_sets.{key} must be a whole number of at "
                             f"least 2")
    if raw.get("show", "after_answer") not in SHOWS:
        raise ValueError(f"decision_assist.option_sets.show must be one of {', '.join(SHOWS)}")
    if raw.get("score", "lac") not in conformal.SCORES:
        raise ValueError(f"decision_assist.option_sets.score must be one of "
                         f"{', '.join(conformal.SCORES)}")
    schemes = raw.get("schemes")
    if schemes is not None:
        known = {x.get("name"): x for x in config.get("annotation_schemes") or []
                 if isinstance(x, dict)}
        if not isinstance(schemes, list):
            raise ValueError("decision_assist.option_sets.schemes must be a list of scheme names")
        for name in schemes:
            if name not in known:
                raise ValueError(f"decision_assist.option_sets.schemes names '{name}', which is "
                                 f"not an annotation scheme")
            if known[name].get("annotation_type") not in SCHEME_TYPES:
                raise ValueError(f"decision_assist.option_sets: scheme '{name}' is "
                                 f"{known[name].get('annotation_type')}; sets cover "
                                 f"{', '.join(SCHEME_TYPES)}")


def eligible(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    s = settings(config)
    out = []
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") not in SCHEME_TYPES:
            continue
        if s["schemes"] is not None and scheme.get("name") not in s["schemes"]:
            continue
        if len(scheme.get("labels") or []) < s["min_options"]:
            continue
        out.append(scheme)
    return out


class OptionSets:
    """Per-scheme thresholds, refitted as unassisted answers come in."""

    def __init__(self, config: Dict[str, Any], assist):
        self.config = config
        self.assist = assist
        self.settings = settings(config)
        self._fits: Dict[str, Dict[str, Any]] = {}
        self._checks: Dict[str, List[int]] = {}
        self._lock = threading.Lock()

    def _pairs(self, scheme: str, user_states: Dict[str, Any]):
        from potato.ai.decision_assist import unassisted_labels
        rows = unassisted_labels(self.config, user_states, scheme)
        if not rows:
            return []
        answers = self.assist.predict_many(sorted({iid for _u, iid, _l in rows}), scheme)
        return [((u, iid), answers[iid][scheme].probabilities, label) for u, iid, label in rows
                if answers.get(iid) and scheme in answers[iid]]

    def refresh(self, scheme: str, user_states: Dict[str, Any]) -> Dict[str, Any]:
        """The scheme's fit, refitted when the unassisted answers have grown."""
        import time
        with self._lock:
            fit = self._fits.get(scheme)
        if fit is not None and time.time() - fit["checked_at"] < RECHECK_SECONDS:
            return fit
        rows = self._pairs(scheme, user_states)
        if fit is not None and len(rows) < fit["n_rows"] * (1 + REFIT_GROWTH):
            fit["checked_at"] = time.time()
            return fit
        if fit is not None and fit.get("qhat") is not None:
            # The previous threshold, on answers it was not fitted on.
            new = [(p, label) for key, p, label in rows if key not in fit["keys"]]
            hits = [int(label in conformal.predict_set(p, fit["qhat"], fit["method"]))
                    for p, label in new]
            with self._lock:
                self._checks.setdefault(scheme, []).extend(hits)
        result = conformal.fit([(p, label) for _k, p, label in rows], self.settings["coverage"],
                               self.settings["score"])
        result["n_rows"] = len(rows)
        result["checked_at"] = time.time()
        result["keys"] = {key for key, _p, _l in rows}
        enough = len(rows) >= self.settings["min_coverage_labels"]
        monitor = conformal.coverage_monitor(self._checks.get(scheme, []),
                                             self.settings["coverage"])
        result["monitor"] = monitor
        result["ready"] = bool(enough and result["qhat"] is not None and monitor["ok"])
        if not enough:
            result["reason"] = (f"{len(rows)} unassisted answers; option sets need "
                                f"{self.settings['min_coverage_labels']}")
        elif not monitor["ok"]:
            result["reason"] = ("coverage on later answers fell below the target; sets are off "
                                "until the threshold is refitted on enough new answers")
        with self._lock:
            self._fits[scheme] = result
        return result

    def describe(self, user_states: Dict[str, Any]) -> Dict[str, Any]:
        out = {}
        for scheme in eligible(self.config):
            try:
                fit = self.refresh(scheme["name"], user_states)
            except Exception as exc:  # noqa: BLE001
                out[scheme["name"]] = {"error": str(exc)}
                continue
            out[scheme["name"]] = {k: v for k, v in fit.items()
                                   if k not in ("keys", "n_rows", "checked_at")}
        return out

    def option_set(self, scheme: Dict[str, Any], instance_id: str,
                   user_states: Dict[str, Any]) -> Optional[List[str]]:
        """The set for an item, [] when it would be every option, None when off."""
        name = scheme["name"]
        fit = self.refresh(name, user_states)
        if not fit.get("ready"):
            return None
        answers = self.assist.wait(instance_id, name, timeout=2.0)
        if not answers or name not in answers:
            return None
        chosen = conformal.predict_set(answers[name].probabilities, fit["qhat"], fit["method"])
        return [] if len(chosen) >= len(scheme.get("labels") or []) else chosen


_instance: Optional[OptionSets] = None
_instance_lock = threading.Lock()


def get_option_sets(config: Dict[str, Any], assist) -> Optional[OptionSets]:
    global _instance
    if assist is None or not settings(config)["enabled"]:
        return None
    with _instance_lock:
        if _instance is None or _instance.config is not config or _instance.assist is not assist:
            _instance = OptionSets(config, assist)
        return _instance


def reset() -> None:
    global _instance
    with _instance_lock:
        _instance = None
