"""
Per-annotator adaptive help (AI assistance wave 4, idea 18).

Assistance arms (``assist_experiment``) give every annotator every kind of
help at random. Some people are helped by a surface and some only follow it.
With ``adaptive``, the study learns, per annotator, whether a surface makes
their answers match the unassisted reference more often, and turns it on or
off for them accordingly (Mozannar and Sontag 2020, learning to defer)::

    assist_experiment:
      salt: study-1
      arms:
        - {name: none, weight: 1}
        - {name: second_look, weight: 1, surfaces: [second_look]}
      adaptive:
        enabled: true
        surfaces: [second_look]
        explore: 0.3          # share of pairs that keep their random arm
        min_answers: 20       # per annotator, with the surface on and with it off
        margin: 0.05

**It must not confound the study it adapts.** ``explore`` of each annotator's
pairs (a salted hash, fixed per pair) keep the arm the experiment assigned.
Only those pairs are used to learn, and with ``adaptive`` on the Assistance
arms report compares arms on those pairs alone: they are still a randomized
sample for every annotator, which the rest are not. Without the
exploration share the policy would learn from its own choices.

**The rule.** For each annotator and surface, the share of exploration answers
that match the reference (the majority answer of the item's ``none``-arm
annotators) is estimated with the surface on and with it off, as Beta
posteriors. Once each side has ``min_answers``, a non-exploration pair gets the
surface when the posterior mean with it on is at least ``margin`` above the
mean with it off, and does not get it when it is ``margin`` below; in between,
or before enough answers, the pair keeps its arm. A pair's decision is made
once, the first time it is asked, and kept, so help does not appear or vanish
while someone is on an item. Learning per label class as well, as the plan
proposed, is not built: it needs many more answers per annotator.

This is research-grade: it needs a lot of arm data, and an admin should read
``GET /admin/api/assist_adaptive`` before trusting it.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "surfaces": [], "explore": 0.3, "min_answers": 20,
            "margin": 0.05, "refit_seconds": 60}
STATE_FILE = "assist_adaptive.json"

_lock = threading.Lock()
_state: Dict[str, Any] = {"path": None, "decisions": {}, "posteriors": {}, "fitted_at": 0.0}


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("assist_experiment") or {}).get("adaptive") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("assist_experiment") or {}).get("adaptive")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("assist_experiment.adaptive must be a mapping")
    for key in ("explore", "margin"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"assist_experiment.adaptive.{key} must be a number from 0 to 1")
    if raw.get("enabled") and float(raw.get("explore", DEFAULTS["explore"])) <= 0:
        raise ValueError("assist_experiment.adaptive.explore must be above 0: without "
                         "randomized pairs the policy learns from its own choices")
    n = raw.get("min_answers", DEFAULTS["min_answers"])
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError("assist_experiment.adaptive.min_answers must be a whole number of "
                         "at least 1")
    surfaces = raw.get("surfaces", [])
    from potato.ai.exposure import SURFACES
    if not isinstance(surfaces, list) or set(surfaces) - set(SURFACES):
        raise ValueError(f"assist_experiment.adaptive.surfaces must list surfaces from "
                         f"{', '.join(SURFACES)}")


def exploring(config: Dict[str, Any], user_id: str, instance_id: str) -> bool:
    """Whether the pair keeps its random arm (and is used to learn)."""
    from potato.assist_holdout import holdout_draw
    salt = ((config.get("assist_experiment") or {}).get("salt") or "")
    return holdout_draw(f"{salt}:adaptive-explore", str(user_id), str(instance_id)) \
        < float(settings(config)["explore"])


# -- learning -------------------------------------------------------------------------

def posterior_mean(correct: int, total: int) -> float:
    return (1 + correct) / (2 + total)


def learn(config: Dict[str, Any], user_states: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """``{user: {surface: {on: [correct, n], off: [correct, n]}}}`` from
    exploration pairs only, scored against the unassisted reference."""
    from potato.ai.second_look import saved_answer
    from potato.assist_holdout import NONE_ARM, assigned_arm, is_quality_control_item, \
        surface_on_by_arm
    s = settings(config)
    out: Dict[str, Dict[str, Any]] = defaultdict(dict)
    schemes = [x for x in config.get("annotation_schemes") or []
               if isinstance(x, dict) and x.get("annotation_type") in ("radio", "select",
                                                                       "likert", "triage")]
    for scheme in schemes:
        rows = []
        for user_id, state in user_states.items():
            try:
                annotated = list(state.get_annotated_instance_ids())
            except Exception:  # noqa: BLE001
                continue
            for iid in annotated:
                if is_quality_control_item(iid):
                    continue
                answer = saved_answer(state, iid, scheme)
                if isinstance(answer, str):
                    rows.append((str(user_id), str(iid), answer,
                                 assigned_arm(config, user_id, iid)))
        unassisted = defaultdict(Counter)
        for _u, iid, answer, arm in rows:
            if arm == NONE_ARM:
                unassisted[iid][answer] += 1
        reference = {}
        for iid, counts in unassisted.items():
            (top, n), *rest = counts.most_common()
            if not rest or rest[0][1] < n:
                reference[iid] = top
        for user_id, iid, answer, arm in rows:
            if iid not in reference or not exploring(config, user_id, iid):
                continue
            # The none-arm answers define the reference; they are not scored
            # against themselves.
            if arm == NONE_ARM:
                continue
            for surface in s["surfaces"]:
                side = "on" if surface_on_by_arm(config, user_id, iid, surface) else "off"
                cell = out[user_id].setdefault(surface, {"on": [0, 0], "off": [0, 0]})
                cell[side][0] += int(answer == reference[iid])
                cell[side][1] += 1
    return dict(out)


def policy(cell: Dict[str, List[int]], min_answers: int, margin: float) -> Optional[bool]:
    """True (give it), False (withhold it) or None (keep the arm)."""
    (c_on, n_on), (c_off, n_off) = cell.get("on", [0, 0]), cell.get("off", [0, 0])
    if n_on < min_answers or n_off < min_answers:
        return None
    diff = posterior_mean(c_on, n_on) - posterior_mean(c_off, n_off)
    if diff >= margin:
        return True
    if diff <= -margin:
        return False
    return None


# -- deciding ------------------------------------------------------------------------------

def _path(config: Dict[str, Any]) -> str:
    return os.path.join(str(config.get("task_dir") or "."), ".potato", STATE_FILE)


def _load(config: Dict[str, Any]) -> None:
    path = _path(config)
    if _state["path"] == path:
        return
    _state.update(path=path, decisions={}, posteriors={}, fitted_at=0.0)
    try:
        with open(path) as handle:
            saved = json.load(handle)
        _state["decisions"] = saved.get("decisions", {})
    except (OSError, ValueError):
        pass


def _save(config: Dict[str, Any]) -> None:
    path = _path(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as handle:
        json.dump({"decisions": _state["decisions"]}, handle)
    os.replace(path + ".tmp", path)


def _refresh(config: Dict[str, Any]) -> None:
    if time.time() - _state["fitted_at"] < float(settings(config)["refit_seconds"]):
        return
    from potato.user_state_management import get_user_state_manager
    try:
        usm = get_user_state_manager()
        states = {u: usm.get_user_state(u) for u in usm.get_user_ids()}
    except Exception:  # noqa: BLE001
        return
    _state["posteriors"] = learn(config, states)
    _state["fitted_at"] = time.time()


def decide(config: Dict[str, Any], user_id: Optional[str], instance_id: Optional[str],
           surface: str) -> Optional[bool]:
    """The adaptive decision for a pair and surface, or None to use the arm.
    Made once per pair and surface, then kept."""
    s = settings(config)
    if not s["enabled"] or surface not in (s["surfaces"] or []) or not user_id \
            or instance_id is None:
        return None
    if exploring(config, user_id, instance_id):
        return None
    key = f"{user_id}\t{instance_id}\t{surface}"
    with _lock:
        _load(config)
        if key in _state["decisions"]:
            return _state["decisions"][key]
        _refresh(config)
        cell = (_state["posteriors"].get(str(user_id)) or {}).get(surface) or {}
        choice = policy(cell, int(s["min_answers"]), float(s["margin"]))
        if choice is None:
            return None
        _state["decisions"][key] = choice
        _save(config)
        return choice


def report(config: Dict[str, Any], user_states: Dict[str, Any]) -> Dict[str, Any]:
    s = settings(config)
    learned = learn(config, user_states)
    rows = []
    for user_id, surfaces in sorted(learned.items()):
        for surface, cell in sorted(surfaces.items()):
            (c_on, n_on), (c_off, n_off) = cell["on"], cell["off"]
            rows.append({"annotator": user_id, "surface": surface,
                         "on": {"answers": n_on, "match_reference": round(posterior_mean(c_on, n_on), 4)},
                         "off": {"answers": n_off, "match_reference": round(posterior_mean(c_off, n_off), 4)},
                         "policy": {True: "give", False: "withhold", None: "keep arm"}[
                             policy(cell, int(s["min_answers"]), float(s["margin"]))]})
    with _lock:
        _load(config)
        decided = Counter(("give" if v else "withhold") for v in _state["decisions"].values())
    return {"enabled": bool(s["enabled"]), "surfaces": s["surfaces"], "explore": s["explore"],
            "rows": rows, "decisions": dict(decided)}


def reset() -> None:
    with _lock:
        _state.update(path=None, decisions={}, posteriors={}, fitted_at=0.0)
