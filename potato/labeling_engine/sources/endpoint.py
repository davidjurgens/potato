"""
A model served somewhere else, asked over HTTP.

``protocol: potato`` (the default) is a small JSON protocol a model server
implements in a few lines (``docs/labeling-engine/endpoint-protocol.md``):

    GET  <base_url>/v1/info      -> {"model": ..., "revision": ...}
    POST <base_url>/v1/predict   {"schema": {...}, "items": [{"id", "text",
                                  "data", "media"?}]}
                                 -> {"predictions": [{"id", "prediction",
                                     "confidence"?}]}

Each ``prediction`` is read by the reader a person's answer goes through
(``Family.from_payload``), so the server answers in the shape the scheme
stores: a label, a list of labels, a number, boxes, spans, segments.

Any other ``protocol`` names one of the training bridges, the predict-only
trainers for services Potato does not run (``roboflow``, ``label-studio-ml``,
``cvat-nuclio``, ``hf-inference``, ``openai-vlm-boxes``). Their options are
the bridge's parameters, and they predict on inputs built as a training run's
are.

Options (``potato``): ``api_key_env`` (environment variable holding a bearer
token; the source's ``api_key`` works too), ``batch_size`` (16; 8 when images are sent), ``send_media`` (send
each item's image as base64; on for image schemes), ``image_field``. The
source's ``timeout`` (60 s) and ``revision`` apply. A server whose
``/v1/info`` names a different revision from the configured one is refused:
a new model behind the same URL must be a new labeler.

Item text goes through PII redaction when the engine's ``pii_redaction``
feature is on and the server is not on this machine. Images are sent as they
are.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from ..model.records import Prediction
from ..schemes import SchemeSpec
from .base import Source, SourceError

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "1"
DEFAULT_BATCH = 16
MEDIA_BATCH = 8
DEFAULT_TIMEOUT = 60.0
#: The longest a Retry-After is waited for; the call layer waits it before
#: its next attempt, never after the last one.
MAX_RETRY_AFTER = 30.0
#: How often a configured revision is checked against /v1/info.
INFO_RECHECK_S = 300.0
#: Options that do not change an answer, so changing one is not a new labeler.
_NOT_THE_MODEL = ("batch_size", "timeout_s", "protocol")


def is_secret_name(name: str) -> bool:
    """Whether an option or query key holds a credential: ``api_key``,
    ``secret_key``, ``auth_token``, ``password`` and the like. By whole name
    or suffix, so ``max_tokens``, ``tokenizer`` and ``label_key`` are model
    options, not secrets."""
    low = str(name).lower().replace("-", "_")
    return (low in ("key", "apikey", "token", "secret", "password", "passwd", "pwd",
                    "passphrase", "auth", "authorization", "bearer", "signature", "sig",
                    "access_token", "credential", "credentials", "cookie", "jwt",
                    "session", "session_id", "code")
            or low.endswith(("api_key", "apikey", "access_key", "secret_key",
                             "private_key", "_token", "_secret", "_password",
                             "_credential", "_credentials", "_cookie")))
_IMAGE_TYPES = ("image_annotation", "microscopy")


class EndpointTimeout(Exception):
    """The server did not answer in time (retried by the call layer)."""


class EndpointConnectionError(Exception):
    """The server could not be reached (retried by the call layer)."""


class EndpointError(Exception):
    """The server answered with an error, or with something unreadable.
    ``retry_after`` is the wait the server asked for, in seconds."""

    def __init__(self, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.retry_after = retry_after


class EndpointSource(Source):
    kind = "endpoint"
    CODE_VERSION = "1"

    def __init__(self, cfg, app_config=None, engine_cfg=None):
        super().__init__(cfg, app_config, engine_cfg)
        self._lock = threading.Lock()
        self._checked: Dict[str, bool] = {}
        self._fit_locks: Dict[str, threading.Lock] = {}
        self._info_checked_at: Optional[float] = None

    def _opt(self, key, default=None):
        return (self.cfg.options or {}).get(key, default)

    @property
    def protocol(self) -> str:
        return str(self._opt("protocol") or "potato")

    # -- what it can label -------------------------------------------------

    def _bridge(self):
        """The bridge trainer's class for a non-potato protocol."""
        from potato.training.registry import get_trainer_class, trainer_names
        if self.protocol not in trainer_names():
            raise SourceError(f"source {self.id!r}: protocol {self.protocol!r} is neither "
                              "potato nor a training bridge")
        try:
            cls = get_trainer_class(self.protocol)
        except Exception as e:
            raise SourceError(f"source {self.id!r}: {self.protocol} is not usable here: "
                              f"{e}") from e
        if not getattr(cls, "predict_only", False):
            raise SourceError(f"source {self.id!r}: {self.protocol!r} trains a model; use "
                              "a training run (kind: trained) for it")
        return cls

    def _problem(self, scheme: SchemeSpec) -> Optional[str]:
        from ..families import family_for
        if family_for(scheme).kind == "unsupported":
            return (f"the engine cannot score {scheme.annotation_type} scheme "
                    f"{scheme.name!r}")
        if self.protocol == "potato":
            return None
        from potato.training.registry import kind_of_schema
        try:
            cls = self._bridge()
        except SourceError as e:
            return str(e)
        kind = kind_of_schema(scheme.raw)
        if kind not in cls.kinds:
            return f"{self.protocol} does not predict {kind} answers ({scheme.name!r})"
        types = getattr(cls, "annotation_types", ()) or ()
        if types and scheme.annotation_type not in types:
            return f"{self.protocol} labels {', '.join(types)} schemes only"
        return None

    def supports(self, scheme: SchemeSpec) -> bool:
        return self._problem(scheme) is None

    def unsupported_reason(self, scheme: SchemeSpec) -> str:
        why = self._problem(scheme)
        if why:
            return f"source {self.id!r} (endpoint): {why}"
        return super().unsupported_reason(scheme)

    def _model_options(self) -> Dict[str, Any]:
        """The options that can change an answer, without secrets: never a
        key-like value (only the name of the variable holding one), and not
        batch sizes or timeouts."""
        out = {}
        for k, v in sorted((self.cfg.options or {}).items()):
            low = str(k).lower()
            if low in _NOT_THE_MODEL or low.endswith("_env") or is_secret_name(low):
                continue
            out[k] = v
        return out

    def prompt_template(self, scheme: SchemeSpec) -> str:
        # The address and options, never a network read: the version is
        # computed on every status page, and a server that is down must not
        # change which labeler this is.
        return json.dumps({"protocol": self.protocol, "v": PROTOCOL_VERSION,
                           "url": versioned_url(self.cfg.base_url),
                           "options": self._model_options()},
                          sort_keys=True, default=str)

    def version(self, scheme: SchemeSpec):
        import dataclasses
        sv = super().version(scheme)
        # The version is stored and exported: no credentials in it.
        params = {k: v for k, v in sv.params.items() if k not in ("options", "base_url")}
        params["base_url"] = versioned_url(self.cfg.base_url)
        params["options"] = self._model_options()
        return dataclasses.replace(sv, params=params, version_id="")

    # -- predicting --------------------------------------------------------

    def predict_batch(self, items, scheme, ctx, sv) -> List[Prediction]:
        why = self._problem(scheme)
        if why:
            raise SourceError(f"source {self.id!r}: {why}")
        if self.protocol == "potato":
            return self._predict_potato(list(items), scheme, ctx, sv)
        return self._predict_bridge(list(items), scheme, ctx, sv)

    # .. protocol potato ...................................................

    def _url(self, path: str) -> str:
        base = str(self.cfg.base_url or "").rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise SourceError(f"source {self.id!r}: base_url must be an http(s) address")
        return base + path

    def _token(self) -> str:
        env = self._opt("api_key_env")
        if not env:
            return str(self.cfg.api_key or "")
        value = os.environ.get(str(env), "")
        if not value:
            raise SourceError(f"source {self.id!r}: api_key_env names {env}, which is not "
                              "set in the server's environment")
        return value

    def _timeout(self) -> float:
        return float(self.cfg.timeout or DEFAULT_TIMEOUT)

    def _request(self, method: str, path: str, body: Any = None) -> Any:
        import requests
        url = self._url(path)
        shown = public_url(url)
        token = self._token()
        secrets = [token] + _url_secrets(self.cfg.base_url)

        def clean(text, n):
            return _scrub(text, secrets)[:n]

        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            # Never followed: a redirect to another host would carry the
            # items there, and redaction was decided for this one.
            response = requests.request(method, url, json=body, headers=headers,
                                        timeout=self._timeout(), allow_redirects=False)
        except requests.Timeout:
            raise EndpointTimeout(f"{shown} timed out after {self._timeout():g} s")
        except requests.RequestException as e:
            raise EndpointConnectionError(f"could not reach {shown}: {type(e).__name__}")
        code = response.status_code
        if 300 <= code < 400:
            raise EndpointError(
                f"{shown} answered {code}, a redirect to "
                f"{clean(public_url(response.headers.get('Location', '?')), 300)}; Potato "
                "does not follow redirects with item data. Set base_url to the final "
                "address")
        if code == 429 or code >= 500:
            # "status 5xx" is what the call layer retries on, after the wait
            # the server asked for.
            raise EndpointError(f"{shown} answered status {code}: "
                                f"{clean(response.text, 300)}",
                                retry_after=_retry_after(response.headers.get("Retry-After")))
        if code >= 400:
            raise EndpointError(f"{shown} answered {code}: {clean(response.text, 300)}")
        try:
            return response.json()
        except ValueError:
            raise EndpointError(f"{shown} answered with something that is not JSON: "
                                f"{clean(response.text, 200)}")

    def _check_revision(self) -> None:
        """Refuse a server that serves another revision than the configured
        one. Asked once per process; an unreachable /v1/info is left to the
        predict call, which fails with the reason."""
        want = str(self.cfg.raw.get("revision") or "")
        with self._lock:
            if (self._info_checked_at is not None
                    and time.time() - self._info_checked_at < INFO_RECHECK_S):
                return
            self._info_checked_at = time.time()
        try:
            info = self._request("GET", "/v1/info")
        except (EndpointTimeout, EndpointConnectionError, EndpointError) as e:
            (logger.warning if want else logger.info)(
                "endpoint %s: /v1/info not read (%s)%s", self.id, e,
                "; the configured revision could not be checked" if want else "")
            return
        have = str(info.get("revision") or "") if isinstance(info, dict) else ""
        if want and not have:
            logger.warning("endpoint %s: /v1/info names no revision; the configured "
                           "revision %r could not be checked", self.id, want)
        if want and have and have != want:
            raise SourceError(
                f"source {self.id!r}: the server serves revision {have!r}, the config "
                f"says {want!r}. Set revision: {have!r} to label with it; that makes it a "
                "new labeler, and contracts certified on the old one go stale")
        if have and not want:
            logger.warning("endpoint %s serves revision %r; set the source's revision to "
                           "it so a new model behind this URL is a new labeler",
                           self.id, have)

    def _media(self, item, scheme) -> Optional[Dict[str, str]]:
        send = self._opt("send_media")
        if send is None:
            send = scheme.annotation_type in _IMAGE_TYPES
        if not send:
            return None
        from .base import image_reference, local_image_file
        path = local_image_file(self.app_config,
                                image_reference(item, self._opt("image_field")), item=item)
        if not path:
            return None
        import base64
        import mimetypes
        with open(path, "rb") as f:
            raw = f.read()
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        # Not the file's own name: a name can be personal data, and it would
        # go out unredacted beside text that was redacted.
        return {"name": "image" + (mimetypes.guess_extension(mime) or ""),
                "mime": mime, "base64": base64.b64encode(raw).decode("ascii")}

    def _predict_potato(self, items, scheme, ctx, sv) -> List[Prediction]:
        from .trained import predictions_from_replies
        self._check_revision()
        media = {i.item_id: self._media(i, scheme) for i in items}
        size = int(self._opt("batch_size") or (
            MEDIA_BATCH if any(media.values()) else DEFAULT_BATCH))
        schema = {"name": scheme.name, "annotation_type": scheme.annotation_type,
                  "labels": list(scheme.labels), "description": scheme.description}
        out: List[Prediction] = []
        for start in range(0, len(items), max(1, size)):
            chunk = items[start:start + max(1, size)]
            # The text goes out as the call's prompt, so PII redaction (when
            # on) sees exactly what is sent. Images are added afterwards.
            prompt = json.dumps({"schema": schema, "items": [
                {"id": i.item_id, "text": i.text, "data": i.data} for i in chunk]},
                ensure_ascii=False, sort_keys=True, default=str)

            def invoke(sent, chunk=chunk):
                body = json.loads(sent)
                for entry in body["items"]:
                    if media.get(entry["id"]):
                        entry["media"] = media[entry["id"]]
                return _replies(self._request("POST", "/v1/predict", body)), None

            res = ctx.call(sv, None, prompt, schema_hash=scheme.schema_hash(),
                           max_output_tokens=0, base_url=self.cfg.base_url,
                           concurrency=self.concurrency or 1, invoke=invoke,
                           cacheable=False)
            if not res.ok:
                out.extend(Prediction(i.item_id, scheme.name, sv.version_id, None,
                                      status="error", call_ids=[res.call_id],
                                      reasoning=res.error) for i in chunk)
                continue
            out.extend(predictions_from_replies(scheme, sv, chunk, res.reply or {},
                                                res.call_id))
        return out

    # .. a training bridge .................................................

    def _predict_bridge(self, items, scheme, ctx, sv) -> List[Prediction]:
        from potato.training.base import TrainingSpec
        from potato.training.dataset import schema_specs_from_config
        from potato.training.registry import resolve_params
        from .trained import _Quiet, model_records, predictions_from_replies
        cls = self._bridge()
        trainer = cls()
        given = {k: v for k, v in (self.cfg.options or {}).items() if k != "protocol"}
        try:
            params = resolve_params(self.app_config, self.protocol, given)
        except ValueError as e:
            raise SourceError(f"source {self.id!r}: {e}") from e
        params.update(cls.server_params(self.app_config, [scheme.name], dict(params)) or {})
        workdir = os.path.join(self.app_config.get("task_dir", "."), "engine_models",
                               f"endpoint-{_safe(self.id)}-{_safe(scheme.name)}-"
                               + hashlib.sha256(f"{self.id}\0{scheme.name}".encode())
                               .hexdigest()[:8])
        spec = TrainingSpec(run_id=f"endpoint-{self.id}", trainer=self.protocol,
                            schemas=schema_specs_from_config(self.app_config, [scheme.name]),
                            bundle_dir="", workdir=workdir, params=params)
        key = sv.version_id

        def prepare(run_spec, bundle):
            # The bridge's own check: it asks the service once and writes the
            # card its predict reads. Once per labeler per process, and one
            # thread at a time: they would write the same card.
            with self._lock:
                lock = self._fit_locks.setdefault(key, threading.Lock())
            with lock:
                if self._checked.get(key):
                    return
                problems = trainer.validate(run_spec, bundle)
                if problems:
                    raise SourceError("; ".join(problems))
                trainer.fit(run_spec, bundle, _Quiet())
                self._checked[key] = True

        def run_all(_prompt):
            found = model_records(self.app_config, trainer, spec, workdir, items, prepare)
            return ({iid: v for (iid, name), v in found.items() if name == scheme.name},
                    None)

        res = ctx.call(sv, None, "\n".join(i.item_id for i in items),
                       schema_hash=scheme.schema_hash(), max_output_tokens=0,
                       invoke=run_all, cacheable=False)
        if not res.ok:
            return [Prediction(i.item_id, scheme.name, sv.version_id, None, status="error",
                               call_ids=[res.call_id], reasoning=res.error) for i in items]
        return predictions_from_replies(scheme, sv, items, res.reply or {}, res.call_id)


def _retry_after(value: Optional[str]) -> float:
    """Seconds a Retry-After header asks for (a number, or an HTTP date),
    capped at MAX_RETRY_AFTER; 0 for anything unreadable or past, when the
    call layer's own backoff applies."""
    if value is None:
        return 0.0
    try:
        wait = float(value)
    except (TypeError, ValueError):
        from email.utils import parsedate_to_datetime
        try:
            wait = parsedate_to_datetime(str(value)).timestamp() - time.time()
        except (TypeError, ValueError, IndexError):
            return 0.0
    if not math.isfinite(wait):
        return 0.0
    return max(0.0, min(MAX_RETRY_AFTER, wait))


def public_url(url: Optional[str]) -> str:
    """*url* without a user and password or a query string, where a key may
    be: what errors, the log and the stored version show."""
    if not url:
        return ""
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return "?"
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def versioned_url(url: Optional[str]) -> str:
    """The address as a source version records it: :func:`public_url`, plus
    the query's keys and its non-secret values, sorted. A query can choose
    the model (``?model=b``), so it is part of which labeler this is; a key
    in it is not, and is recorded by name only."""
    shown = public_url(url)
    if not url:
        return shown
    from urllib.parse import parse_qsl
    try:
        pairs = parse_qsl(urlsplit(str(url)).query, keep_blank_values=True)
    except ValueError:
        return shown
    if not pairs:
        return shown
    kept = sorted((k, "" if is_secret_name(k) else v) for k, v in pairs)
    return shown + "?" + "&".join(f"{k}={v}" if not is_secret_name(k) else f"{k}=*"
                                  for k, v in kept)


def _url_secrets(url: Optional[str]) -> List[str]:
    """The password and query values in *url*, to scrub from error text."""
    if not url:
        return []
    from urllib.parse import parse_qsl
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return []
    out = [parts.password or ""]
    out += [v for k, v in parse_qsl(parts.query) if is_secret_name(k)]
    return [x for x in out if x]


def _scrub(text: Any, secrets: List[str]) -> str:
    """*text* with every secret removed, however short (the bridges' scrub
    leaves values under four characters, to spare common words; a token of
    three characters is still the token)."""
    from potato.training.trainers._bridge_common import scrub
    out = "" if text is None else str(text)
    for value in secrets:
        if value:
            out = out.replace(value, "[redacted]")
    return scrub(out, secrets)


def _replies(answer: Any) -> Dict[str, List[Any]]:
    """``{item id: [prediction, confidence]}`` from a /v1/predict answer: a
    ``{"predictions": [...]}`` object or the bare list."""
    rows = answer.get("predictions") if isinstance(answer, dict) else answer
    if not isinstance(rows, list):
        raise EndpointError("/v1/predict answered without a predictions list")
    out: Dict[str, List[Any]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("id") is not None:
            out[str(row["id"])] = [row.get("prediction"), row.get("confidence")]
    return out


def _safe(name: str) -> str:
    import re
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(name))[:80]
