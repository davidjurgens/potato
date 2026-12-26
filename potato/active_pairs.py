"""
Informative pairs for pairwise ranking (AI assistance wave 3, idea 12).

A pairwise study that ranks a pool of items does not need every pair judged.
``active_pairs`` turns the pool into pair items round by round, and picks each
round's pairs where a judgment tells the most::

    active_pairs:
      scheme: preference        # a pairwise scheme (binary mode)
      pairs_per_round: 20
      max_rounds: 10
      random_share: 0.2         # pairs drawn at random each round
      audit_rate: 0.1           # share of model-confident pairs still sent to people
      confident: 0.95
      seed: 0

**Rounds.** Round 1 pairs the pool at random, each item at least once. When
every pair of a round has a judgment, the next round is generated: a
Bradley-Terry model is fitted on the human judgments so far, and the pairs
with the most expected information (the outcome's uncertainty, p(1 - p),
times how uncertain the two items' scores still are) are chosen from those not
yet asked. ``random_share`` of each round is drawn at random instead, so the
ranking does not depend only on where the model looked.

**The decision model** (``decision_assist``), when the study has one, is
asked about candidate pairs in both orders and the two answers averaged,
which cancels a preference for the first or second position. Its answers enter
the fit as a weak prior (one pseudo-judgment per pair). A pair it is at least
``confident`` sure of goes to people only at ``audit_rate``, and only once a
temperature fitted on the study's own judgments passes the calibration gate
(``decision_assist.min_calibration_labels`` judged pairs): an uncalibrated
0.95 is a number, not a 95% chance.

**The reported ranking** is fitted on human judgments only.
"""

from __future__ import annotations

import logging
import math
import random
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"scheme": None, "pairs_per_round": 20, "max_rounds": 10, "random_share": 0.2,
            "audit_rate": 0.1, "confident": 0.95, "seed": 0, "prior_weight": 1.0}
ID_PREFIX = "ap"
PRIOR_SD = 2.0


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (config or {}).get("active_pairs") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = (config or {}).get("active_pairs")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("active_pairs must be a mapping")
    scheme = next((s for s in config.get("annotation_schemes") or []
                   if isinstance(s, dict) and s.get("name") == raw.get("scheme")), None)
    if scheme is None or scheme.get("annotation_type") != "pairwise" \
            or scheme.get("mode", "binary") != "binary":
        raise ValueError("active_pairs.scheme must name a pairwise scheme in binary mode")
    for key, low in (("pairs_per_round", 1), ("max_rounds", 1)):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, int) or value < low:
            raise ValueError(f"active_pairs.{key} must be a whole number of at least {low}")
    for key in ("random_share", "audit_rate", "confident"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"active_pairs.{key} must be a number from 0 to 1")
    if config.get("ibws_config") or config.get("bws_config"):
        raise ValueError("active_pairs replaces the item list with pairs; it cannot be "
                         "combined with bws_config or ibws_config")


# -- Bradley-Terry ----------------------------------------------------------------------

def fit_bt(items: List[str], judgments: Iterable[Tuple[str, str, float]],
           prior_sd: float = PRIOR_SD) -> Tuple[Dict[str, float], Dict[str, float]]:
    """MAP Bradley-Terry scores and their Laplace variances.

    ``judgments`` are ``(i, j, w)``: i beat j with weight w (1 for a person,
    fractional for a model's soft vote). A Gaussian prior keeps scores finite
    when an item has won or lost everything.
    """
    import numpy as np
    from scipy.optimize import minimize
    index = {iid: k for k, iid in enumerate(items)}
    rows = [(index[i], index[j], float(w)) for i, j, w in judgments
            if i in index and j in index and i != j and w > 0]
    n = len(items)
    if n == 0:
        return {}, {}
    winners = np.array([r[0] for r in rows], dtype=int)
    losers = np.array([r[1] for r in rows], dtype=int)
    weights = np.array([r[2] for r in rows], dtype=float)
    precision = 1.0 / (prior_sd ** 2)

    def loss(s):
        d = s[winners] - s[losers] if rows else np.zeros(0)
        value = float(np.sum(weights * np.logaddexp(0.0, -d))) + 0.5 * precision * float(s @ s)
        grad = precision * s
        if rows:
            g = -weights / (1.0 + np.exp(d))
            np.add.at(grad, winners, g)
            np.add.at(grad, losers, -g)
        return value, grad

    result = minimize(loss, np.zeros(n), jac=True, method="L-BFGS-B")
    s = result.x
    hessian = np.full(n, precision)
    if rows:
        d = s[winners] - s[losers]
        p = 1.0 / (1.0 + np.exp(-d))
        h = weights * p * (1 - p)
        np.add.at(hessian, winners, h)
        np.add.at(hessian, losers, h)
    scores = {iid: float(s[k]) for iid, k in index.items()}
    variances = {iid: float(1.0 / hessian[k]) for iid, k in index.items()}
    return scores, variances


def win_probability(scores: Dict[str, float], i: str, j: str) -> float:
    return 1.0 / (1.0 + math.exp(-(scores.get(i, 0.0) - scores.get(j, 0.0))))


def information(scores: Dict[str, float], variances: Dict[str, float], i: str, j: str) -> float:
    """Expected information of judging (i, j): outcome uncertainty times how
    uncertain the two scores are."""
    p = win_probability(scores, i, j)
    return p * (1 - p) * (variances.get(i, PRIOR_SD ** 2) + variances.get(j, PRIOR_SD ** 2))


def pair_key(i: str, j: str) -> Tuple[str, str]:
    return (i, j) if i <= j else (j, i)


# -- the manager -------------------------------------------------------------------------

class ActivePairs:
    """One study's pool, its rounds of pairs and what is known about them."""

    def __init__(self, config: Dict[str, Any], pool: List[Dict[str, Any]], id_key: str,
                 text_key: str, model=None):
        self.config = config
        self.s = settings(config)
        self.id_key, self.text_key = id_key, text_key
        self.pool = {str(item[id_key]): item for item in pool}
        self.items = sorted(self.pool)
        self.model = model                      # callable (text_a, text_b) -> P(a wins) or None
        self.round = 0
        self.round_pairs: Dict[int, List[str]] = {}
        self.pairs: Dict[str, Tuple[str, str]] = {}   # pair item id -> (left, right)
        self.asked: set = set()
        # (i, j) sorted -> P(i beats j), the model's raw answer (both orders averaged)
        self.model_p: Dict[Tuple[str, str], float] = {}
        self.audited_out = 0
        self.calibration: Optional[Dict[str, Any]] = None
        self._entry: Optional[Dict[str, Any]] = None
        self.completed = False
        self._lock = threading.Lock()
        # Held for a whole advance (read judgments, check the round, make the
        # next one), so two requests cannot both see round N complete and
        # each add a round.
        self.advance_lock = threading.Lock()

    # -- pair items --------------------------------------------------------------

    def _item(self, left: str, right: str, n: int) -> Dict[str, Any]:
        pid = f"{ID_PREFIX}_r{self.round}_{n:04d}"
        self.pairs[pid] = (left, right)
        self.asked.add(pair_key(left, right))
        return {self.id_key: pid, self.text_key: [self._text(left), self._text(right)],
                "_active_pairs": {"round": self.round, "left": left, "right": right}}

    def _text(self, iid: str) -> str:
        value = self.pool[iid].get(self.text_key, "")
        return value if isinstance(value, str) else str(value)

    # -- the model ---------------------------------------------------------------

    def _model_probability(self, i: str, j: str) -> Optional[float]:
        """P(i beats j), asked in both orders and averaged; cached."""
        if self.model is None:
            return None
        key = pair_key(i, j)
        if key not in self.model_p:
            try:
                forward = float(self.model(self._text(key[0]), self._text(key[1])))
                backward = float(self.model(self._text(key[1]), self._text(key[0])))
            except Exception as exc:  # noqa: BLE001 - no prior for this pair
                logger.info("active_pairs: model did not answer: %s", exc)
                return None
            self.model_p[key] = (forward + (1.0 - backward)) / 2.0
        p = self.model_p[key]
        if self._entry is not None:
            from potato.ai.decision_calibration import calibrate_distribution
            p = calibrate_distribution({"first": p, "second": 1 - p}, self._entry)["first"]
        return p if i == key[0] else 1.0 - p

    # -- rounds ------------------------------------------------------------------

    def first_round(self, stored: Optional[List[List[str]]] = None) -> List[Dict[str, Any]]:
        """Random pairs covering every item at least once, or, after a
        restart, the round-1 pairs the study started with (``stored``:
        ``[[pair id, left, right], ...]``), so a changed pool, seed or
        ``pairs_per_round`` cannot remap judgments already given."""
        if stored:
            with self._lock:
                self.round = 1
                out = []
                for pid, left, right in stored:
                    if left not in self.pool or right not in self.pool:
                        raise ValueError(
                            f"active_pairs: round-1 pair {pid} compares {left} and {right}, "
                            f"and the pool no longer has both; restore the data file, or "
                            f"start a new task directory for a new pool")
                    self.pairs[pid] = (left, right)
                    self.asked.add(pair_key(left, right))
                    out.append({self.id_key: pid, self.text_key: [self._text(left), self._text(right)],
                                "_active_pairs": {"round": 1, "left": left, "right": right}})
                self.round_pairs[1] = [o[self.id_key] for o in out]
                return out
        with self._lock:
            self.round = 1
            rng = random.Random(self.s["seed"])
            order = list(self.items)
            rng.shuffle(order)
            pairs = []
            for k in range(0, len(order) - 1, 2):
                pairs.append((order[k], order[k + 1]))
            if len(order) % 2 and len(order) > 1:
                pairs.append((order[-1], order[0]))
            while len(pairs) < int(self.s["pairs_per_round"]) and len(self.items) > 1:
                i, j = rng.sample(self.items, 2)
                if pair_key(i, j) not in {pair_key(*p) for p in pairs}:
                    pairs.append((i, j))
                elif len(pairs) >= len(self.items) * (len(self.items) - 1) // 2:
                    break
            out = [self._item(left, right, n + 1) for n, (left, right) in enumerate(pairs)]
            self.round_pairs[1] = [o[self.id_key] for o in out]
            return out

    def next_round(self, judgments: List[Tuple[str, str, float]],
                   calibrated: bool = False) -> List[Dict[str, Any]]:
        """The next round's pairs, chosen on the judgments so far (``(winner,
        loser, weight)`` in pool ids). [] when the study is done."""
        with self._lock:
            if self.round >= int(self.s["max_rounds"]):
                self.completed = True
                return []
            rng = random.Random(f"{self.s['seed']}:{self.round + 1}")
            prior = []
            weight = float(self.s["prior_weight"])
            candidates = [(i, j) for a, i in enumerate(self.items) for j in self.items[a + 1:]
                          if pair_key(i, j) not in self.asked]
            if not candidates:
                self.completed = True
                return []
            for i, j in candidates:
                p = self._model_probability(i, j)
                if p is not None:
                    prior.append((i, j, weight * p))
                    prior.append((j, i, weight * (1 - p)))
            scores, variances = fit_bt(self.items, list(judgments) + prior)
            budget = int(self.s["pairs_per_round"])
            n_random = int(round(budget * float(self.s["random_share"])))
            ranked = sorted(candidates, key=lambda c: (-information(scores, variances, *c), c))
            chosen: List[Tuple[str, str]] = []
            for i, j in ranked:
                if len(chosen) >= budget - n_random:
                    break
                p = self._model_probability(i, j) if calibrated else None
                if p is not None and max(p, 1 - p) >= float(self.s["confident"]):
                    if rng.random() >= float(self.s["audit_rate"]):
                        self.audited_out += 1
                        continue
                chosen.append((i, j))
            rest = [c for c in candidates if c not in chosen]
            rng.shuffle(rest)
            chosen.extend(rest[:max(0, budget - len(chosen))])
            if not chosen:
                self.completed = True
                return []
            self.round += 1
            out = []
            for n, (i, j) in enumerate(chosen):
                left, right = (i, j) if rng.random() < 0.5 else (j, i)
                out.append(self._item(left, right, n + 1))
            self.round_pairs[self.round] = [o[self.id_key] for o in out]
            return out

    def restore(self, items: Iterable[Dict[str, Any]]) -> int:
        """Rebuild the rounds from pair items already loaded (after a restart:
        later rounds come back as runtime items). Returns the round reached."""
        with self._lock:
            for item in items:
                meta = item.get("_active_pairs") if isinstance(item, dict) else None
                if not isinstance(meta, dict):
                    continue
                pid = str(item.get(self.id_key))
                left, right = str(meta.get("left")), str(meta.get("right"))
                if left not in self.pool or right not in self.pool:
                    continue
                self.pairs[pid] = (left, right)
                self.asked.add(pair_key(left, right))
                n = int(meta.get("round", 1))
                self.round_pairs.setdefault(n, [])
                if pid not in self.round_pairs[n]:
                    self.round_pairs[n].append(pid)
                self.round = max(self.round, n)
            return self.round

    def calibrate(self, judgments: List[Tuple[str, str, float]], minimum: int) -> bool:
        """Fit a temperature for the model's pair answers on the judged pairs
        it was asked about; True once at least ``minimum`` judgments went
        into the fit. The audit rule acts only then."""
        from potato.ai.decision_calibration import fit_question
        pairs = []
        for winner, loser, _w in judgments:
            key = pair_key(winner, loser)
            if key in self.model_p:
                p = self.model_p[key]
                pairs.append(({"first": p, "second": 1 - p},
                              "first" if winner == key[0] else "second"))
        if len(pairs) < minimum:
            return False
        # Fitted on the raw answers each time (model_p is never overwritten),
        # and applied when a probability is read.
        self._entry = fit_question(pairs, ["first", "second"])
        self.calibration = {"n": len(pairs), "temperature": self._entry.get("temperature")}
        return True

    def round_complete(self, judged_pair_ids: Iterable[str]) -> bool:
        done = set(judged_pair_ids)
        current = self.round_pairs.get(self.round) or []
        return bool(current) and all(pid in done for pid in current)

    def ranking(self, judgments: List[Tuple[str, str, float]]) -> List[Dict[str, Any]]:
        """The pool ranked on human judgments only, best first."""
        scores, variances = fit_bt(self.items, judgments)
        order = sorted(self.items, key=lambda i: (-scores.get(i, 0.0), i))
        return [{"id": iid, "rank": n + 1, "score": round(scores[iid], 4),
                 "sd": round(math.sqrt(variances[iid]), 4)} for n, iid in enumerate(order)]

    def describe(self, judgments: List[Tuple[str, str, float]]) -> Dict[str, Any]:
        return {"round": self.round, "max_rounds": int(self.s["max_rounds"]),
                "completed": self.completed, "pool": len(self.items),
                "model_calibration": self.calibration,
                "pairs_asked": len(self.asked), "judgments": len(judgments),
                "model_confident_skipped": self.audited_out,
                "all_pairs": len(self.items) * (len(self.items) - 1) // 2,
                "ranking": self.ranking(judgments)}


# -- reading the judgments ------------------------------------------------------------------

def choice_of(value_map: Any) -> Optional[str]:
    """"A" or "B" from a binary pairwise answer in data order, else None."""
    if not isinstance(value_map, dict):
        return None
    for key in ("selection", "choice", "value"):
        v = value_map.get(key)
        if isinstance(v, str) and v.strip().upper() in ("A", "B"):
            return v.strip().upper()
    for name, v in value_map.items():
        if str(name).upper() in ("A", "B") and v not in (None, False, "", "false"):
            return str(name).upper()
    return None


def judgments_from(manager: ActivePairs, scheme_name: str, user_states: Dict[str, Any],
                   values_for=None) -> Tuple[List[Tuple[str, str, float]], set]:
    """``(winner, loser, 1.0)`` per human judgment, and the pair ids judged.

    ``values_for(user_state, pair_id)`` returns ``{schema: {name: value}}`` in
    data order (annotation_values.user_values); a tie or skip adds nothing.
    """
    if values_for is None:
        from potato.server_utils.annotation_values import user_values
        values_for = user_values
    out, judged = [], set()
    for state in user_states.values():
        try:
            annotated = list(state.get_annotated_instance_ids())
        except Exception:  # noqa: BLE001
            continue
        for pid in annotated:
            pair = manager.pairs.get(str(pid))
            if pair is None:
                continue
            choice = choice_of((values_for(state, pid) or {}).get(scheme_name))
            if choice is None:
                continue
            judged.add(str(pid))
            left, right = pair
            out.append((left, right, 1.0) if choice == "A" else (right, left, 1.0))
    return out, judged


ROUND_ONE_FILE = "active_pairs_round1.json"


def round_one_path(config: Dict[str, Any]) -> str:
    import os
    return os.path.join(str(config.get("task_dir") or "."), ".potato", ROUND_ONE_FILE)


def load_round_one(config: Dict[str, Any]) -> Optional[List[List[str]]]:
    """The stored round-1 pairs; None when the study has not started.

    A file that exists but cannot be read raises: regenerating round 1
    instead would attach the judgments already given to different pairs.
    """
    import json
    import os
    path = round_one_path(config)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            pairs = json.load(handle).get("pairs")
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"active_pairs: {path} cannot be read ({exc}); it records which pool "
                         f"items each round-1 pair compares. Restore it from a backup; "
                         f"regenerating it would remap the judgments already given") from None
    if not isinstance(pairs, list) or not all(
            isinstance(p, list) and len(p) == 3 for p in pairs):
        raise ValueError(f"active_pairs: {path} does not hold [[pair id, left, right], ...]")
    return pairs


def judged_round_one_on_disk(config: Dict[str, Any]) -> bool:
    """Whether any saved annotator state already names a round-1 pair id:
    a study that started before round 1 was stored, or whose .potato
    directory was left behind in a move."""
    import glob
    import os
    out = os.path.join(str(config.get("task_dir") or "."),
                       str(config.get("output_annotation_dir") or "annotation_output"))
    marker = f'"{ID_PREFIX}_r1_'
    for path in glob.glob(os.path.join(out, "*", "user_state.json")):
        try:
            with open(path, encoding="utf-8") as handle:
                if marker in handle.read():
                    return True
        except OSError:
            continue
    return False


def save_round_one(config: Dict[str, Any], manager: "ActivePairs") -> None:
    import json
    import os
    path = round_one_path(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pairs = [[pid, *manager.pairs[pid]] for pid in manager.round_pairs.get(1, [])]
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump({"pairs": pairs}, handle)
    os.replace(path + ".tmp", path)


def decision_model(config: Dict[str, Any]):
    """``(text_a, text_b) -> P(a preferred)`` from the study's decision model,
    or None without one. The question is the pairwise scheme's description."""
    from potato.ai.decision_assist import get_decision_assist
    from potato.ai.decision_endpoint import DecisionQuestion
    assist = get_decision_assist(config)
    if assist is None:
        return None
    scheme = next((x for x in config.get("annotation_schemes") or []
                   if isinstance(x, dict) and x.get("name") == settings(config)["scheme"]), {})
    question = DecisionQuestion(id=f"pairs:{scheme.get('name')}", kind="choice",
                                text=str(scheme.get("description") or "Which is better?"),
                                options=["A", "B"])

    def ask(text_a: str, text_b: str) -> float:
        [answer] = assist.endpoint().decide(f"A: {text_a}\n\nB: {text_b}", [question])
        return float(answer.probabilities.get("A", 0.5))
    return ask


def advance(config: Dict[str, Any], manager: "ActivePairs", user_states: Dict[str, Any]
            ) -> List[Dict[str, Any]]:
    """The next round's pair items if the current round is fully judged.

    The whole check-and-generate runs under the manager's advance lock: two
    requests that both found round N complete would otherwise each add a
    round, and the second would be chosen without the first one's judgments.
    """
    with manager.advance_lock:
        if manager.completed:
            return []
        judgments, judged = judgments_from(manager, manager.s["scheme"], user_states)
        if not manager.round_complete(judged):
            return []
        from potato.ai.decision_assist import DEFAULT_MIN_CALIBRATION_LABELS, block
        minimum = int(block(config).get("min_calibration_labels",
                                        DEFAULT_MIN_CALIBRATION_LABELS))
        calibrated = manager.calibrate(judgments, minimum) if manager.model else False
        return manager.next_round(judgments, calibrated=calibrated)


_manager: Optional[ActivePairs] = None
_manager_lock = threading.Lock()


def init_manager(config, pool, id_key, text_key, model=None) -> ActivePairs:
    global _manager
    with _manager_lock:
        _manager = ActivePairs(config, pool, id_key, text_key, model)
        return _manager


def get_manager() -> Optional[ActivePairs]:
    return _manager


def clear_manager() -> None:
    global _manager
    with _manager_lock:
        _manager = None
