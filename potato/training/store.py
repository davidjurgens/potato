"""Where training runs are recorded.

Every run leaves three kinds of trace, and they are separated because they have
different lifetimes:

``training_runs``
    One row per run: what was trained, on how much, how it scored, where the
    artifacts landed. This is a provenance ledger, not an experiment tracker --
    it answers "where did this prediction come from", not "which hyperparameters
    win".

``training_run_items``
    Which instance went into which split. This is the leak guard. Without it
    there is no way to refuse to prelabel an item the model was fitted on, and
    no way to tell whether round two's metrics were computed on data round one
    already saw.

``training_predictions``
    The durable copy of what a run predicted. Predictions written into item data
    at runtime do not survive a restart -- under the default in-memory store,
    ``item_data["predictions"]`` is populated from the input file at load time
    and nothing re-persists it. This table is what gets replayed at boot.

The subsystem that replaced this one -- ``DatabaseStateManager`` in
``active_learning_manager`` -- was a stub that logged "initialized successfully"
while creating no tables and saving no metrics. Nothing here should be able to
fail that quietly: every write commits or raises.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "TrainingRun",
    "RUN_STATES",
    "TERMINAL_STATES",
    "new_run_id",
    "record_run",
    "load_run",
    "list_runs",
    "latest_run",
    "delete_run",
    "prune_runs",
    "record_run_items",
    "run_item_splits",
    "training_split_ids",
    "all_training_split_ids",
    "record_predictions",
    "load_predictions",
    "predictions_for_instance",
    "delete_predictions_for_run",
    "register_backend",
    "backend_for_token",
    "touch_backend",
    "list_backends",
]


#: Run lifecycle. ``waiting`` is a run behind another in the manager's queue;
#: ``queued`` is a remote run waiting for its agent or scheduler. ``building``
#: covers bundle construction, which happens in the parent and can take a
#: while on a large corpus, so it is worth showing.
RUN_STATES = (
    "waiting", "queued", "building", "running", "evaluating",
    "success", "error", "cancelled",
)

#: States after which no further progress events are expected.
TERMINAL_STATES = frozenset({"success", "error", "cancelled"})


def new_run_id() -> str:
    """A sortable run id.

    Timestamp first so a directory listing is chronological, with a short
    random tail because two runs can start inside the same second.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return "%s-%s" % (stamp, uuid.uuid4().hex[:6])


@dataclass
class TrainingRun:
    """One training run, from queued to terminal."""

    run_id: str
    trainer: str
    #: ``"local"`` for the subprocess worker, otherwise the name of a backend
    #: under ``model_training.backends``.
    backend: str = "local"
    schema_names: List[str] = field(default_factory=list)
    kinds: List[str] = field(default_factory=list)
    status: str = "queued"
    #: ``manual`` | ``auto`` | ``api`` -- worth keeping, because "did a human
    #: ask for this run" changes how you read a sudden metric drop.
    trigger: str = "manual"
    created_at: float = 0.0
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    n_train: int = 0
    n_val: int = 0
    n_test: int = 0
    split_seed: int = 0
    params: Dict[str, Any] = field(default_factory=dict)
    metrics: Dict[str, Any] = field(default_factory=dict)
    artifact_dir: str = ""
    model_version: str = ""
    bundle_digest: str = ""
    error: str = ""
    error_code: str = ""
    pid: Optional[int] = None
    host: str = ""
    #: Where an agent backend left the model, ``host:/path``. The server
    #: holds only the predictions for such a run; ``artifact_dir`` is its
    #: own copy of what came back.
    artifact_uri: str = ""

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = time.time()
        if not self.host:
            self.host = os.uname().nodename if hasattr(os, "uname") else ""

    @property
    def duration(self) -> Optional[float]:
        """Wall-clock seconds, or ``None`` while still running."""
        if self.started_at is None or self.finished_at is None:
            return None
        return self.finished_at - self.started_at

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATES

    def to_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        out["duration"] = self.duration
        return out


# --------------------------------------------------------------- persistence

_MIGRATION = None
_BACKENDS_MIGRATION = None
_ARTIFACT_URI_MIGRATION = None
_PINNED_MIGRATION = None
_HUB_MIGRATION = None


def _artifact_uri_migration():
    from potato.persistence import Migration
    return Migration(
        name="0003_training_run_artifact_uri",
        sql="ALTER TABLE training_runs ADD COLUMN artifact_uri "
            "TEXT NOT NULL DEFAULT '';",
    )


def _pinned_migration():
    from potato.persistence import Migration
    return Migration(
        name="0004_training_pinned_items",
        sql="""
        CREATE TABLE IF NOT EXISTS training_pinned_items (
            project     TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            reason      TEXT NOT NULL,
            source      TEXT NOT NULL DEFAULT '',
            added_by    TEXT NOT NULL DEFAULT '',
            added_at    REAL NOT NULL,
            PRIMARY KEY (project, instance_id, reason)
        );
        """,
    )


def _hub_migration():
    from potato.persistence import Migration
    return Migration(
        name="0005_training_hub_pushes",
        sql="""
        CREATE TABLE IF NOT EXISTS training_hub_pushes (
            project    TEXT NOT NULL,
            run_id     TEXT NOT NULL,
            repo_id    TEXT NOT NULL,
            revision   TEXT NOT NULL DEFAULT '',
            url        TEXT NOT NULL DEFAULT '',
            private    INTEGER NOT NULL DEFAULT 1,
            pushed_by  TEXT NOT NULL DEFAULT '',
            pushed_at  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_training_hub_pushes_run
            ON training_hub_pushes (project, run_id);
        """,
    )


def _backends_migration():
    from potato.persistence import Migration
    return Migration(
        name="0002_training_backends",
        sql="""
        CREATE TABLE IF NOT EXISTS training_backends (
            project      TEXT NOT NULL,
            name         TEXT NOT NULL,
            token_digest TEXT NOT NULL,
            created_at   REAL NOT NULL,
            last_seen    REAL,
            agent_info   TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (project, name)
        );
        """,
    )


def _db(task_dir: str):
    from potato.persistence import Migration, get_db, register_migration

    global _MIGRATION, _BACKENDS_MIGRATION
    if _BACKENDS_MIGRATION is None:
        _BACKENDS_MIGRATION = _backends_migration()
    global _ARTIFACT_URI_MIGRATION, _PINNED_MIGRATION, _HUB_MIGRATION
    if _HUB_MIGRATION is None:
        _HUB_MIGRATION = _hub_migration()
    if _ARTIFACT_URI_MIGRATION is None:
        _ARTIFACT_URI_MIGRATION = _artifact_uri_migration()
    if _PINNED_MIGRATION is None:
        _PINNED_MIGRATION = _pinned_migration()
    if _MIGRATION is None:
        _MIGRATION = Migration(
            name="0001_training_runs",
            sql="""
            CREATE TABLE IF NOT EXISTS training_runs (
                project       TEXT NOT NULL,
                run_id        TEXT NOT NULL,
                trainer       TEXT NOT NULL,
                backend       TEXT NOT NULL DEFAULT 'local',
                schema_names  TEXT NOT NULL DEFAULT '[]',
                kinds         TEXT NOT NULL DEFAULT '[]',
                status        TEXT NOT NULL,
                trigger       TEXT NOT NULL DEFAULT 'manual',
                created_at    REAL NOT NULL,
                started_at    REAL,
                finished_at   REAL,
                n_train       INTEGER NOT NULL DEFAULT 0,
                n_val         INTEGER NOT NULL DEFAULT 0,
                n_test        INTEGER NOT NULL DEFAULT 0,
                split_seed    INTEGER NOT NULL DEFAULT 0,
                params        TEXT NOT NULL DEFAULT '{}',
                metrics       TEXT NOT NULL DEFAULT '{}',
                artifact_dir  TEXT NOT NULL DEFAULT '',
                model_version TEXT NOT NULL DEFAULT '',
                bundle_digest TEXT NOT NULL DEFAULT '',
                error         TEXT NOT NULL DEFAULT '',
                error_code    TEXT NOT NULL DEFAULT '',
                pid           INTEGER,
                host          TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (project, run_id)
            );
            CREATE INDEX IF NOT EXISTS idx_training_runs_recent
                ON training_runs (project, created_at DESC);

            CREATE TABLE IF NOT EXISTS training_run_items (
                project     TEXT NOT NULL,
                run_id      TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                split       TEXT NOT NULL,
                PRIMARY KEY (project, run_id, instance_id)
            );
            CREATE INDEX IF NOT EXISTS idx_training_run_items_split
                ON training_run_items (project, run_id, split);

            CREATE TABLE IF NOT EXISTS training_predictions (
                project     TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                schema_name TEXT NOT NULL,
                run_id      TEXT NOT NULL,
                payload     TEXT NOT NULL,
                confidence  REAL,
                created_at  REAL NOT NULL,
                PRIMARY KEY (project, instance_id, schema_name)
            );
            CREATE INDEX IF NOT EXISTS idx_training_predictions_run
                ON training_predictions (project, run_id);
            """,
        )
    register_migration(_MIGRATION)
    register_migration(_BACKENDS_MIGRATION)
    register_migration(_ARTIFACT_URI_MIGRATION)
    register_migration(_PINNED_MIGRATION)
    register_migration(_HUB_MIGRATION)
    return get_db(task_dir)


def _project(config: Dict[str, Any]) -> str:
    return config.get("annotation_task_name", "default")


def _task_dir(config: Dict[str, Any]) -> str:
    return config.get("task_dir", ".")


def training_root(config: Dict[str, Any]) -> str:
    """Where runs live: ``<task_dir>/<output_annotation_dir>/training``."""
    output_dir = config.get("output_annotation_dir", "annotation_output")
    return os.path.join(_task_dir(config), output_dir, "training")


def run_dir(config: Dict[str, Any], run_id: str) -> str:
    """One run's folder: its ``spec.json``, ``bundle/`` and ``artifacts/``."""
    return os.path.join(training_root(config), "runs", run_id)


# ------------------------------------------------------------------ runs

def record_run(config: Dict[str, Any], run: TrainingRun) -> None:
    """Insert or update one run.

    Called repeatedly as a run progresses, so it is an upsert rather than an
    insert. Raises on failure: a run that trained for an hour and then vanished
    because the write was swallowed is worse than a loud error.
    """
    if run.status not in RUN_STATES:
        raise ValueError(
            "Unknown run status %r; expected one of %s"
            % (run.status, ", ".join(RUN_STATES)))

    conn = _db(_task_dir(config))
    conn.execute(
        """INSERT INTO training_runs
               (project, run_id, trainer, backend, schema_names, kinds,
                status, trigger, created_at, started_at, finished_at,
                n_train, n_val, n_test, split_seed, params, metrics,
                artifact_dir, model_version, bundle_digest, error, error_code,
                pid, host, artifact_uri)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(project, run_id) DO UPDATE SET
               trainer=excluded.trainer, backend=excluded.backend,
               schema_names=excluded.schema_names, kinds=excluded.kinds,
               status=excluded.status, trigger=excluded.trigger,
               started_at=excluded.started_at,
               finished_at=excluded.finished_at,
               n_train=excluded.n_train, n_val=excluded.n_val,
               n_test=excluded.n_test, split_seed=excluded.split_seed,
               params=excluded.params, metrics=excluded.metrics,
               artifact_dir=excluded.artifact_dir,
               model_version=excluded.model_version,
               bundle_digest=excluded.bundle_digest,
               error=excluded.error, error_code=excluded.error_code,
               pid=excluded.pid, host=excluded.host,
               artifact_uri=excluded.artifact_uri""",
        (_project(config), run.run_id, run.trainer, run.backend,
         json.dumps(run.schema_names), json.dumps(run.kinds),
         run.status, run.trigger, run.created_at, run.started_at,
         run.finished_at, run.n_train, run.n_val, run.n_test, run.split_seed,
         json.dumps(run.params), json.dumps(run.metrics), run.artifact_dir,
         run.model_version, run.bundle_digest, run.error, run.error_code,
         run.pid, run.host, run.artifact_uri),
    )
    conn.commit()


def _row_to_run(row) -> TrainingRun:
    return TrainingRun(
        run_id=row["run_id"], trainer=row["trainer"], backend=row["backend"],
        schema_names=json.loads(row["schema_names"] or "[]"),
        kinds=json.loads(row["kinds"] or "[]"),
        status=row["status"], trigger=row["trigger"],
        created_at=row["created_at"], started_at=row["started_at"],
        finished_at=row["finished_at"], n_train=row["n_train"],
        n_val=row["n_val"], n_test=row["n_test"],
        split_seed=row["split_seed"],
        params=json.loads(row["params"] or "{}"),
        metrics=json.loads(row["metrics"] or "{}"),
        artifact_dir=row["artifact_dir"], model_version=row["model_version"],
        bundle_digest=row["bundle_digest"], error=row["error"],
        error_code=row["error_code"], pid=row["pid"], host=row["host"],
        artifact_uri=row["artifact_uri"] if "artifact_uri" in row.keys() else "")


def load_run(config: Dict[str, Any], run_id: str) -> Optional[TrainingRun]:
    """One run by id, or ``None``."""
    try:
        row = _db(_task_dir(config)).execute(
            "SELECT * FROM training_runs WHERE project = ? AND run_id = ?",
            (_project(config), run_id)).fetchone()
    except Exception:
        logger.debug("Could not read training run %s", run_id, exc_info=True)
        return None
    return _row_to_run(row) if row else None


def list_runs(config: Dict[str, Any], limit: int = 50,
              trainer: Optional[str] = None,
              status: Optional[str] = None) -> List[TrainingRun]:
    """Runs for this project, newest first."""
    sql = "SELECT * FROM training_runs WHERE project = ?"
    params: List[Any] = [_project(config)]
    if trainer:
        sql += " AND trainer = ?"
        params.append(trainer)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(int(limit))

    try:
        rows = _db(_task_dir(config)).execute(sql, params).fetchall()
    except Exception:
        logger.debug("Could not list training runs", exc_info=True)
        return []
    return [_row_to_run(r) for r in rows]


def latest_run(config: Dict[str, Any], trainer: Optional[str] = None,
               schema_name: Optional[str] = None,
               status: str = "success") -> Optional[TrainingRun]:
    """The newest run matching the filters.

    This is how a consumer asks "what model do we currently have for this
    schema" without knowing any run ids.
    """
    for run in list_runs(config, limit=200, trainer=trainer, status=status):
        if schema_name is None or schema_name in run.schema_names:
            return run
    return None


def delete_run(config: Dict[str, Any], run_id: str) -> None:
    """Forget a run and everything keyed to it, except its predictions.

    Predictions outlive their run deliberately -- see :func:`prune_runs`.
    """
    conn = _db(_task_dir(config))
    project = _project(config)
    conn.execute("DELETE FROM training_run_items WHERE project = ? "
                 "AND run_id = ?", (project, run_id))
    conn.execute("DELETE FROM training_runs WHERE project = ? AND run_id = ?",
                 (project, run_id))
    conn.commit()


def prune_runs(config: Dict[str, Any], retain: int = 5) -> List[str]:
    """Drop old runs, keeping the newest *retain* and anything still cited.

    A run whose predictions are live is never pruned however old it is.
    Deleting it would strand every one of those predictions with a run id that
    resolves to nothing, and "where did this prelabel come from" is the whole
    reason the ledger exists. Retention by record rather than by file mtime is
    the difference; mtime-based cleanup cannot see the citation.

    Returns the run ids actually deleted.
    """
    runs = list_runs(config, limit=10_000)
    if len(runs) <= retain:
        return []

    conn = _db(_task_dir(config))
    project = _project(config)
    try:
        cited = {r["run_id"] for r in conn.execute(
            "SELECT DISTINCT run_id FROM training_predictions "
            "WHERE project = ?", (project,)).fetchall()}
    except Exception:
        logger.debug("Could not read cited runs; pruning nothing",
                     exc_info=True)
        return []

    deleted = []
    for run in runs[retain:]:
        if run.run_id in cited:
            continue
        # An in-flight run is not old, it is just slow.
        if not run.is_terminal:
            continue
        delete_run(config, run.run_id)
        deleted.append(run.run_id)

    if deleted:
        logger.info("Pruned %d training run(s): %s",
                    len(deleted), ", ".join(deleted))
    return deleted


# ------------------------------------------------------------- run items

def record_run_items(config: Dict[str, Any], run_id: str,
                     splits: Dict[str, Iterable[str]]) -> int:
    """Record which instance landed in which split.

    *splits* maps a split name to its instance ids, e.g.
    ``{"train": [...], "val": [...]}``. Returns the number of rows written.
    """
    conn = _db(_task_dir(config))
    project = _project(config)
    rows = [(project, run_id, iid, split)
            for split, ids in splits.items() for iid in ids]
    if not rows:
        return 0
    conn.executemany(
        """INSERT INTO training_run_items (project, run_id, instance_id, split)
           VALUES (?,?,?,?)
           ON CONFLICT(project, run_id, instance_id)
           DO UPDATE SET split = excluded.split""", rows)
    conn.commit()
    return len(rows)


def run_item_splits(config: Dict[str, Any], run_id: str) -> Dict[str, str]:
    """``{instance_id: split}`` for one run."""
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT instance_id, split FROM training_run_items "
            "WHERE project = ? AND run_id = ?",
            (_project(config), run_id)).fetchall()
    except Exception:
        logger.debug("Could not read run items for %s", run_id, exc_info=True)
        return {}
    return {r["instance_id"]: r["split"] for r in rows}


def training_split_ids(config: Dict[str, Any], run_id: str) -> set:
    """Instance ids this run *fitted on*.

    The write-back layer's leak guard. Predicting onto an item the model was
    trained on produces a confident, meaningless prelabel, and if a human then
    accepts it the error is laundered into the next round's training data.
    """
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT instance_id FROM training_run_items "
            "WHERE project = ? AND run_id = ? AND split = 'train'",
            (_project(config), run_id)).fetchall()
    except Exception:
        logger.debug("Could not read train split for %s", run_id,
                     exc_info=True)
        return set()
    return {r["instance_id"] for r in rows}


def heldout_in_other_runs(config: Dict[str, Any], instance_ids: Iterable[str],
                          run_id: str) -> Dict[str, List[str]]:
    """``{run_id: [ids]}``: which of *instance_ids* other runs held out
    (val or test)."""
    wanted = {str(i) for i in instance_ids}
    if not wanted:
        return {}
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT run_id, instance_id FROM training_run_items "
            "WHERE project = ? AND run_id != ? AND split IN ('val', 'test')",
            (_project(config), run_id)).fetchall()
    except Exception:
        logger.debug("Could not read held-out splits", exc_info=True)
        return {}
    out: Dict[str, List[str]] = {}
    for r in rows:
        if r["instance_id"] in wanted:
            out.setdefault(r["run_id"], []).append(r["instance_id"])
    return {k: sorted(v) for k, v in out.items()}


def all_training_split_ids(config: Dict[str, Any]) -> set:
    """Instance ids any recorded run fitted on.

    An older run's prelabel on an item a newer run trained on is a prelabel on
    an item that now has a human label; write-back keeps it off.
    """
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT DISTINCT instance_id FROM training_run_items "
            "WHERE project = ? AND split = 'train'",
            (_project(config),)).fetchall()
    except Exception:
        logger.debug("Could not read train splits", exc_info=True)
        return set()
    return {r["instance_id"] for r in rows}


def fitted_split_ids(config: Dict[str, Any],
                     splits: Tuple[str, ...] = ("train", "val"),
                     run_id: Optional[str] = None) -> set:
    """Instance ids any recorded run (or the one *run_id* names) used in
    ``splits`` (fitting and model selection), raising when the ledger cannot
    be read.

    For comparisons that must not score a model on items it saw: unlike
    :func:`all_training_split_ids`, an unreadable ledger is an error here,
    not an empty set that would make every trained item look held out.
    """
    marks = ",".join("?" for _ in splits)
    sql = ("SELECT DISTINCT instance_id FROM training_run_items "
           f"WHERE project = ? AND split IN ({marks})")
    args: List[Any] = [_project(config), *splits]
    if run_id is not None:
        sql += " AND run_id = ?"
        args.append(run_id)
    rows = _db(_task_dir(config)).execute(sql, args).fetchall()
    return {r["instance_id"] for r in rows}


# ----------------------------------------------------------- predictions

def record_predictions(
    config: Dict[str, Any], run_id: str,
    predictions: Sequence[Tuple[str, str, Any, Optional[float]]],
) -> int:
    """Store predictions as ``(instance_id, schema_name, payload, confidence)``.

    One prediction per (instance, schema): a newer run supersedes an older
    one rather than accumulating, because item data has room for exactly one
    prelabel per schema and a table that disagreed with it would be a second
    source of truth.
    """
    if not predictions:
        return 0
    now = time.time()
    conn = _db(_task_dir(config))
    project = _project(config)
    conn.executemany(
        """INSERT INTO training_predictions
               (project, instance_id, schema_name, run_id, payload,
                confidence, created_at)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(project, instance_id, schema_name) DO UPDATE SET
               run_id=excluded.run_id, payload=excluded.payload,
               confidence=excluded.confidence,
               created_at=excluded.created_at""",
        [(project, iid, schema, run_id, json.dumps(payload), conf, now)
         for iid, schema, payload, conf in predictions])
    conn.commit()
    return len(predictions)


def has_prediction(config: Dict[str, Any], instance_id: str,
                   schema_name: str) -> bool:
    """Whether training stored a prediction for this item and scheme."""
    try:
        row = _db(_task_dir(config)).execute(
            "SELECT 1 FROM training_predictions WHERE project = ? AND "
            "instance_id = ? AND schema_name = ?",
            (_project(config), str(instance_id), str(schema_name))).fetchone()
    except Exception:
        logger.debug("Could not read training predictions", exc_info=True)
        return False
    return row is not None


def load_predictions(config: Dict[str, Any], run_id: Optional[str] = None,
                     instance_ids: Optional[Iterable[str]] = None
                     ) -> List[Dict[str, Any]]:
    """Every stored prediction, optionally filtered to one run or to some
    items.

    Replayed into item data at boot, because runtime-written predictions are
    not durable on their own.
    """
    sql = ("SELECT instance_id, schema_name, run_id, payload, confidence, "
           "created_at FROM training_predictions WHERE project = ?")
    params: List[Any] = [_project(config)]
    if run_id:
        sql += " AND run_id = ?"
        params.append(run_id)

    try:
        rows = _db(_task_dir(config)).execute(sql, params).fetchall()
    except Exception:
        logger.debug("Could not read training predictions", exc_info=True)
        return []

    wanted = None if instance_ids is None else {str(i) for i in instance_ids}
    out = []
    for row in rows:
        if wanted is not None and row["instance_id"] not in wanted:
            continue
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            logger.warning("Skipping unparseable prediction for %s/%s",
                           row["instance_id"], row["schema_name"])
            continue
        out.append({
            "instance_id": row["instance_id"],
            "schema_name": row["schema_name"],
            "run_id": row["run_id"],
            "payload": payload,
            "confidence": row["confidence"],
            "created_at": row["created_at"],
        })
    return out


def predictions_for_instance(config: Dict[str, Any], instance_id: str
                             ) -> Dict[str, Any]:
    """``{schema_name: payload}`` for one instance."""
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT schema_name, payload FROM training_predictions "
            "WHERE project = ? AND instance_id = ?",
            (_project(config), instance_id)).fetchall()
    except Exception:
        return {}

    out = {}
    for row in rows:
        try:
            out[row["schema_name"]] = json.loads(row["payload"])
        except (TypeError, ValueError):
            continue
    return out


def prediction_runs(config: Dict[str, Any],
                    instance_ids: Optional[Iterable[str]] = None
                    ) -> Dict[Tuple[str, str], str]:
    """``{(instance_id, schema_name): run_id}`` for the stored predictions.

    The stored prediction for a pair is the latest run's, so this names the
    run behind the prelabel an annotator sees.
    """
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT instance_id, schema_name, run_id FROM training_predictions "
            "WHERE project = ?", (_project(config),)).fetchall()
    except Exception:
        return {}
    wanted = None if instance_ids is None else {str(i) for i in instance_ids}
    return {(row["instance_id"], row["schema_name"]): row["run_id"]
            for row in rows
            if wanted is None or row["instance_id"] in wanted}


def delete_predictions_for_run(config: Dict[str, Any], run_id: str) -> int:
    """Retract a run's predictions -- the undo for a bad write-back."""
    conn = _db(_task_dir(config))
    cur = conn.execute(
        "DELETE FROM training_predictions WHERE project = ? AND run_id = ?",
        (_project(config), run_id))
    conn.commit()
    return cur.rowcount or 0


# ------------------------------------------------------------ hub pushes

def record_hub_push(config: Dict[str, Any], run_id: str, repo_id: str,
                    revision: str, url: str, private: bool,
                    pushed_by: str) -> None:
    conn = _db(_task_dir(config))
    conn.execute(
        """INSERT INTO training_hub_pushes
               (project, run_id, repo_id, revision, url, private, pushed_by,
                pushed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (_project(config), run_id, repo_id, revision, url, int(bool(private)),
         pushed_by, time.time()))
    conn.commit()


def hub_pushes(config: Dict[str, Any], run_id: str) -> List[Dict[str, Any]]:
    """Every push of a run's model, oldest first."""
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT repo_id, revision, url, private, pushed_by, pushed_at "
            "FROM training_hub_pushes WHERE project = ? AND run_id = ? "
            "ORDER BY pushed_at", (_project(config), run_id)).fetchall()
    except Exception:
        logger.debug("Could not read hub pushes", exc_info=True)
        return []
    return [dict(r, private=bool(r["private"])) for r in rows]


# ---------------------------------------------------------- pinned items

#: Why an item was pinned to the train split. ``hard_example`` comes from a
#: catalog slice, such as the items the model found nothing on.
PIN_REASONS = ("hard_example",)


def pin_items(config: Dict[str, Any], instance_ids: Sequence[str],
              reason: str = "hard_example", source: str = "",
              added_by: str = "") -> int:
    """Pin items to the train split of every later run. Returns how many
    were new."""
    if reason not in PIN_REASONS:
        raise ValueError("Unknown pin reason %r; expected one of %s"
                         % (reason, ", ".join(PIN_REASONS)))
    conn = _db(_task_dir(config))
    before = conn.total_changes
    now = time.time()
    conn.executemany(
        """INSERT OR IGNORE INTO training_pinned_items
               (project, instance_id, reason, source, added_by, added_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [(_project(config), str(i), reason, source, added_by, now)
         for i in dict.fromkeys(str(i) for i in instance_ids)])
    conn.commit()
    return conn.total_changes - before


def unpin_items(config: Dict[str, Any], instance_ids: Optional[Sequence[str]] = None,
                reason: str = "hard_example") -> int:
    """Unpin the given items, or every item pinned for *reason*."""
    conn = _db(_task_dir(config))
    if instance_ids is None:
        cur = conn.execute(
            "DELETE FROM training_pinned_items WHERE project = ? AND reason = ?",
            (_project(config), reason))
    else:
        cur = conn.executemany(
            "DELETE FROM training_pinned_items "
            "WHERE project = ? AND reason = ? AND instance_id = ?",
            [(_project(config), reason, str(i)) for i in instance_ids])
    conn.commit()
    return cur.rowcount or 0


def pinned_items(config: Dict[str, Any]) -> Dict[str, List[str]]:
    """``{reason: [instance_id, ...]}``, oldest first."""
    try:
        rows = _db(_task_dir(config)).execute(
            "SELECT instance_id, reason FROM training_pinned_items "
            "WHERE project = ? ORDER BY added_at, instance_id",
            (_project(config),)).fetchall()
    except Exception:
        logger.debug("Could not read pinned items", exc_info=True)
        return {}
    out: Dict[str, List[str]] = {}
    for row in rows:
        out.setdefault(row["reason"], []).append(row["instance_id"])
    return out


# ------------------------------------------------------------- backends

def _token_digest(token: str) -> str:
    # Unsalted SHA-256, as potato.server_utils.agent_tokens does: the tokens
    # are 256 random bits, so there is no dictionary for a salt to defeat.
    import hashlib
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def register_backend(config: Dict[str, Any], name: str) -> str:
    """Issue a token for a manually started agent and return it.

    Registering a name again replaces its token, which is how a leaked token
    is rotated. The plaintext is returned once and never stored.
    """
    import secrets

    token = secrets.token_urlsafe(32)
    conn = _db(_task_dir(config))
    conn.execute(
        """INSERT INTO training_backends
               (project, name, token_digest, created_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(project, name) DO UPDATE SET
               token_digest = excluded.token_digest,
               created_at = excluded.created_at""",
        (_project(config), name, _token_digest(token), time.time()))
    conn.commit()
    return token


def backend_for_token(config: Dict[str, Any], token: str) -> Optional[str]:
    """The registered backend name a token belongs to, or None."""
    import hmac

    if not token:
        return None
    digest = _token_digest(token)
    conn = _db(_task_dir(config))
    rows = conn.execute(
        "SELECT name, token_digest FROM training_backends WHERE project = ?",
        (_project(config),)).fetchall()
    for row in rows:
        if hmac.compare_digest(row["token_digest"], digest):
            return row["name"]
    return None


def touch_backend(config: Dict[str, Any], name: str,
                  agent_info: Optional[Dict[str, Any]] = None) -> None:
    conn = _db(_task_dir(config))
    if agent_info is None:
        conn.execute(
            "UPDATE training_backends SET last_seen = ? "
            "WHERE project = ? AND name = ?",
            (time.time(), _project(config), name))
    else:
        conn.execute(
            "UPDATE training_backends SET last_seen = ?, agent_info = ? "
            "WHERE project = ? AND name = ?",
            (time.time(), json.dumps(agent_info), _project(config), name))
    conn.commit()


def list_backends(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Registered agents: name, when registered, when last heard from."""
    conn = _db(_task_dir(config))
    rows = conn.execute(
        "SELECT name, created_at, last_seen, agent_info "
        "FROM training_backends WHERE project = ? ORDER BY name",
        (_project(config),)).fetchall()
    out = []
    for row in rows:
        try:
            info = json.loads(row["agent_info"] or "{}")
        except ValueError:
            info = {}
        out.append({"name": row["name"], "created_at": row["created_at"],
                    "last_seen": row["last_seen"], "agent_info": info})
    return out
