"""
Calibration-sample selection.

Given the LLM-labeled instance ids, pick the subset that human(s) will
*blind*-label for calibration. Mirrors the deterministic stratify+seed logic of
``server_utils/overlap_sampler.py`` but returns a plain id list (we don't want
the overlap mechanism's per-item annotator-cap stamping here).

Strategies:
- random     : uniform random sample of ``sample_size`` ids
- stratified : proportional allocation across strata defined by an item-data
               field (or, for the calibration use-case, the modal LLM label)
- all        : every labeled id (ignores sample_size)
"""

import json
import logging
import random as _random
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def _stratum_key(value: Any) -> Any:
    """A dict key for one stratum.

    A multiselect modal label is a list of names and a span modal label a list
    of {start, end, label, confidence} dicts; both stratify on the set of label
    names. Offsets and confidence would put nearly every item with a span in a
    stratum of its own. Any other value that cannot be a dict key (a list or
    dict from a stratify_by field) becomes its JSON text, or its repr when
    JSON cannot sort its keys.
    """
    if value is None:
        return "__none__"
    if isinstance(value, (list, tuple)) and all(
            isinstance(v, str) or (isinstance(v, dict) and "label" in v)
            for v in value):
        names = {str(v["label"]) if isinstance(v, dict) else v for v in value}
        return ("__labels__",) + tuple(sorted(names))
    try:
        hash(value)
        return value
    except TypeError:
        pass
    try:
        return json.dumps(value, sort_keys=True, default=str)
    except TypeError:
        return repr(value)


def select_calibration_sample(
    instance_ids: List[str],
    sampling_cfg,                                   # SamplingConfig
    stratum_of: Optional[Callable[[str], Any]] = None,
) -> List[str]:
    """Return a deterministic subset of ``instance_ids`` to show humans.

    Args:
        instance_ids: candidate ids (the LLM-labeled items).
        sampling_cfg: a SamplingConfig (strategy / sample_size / seed / stratify_by).
        stratum_of: optional callable mapping an id -> a stratum key. Required
            for the 'stratified' strategy; ignored otherwise. (The manager
            wires this to either an item-data field or the modal LLM label.)
    """
    ids = sorted(set(instance_ids))
    if not ids:
        return []

    strategy = sampling_cfg.strategy
    if strategy == "all":
        return ids

    sample_size = min(sampling_cfg.sample_size, len(ids))
    seed = sampling_cfg.seed

    if strategy == "random" or stratum_of is None:
        if strategy == "stratified" and stratum_of is None:
            logger.warning("judge_calibration: stratified sampling requested but no "
                           "stratum mapping available; falling back to random")
        rng = _random.Random(seed)
        shuffled = list(ids)
        rng.shuffle(shuffled)
        return sorted(shuffled[:sample_size])

    # stratified: systematic sampling over the strata laid end to end. The
    # strata and the items in each are shuffled with the seed, and items are
    # taken at even steps from a random start, so each stratum gets the floor
    # or the ceiling of its proportional share. A stratum whose share is under
    # one item is drawn in some samples and not others, depending on the seed.
    # Fixed quotas (at least one per stratum, or largest remainder) gave the
    # same strata on every seed: rare label sets were over-sampled or never
    # drawn.
    strata: Dict[Any, List[str]] = defaultdict(list)
    for iid in ids:
        strata[_stratum_key(stratum_of(iid))].append(iid)

    rng = _random.Random(seed)
    keys = sorted(strata.keys(), key=str)
    rng.shuffle(keys)
    line: List[str] = []
    for key in keys:
        bucket = sorted(strata[key])
        rng.shuffle(bucket)
        line.extend(bucket)
    n = len(line)
    start = rng.randrange(n)
    return sorted(line[(j * n + start) // sample_size] for j in range(sample_size))
