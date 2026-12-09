"""
Segment proposals for audio (AI assistance wave 3, idea 17).

Instead of finding every stretch of speech by ear, the annotator gets ghost
segments where voice-activity detection (or speaker diarization) found speech,
to accept, adjust or ignore::

    segment_proposals:
      enabled: true
      schemes: [utterances]       # audio_annotation schemes (the video player does not show them yet)
      source: vad                 # vad (Silero) or diarization (sherpa-onnx, with speakers)
      min_seconds: 0.4

Proposals come from :mod:`potato.server_utils.transcripts.vad` and
:mod:`...diarize`, the same offline models ``potato transcripts`` uses
(``pip install "potato-annotation[transcribe]"``). They run on this server, on
the item's media file; a remote URL gets no proposals. Each file's proposals
are computed once and cached under ``<task_dir>/.potato/segment_proposals``.

Ghost segments are a suggestion of where, never of what: they carry no label.
They appear before the annotator has drawn anything, so they are recorded
(``segment_proposals``, before the answer) with how many were offered, and a
study that measures boundary accuracy should run them as an arm.

Not built yet: labelling each proposed segment with a conformal set of labels
from its transcript (plans/ai-assistance-ideas.md, idea 17).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "schemes": [], "source": "vad", "min_seconds": 0.4}
SOURCES = ("vad", "diarization")
MEDIA_KEYS = ("audio", "video", "audio_url", "video_url", "media", "url", "path", "file")
DIRECTORY = "segment_proposals"

_lock = threading.Lock()
_file_locks: Dict[str, threading.Lock] = {}


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (config or {}).get("segment_proposals") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = (config or {}).get("segment_proposals")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("segment_proposals must be a mapping")
    if raw.get("source", "vad") not in SOURCES:
        raise ValueError(f"segment_proposals.source must be one of {', '.join(SOURCES)}")
    m = raw.get("min_seconds", DEFAULTS["min_seconds"])
    if isinstance(m, bool) or not isinstance(m, (int, float)) or m < 0:
        raise ValueError("segment_proposals.min_seconds must be a number of at least 0")
    if not raw.get("enabled"):
        return
    known = {s.get("name"): s for s in config.get("annotation_schemes") or []
             if isinstance(s, dict)}
    schemes = raw.get("schemes")
    if not isinstance(schemes, list) or not schemes:
        raise ValueError("segment_proposals.schemes must list audio_annotation schemes")
    for name in schemes:
        # The audio player draws them; the video player does not yet, and a
        # scheme it would leave inert is refused rather than accepted.
        if (known.get(name) or {}).get("annotation_type") != "audio_annotation":
            raise ValueError(f"segment_proposals.schemes: '{name}' is not an "
                             f"audio_annotation scheme")


def media_path(config: Dict[str, Any], scheme: Dict[str, Any], item_data: Dict[str, Any]
               ) -> Optional[str]:
    """The item's media file on this server, or None (remote or missing)."""
    keys = [scheme.get("source_field"), (config.get("item_properties") or {}).get("text_key")]
    keys += list(MEDIA_KEYS)
    task_dir = os.path.realpath(str(config.get("task_dir") or "."))
    for key in keys:
        value = item_data.get(key) if key else None
        if not isinstance(value, str) or not value.strip():
            continue
        if value.startswith(("http://", "https://", "data:")):
            return None
        path = os.path.realpath(value if os.path.isabs(value) else os.path.join(task_dir, value))
        # Only files under the task directory: an item cannot point the server
        # at an arbitrary file on disk.
        if os.path.commonpath([task_dir, path]) != task_dir:
            return None
        if os.path.isfile(path):
            return path
    return None


def _cache_path(config: Dict[str, Any], path: str, source: str) -> str:
    stat = os.stat(path)
    key = hashlib.sha256(f"{path}|{stat.st_size}|{stat.st_mtime_ns}|{source}".encode()
                         ).hexdigest()[:24]
    return os.path.join(str(config.get("task_dir") or "."), ".potato", DIRECTORY, f"{key}.json")


def _compute(path: str, source: str) -> List[Dict[str, Any]]:
    if source == "diarization":
        from potato.server_utils.transcripts.diarize import diarize_file
        return [{"start": round(float(t["start"]), 3), "end": round(float(t["end"]), 3),
                 "speaker": t.get("speaker")} for t in diarize_file(path)]
    from potato.server_utils.transcripts.vad import speech_regions
    regions, _backend = speech_regions(path)
    return [{"start": round(float(a), 3), "end": round(float(b), 3)} for a, b in regions]


def proposals(config: Dict[str, Any], path: str,
              compute: Optional[Callable[[str, str], List[Dict[str, Any]]]] = None
              ) -> List[Dict[str, Any]]:
    """Speech segments in ``path`` at least ``min_seconds`` long, cached."""
    s = settings(config)
    cache = _cache_path(config, path, s["source"])
    # One lock per file: a long diarization holds back only requests for the
    # same recording, not every annotator's (the module lock only hands out
    # the per-file locks).
    with _lock:
        file_lock = _file_locks.setdefault(cache, threading.Lock())
    with file_lock:
        if os.path.exists(cache):
            with open(cache) as handle:
                found = json.load(handle)
        else:
            found = (compute or _compute)(path, s["source"])
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            tmp = f"{cache}.{threading.get_ident()}.tmp"
            with open(tmp, "w") as handle:
                json.dump(found, handle)
            os.replace(tmp, cache)
    return [seg for seg in found if seg["end"] - seg["start"] >= float(s["min_seconds"])]


def offer(config: Dict[str, Any], user_state, user_id: str, instance_id: str,
          scheme_name: str, item_data: Dict[str, Any],
          compute=None) -> Dict[str, Any]:
    """``{segments: [...]}`` for the page, recorded the first time."""
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    scheme = next((x for x in config.get("annotation_schemes") or []
                   if isinstance(x, dict) and x.get("name") == scheme_name), None)
    if not s["enabled"] or scheme is None or scheme_name not in (s["schemes"] or []):
        return {"segments": []}
    if not surface_on(config, user_id, instance_id, "segment_proposals"):
        return {"segments": []}
    path = media_path(config, scheme, item_data)
    if path is None:
        return {"segments": [], "reason": "no local media file"}
    segments = proposals(config, path, compute)
    record = False
    if segments and not any(r.get("scheme") == scheme_name
                            for r in exposures(user_state, instance_id, "segment_proposals")):
        log_exposure(user_state, instance_id, scheme_name, "segment_proposals", "before_answer",
                     arm=assigned_arm(config, user_id, instance_id), scheme=scheme_name,
                     source=s["source"], offered=len(segments))
        record = True
    return {"segments": segments, "source": s["source"], "record": record}
