"""
The MONAI Label loop: Potato's items and finished labels go to a MONAI Label
server, the server trains on them, and its active-learning strategy picks the
next item an annotator gets.

    monai_label:
      servers:
        local: {url: "http://127.0.0.1:8000", token_env: MONAI_LABEL_TOKEN}
      loop:
        server: local
        model: segmentation_spleen
        schema: spleen               # needed only with two volume schemes
        trigger: fully_annotated     # or adjudicated
        train_after: 10              # start training every 10 labels sent
        strategy: random             # MONAI's /activelearning/<strategy>

Images. Each item's volume goes to ``PUT /datastore/image?image=<item id>``
as the 3D view gets it (volumes.engine_nifti: canonical voxel order, a fresh
header with the voxels and the affine and nothing else). The file the item
names is never sent: a DICOM header or a NIfTI's free-text fields can carry
patient data. Item ids must be plain names (letters, digits, ``.``, ``_``,
``-``) because MONAI's local datastore makes a file name of the id.

Labels. An item's label is final when (``trigger: fully_annotated``, the
default) ``min_annotators`` people have answered it, or (``trigger:
adjudicated``) an adjudicator has decided it. An adjudicated decision always
wins. With one answer that answer is sent; with several, their per-voxel
majority (or STAPLE, ``consensus: staple``). An item waiting in the
adjudication queue is held until it is decided. The masks become one label
map in the model's values (monai_label.scheme_values) on the same grid as the
uploaded image, sent to ``PUT /datastore/label?image=<id>&tag=final``. A
label identical to the last one sent is not sent again.

The hooks (:func:`on_save` from annotation_commit, :func:`on_adjudication`
from the adjudication manager) only write a row to a small SQLite queue in
``<task_dir>/.potato/monai_label.sqlite``. A background thread does the
network work, with timeouts and exponential backoff; failures are logged and
shown at ``GET /admin/api/monai_label``. Nothing here raises at an annotator.

Training. After every ``train_after`` labels sent (new or changed), Potato
calls ``POST /train/<model>`` with ``train_params`` as the body. ``potato
monai-label train`` and ``POST /admin/api/monai_label/train`` start it by
hand; ``GET /train/`` is read for the status.

Active learning. With ``strategy`` set and ``assignment_strategy:
active_learning``, each assignment asks ``POST /activelearning/<strategy>``
(``strategy_timeout`` seconds, 2 by default) for an item, and serves it first
when it is one this user may be given. Any error, timeout, or an id the user
may not have falls back to the normal order; after an error the server is not
asked again for a minute.

Security. MONAI Label has no authentication beyond an optional bearer token
and its documentation says to run it on a trusted network. Servers come only
from the config, tokens only from environment variables, redirects are not
followed, and nothing from item data goes into a URL: the item id travels as
a query parameter, and the model and strategy names are config values checked
against a plain-name pattern.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TRIGGERS = ("fully_annotated", "adjudicated")
CONSENSUS = ("majority", "staple")
#: Item ids, model and strategy names that may be sent. MONAI's local
#: datastore names files after the image id, so no separators or leading dot.
PLAIN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
LOOP_KEYS = ("server", "model", "schema", "trigger", "min_annotators", "consensus",
             "train_after", "train_params", "strategy", "strategy_params",
             "strategy_timeout", "timeout", "push_images_on_start")
DB_NAME = os.path.join(".potato", "monai_label.sqlite")
MAX_ATTEMPTS = 6
#: Seconds the active-learning query is skipped after it fails.
AL_PAUSE = 60.0
#: Seconds a model's /info/ label values are reused.
INFO_TTL = 300.0


class _Transient(Exception):
    """A failure worth retrying (no answer, 408, 429, 5xx)."""


# ---------------------------------------------------------------------------
# Settings and validation
# ---------------------------------------------------------------------------

def _volume_schemes(config) -> List[dict]:
    return [s for s in (config or {}).get("annotation_schemes") or []
            if isinstance(s, dict) and s.get("annotation_type") == "volume_annotation"]


def _assignment_strategy(config) -> str:
    strat = (config or {}).get("assignment_strategy")
    if isinstance(strat, dict):
        strat = strat.get("name")
    return str(strat or "").lower()


def validate_config(config: Dict[str, Any], error=ValueError) -> None:
    """Check ``monai_label`` (servers and loop); raise ``error`` with every problem."""
    block = (config or {}).get("monai_label")
    if block is None:
        return
    problems: List[str] = []
    if not isinstance(block, dict):
        raise error("monai_label must be a mapping with 'servers' (and optionally 'loop')")
    servers = block.get("servers")
    if servers is not None and not isinstance(servers, dict):
        problems.append("monai_label.servers must map server names to {url, token_env}")
        servers = {}
    for name, server in (servers or {}).items():
        where = f"monai_label.servers.{name}"
        if not isinstance(server, dict):
            problems.append(f"{where} must be a mapping with url and token_env")
            continue
        if not str(server.get("url") or "").startswith(("http://", "https://")):
            problems.append(f"{where}.url must be an http:// or https:// URL")
        if server.get("token_env") is not None and not isinstance(server.get("token_env"), str):
            problems.append(f"{where}.token_env must name an environment variable")
    loop = block.get("loop")
    if loop is not None:
        problems += _loop_problems(config, loop, servers or {})
    if problems:
        raise error("Invalid monai_label configuration:\n  - " + "\n  - ".join(problems))


def _loop_problems(config, loop, servers) -> List[str]:
    if not isinstance(loop, dict):
        return ["monai_label.loop must be a mapping (server, model, ...)"]
    out = []
    where = "monai_label.loop"
    server = loop.get("server")
    if not isinstance(server, str) or not server:
        out.append(f"{where}.server is required: a server named under monai_label.servers")
    elif server not in servers:
        out.append(f"{where}.server '{server}' is not under monai_label.servers "
                   f"(has: {', '.join(sorted(servers)) or 'none'})")
    model = loop.get("model")
    if not isinstance(model, str) or not PLAIN_NAME.match(model):
        out.append(f"{where}.model is required: the MONAI Label model to send labels for "
                   f"and train (letters, digits, '.', '_', '-')")
    schemes = _volume_schemes(config)
    names = [s.get("name") for s in schemes]
    schema = loop.get("schema")
    if schema is not None:
        if schema not in names:
            out.append(f"{where}.schema '{schema}' is not a volume_annotation scheme "
                       f"(volume schemes: {', '.join(map(str, names)) or 'none'})")
    elif len(schemes) != 1:
        out.append(f"{where}.schema is required: the config has {len(schemes)} "
                   f"volume_annotation schemes" + (f" ({', '.join(map(str, names))})"
                                                   if names else ""))
    trigger = loop.get("trigger", "fully_annotated")
    if trigger not in TRIGGERS:
        out.append(f"{where}.trigger must be fully_annotated or adjudicated, not {trigger!r}")
    elif trigger == "adjudicated" and not ((config.get("adjudication") or {}).get("enabled")):
        out.append(f"{where}.trigger is adjudicated but adjudication.enabled is not true, "
                   f"so no label would ever be sent")
    for key in ("min_annotators",):
        value = loop.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                  or value < 1):
            out.append(f"{where}.{key} must be a whole number of at least 1")
    value = loop.get("train_after")
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        out.append(f"{where}.train_after must be a whole number (0 turns automatic "
                   f"training off)")
    if loop.get("consensus", "majority") not in CONSENSUS:
        out.append(f"{where}.consensus must be majority or staple")
    for key in ("train_params", "strategy_params"):
        if loop.get(key) is not None and not isinstance(loop.get(key), dict):
            out.append(f"{where}.{key} must be a mapping")
    strategy = loop.get("strategy")
    if strategy is not None:
        if not isinstance(strategy, str) or not PLAIN_NAME.match(strategy):
            out.append(f"{where}.strategy must be a MONAI Label strategy name "
                       f"(random, first, epistemic, ...)")
        elif _assignment_strategy(config) != "active_learning":
            out.append(f"{where}.strategy picks items only under assignment_strategy: "
                       f"active_learning (the config has "
                       f"{_assignment_strategy(config) or 'the default'})")
    for key, ceiling in (("strategy_timeout", 30), ("timeout", 3600)):
        value = loop.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not 0 < value <= ceiling):
            out.append(f"{where}.{key} must be a number of seconds above 0 and at most {ceiling}")
    if loop.get("push_images_on_start") is not None \
            and not isinstance(loop.get("push_images_on_start"), bool):
        out.append(f"{where}.push_images_on_start must be true or false")
    return out


def settings(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The resolved loop settings, or None when there is no ``monai_label.loop``."""
    loop = ((config or {}).get("monai_label") or {}).get("loop")
    if not isinstance(loop, dict):
        return None
    schemes = _volume_schemes(config)
    scheme = next((s for s in schemes if s.get("name") == loop.get("schema")), None) \
        if loop.get("schema") else (schemes[0] if len(schemes) == 1 else None)
    if scheme is None:
        return None
    min_annotators = loop.get("min_annotators")
    if not min_annotators:
        try:
            from potato.server_utils.config_module import resolve_num_annotators_per_item
            cap = resolve_num_annotators_per_item(config)
        except Exception:  # noqa: BLE001 - a bad cap is validation's to report
            cap = -1
        min_annotators = cap if isinstance(cap, int) and cap > 0 else 1
    return {
        "server": str(loop.get("server")),
        "model": str(loop.get("model")),
        "scheme": scheme,
        "source_field": scheme.get("source_field") or "volume",
        "trigger": loop.get("trigger") or "fully_annotated",
        "min_annotators": int(min_annotators),
        "consensus": loop.get("consensus") or "majority",
        "train_after": int(loop.get("train_after") or 0),
        "train_params": dict(loop.get("train_params") or {}),
        "strategy": loop.get("strategy") or None,
        "strategy_params": dict(loop.get("strategy_params") or {}),
        "strategy_timeout": float(loop.get("strategy_timeout") or 2.0),
        "timeout": float(loop.get("timeout") or 120.0),
        "push_images_on_start": bool(loop.get("push_images_on_start", False)),
    }


# ---------------------------------------------------------------------------
# The MONAI Label client
# ---------------------------------------------------------------------------

class Client:
    """The few MONAI Label calls the loop makes. Every call names the server
    from the config, carries the token from the environment, has a timeout,
    and does not follow redirects."""

    def __init__(self, config, cfg, session=None):
        from potato.media.monai_label import _server
        self.server = _server(config, cfg["server"])
        self.config = config
        self.cfg = cfg
        self._session = session

    @property
    def session(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
        return self._session

    def _call(self, method, path, timeout, **kwargs):
        import requests
        from potato.media.monai_label import MonaiLabelError, _headers
        try:
            response = self.session.request(method, f"{self.server['url']}{path}",
                                            headers=_headers(self.server), timeout=timeout,
                                            allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise _Transient(f"could not reach MONAI Label: {type(exc).__name__}") from None
        code = response.status_code
        if 200 <= code < 300:
            return response
        detail = ""
        try:
            body = response.json()
            detail = str(body.get("detail") if isinstance(body, dict) else body)[:200]
        except ValueError:
            pass
        message = f"MONAI Label answered HTTP {code} for {method} {path}" + (
            f": {detail}" if detail else "")
        if code in (408, 429) or code >= 500:
            raise _Transient(message)
        raise MonaiLabelError(message)

    def put_image(self, item_id: str, nifti: bytes) -> None:
        self._call("PUT", "/datastore/image", self.cfg["timeout"], params={"image": item_id},
                   data={"params": "{}"},
                   files={"file": ("image.nii.gz", nifti, "application/octet-stream")})

    def put_label(self, item_id: str, nifti: bytes, info: Dict[str, Any]) -> None:
        self._call("PUT", "/datastore/label", self.cfg["timeout"],
                   params={"image": item_id, "tag": "final"},
                   data={"params": json.dumps(info)},
                   files={"label": ("label.nii.gz", nifti, "application/octet-stream")})

    def model_labels(self) -> Dict[str, int]:
        """``{label name: value}`` the loop's model declares in ``GET /info/``
        (as monai_label.model_labels, with an unreachable server retryable)."""
        from potato.media.monai_label import MonaiLabelError
        body = self._call("GET", "/info/", 30).json() or {}
        models = body.get("models") or {}
        model = self.cfg["model"]
        if model not in models:
            raise MonaiLabelError(f"MONAI Label has no model '{model}' (it has "
                                  f"{', '.join(sorted(models)) or 'none'})")
        labels = models[model].get("labels") or {}
        if isinstance(labels, list):
            labels = {name: n for n, name in enumerate(labels, start=1)}
        return {str(k): int(v) for k, v in labels.items()}

    def train(self) -> Dict[str, Any]:
        response = self._call("POST", f"/train/{self.cfg['model']}", 30,
                              json=self.cfg["train_params"] or None)
        try:
            return response.json() if response.content else {}
        except ValueError:
            return {}

    def train_status(self) -> Dict[str, Any]:
        from potato.media.monai_label import MonaiLabelError
        try:
            response = self._call("GET", "/train/", 10)
        except MonaiLabelError as exc:
            if "HTTP 404" in str(exc):
                return {"status": "none", "detail": "no training task has run"}
            raise
        task = response.json() if response.content else {}
        if not isinstance(task, dict):
            return {"status": "unknown"}
        out = {k: task.get(k) for k in ("id", "status", "start_ts", "end_ts") if k in task}
        result = task.get("result")
        if result is not None and len(json.dumps(result, default=str)) <= 2000:
            out["result"] = result
        return out

    def datastore_stats(self) -> Dict[str, Any]:
        response = self._call("GET", "/datastore/", 10, params={"output": "stats"})
        body = response.json() if response.content else {}
        return body if isinstance(body, dict) else {}

    def sample(self) -> Optional[str]:
        response = self._call("POST", f"/activelearning/{self.cfg['strategy']}",
                              self.cfg["strategy_timeout"],
                              json=self.cfg["strategy_params"] or {})
        body = response.json() if response.content else {}
        found = body.get("id") if isinstance(body, dict) else None
        return str(found) if found not in (None, "") else None


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------

class Store:
    """What was sent, what waits, and what failed: one row per item for the
    image and one for the label, plus the training counter."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            for table in ("images", "labels"):
                db.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                    item_id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL DEFAULT 0,
                    last_error TEXT DEFAULT '', detail TEXT DEFAULT '', sent_hash TEXT DEFAULT '',
                    sent_at REAL, updated_at REAL NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def queue(self, table: str, item_id: str, force: bool = False) -> bool:
        """Mark an item to be (re)sent. An image already sent stays sent unless forced."""
        with self._lock, self._connect() as db:
            row = db.execute(f"SELECT status FROM {table} WHERE item_id=?", (item_id,)).fetchone()
            if row and table == "images" and row[0] == "sent" and not force:
                return False
            db.execute(f"""INSERT INTO {table} (item_id, status, attempts, next_attempt_at,
                    updated_at) VALUES (?, 'pending', 0, 0, ?)
                ON CONFLICT(item_id) DO UPDATE SET status='pending', attempts=0,
                    next_attempt_at=0, updated_at=excluded.updated_at""",
                       (item_id, time.time()))
        return True

    def due(self, table: str, now: Optional[float] = None, limit: int = 50) -> List[Tuple[str, int]]:
        with self._lock, self._connect() as db:
            return db.execute(f"""SELECT item_id, attempts FROM {table}
                WHERE status='pending' AND next_attempt_at<=? ORDER BY updated_at LIMIT ?""",
                              (time.time() if now is None else now, limit)).fetchall()

    def row(self, table: str, item_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as db:
            db.row_factory = sqlite3.Row
            found = db.execute(f"SELECT * FROM {table} WHERE item_id=?", (item_id,)).fetchone()
        return dict(found) if found else None

    def mark(self, table: str, item_id: str, status: str, *, error: str = "", detail: str = "",
             attempts: Optional[int] = None, retry_in: float = 0.0,
             sent_hash: Optional[str] = None) -> None:
        now = time.time()
        with self._lock, self._connect() as db:
            db.execute(f"""INSERT INTO {table} (item_id, status, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(item_id) DO NOTHING""", (item_id, status, now))
            db.execute(f"""UPDATE {table} SET status=?, last_error=?, detail=?,
                    attempts=COALESCE(?, attempts), next_attempt_at=?, updated_at=?,
                    sent_hash=COALESCE(?, sent_hash),
                    sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END
                WHERE item_id=?""",
                       (status, error[:500], detail[:300], attempts, now + retry_in, now,
                        sent_hash, status, now, item_id))

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock, self._connect() as db:
            db.execute("""INSERT INTO meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (key, json.dumps(value)))

    def add_to_counter(self, key: str, n: int) -> int:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            value = (json.loads(row[0]) if row else 0) + n
            db.execute("""INSERT INTO meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (key, json.dumps(value)))
        return value

    def summary(self) -> Dict[str, Any]:
        with self._lock, self._connect() as db:
            counts = {table: dict(db.execute(
                f"SELECT status, COUNT(*) FROM {table} GROUP BY status").fetchall())
                for table in ("images", "labels")}
            errors = []
            for table in ("images", "labels"):
                errors += [{"kind": table[:-1], "item_id": r[0], "status": r[1], "attempts": r[2],
                            "error": r[3], "updated_at": r[4]}
                           for r in db.execute(f"""SELECT item_id, status, attempts, last_error,
                               updated_at FROM {table} WHERE last_error != ''
                               ORDER BY updated_at DESC LIMIT 20""")]
            waiting = [{"item_id": r[0], "reason": r[1]} for r in db.execute(
                """SELECT item_id, detail FROM labels WHERE status='waiting'
                   ORDER BY updated_at DESC LIMIT 50""")]
        errors.sort(key=lambda e: e["updated_at"] or 0, reverse=True)
        return {
            "images": {s: counts["images"].get(s, 0) for s in ("pending", "sent", "failed")},
            "labels": {s: counts["labels"].get(s, 0)
                       for s in ("pending", "sent", "waiting", "failed")},
            "recent_errors": errors[:20],
            "waiting": waiting,
        }


# ---------------------------------------------------------------------------
# Where answers come from: the live server, or the files a stopped one left
# ---------------------------------------------------------------------------

def _parse(value: Any) -> Optional[Dict[str, Any]]:
    from potato.server_utils.iaa.volume_agreement import _annotation
    return _annotation(value)


class LiveSource:
    """Items, answers and decisions from the running server's managers."""

    def __init__(self, scheme_name: str):
        self.scheme_name = scheme_name

    def item_ids(self) -> List[str]:
        from potato.item_state_management import get_item_state_manager
        return [str(i) for i in get_item_state_manager().get_instance_ids()]

    def item(self, item_id: str) -> Dict[str, Any]:
        from potato.item_state_management import get_item_state_manager
        found = get_item_state_manager().find_item(item_id)
        data = found.get_data() if found is not None and hasattr(found, "get_data") else None
        return data if isinstance(data, dict) else {}

    def annotator_count(self, item_id: str) -> int:
        from potato.item_state_management import get_item_state_manager
        return len(get_item_state_manager().get_annotators_for_item(item_id) or ())

    def answers(self, item_id: str) -> Dict[str, Dict[str, Any]]:
        from potato.item_state_management import get_item_state_manager
        from potato.user_state_management import get_user_state_manager
        usm = get_user_state_manager()
        out = {}
        for user in sorted(get_item_state_manager().get_annotators_for_item(item_id) or ()):
            state = usm.get_user_state(user)
            if state is None:
                continue
            for _ in range(3):        # the annotator may be saving on another thread
                try:
                    labels = list((state.get_label_annotations(item_id) or {}).items())
                    break
                except RuntimeError:
                    time.sleep(0.01)
            else:
                continue
            mine = {label.get_name(): value for label, value in labels
                    if getattr(label, "get_schema", lambda: None)() == self.scheme_name}
            answer = _parse(mine) or next((a for a in map(_parse, mine.values()) if a), None)
            if answer:
                out[user] = answer
        return out

    def decision(self, item_id: str) -> Optional[Dict[str, Any]]:
        try:
            from potato.adjudication import get_adjudication_manager
            manager = get_adjudication_manager()
            decided = manager.decisions.get(str(item_id)) if manager else None
        except Exception:  # noqa: BLE001 - adjudication is optional
            return None
        return _parse((decided.label_decisions or {}).get(self.scheme_name)) if decided else None

    def awaiting_adjudication(self, item_id: str) -> bool:
        try:
            from potato.adjudication import get_adjudication_manager
            manager = get_adjudication_manager()
            queued = manager.queue.get(str(item_id)) if manager else None
        except Exception:  # noqa: BLE001
            return False
        return queued is not None and getattr(queued, "status", "") != "completed"


class FileSource:
    """The same, read from a study's output directory (``potato monai-label``
    with the server stopped or running): the export's view of the answers."""

    def __init__(self, context, scheme: Dict[str, Any]):
        from potato.export.volume_exporter import ADJUDICATED, _records
        self.context = context
        self._answers: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._decisions: Dict[str, Dict[str, Any]] = {}
        for record, _item, annotation in _records(context, scheme):
            iid = str(record.get("instance_id"))
            if record.get("user_id") == ADJUDICATED:
                self._decisions[iid] = annotation
            else:
                self._answers.setdefault(iid, {})[str(record.get("user_id"))] = annotation

    def item_ids(self) -> List[str]:
        return [str(i) for i in self.context.items]

    def item(self, item_id: str) -> Dict[str, Any]:
        found = self.context.items.get(str(item_id))
        return found if isinstance(found, dict) else {}

    def annotator_count(self, item_id: str) -> int:
        return len(self._answers.get(str(item_id), {}))

    def answers(self, item_id: str) -> Dict[str, Dict[str, Any]]:
        return dict(self._answers.get(str(item_id), {}))

    def decision(self, item_id: str) -> Optional[Dict[str, Any]]:
        return self._decisions.get(str(item_id))

    def awaiting_adjudication(self, item_id: str) -> bool:
        # The adjudication queue lives in the server's memory, not on disk:
        # from files only a decision is known. Use trigger: adjudicated when
        # every label must wait for an adjudicator.
        return False


# ---------------------------------------------------------------------------
# Label maps
# ---------------------------------------------------------------------------

def label_nifti(labels_ijk, volume) -> bytes:
    """A label map as .nii.gz bytes on the uploaded image's grid: canonical
    voxel order and affine (as volumes.engine_nifti), a fresh header."""
    import nibabel as nib
    import numpy as np
    top = int(np.max(labels_ijk, initial=0))
    image = nib.Nifti1Image(np.asarray(labels_ijk, dtype=np.uint8 if top <= 255 else np.uint16),
                            np.asarray(volume.affine, dtype=float))
    image.header.set_xyzt_units("mm")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as gz:
        gz.write(image.to_bytes())
    return buffer.getvalue()


def labelmap_from_masks(masks: Dict[str, Any], shape, values: Dict[str, int],
                        order: List[str]):
    """``{label: boolean mask}`` as one integer map, each label as its value;
    where labels overlap the later one in ``order`` wins (as volume_masks.labelmap)."""
    import numpy as np
    top = max((int(values[name]) for name in order), default=0)
    out = np.zeros(tuple(int(n) for n in shape), dtype=np.uint8 if top <= 255 else np.uint16)
    for name in order:
        mask = masks.get(name)
        if mask is not None:
            out[mask] = int(values[name])
    return out


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------

class Loop:
    def __init__(self, config, cfg, store: Store, source, session=None):
        self.config = config
        self.cfg = cfg
        self.store = store
        self.source = source
        self.client = Client(config, cfg, session=session)
        self._values: Optional[Tuple[float, Dict[str, int]]] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._al_lock = threading.Lock()
        self.al = {"asked": 0, "suggested": 0, "errors": 0, "skipped": 0,
                   "last_error": "", "paused_until": 0.0}
        self.images_queued_at_start = False

    # -- values ---------------------------------------------------------------

    def model_values(self) -> Dict[str, int]:
        """Each scheme label's value in the model's label map (cached briefly)."""
        from potato.media.monai_label import scheme_values
        if self._values and time.time() - self._values[0] < INFO_TTL:
            return self._values[1]
        values = scheme_values(self.cfg["scheme"], self.client.model_labels())
        self._values = (time.time(), values)
        return values

    # -- images ---------------------------------------------------------------

    def _volume(self, item_id: str):
        from potato.media.volumes import open_item_volume
        path = self.source.item(item_id).get(self.cfg["source_field"])
        if not isinstance(path, str) or not path:
            raise ValueError(f"item {item_id} names no volume in '{self.cfg['source_field']}'")
        return open_item_volume(self.config, path)

    def push_image(self, item_id: str, volume=None) -> None:
        """Send one item's image (engine_nifti: canonical, fresh header)."""
        from potato.media.volumes import engine_nifti
        if not PLAIN_NAME.match(item_id):
            raise ValueError(f"item id {item_id!r} cannot be a MONAI Label image id: use "
                             f"letters, digits, '.', '_' and '-' only")
        volume = volume if volume is not None else self._volume(item_id)
        self.client.put_image(item_id, engine_nifti(volume))
        self.store.mark("images", item_id, "sent", attempts=0)

    # -- labels ---------------------------------------------------------------

    def final_answer(self, item_id: str) -> Tuple[Optional[List[Dict[str, Any]]], str]:
        """``(answers to combine, how)`` when the item's label is final, else
        ``(None, why it waits)``."""
        decided = self.source.decision(item_id)
        if decided:
            return [decided], "adjudicated"
        if self.cfg["trigger"] == "adjudicated":
            return None, "no adjudicated decision yet"
        if self.source.awaiting_adjudication(item_id):
            return None, "waiting for adjudication"
        answers = list(self.source.answers(item_id).values())
        if len(answers) < self.cfg["min_annotators"]:
            return None, f"{len(answers)} of {self.cfg['min_annotators']} annotators"
        return answers, ("single" if len(answers) == 1 else self.cfg["consensus"])

    def build_label(self, item_id: str, volume=None) -> Tuple[Optional[bytes], str, Any, int]:
        """``(label .nii.gz, how, volume, readers)``; bytes None with the reason when not final."""
        from potato.media.volume_masks import label_volume
        answers, how = self.final_answer(item_id)
        if answers is None:
            return None, how, None, 0
        volume = volume if volume is not None else self._volume(item_id)
        shape = list(volume.shape)
        fitting = [a for a in answers if list(a.get("shape") or shape) == shape]
        if not fitting:
            raise ValueError(f"the answers were drawn on a volume of shape "
                             f"{answers[0].get('shape')}; the file is now {shape}")
        values = self.model_values()
        order = list(values)
        if len(fitting) == 1:
            masks = {name: label_volume(fitting[0], shape, name) for name in order}
        else:
            from potato.media.volume_consensus import consensus_masks
            method = "staple" if how == "staple" and len(fitting) >= 3 else "majority"
            masks = consensus_masks(fitting, shape, order, method)
        return (label_nifti(labelmap_from_masks(masks, shape, values, order), volume), how,
                volume, len(fitting))

    def push_label(self, item_id: str, force: bool = False) -> str:
        """Send an item's final label. Returns sent, unchanged or waiting."""
        if not PLAIN_NAME.match(item_id):
            raise ValueError(f"item id {item_id!r} cannot be a MONAI Label image id: use "
                             f"letters, digits, '.', '_' and '-' only")
        data, how, volume, readers = self.build_label(item_id)
        if data is None:
            self.store.mark("labels", item_id, "waiting", detail=how, attempts=0)
            return "waiting"
        digest = hashlib.sha256(data).hexdigest()
        previous = self.store.row("labels", item_id) or {}
        if previous.get("sent_hash") == digest and not force:
            self.store.mark("labels", item_id, "sent", detail=how, attempts=0)
            return "unchanged"
        image = self.store.row("images", item_id) or {}
        if image.get("status") != "sent":
            self.push_image(item_id, volume)
        # Only how the label was reached and how many people: no names.
        self.client.put_label(item_id, data, {"source": "potato", "method": how,
                                              "annotators": readers})
        self.store.mark("labels", item_id, "sent", detail=how, attempts=0, sent_hash=digest)
        logger.info("MONAI Label: sent the %s label for %s", how, item_id)
        self._count_label()
        return "sent"

    # -- training -------------------------------------------------------------

    def _count_label(self) -> None:
        count = self.store.add_to_counter("labels_since_training", 1)
        if self.cfg["train_after"] and count >= self.cfg["train_after"]:
            self.train("auto")

    def train(self, trigger: str = "manual") -> Dict[str, Any]:
        """Start training the model. Never raises; the outcome is recorded."""
        from potato.media.monai_label import MonaiLabelError
        record: Dict[str, Any] = {"at": time.time(), "trigger": trigger,
                                  "labels": self.store.get_meta("labels_since_training", 0)}
        try:
            answer = self.client.train()
            record.update(started=True, task=answer if isinstance(answer, dict) else {})
            self.store.set_meta("labels_since_training", 0)
        except (MonaiLabelError, _Transient) as exc:
            busy = "HTTP 409" in str(exc) or "HTTP 429" in str(exc)
            record.update(started=False, error=("a training task is already running"
                                                if busy else str(exc)))
            logger.warning("MONAI Label: training (%s) did not start: %s", trigger,
                           record["error"])
        self.store.set_meta("last_training", record)
        return record

    # -- active learning --------------------------------------------------------

    def suggest(self, username: str) -> Optional[str]:
        """MONAI's next item, or None (no strategy, paused, error, nothing left)."""
        if not self.cfg["strategy"]:
            return None
        with self._al_lock:
            if time.time() < self.al["paused_until"]:
                self.al["skipped"] += 1
                return None
            self.al["asked"] += 1
        try:
            found = self.client.sample()
        except Exception as exc:  # noqa: BLE001 - assignment falls back to its order
            with self._al_lock:
                self.al["errors"] += 1
                self.al["last_error"] = str(exc)[:300]
                self.al["paused_until"] = time.time() + AL_PAUSE
            logger.warning("MONAI Label active learning failed (%s); using the normal "
                           "order for %ds", exc, int(AL_PAUSE))
            return None
        if found:
            with self._al_lock:
                self.al["suggested"] += 1
        return found

    # -- the worker -------------------------------------------------------------

    def process_due(self, now: Optional[float] = None) -> int:
        """Send every due image and label. Returns how many were sent."""
        from potato.media.monai_label import MonaiLabelError
        from potato.media.volumes import VolumeError
        if self.cfg["push_images_on_start"] and not self.images_queued_at_start:
            self.images_queued_at_start = True
            for iid in self.source.item_ids():
                if self.source.item(iid).get(self.cfg["source_field"]):
                    self.store.queue("images", iid)
        sent = 0
        for table in ("images", "labels"):
            for item_id, attempts in self.store.due(table, now):
                try:
                    if table == "images":
                        self.push_image(item_id)
                        sent += 1
                    else:
                        sent += self.push_label(item_id) == "sent"
                except _Transient as exc:
                    attempts += 1
                    failed = attempts >= MAX_ATTEMPTS
                    self.store.mark(table, item_id, "failed" if failed else "pending",
                                    error=str(exc), attempts=attempts,
                                    retry_in=min(3600.0, 30.0 * 2 ** attempts))
                    logger.warning("MONAI Label: %s for %s not sent (%s)%s", table[:-1],
                                   item_id, exc, "; giving up" if failed else "; will retry")
                except (MonaiLabelError, VolumeError, ValueError, OSError) as exc:
                    self.store.mark(table, item_id, "failed", error=_public(exc),
                                    attempts=attempts + 1)
                    logger.warning("MONAI Label: %s for %s not sent: %s", table[:-1],
                                   item_id, exc)
                except Exception as exc:  # noqa: BLE001 - one bad item must not stop the rest
                    self.store.mark(table, item_id, "failed", error=_public(exc),
                                    attempts=attempts + 1)
                    logger.exception("MONAI Label: %s for %s failed", table[:-1], item_id)
        return sent

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="monai-label-loop")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.process_due()
            except Exception:  # noqa: BLE001 - the worker outlives one bad pass
                logger.exception("MONAI Label loop worker error")
            self._wake.wait(timeout=15)
            self._wake.clear()

    # -- status -----------------------------------------------------------------

    def status(self, remote: bool = True) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "enabled": True, "server": self.cfg["server"], "model": self.cfg["model"],
            "schema": self.cfg["scheme"].get("name"), "trigger": self.cfg["trigger"],
            "min_annotators": self.cfg["min_annotators"], **self.store.summary(),
            "training": {"train_after": self.cfg["train_after"],
                         "labels_since_training": self.store.get_meta("labels_since_training", 0),
                         "last_trigger": self.store.get_meta("last_training")},
            "active_learning": {"strategy": self.cfg["strategy"], **dict(self.al)},
        }
        if remote:
            try:
                out["training"]["server_status"] = self.client.train_status()
            except Exception as exc:  # noqa: BLE001 - shown, not raised
                # Potato's own MonaiLabelError and _Transient carry a fixed
                # message (HTTP status, error type); anything else, such as a
                # non-JSON answer's decoder error, is logged instead.
                from potato.server_utils.public_errors import user_message
                out["training"]["server_status"] = {
                    "error": user_message(exc, "Reading MONAI Label's training status", logger)}
        return out


def _public(exc) -> str:
    from potato.server_utils.public_errors import public_error
    return public_error(exc)


def store_path(config) -> str:
    return os.path.join(os.path.abspath((config or {}).get("task_dir") or "."), DB_NAME)


# ---------------------------------------------------------------------------
# The server's loop, its hooks and its routes
# ---------------------------------------------------------------------------

_LOOP: Optional[Loop] = None
_LOOP_LOCK = threading.Lock()


def get_loop() -> Optional[Loop]:
    return _LOOP


def start(config, session=None) -> Optional[Loop]:
    """Replace the server's loop with one for ``config`` (None when it has no loop)."""
    global _LOOP
    clear()
    cfg = settings(config)
    if cfg is None:
        return None
    from potato.item_state_management import register_assignment_preference
    loop = Loop(config, cfg, Store(store_path(config)),
                LiveSource(cfg["scheme"].get("name")), session=session)
    with _LOOP_LOCK:
        _LOOP = loop
    if cfg["strategy"]:
        register_assignment_preference(_preferred)
    loop.start()
    if cfg["push_images_on_start"]:
        loop.wake()
    return loop


def clear() -> None:
    global _LOOP
    from potato.item_state_management import unregister_assignment_preference
    unregister_assignment_preference(_preferred)
    with _LOOP_LOCK:
        if _LOOP is not None:
            _LOOP.stop()
        _LOOP = None


def _preferred(username: str) -> List[str]:
    loop = _LOOP
    found = loop.suggest(username) if loop is not None else None
    return [found] if found else []


def on_save(instance_id: str) -> bool:
    """After a save: queue the item's label when enough people have answered.
    Cheap when the loop is off; never raises."""
    loop = _LOOP
    if loop is None or loop.cfg["trigger"] != "fully_annotated":
        return False
    try:
        iid = str(instance_id)
        if not loop.source.item(iid).get(loop.cfg["source_field"]):
            return False
        if loop.source.annotator_count(iid) < loop.cfg["min_annotators"]:
            return False
        loop.store.queue("labels", iid)
        loop.wake()
        return True
    except Exception:  # noqa: BLE001 - a save must never fail because of this
        logger.exception("Could not queue the MONAI Label label for %s", instance_id)
        return False


def on_adjudication(decision) -> bool:
    """After an adjudication decision on the loop's scheme: queue its label."""
    loop = _LOOP
    if loop is None:
        return False
    try:
        if loop.cfg["scheme"].get("name") not in (decision.label_decisions or {}):
            return False
        loop.store.queue("labels", str(decision.instance_id))
        loop.wake()
        return True
    except Exception:  # noqa: BLE001 - the decision is already saved
        logger.exception("Could not queue the MONAI Label label for an adjudication")
        return False


def register_monai_label_routes(app, config) -> None:
    """Start the loop for ``config`` and add its admin endpoints.

    ``GET /admin/api/monai_label`` (view_admin_dashboard): what was sent,
    what waits and why, recent errors, the training counter, the last
    training start and MONAI's own training status. ``POST
    /admin/api/monai_label/train``, ``/push_images`` and ``/push_labels``
    (manage_study, same origin): start training, queue every item's image,
    or re-check every item's label. None of them serves media.
    """
    from flask import jsonify, request

    from potato.server_utils.origin_check import same_origin_required
    from potato.server_utils.rbac import Permission, require_permission

    try:
        start(config)
    except Exception:  # noqa: BLE001 - a bad loop must not stop the server
        logger.exception("MONAI Label loop did not start")

    def status():
        loop = get_loop()
        if loop is None:
            return jsonify({"enabled": False})
        return jsonify(loop.status(remote=request.args.get("remote") not in ("0", "false")))

    def train():
        loop = get_loop()
        if loop is None:
            return jsonify({"enabled": False}), 404
        record = loop.train("admin")
        return jsonify(record), (200 if record.get("started") else 502)

    def queue_all(table):
        loop = get_loop()
        if loop is None:
            return jsonify({"enabled": False}), 404
        force = (request.get_json(silent=True) or {}).get("force") is True
        queued = sum(loop.store.queue(table, iid, force=force) for iid in loop.source.item_ids()
                     if loop.source.item(iid).get(loop.cfg["source_field"]))
        loop.wake()
        return jsonify({"queued": queued})

    view = require_permission(Permission.VIEW_ADMIN_DASHBOARD)
    manage = require_permission(Permission.MANAGE_STUDY)
    if "admin_api_monai_label" in getattr(app, "view_functions", {}):
        return
    app.add_url_rule("/admin/api/monai_label", "admin_api_monai_label", view(status),
                     methods=["GET"])
    app.add_url_rule("/admin/api/monai_label/train", "admin_api_monai_label_train",
                     manage(same_origin_required(train)), methods=["POST"])
    app.add_url_rule("/admin/api/monai_label/push_images", "admin_api_monai_label_push_images",
                     manage(same_origin_required(lambda: queue_all("images"))), methods=["POST"])
    app.add_url_rule("/admin/api/monai_label/push_labels", "admin_api_monai_label_push_labels",
                     manage(same_origin_required(lambda: queue_all("labels"))), methods=["POST"])


# ---------------------------------------------------------------------------
# potato monai-label
# ---------------------------------------------------------------------------

def _cli_loop(config_path: str, session=None) -> Loop:
    from potato.export.cli import build_export_context
    context = build_export_context(config_path)
    validate_config(context.config, ValueError)
    cfg = settings(context.config)
    if cfg is None:
        raise ValueError("the config has no monai_label.loop")
    return Loop(context.config, cfg, Store(store_path(context.config)),
                FileSource(context, cfg["scheme"]), session=session)


def main(argv: Optional[List[str]] = None, session=None) -> int:
    import argparse
    from potato.media.monai_label import MonaiLabelError
    parser = argparse.ArgumentParser(
        prog="potato monai-label",
        description="Send a study's images and finished labels to the MONAI Label server "
                    "named in monai_label.loop, start training, or show the loop's status.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("push-images", "send items' volumes to MONAI's datastore"),
                       ("push-labels", "send items' final labels (and their images if needed)"),
                       ("train", "start training the loop's model"),
                       ("status", "what was sent, what waits, and the training status")):
        command = sub.add_parser(name, help=text)
        command.add_argument("config")
        if name.startswith("push"):
            command.add_argument("--items", nargs="+", metavar="ID",
                                 help="only these items (default: every item with a volume)")
            command.add_argument("--force", action="store_true",
                                 help="send again what was already sent")
    args = parser.parse_args(argv)
    try:
        loop = _cli_loop(args.config, session=session)
    except (ValueError, OSError) as exc:
        print(f"potato monai-label: {exc}", file=sys.stderr)
        return 2
    except MonaiLabelError as exc:
        print(f"potato monai-label: {exc}", file=sys.stderr)
        return 2
    if args.command == "status":
        print(json.dumps(loop.status(remote=True), indent=2, default=str))
        return 0
    if args.command == "train":
        record = loop.train("cli")
        print("Training started." if record.get("started")
              else f"Training did not start: {record.get('error')}")
        return 0 if record.get("started") else 1
    ids = args.items or [i for i in loop.source.item_ids()
                         if loop.source.item(i).get(loop.cfg["source_field"])]
    tally: Dict[str, int] = {}
    failures = 0
    for iid in ids:
        try:
            if args.command == "push-images":
                image = loop.store.row("images", iid) or {}
                if image.get("status") == "sent" and not args.force:
                    outcome = "already sent"
                else:
                    loop.push_image(iid)
                    outcome = "sent"
            else:
                outcome = loop.push_label(iid, force=args.force)
                if outcome == "waiting":
                    outcome = f"waiting ({(loop.store.row('labels', iid) or {}).get('detail')})"
        except (MonaiLabelError, _Transient, ValueError, OSError) as exc:
            table = "images" if args.command == "push-images" else "labels"
            loop.store.mark(table, iid, "failed", error=_public(exc))
            outcome = f"failed: {_public(exc)}"
            failures += 1
        print(f"{iid}: {outcome}")
        key = outcome.split(":")[0].split(" (")[0]
        tally[key] = tally.get(key, 0) + 1
    print(", ".join(f"{n} {what}" for what, n in sorted(tally.items())) or "no items")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
