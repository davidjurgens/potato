"""
``potato serve-model``: a finished training run as an HTTP model server.

It speaks the labelling engine's endpoint protocol
(``docs/labeling-engine/endpoint-protocol.md``), so the model can be called
by any program, and by another Potato study through an ``endpoint`` source:

    GET  /v1/info      -> {"model", "revision", "schemas", "run_id"}
    POST /v1/predict   {"schema": {"name"}, "items": [{"id", "text", "data",
                        "media"?}]} -> {"predictions": [{"id", "prediction",
                        "confidence"}]}

**Serve, sample, verify.** A share of the requests is kept as annotation
items, so the model's accuracy is still measured after it is deployed: every
request at random with probability ``sample_rate`` (the audit), and every one
whose confidence is under ``low_confidence``. Each kept item carries the
model's answer as a prelabel (``predictions``) and its inclusion probability
(``_served``), and is appended to ``<task_dir>/served/<run id>/served-<day>.jsonl``.
Point the study's ``data_directory`` at that folder with
``watch_data_directory: true`` and people label what the model saw; the
model validation report weights them by their inclusion probability, so the
audit share estimates accuracy on all traffic and not on the doubtful part.

The model runs where the server runs. Inputs are built as the run's training
inputs were (``build_bundle(predict_only=True)``), one request at a time.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import mimetypes
import os
import random
import re
import secrets
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8600
DEFAULT_SAMPLE_RATE = 0.05
MAX_ITEMS = 64
MAX_BODY_BYTES = 64 * 1024 * 1024
SERVED_DIR = "served"
#: The most a server keeps on disk (kept requests and their images) before it
#: stops keeping more. Requests are still answered.
DEFAULT_MAX_KEPT_MB = 2048


class ServeError(RuntimeError):
    """The model cannot be served as asked."""


class ServedModel:
    """A training run that answers prediction requests and keeps a sample."""

    def __init__(self, config: Dict[str, Any], run_id: str, *,
                 sample_rate: float = DEFAULT_SAMPLE_RATE,
                 low_confidence: Optional[float] = None,
                 sample_dir: Optional[str] = None, seed: Optional[int] = None,
                 max_kept_mb: float = DEFAULT_MAX_KEPT_MB):
        from potato.labeling_engine.config.schema import SourceConfig
        from potato.labeling_engine.schemes import scheme_specs
        from potato.labeling_engine.sources.trained import TrainedSource
        if not 0.0 <= float(sample_rate) <= 1.0:
            raise ServeError("sample_rate must be between 0 and 1")
        if low_confidence is not None and not 0.0 <= float(low_confidence) <= 1.0:
            raise ServeError("low_confidence must be between 0 and 1")
        self.config = config
        self.run_id = str(run_id)
        self.source = TrainedSource(SourceConfig(
            id="served", kind="trained", endpoint_type="trained",
            options={"run_id": self.run_id}, raw={"id": "served", "kind": "trained"}),
            config)
        spec, run, problem = self.source._run()
        if spec is None:
            raise ServeError(problem)
        self.spec, self.run = spec, run
        self.artifact_dir = run.artifact_dir if run is not None and run.artifact_dir \
            else spec.workdir
        specs = {s.name: s for s in scheme_specs(config)}
        self.schemes = {}
        for s in spec.schemas:
            scheme = specs.get(s.name)
            if scheme is None:
                continue
            why = self.source._stored_problem(scheme)
            if why is None:
                self.schemes[s.name] = scheme
        if not self.schemes:
            raise ServeError(f"run {self.run_id!r} has no scheme this config can serve "
                             f"({', '.join(s.name for s in spec.schemas)})")
        self.sample_rate = float(sample_rate)
        self.low_confidence = None if low_confidence is None else float(low_confidence)
        task_dir = config.get("task_dir", ".")
        self.sample_dir = sample_dir or os.path.join(task_dir, SERVED_DIR, _safe(self.run_id))
        # Kept images go under the media directory, so the annotation page
        # shows them by a /media/ reference, the one kind an outside item may
        # name.
        media = config.get("media_directory") or "media"
        media_root = media if os.path.isabs(media) else os.path.join(task_dir, media)
        self.media_rel = "/".join((SERVED_DIR, _safe(self.run_id)))
        self.media_dir = os.path.join(media_root, SERVED_DIR, _safe(self.run_id))
        self.max_kept_bytes = int(float(max_kept_mb) * 1024 * 1024)
        self.kept_bytes = _size_of(self.sample_dir) + _size_of(self.media_dir)
        self._full_logged = False
        self._rng = random.Random(seed if seed is not None else secrets.randbits(64))
        self._lock = threading.Lock()
        self._model_lock = threading.Lock()
        self.revision = ":".join(x for x in (self.run_id, getattr(run, "model_version", "")
                                             or "") if x)

    # -- the protocol ------------------------------------------------------

    def info(self) -> Dict[str, Any]:
        return {"model": self.spec.trainer, "revision": self.revision,
                "run_id": self.run_id, "schemas": sorted(self.schemes),
                "served_by": "potato serve-model"}

    def _scheme(self, body: Dict[str, Any]):
        name = (body.get("schema") or {}).get("name") if isinstance(
            body.get("schema"), dict) else body.get("schema")
        if name is not None and not isinstance(name, str):
            raise ServeError("schema.name must be text")
        if name is None and len(self.schemes) == 1:
            name = next(iter(self.schemes))
        if name not in self.schemes:
            raise ServeError(f"schema {name!r} is not served here; this model serves "
                             f"{', '.join(sorted(self.schemes))}")
        return self.schemes[name]

    def predict(self, body: Dict[str, Any]) -> Dict[str, Any]:
        from potato.labeling_engine.families import _conf, family_for
        from potato.labeling_engine.items import ItemView
        from potato.labeling_engine.sources.trained import model_records
        from potato.training.registry import get_trainer
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            raise ServeError("the request needs an items list")
        scheme = self._scheme(body)
        raw_items = body["items"]
        if len(raw_items) > MAX_ITEMS:
            raise ServeError(f"at most {MAX_ITEMS} items per request")
        request_id = uuid.uuid4().hex[:12]
        views, seen, images = [], set(), {}
        for k, entry in enumerate(raw_items):
            if not isinstance(entry, dict):
                raise ServeError(f"item {k} is not an object")
            iid = str(entry.get("id") if entry.get("id") is not None else k)
            if iid in seen:
                raise ServeError(f"item id {iid!r} appears twice")
            seen.add(iid)
            view, image = self._view(entry, iid, scheme)
            views.append(view)
            if image is not None:
                images[iid] = image
        with self._model_lock:
            found = model_records(self.config, get_trainer(self.spec.trainer), self.spec,
                                  self.artifact_dir, views)
        fam = family_for(scheme)
        out = []
        kept = []
        for view in views:
            payload, record_conf = found.get((view.item_id, scheme.name), (None, None))
            conf = _conf(record_conf)
            if conf is None and payload is not None:
                conf = fam.from_payload(payload).confidence
            out.append({"id": view.item_id, "prediction": payload, "confidence": conf})
            kept.extend(self._sample(view, scheme, payload, conf, request_id,
                                     images.get(view.item_id)))
        if kept:
            self._append(kept)
        return {"predictions": out, "revision": self.revision}

    # -- inputs ------------------------------------------------------------

    def _view(self, entry, iid, scheme):
        """The request item as the model's input, and its image as
        ``(bytes, mime)`` or None.

        The item is marked as from an outside sender, so building the model's
        inputs reads none of its values as a file path (steps, turns, a
        structure, any media field), and every media field it names is
        dropped besides: the only media a request brings are the bytes it
        sends, given to the model inline. A path in a request would be a file
        on this server, and a URL a fetch from it, that the caller has no
        business causing."""
        from potato.labeling_engine.items import ItemView
        from potato.server_utils.item_files import mark_untrusted
        from potato.training.dataset import _DATA_URI_SUFFIXES, _MEDIA_KEYS, _media_field
        text_key = (self.config.get("item_properties") or {}).get("text_key", "text")
        data = dict(entry.get("data") or {}) if isinstance(entry.get("data"), dict) else {}
        text = entry.get("text")
        if text is not None and text_key not in data:
            data[text_key] = text
        field = _media_field(self.config, scheme.raw)
        for key in set(_MEDIA_KEYS) | ({field} if field else set()) \
                | ({scheme.raw["basemap_field"]} if scheme.raw.get("basemap_field") else set()):
            data.pop(key, None)
        mark_untrusted(data, "serve-model")
        image = None
        media = entry.get("media")
        if isinstance(media, dict) and media.get("base64"):
            mime = str(media.get("mime") or "").lower()
            if mime not in _DATA_URI_SUFFIXES:
                raise ServeError(f"media.mime must be one of {', '.join(sorted(_DATA_URI_SUFFIXES))}")
            try:
                raw = base64.b64decode(str(media["base64"]), validate=True)
            except (ValueError, TypeError):
                raise ServeError("media.base64 is not base64")
            data[field or "image"] = f"data:{mime};base64,{base64.b64encode(raw).decode()}"
            image = (raw, mime)
        return ItemView(iid, str(data.get(text_key) or ""), data), image

    def _save_image(self, image) -> str:  # called under self._lock
        """A kept request's image under the media directory, by its content
        hash; the ``/media/`` reference the annotation page shows."""
        from potato.training.dataset import _DATA_URI_SUFFIXES
        raw, mime = image
        os.makedirs(self.media_dir, exist_ok=True)
        name = hashlib.sha256(raw).hexdigest()[:24] + _DATA_URI_SUFFIXES[mime]
        path = os.path.join(self.media_dir, name)
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(raw)
            self.kept_bytes += len(raw)
        return f"/media/{self.media_rel}/{name}"

    # -- sampling ----------------------------------------------------------

    def _sample(self, view, scheme, payload, conf, request_id,
                image=None) -> List[Dict[str, Any]]:
        """The kept item for this prediction, or nothing.

        Inclusion is decided before the answer is looked at for the audit
        share, and always for a low-confidence answer, so every kept item's
        probability of being kept is known: 1 for low confidence, the sample
        rate otherwise. That is what lets the report weight them back to the
        whole traffic."""
        with self._lock:
            draw = self._rng.random()
        low = (self.low_confidence is not None and conf is not None
               and conf < self.low_confidence)
        if low:
            stratum, prob = "low_confidence", 1.0
        elif draw < self.sample_rate:
            stratum, prob = "audit", self.sample_rate
        else:
            return []
        with self._lock:
            if self.kept_bytes >= self.max_kept_bytes:
                if not self._full_logged:
                    logger.warning("serve-model: %s holds %.0f MB, the --max-kept-mb cap; "
                                   "no more requests are kept. The report's estimates "
                                   "cover the requests answered until now.",
                                   self.sample_dir, self.kept_bytes / 1048576)
                    self._full_logged = True
                return []
        id_key = (self.config.get("item_properties") or {}).get("id_key", "id")
        # The kept copy is shown to annotators: a /media/ reference or a data
        # URI from the request is not, nor kept on disk as one.
        item = {k: _without_references(v) for k, v in view.data.items()}
        if image is not None:
            from potato.training.dataset import _media_field
            with self._lock:
                item[_media_field(self.config, scheme.raw) or "image"] = self._save_image(image)
        item[id_key] = f"served-{request_id}-{_safe(view.item_id)}"
        from potato.model_review import prediction_field
        item[prediction_field(self.config)] = {
            scheme.name: payload, **({"confidence": conf} if conf is not None else {})}
        item["_served"] = {"run_id": self.run_id, "revision": self.revision,
                           "stratum": stratum, "inclusion_prob": prob,
                           "request_id": request_id, "client_id": view.item_id,
                           "confidence": conf, "received_at": time.time()}
        return [item]

    def _append(self, items: Sequence[Dict[str, Any]]) -> None:
        os.makedirs(self.sample_dir, exist_ok=True)
        day = time.strftime("%Y%m%d", time.gmtime())
        path = os.path.join(self.sample_dir, f"served-{day}.jsonl")
        lines = "".join(json.dumps(i, ensure_ascii=False, default=str) + "\n" for i in items)
        with self._lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(lines)
            self.kept_bytes += len(lines.encode("utf-8"))


def _without_references(value: Any) -> Any:
    """*value* with every string that names a /media/ file or carries a data
    URI emptied, at any depth."""
    if isinstance(value, str):
        low = value.strip().lower()
        return "" if low.startswith(("/media/", "data:")) else value
    if isinstance(value, list):
        return [_without_references(v) for v in value]
    if isinstance(value, dict):
        return {k: _without_references(v) for k, v in value.items()}
    return value


def _size_of(folder: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _is_loopback(host: str) -> bool:
    """Whether every address *host* names is this machine's."""
    import ipaddress
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    try:
        return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_loopback
                                   for i in infos)
    except ValueError:
        return False


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(name))[:80]


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def create_app(model: ServedModel, token: str = ""):
    from flask import Flask, jsonify, request
    app = Flask("potato-serve-model")
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES

    def authorised() -> bool:
        if not token:
            return True
        given = request.headers.get("Authorization", "")
        return secrets.compare_digest(given, f"Bearer {token}")

    @app.get("/v1/info")
    def info():
        if not authorised():
            return jsonify({"error": "missing or wrong bearer token"}), 401
        return jsonify(model.info())

    @app.post("/v1/predict")
    def predict():
        if not authorised():
            return jsonify({"error": "missing or wrong bearer token"}), 401
        try:
            body = request.get_json(silent=True)
        except (ValueError, RecursionError):
            return jsonify({"error": "the body is not JSON this server reads"}), 400
        try:
            return jsonify(model.predict(body))
        except ServeError as e:
            return jsonify({"error": str(e)}), 400
        except Exception:
            logger.exception("serve-model: prediction failed")
            return jsonify({"error": "the model failed on this request; see the "
                                     "server log"}), 500

    @app.get("/healthz")
    def health():
        return jsonify({"ok": True})

    return app


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="potato serve-model",
        description="Serve a finished training run over HTTP, and keep a sample of "
                    "the requests for people to label.")
    p.add_argument("config_file")
    p.add_argument("--run", required=True, help="the training run id (Training page)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--api-key-env", default="POTATO_SERVE_KEY",
                   help="environment variable holding the bearer token clients send")
    p.add_argument("--sample-rate", type=float, default=DEFAULT_SAMPLE_RATE,
                   help="share of requests kept at random for people to label (0.05)")
    p.add_argument("--low-confidence", type=float, default=None,
                   help="also keep every answer whose confidence is under this")
    p.add_argument("--max-kept-mb", type=float, default=DEFAULT_MAX_KEPT_MB,
                   help="stop keeping requests once the kept items and images reach "
                        "this many megabytes (2048)")
    p.add_argument("--no-auth", action="store_true",
                   help="serve without a token (only on this machine)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    ns = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    token = os.environ.get(ns.api_key_env, "") if ns.api_key_env else ""
    if not token and not ns.no_auth:
        print(f"Set {ns.api_key_env} to the token clients will send, or pass --no-auth "
              "to serve on this machine without one.")
        return 2
    if ns.no_auth and not _is_loopback(ns.host):
        print("--no-auth serves only on this machine (--host 127.0.0.1).")
        return 2
    from potato.labeling_engine.cli import load_study  # noqa: F401 (config loader)
    from types import SimpleNamespace
    from potato.server_utils.config_module import init_config
    import potato.server_utils.config_module as cm
    init_config(SimpleNamespace(config_file=ns.config_file, verbose=False,
                                very_verbose=False, customjs=None, customjs_hostname=None,
                                debug=False, persist_sessions=False,
                                require_password=None, port=None))
    try:
        model = ServedModel(cm.config, ns.run, sample_rate=ns.sample_rate,
                            low_confidence=ns.low_confidence, max_kept_mb=ns.max_kept_mb)
    except ServeError as e:
        print(f"Cannot serve run {ns.run}: {e}")
        return 1
    from werkzeug.serving import make_server
    server = make_server(ns.host, ns.port, create_app(model, token), threaded=True)
    print(f"Serving run {ns.run} ({model.spec.trainer}; {', '.join(sorted(model.schemes))}) "
          f"on http://{ns.host}:{server.server_port}. Keeping {ns.sample_rate:.0%} of "
          f"requests at random in {model.sample_dir}.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
