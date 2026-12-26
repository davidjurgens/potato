"""
Label sets for proposed segments (follow-up to AI assistance idea 17).

A proposed speech segment says where; this says what it probably is. The
segment's words come from a local Whisper transcript of the item's media
(``potato transcripts``' engine, run once per file and cached; a page never
waits for it: an untranscribed file is queued in the background and its
proposals come without sets until it is done), the study's
decision model answers a choice over the scheme's labels with those words as
its input, and a **split conformal** threshold fitted on the study's own
labelled segments turns that into a set of labels holding the annotator's
label at least ``coverage`` of the time (see :mod:`potato.ai.conformal`)::

    segment_proposals:
      enabled: true
      schemes: [utterances]
      label_sets:
        enabled: true
        coverage: 0.9
        min_labels: 30
        asr_model: base

The set is a suggestion: the page offers "Add as <label>" for each label in
it beside the plain Add, and nothing is labelled without a click. A set that
would be every label is not shown. The guarantee is about matching the
study's annotators on segments like the ones it was fitted on, not gold, and
only for labels a segment's words can tell apart (speech versus music is a
question about sound, not words).

**Fitting.** An admin asks for a fit (``POST /admin/api/segment_label_sets``)
once annotators have labelled segments: every saved segment whose item has a
local media file is transcribed (cached), scored, and the threshold is the
conformal quantile of ``1 - p(label)``. Sets stay off until ``min_labels``
segments went into the fit. Item audio and transcripts go to the decision
model, so it must run on this server.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "coverage": 0.9, "min_labels": 30, "asr_model": "base",
            "language": None}
DIRECTORY = "segment_label_sets"
MAX_TEXT = 2000

_lock = threading.Lock()
_file_locks: Dict[str, threading.Lock] = {}


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (((config or {}).get("segment_proposals") or {}).get("label_sets")) or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("segment_proposals") or {}).get("label_sets")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("segment_proposals.label_sets must be a mapping")
    cov = raw.get("coverage", DEFAULTS["coverage"])
    if isinstance(cov, bool) or not isinstance(cov, (int, float)) or not 0.5 <= cov < 1:
        raise ValueError("segment_proposals.label_sets.coverage must be a number from 0.5 to "
                         "below 1")
    n = raw.get("min_labels", DEFAULTS["min_labels"])
    if isinstance(n, bool) or not isinstance(n, int) or n < 10:
        raise ValueError("segment_proposals.label_sets.min_labels must be a whole number of at "
                         "least 10")
    if not raw.get("enabled"):
        return
    block = config.get("decision_assist") or {}
    if not block.get("enabled"):
        raise ValueError("segment_proposals.label_sets needs decision_assist: the decision model "
                         "scores each segment's words")
    source = block.get("source") or {}
    from potato.ai.assist_router import locality
    from potato.ai.decision_assist import source_ai_config
    if locality(source.get("endpoint_type"), source_ai_config(source)) != "local":
        raise ValueError("segment_proposals.label_sets sends what is said in the item's media to "
                         "the decision model, so the model must run on this server; "
                         "decision_assist.source is remote")


# -- transcripts ------------------------------------------------------------------------

def _transcript_path(config: Dict[str, Any], path: str, model: str,
                     language: Optional[str] = None) -> str:
    stat = os.stat(path)
    key = hashlib.sha256(f"{path}|{stat.st_size}|{stat.st_mtime_ns}|{model}|{language or ''}"
                         .encode()).hexdigest()[:24]
    return os.path.join(str(config.get("task_dir") or "."), ".potato", DIRECTORY,
                        f"{key}.transcript.json")


_pending: Dict[str, threading.Thread] = {}


def _write(cache: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    tmp = f"{cache}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    os.replace(tmp, cache)


def _run(config: Dict[str, Any], path: str, cache: str, transcribe=None) -> None:
    """Transcribe into the cache; a failure is cached too, with its error,
    so it is not retried on every request."""
    s = settings(config)
    from potato.ai.segment_proposals import has_audio
    try:
        if not has_audio(path):
            segments: List[Dict[str, Any]] = []
        elif transcribe is not None:
            segments = transcribe(path)
        else:
            from potato.server_utils.transcripts.transcribe import transcribe_file
            result = transcribe_file(path, model=str(s["asr_model"]), language=s["language"])
            segments = [{"start": float(x.get("start", 0)), "end": float(x.get("end", 0)),
                         "text": str(x.get("text") or "").strip()}
                        for x in result.get("segments") or []]
        _write(cache, segments)
    except Exception as exc:  # noqa: BLE001 - recorded, not raised into a request
        logger.warning("segment label sets: could not transcribe %s: %s", path, exc)
        _write(cache, {"error": f"{type(exc).__name__}: {exc}"})


def transcript(config: Dict[str, Any], path: str, transcribe=None, block: bool = True
               ) -> Optional[List[Dict[str, Any]]]:
    """``[{start, end, text}]`` for the file, transcribed once and cached.

    With ``block=False`` (the annotation page) a file not yet transcribed is
    queued in the background and None is returned at once, so no request waits
    on Whisper; the admin fit transcribes with ``block=True``. A cached
    failure gives None either way.
    """
    s = settings(config)
    cache = _transcript_path(config, path, str(s["asr_model"]), s["language"])
    with _lock:
        file_lock = _file_locks.setdefault(cache, threading.Lock())
    if not block:
        if os.path.exists(cache):
            return _read(cache)
        with _lock:
            running = _pending.get(cache)
            if running is None or not running.is_alive():
                def job():
                    with file_lock:
                        if not os.path.exists(cache):
                            _run(config, path, cache, transcribe)
                thread = threading.Thread(target=job, name="segment-transcript", daemon=True)
                _pending[cache] = thread
                thread.start()
        return None
    with file_lock:
        if not os.path.exists(cache):
            _run(config, path, cache, transcribe)
    return _read(cache)


def _read(cache: str) -> Optional[List[Dict[str, Any]]]:
    try:
        with open(cache, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, list) else None


def words_in(segments: List[Dict[str, Any]], start: float, end: float) -> str:
    """The transcript text that overlaps [start, end)."""
    parts = [x["text"] for x in segments
             if x.get("text") and float(x["start"]) < end and float(x["end"]) > start]
    return " ".join(parts)[:MAX_TEXT]


# -- the model and the threshold -------------------------------------------------------------

def labels_of(scheme: Dict[str, Any]) -> List[str]:
    out = []
    for label in scheme.get("labels") or []:
        name = label.get("name") if isinstance(label, dict) else label
        if name is not None and str(name) not in out:
            out.append(str(name))
    return out


def question(scheme: Dict[str, Any]):
    from potato.ai.decision_endpoint import DecisionQuestion
    return DecisionQuestion(id=f"segment_labels:{scheme.get('name')}", kind="choice",
                            text=str(scheme.get("description") or "Which label fits this segment?"),
                            options=labels_of(scheme))


#: Distributions already asked, by (model, scheme question, words). The page
#: asks for an item's proposals on every load, and a segment's words do not
#: change, so each is asked once per model.
_DIST_CACHE_SIZE = 20000
_dist_cache: "OrderedDict[Tuple[str, str, str], Dict[str, float]]" = OrderedDict()
_dist_lock = threading.Lock()


def distribution(assist, scheme: Dict[str, Any], text: str) -> Dict[str, float]:
    q = question(scheme)
    key = (str(getattr(assist, "model_version", "")),
           hashlib.sha256(json.dumps([q.id, q.text, list(q.options)]).encode()).hexdigest(),
           hashlib.sha256(text.encode("utf-8")).hexdigest())
    with _dist_lock:
        hit = _dist_cache.get(key)
        if hit is not None:
            _dist_cache.move_to_end(key)
            return dict(hit)
    [answer] = assist.endpoint().decide(text, [q])
    out = {k: float(v) for k, v in answer.probabilities.items()}
    with _dist_lock:
        _dist_cache[key] = out
        while len(_dist_cache) > _DIST_CACHE_SIZE:
            _dist_cache.popitem(last=False)
    return dict(out)


def _fit_path(config: Dict[str, Any], scheme_name: str) -> str:
    from potato.ai.study_files import study_file
    return study_file(config, DIRECTORY, scheme_name, "json")


def load_fit(config: Dict[str, Any], scheme_name: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_fit_path(config, scheme_name), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def status(config: Dict[str, Any], scheme_name: str) -> Dict[str, Any]:
    fit = load_fit(config, scheme_name)
    minimum = int(settings(config)["min_labels"])
    n = int((fit or {}).get("n") or 0)
    ready = bool(fit) and fit.get("qhat") is not None and n >= minimum
    reason = "" if ready else ("no fit yet: POST /admin/api/segment_label_sets" if not fit
                               else f"fitted on {n} segments; label_sets.min_labels is {minimum}")
    return {"ready": ready, "reason": reason, **(fit or {})}


def saved_segments(user_states: Dict[str, Any], scheme_name: str
                   ) -> List[Tuple[str, float, float, str]]:
    """``(item, start, end, label)`` for every saved, labelled segment."""
    out = []
    for state in user_states.values():
        try:
            annotated = list(state.get_annotated_instance_ids())
        except Exception:  # noqa: BLE001
            continue
        for iid in annotated:
            for label, value in (state.get_label_annotations(iid) or {}).items():
                if getattr(label, "get_schema", lambda: None)() != scheme_name \
                        or label.get_name() != "_data":
                    continue
                try:
                    data = json.loads(value) if isinstance(value, str) else value
                except (TypeError, ValueError):
                    continue
                for seg in (data or {}).get("segments") or []:
                    if isinstance(seg, dict) and seg.get("label") not in (None, "", "unlabeled"):
                        out.append((str(iid), float(seg.get("start_time", 0)),
                                    float(seg.get("end_time", 0)), str(seg["label"])))
    return out


def fit(config: Dict[str, Any], scheme_name: str, user_states: Dict[str, Any], assist,
        media_for, transcribe=None) -> Dict[str, Any]:
    """Fit the conformal threshold on the study's labelled segments and save it.
    ``media_for(item id)`` gives the item's local media path or None."""
    from potato.ai import conformal
    s = settings(config)
    scheme = next((x for x in config.get("annotation_schemes") or []
                   if isinstance(x, dict) and x.get("name") == scheme_name), None)
    if scheme is None:
        raise ValueError(f"no scheme '{scheme_name}'")
    options = set(labels_of(scheme))
    pairs, transcripts = [], {}
    for iid, start, end, label in saved_segments(user_states, scheme_name):
        if label not in options:
            continue
        path = media_for(iid)
        if not path:
            continue
        if path not in transcripts:
            transcripts[path] = transcript(config, path, transcribe) or []
        text = words_in(transcripts[path], start, end)
        if text:
            pairs.append((distribution(assist, scheme, text), label))
    if len(pairs) < int(s["min_labels"]):
        raise ValueError(f"{len(pairs)} labelled segments with words in them; "
                         f"label_sets.min_labels is {s['min_labels']}")
    result = conformal.fit(pairs, float(s["coverage"]))
    result["model"] = assist.model_version
    path = _fit_path(config, scheme_name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    os.replace(path + ".tmp", path)
    return status(config, scheme_name)


def label_sets(config: Dict[str, Any], assist, scheme: Dict[str, Any], path: str,
               proposals: List[Dict[str, Any]], transcribe=None) -> List[Dict[str, Any]]:
    """The proposals with ``labels`` (a set smaller than every label) where
    the fit is ready and the segment has words; others are unchanged."""
    from potato.ai import conformal
    gate = status(config, scheme.get("name"))
    if not gate["ready"] or assist is None:
        return proposals
    words = transcript(config, path, transcribe, block=False)
    if not words:
        return proposals          # still being transcribed, or it failed
    every = set(labels_of(scheme))
    out = []
    for seg in proposals:
        seg = dict(seg)
        text = words_in(words, float(seg["start"]), float(seg["end"]))
        if text:
            chosen = conformal.predict_set(distribution(assist, scheme, text),
                                           float(gate["qhat"]))
            if chosen and set(chosen) != every:
                seg["labels"] = chosen
        out.append(seg)
    return out
