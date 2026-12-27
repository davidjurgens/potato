"""
A randomized no-assistance comparison group for AI-assisted studies.

Every assistance surface Potato has -- hints, option highlights,
pre-annotations, visual AI, the inline judge, critique, chat -- shows the
annotator a model's view before they answer, and an answer given after a
suggestion is pulled toward it. Whether it was pulled, and how far, can only be
measured against answers given without one, by the same kind of annotator on
the same kind of item.

`ai_support.holdout.fraction` withholds every surface from a random share of
(annotator, item) pairs. The draw is a salted hash, so it is the same on every
request and after a restart, and it is per pair rather than per item: each
item gets some assisted and some unassisted annotators, so the two groups can
be compared item by item. The comparison is by assignment, not by whether an
annotator chose to open a hint, which would confound the suggestion with the
people who ask for one.

Attention checks and gold standards are in the group too: they test the
annotator's own judgement, and an answer given beside a hint tests the hint.
They must look like every other item, so they are withheld in exactly the
state a held-out pair is in, and a study that has checks but no comparison
group gets one of ``QC_FLOOR`` of its pairs: otherwise the only items without
a hint would be the checks.

The labeling engine already does this for its own calibration requests;
`assist_withheld` is the union of the two, and it is what the assistance
routes and the page renderer consult.

**Assistance arms.** ``assist_experiment`` generalizes the two groups to any
number of named arms, each with a weight and the assistance surfaces it gets::

    assist_experiment:
      unit: pair            # pair | annotator | block
      salt: study-1
      arms:
        - {name: none, weight: 1}
        - {name: second_look, weight: 1, surfaces: [second_look]}
        - {name: shown, weight: 1}          # no list: every surface

An arm named ``none`` is the comparison group: ``is_held_out`` is true for it,
so every surface that already respects the hold-out respects it, and the AI
influence tab compares it with the rest. ``surface_on`` answers "does this
pair's arm get this surface". Quality-control items are in ``none`` whatever
the draw. With ``unit: annotator`` each annotator stays in one arm; with
``block`` each run of ``block_size`` items in an annotator's order is drawn
on its own, for a within-person crossover.

In a study with quality-control items, an ordinary pair whose draw leaves
fewer than ``QC_FLOOR`` of the annotator's items in ``none`` (no ``none``
arm, a small one, or an annotator or block drawn into another arm) is put in
``none`` with probability ``QC_FLOOR`` as well, so a withheld item never
singles out a check.

**The draws are secret.** Arms, that floor, the adaptive exploration share
and second look's placebo notes are drawn from a hash that includes a
per-study secret in ``<task_dir>/.potato/assist_secret``, made on first use.
Without it the draw is a function of the username and the item id, both
known to the annotator, who could then tell a placebo note from a real one,
pick a username that lands in a chosen arm, or find the checks. An explicit
``ai_support.holdout.fraction`` keeps the draw it had in 2.15, from its
``salt`` alone, so a running study keeps its groups; give it a private
``salt``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import threading
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)


#: The share of (annotator, item) pairs held out when a study has attention
#: checks or gold items and sets no hold-out of its own: enough that a missing
#: hint does not point at a check.
QC_FLOOR = 0.1


def quality_control_configured(config: Dict[str, Any]) -> bool:
    config = config or {}
    return any(isinstance(config.get(k), dict) and config[k].get("enabled")
               for k in ("attention_checks", "gold_standards"))


def qc_floor_applies(config: Dict[str, Any]) -> bool:
    block = ((config or {}).get("ai_support") or {}).get("holdout") or {}
    return ("fraction" not in block and experiment_settings(config) is None
            and quality_control_configured(config))


def announce_qc_floor(config: Dict[str, Any]) -> bool:
    """Log, once at startup, that the floor is in use: it changes a study that
    never asked for a comparison group. Warn when an explicit hold-out has no
    salt, since its draw is then computable from usernames and item ids."""
    block = ((config or {}).get("ai_support") or {}).get("holdout") or {}
    try:
        explicit = float(block.get("fraction") or 0) > 0
    except (TypeError, ValueError):
        explicit = False
    if (explicit and not block.get("salt")
            and quality_control_configured(config) and experiment_settings(config) is None):
        logger.warning(
            "ai_support.holdout has no salt: anyone who knows the hold-out rule can "
            "compute which items are held out, and so which held-out items are "
            "quality-control checks; set ai_support.holdout.salt to a private value")
    if not qc_floor_applies(config):
        return False
    import logging
    logging.getLogger(__name__).info(
        "ai_support.holdout.fraction unset; using %s so quality-control items are "
        "not the only unassisted items; set fraction: 0 to turn this off", QC_FLOOR)
    return True


EXPERIMENT_UNITS = ("pair", "annotator", "block")
NONE_ARM = "none"
DEFAULT_BLOCK_SIZE = 20


def experiment_settings(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """``assist_experiment`` parsed, or None when the study has none."""
    raw = (config or {}).get("assist_experiment")
    if not isinstance(raw, dict) or not raw.get("arms"):
        return None
    arms = []
    for arm in raw.get("arms") or []:
        surfaces = arm.get("surfaces")
        arms.append({"name": str(arm.get("name")), "weight": float(arm.get("weight", 1)),
                     "surfaces": None if surfaces is None else frozenset(map(str, surfaces))})
    return {"unit": str(raw.get("unit") or "pair"), "salt": str(raw.get("salt") or ""),
            "block_size": int(raw.get("block_size") or DEFAULT_BLOCK_SIZE), "arms": arms}


def validate_experiment(config: Dict[str, Any]) -> None:
    """Raise ValueError naming the first problem in ``assist_experiment``."""
    raw = (config or {}).get("assist_experiment")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("assist_experiment must be a mapping")
    if raw.get("unit", "pair") not in EXPERIMENT_UNITS:
        raise ValueError(f"assist_experiment.unit must be one of {', '.join(EXPERIMENT_UNITS)}")
    block = raw.get("block_size", DEFAULT_BLOCK_SIZE)
    if isinstance(block, bool) or not isinstance(block, int) or block < 1:
        raise ValueError("assist_experiment.block_size must be a whole number of at least 1")
    arms = raw.get("arms")
    if not isinstance(arms, list) or len(arms) < 2:
        raise ValueError("assist_experiment.arms must list at least two arms")
    from potato.ai.exposure import SURFACES
    names = []
    for arm in arms:
        if not isinstance(arm, dict) or not isinstance(arm.get("name"), str) or not arm["name"]:
            raise ValueError("each assist_experiment arm needs a name")
        unknown = sorted(set(arm) - {"name", "weight", "surfaces"})
        if unknown:
            raise ValueError(f"assist_experiment arm '{arm['name']}' has unknown keys {unknown}")
        weight = arm.get("weight", 1)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
            raise ValueError(f"assist_experiment arm '{arm['name']}': weight must be positive")
        surfaces = arm.get("surfaces")
        if surfaces is not None:
            if not isinstance(surfaces, list) or not all(isinstance(x, str) for x in surfaces):
                raise ValueError(f"assist_experiment arm '{arm['name']}': surfaces must be a "
                                 f"list of names")
            bad = sorted(set(surfaces) - set(SURFACES))
            if bad:
                raise ValueError(f"assist_experiment arm '{arm['name']}' names unknown surfaces "
                                 f"{bad}; valid: {', '.join(SURFACES)}")
        names.append(arm["name"])
    if len(set(names)) != len(names):
        raise ValueError("assist_experiment arm names must be unique")
    holdout = ((config.get("ai_support") or {}).get("holdout") or {})
    if "fraction" in holdout:
        raise ValueError("set either ai_support.holdout.fraction or assist_experiment, not "
                         "both: an arm named none is the hold-out")
    from potato.assist_adaptive import validate as validate_adaptive
    validate_adaptive(config)


def _item_position(user_id: str, instance_id: str) -> int:
    """Where ``instance_id`` is in the annotator's order (for block units)."""
    try:
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state(str(user_id))
        order = getattr(state, "instance_id_to_order", None) or {}
        if str(instance_id) in order:
            return int(order[str(instance_id)])
    except Exception:  # noqa: BLE001 - no user state yet
        pass
    return 0


SECRET_FILE = "assist_secret"
_secrets: Dict[str, str] = {}
_secret_lock = threading.Lock()


#: A secret shorter than this is not used: an empty or truncated file would
#: give draws anyone can compute (an empty secret is the 2.15 draw).
MIN_SECRET_CHARS = 32


def _read_secret(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except FileNotFoundError:
        return None


def _create_secret_in_place(path: str, fresh: str) -> Optional[str]:
    """Write *fresh* to *path* only if nothing is there yet, for filesystems
    without hard links. Another worker could read the file before the write
    finishes, which the length check in ``study_secret`` reports as an
    error; the processes that run there (Pyodide) have no other worker."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _read_secret(path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(fresh)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        # A short file at the final name would stop every later boot.
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return fresh


def study_secret(config: Dict[str, Any]) -> str:
    """The study's private draw secret, made on first use and kept in
    ``<task_dir>/.potato/assist_secret`` (mode 0600) so draws are the same
    after a restart. A config with no ``task_dir`` (a script, a unit test)
    gets one for this process only, rather than a file in the working
    directory.

    The file is written whole to a temporary name and linked into place, so
    no reader, in this process or another worker, sees it half written. On a
    filesystem without hard links it is created in place instead. A
    file that exists but holds less than ``MIN_SECRET_CHARS`` is refused with
    an error rather than used."""
    if not (config or {}).get("task_dir"):
        with _secret_lock:
            return _secrets.setdefault("<process>", secrets.token_hex(16))
    folder = os.path.join(str(config["task_dir"]), ".potato")
    path = os.path.abspath(os.path.join(folder, SECRET_FILE))
    with _secret_lock:
        if path in _secrets:
            return _secrets[path]
        value = _read_secret(path)
        if value is None:
            os.makedirs(folder, exist_ok=True)
            fresh = secrets.token_hex(16)
            temporary = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(fresh)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    os.link(temporary, path)      # atomic; fails if it exists
                    value = fresh
                except FileExistsError:           # another worker linked first
                    value = _read_secret(path)
                except (AttributeError, NotImplementedError, OSError):
                    # No hard links here (Pyodide, some network or FAT
                    # mounts), or the link failed for another reason: create
                    # the file itself, still only if it does not exist.
                    value = _create_secret_in_place(path, fresh)
            finally:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        if not value or len(value) < MIN_SECRET_CHARS:
            raise RuntimeError(
                f"{path} is empty or too short to be the study's assistance secret. If "
                f"nobody has answered yet, delete it and restart; otherwise restore it "
                f"from a backup, since a new secret moves pairs to other arms")
        _secrets[path] = value
        return value


def _none_share(experiment: Dict[str, Any]) -> float:
    total = sum(arm["weight"] for arm in experiment["arms"])
    none = sum(arm["weight"] for arm in experiment["arms"] if arm["name"] == NONE_ARM)
    return none / total if total else 0.0


def assigned_arm(config: Dict[str, Any], user_id: Optional[str],
                 instance_id: Optional[str]) -> Optional[str]:
    """The arm this annotator is in for this item, or None without an
    experiment. Quality-control items are always in ``none``, and with them
    configured a floor of ordinary pairs is too (see the module notes)."""
    experiment = experiment_settings(config)
    if experiment is None or not user_id or instance_id is None:
        return None
    if is_quality_control_item(instance_id):
        return NONE_ARM
    unit = experiment["unit"]
    if unit == "annotator":
        key = ""
    elif unit == "block":
        key = f"block:{_item_position(str(user_id), str(instance_id)) // experiment['block_size']}"
    else:
        key = str(instance_id)
    secret = study_secret(config)
    draw = holdout_draw(experiment["salt"], str(user_id), key, secret=secret)
    total = sum(arm["weight"] for arm in experiment["arms"])
    edge = 0.0
    name = experiment["arms"][-1]["name"]
    for arm in experiment["arms"]:
        edge += arm["weight"] / total
        if draw < edge:
            name = arm["name"]
            break
    if name != NONE_ARM and quality_control_configured(config):
        # Within this annotator's items, the share in none is the none
        # weight for pair units and nothing for an annotator or block drawn
        # elsewhere; below the floor, the checks would be the only withheld
        # items.
        share = _none_share(experiment) if unit == "pair" else 0.0
        if share < QC_FLOOR and holdout_draw(f"{experiment['salt']}:qc-floor", str(user_id),
                                             str(instance_id), secret=secret) < QC_FLOOR:
            return NONE_ARM
    return name


def arm_settings(config: Dict[str, Any], name: Optional[str]) -> Optional[Dict[str, Any]]:
    experiment = experiment_settings(config)
    for arm in (experiment or {}).get("arms", []):
        if arm["name"] == name:
            return arm
    return None


def surface_on_by_arm(config: Dict[str, Any], user_id: Optional[str],
                      instance_id: Optional[str], surface: str) -> bool:
    """Whether the pair's assigned arm lists ``surface`` (an arm with no
    ``surfaces`` list gets them all), ignoring any adaptive policy."""
    arm = arm_settings(config, assigned_arm(config, user_id, instance_id))
    if arm is None or arm["surfaces"] is None:
        return True
    return surface in arm["surfaces"]


def surface_on(config: Dict[str, Any], user_id: Optional[str], instance_id: Optional[str],
               surface: str) -> bool:
    """Whether this pair gets the assistance ``surface``: not held out (nor
    blind for the engine), and, with an experiment, in an arm that lists the
    surface. With ``assist_experiment.adaptive``, a pair outside the
    exploration share follows the learned per-annotator policy once it has one
    (potato/assist_adaptive.py); the hold-out is never overridden."""
    if assist_withheld(config, user_id, instance_id):
        return False
    adaptive = ((config or {}).get("assist_experiment") or {}).get("adaptive")
    if isinstance(adaptive, dict) and adaptive.get("enabled"):
        from potato.assist_adaptive import decide
        choice = decide(config, user_id, instance_id, surface)
        if choice is not None:
            return choice
    return surface_on_by_arm(config, user_id, instance_id, surface)


def holdout_settings(config: Dict[str, Any]) -> Tuple[float, str]:
    """(fraction, salt) from ``ai_support.holdout``. Unset, the fraction is 0,
    or ``QC_FLOOR`` in a study with quality-control items. With an
    ``assist_experiment``, the fraction is the ``none`` arm's share."""
    experiment = experiment_settings(config)
    if experiment is not None:
        total = sum(arm["weight"] for arm in experiment["arms"])
        none = sum(arm["weight"] for arm in experiment["arms"] if arm["name"] == NONE_ARM)
        return (none / total if total else 0.0), experiment["salt"]
    block = ((config or {}).get("ai_support") or {}).get("holdout") or {}
    try:
        fraction = float(block.get("fraction", 0) or 0)
    except (TypeError, ValueError):
        fraction = 0.0
    fraction = max(0.0, min(1.0, fraction))
    if fraction == 0 and qc_floor_applies(config):
        fraction = QC_FLOOR
    return fraction, str(block.get("salt", "") or "")


def holdout_draw(salt: str, user_id: str, instance_id: str, secret: str = "") -> float:
    """A deterministic number in [0, 1) for this annotator and item. Pass the
    study's ``secret`` for any draw an annotator must not be able to compute;
    without one the draw is the 2.15 one."""
    text = f"{salt}:{user_id}:{instance_id}"
    if secret:
        text = f"{secret}:{text}"
    digest = hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2 ** 64


def is_held_out(config: Dict[str, Any], user_id: Optional[str],
                instance_id: Optional[str]) -> bool:
    """Whether this annotator gets no AI assistance on this item: a pair in
    the comparison group, or a quality-control item (always)."""
    if not user_id or instance_id is None:
        return False
    if is_quality_control_item(instance_id):
        return True
    if experiment_settings(config) is not None:
        return assigned_arm(config, user_id, instance_id) == NONE_ARM
    fraction, salt = holdout_settings(config)
    if fraction <= 0:
        return False
    # The QC floor is new in 2.16 and draws with the secret; an explicit
    # fraction keeps its 2.15 draw so a running study keeps its groups.
    secret = study_secret(config) if qc_floor_applies(config) else ""
    return holdout_draw(salt, str(user_id), str(instance_id), secret=secret) < fraction


def is_quality_control_item(instance_id: Optional[str]) -> bool:
    """An attention check or gold standard: it tests the annotator."""
    if instance_id is None:
        return False
    from potato.labeling_engine.integration.hooks import is_quality_control_item as qc
    return qc(str(instance_id))


def assist_withheld(config: Dict[str, Any], user_id: Optional[str],
                    instance_id: Optional[str]) -> bool:
    """Held out by the study's comparison group (quality-control items
    included), or blind for the engine."""
    if is_held_out(config, user_id, instance_id):
        return True
    if (config or {}).get("labeling_engine", {}).get("enabled"):
        from potato.labeling_engine.integration.hooks import is_blind
        return bool(is_blind(user_id, instance_id))
    return False


def strip_holdout_fields(config: Dict[str, Any], record: Any, user_id: Optional[str],
                         instance_id: Optional[str]) -> Any:
    """``record`` without its pre-annotation field for a held-out pair, or a
    pair whose assistance arm leaves out ``pre_annotation``.

    The page renders pre-annotations server-side, but the item record also
    reaches the browser (the instance-data routes, the page's item JSON), and a
    prediction left in it could be read off the page source. Model training's
    write-back can publish to its own ``writeback.field``, which the page reads
    when no ``pre_annotation`` block is enabled, so that field goes too.
    """
    if not isinstance(record, dict) or (
            not is_held_out(config, user_id, instance_id)
            and surface_on(config, user_id, instance_id, "pre_annotation")):
        return record
    block = (config or {}).get("pre_annotation") or {}
    fields = {str(block.get("field") or "predictions") if isinstance(block, dict) else "predictions"}
    from potato.quality_control import writeback_prelabel_settings
    writeback = writeback_prelabel_settings(config or {})
    if writeback:
        fields.add(str(writeback.get("field") or "predictions"))
    if not fields.intersection(record):
        return record
    return {k: v for k, v in record.items() if k not in fields}


EXPERIMENT_RECORD = "assist_experiment.json"


def _experiment_fingerprint(experiment: Dict[str, Any],
                            config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    secret = study_secret(config or {})
    return {"salt": experiment["salt"],
            "secret": hashlib.sha256(secret.encode("utf-8")).hexdigest()[:12],
            "unit": experiment["unit"],
            "block_size": experiment["block_size"],
            "arms": [[a["name"], a["weight"]] for a in experiment["arms"]]}


def check_experiment_record(config: Dict[str, Any], answers_exist=None) -> None:
    """Refuse to start when ``assist_experiment``'s assignment changed after
    anyone answered: a new salt, unit or arm list reassigns pairs, so answers
    already given would be counted in arms they were not given in. The
    assignment is recorded in ``<task_dir>/.potato/assist_experiment.json``;
    before the first answer it may change freely. ``answers_exist`` (a
    callable) is for tests."""
    import json
    import os
    experiment = experiment_settings(config)
    if experiment is None:
        return
    folder = os.path.join(str(config.get("task_dir") or "."), ".potato")
    path = os.path.join(folder, EXPERIMENT_RECORD)
    current = _experiment_fingerprint(experiment, config)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as handle:
                recorded = json.load(handle)
        except (OSError, ValueError):
            recorded = None
        if recorded is not None and recorded != current:
            check = answers_exist or _answers_exist
            if check():
                raise RuntimeError(
                    "assist_experiment changed after annotators started answering (salt, "
                    "unit, block_size, the arms and their weights, or the study's "
                    f"{SECRET_FILE} file): pairs already "
                    "answered would move to other arms. Put it back as recorded in "
                    f"{path}, or start a new study. Recorded: {recorded}")
    os.makedirs(folder, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(current, handle, indent=2)
    os.replace(temporary, path)


def _answers_exist() -> bool:
    try:
        from potato.user_state_management import get_user_state_manager
        manager = get_user_state_manager()
        return any(manager.get_user_state(uid).get_annotated_instance_ids()
                   for uid in manager.get_user_ids())
    except Exception:  # noqa: BLE001 - no user state manager: nobody has answered
        return False
