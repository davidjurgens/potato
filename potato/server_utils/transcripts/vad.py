"""Where people are talking in a recording, without transcribing it.

Audio description is written into the gaps between dialogue, so the annotator
needs to see where the dialogue is. This finds it offline, for the video
scheme's ``speech_activity_key`` lane (see ``potato transcripts vad``).

Two backends, tried in this order under ``auto``:

``silero``
    The Silero voice-activity model that faster-whisper bundles and runs
    before decoding. faster-whisper exposes it on its own
    (``faster_whisper.vad.get_speech_timestamps``), so this runs the VAD model
    only, with no Whisper model loaded and nothing transcribed. Checked
    against faster-whisper 1.2.1.

``diarization``
    The sherpa-onnx speaker turns from :mod:`.diarize`, merged where they
    overlap. Slower, and it downloads two models on first use, but it is a
    second route when faster-whisper is not installed.

Both come with ``pip install "potato-annotation[transcribe]"``. Nothing here is
imported at server start: the CLI imports this module, and this module imports
its backends inside the functions that use them.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

BACKENDS = ("auto", "silero", "diarization")

_INSTALL_HINT = ('Finding speech needs faster-whisper (or sherpa-onnx): '
                 'pip install "potato-annotation[transcribe]"')

#: faster-whisper decodes and runs Silero at 16 kHz.
_SAMPLE_RATE = 16000


class VadError(RuntimeError):
    """No backend could run, or the file could not be read."""


def silero_available() -> bool:
    """Whether faster-whisper's bundled VAD can be imported."""
    try:
        from faster_whisper.vad import get_speech_timestamps  # noqa: F401
        from faster_whisper.audio import decode_audio  # noqa: F401
    except ImportError:
        return False
    return True


def merge_regions(regions: Sequence[Sequence[float]], gap: float = 0.0) -> List[List[float]]:
    """Sort ``[[start, end], ...]`` and join regions that overlap or sit
    within ``gap`` seconds of each other. Zero-length and reversed regions are
    dropped. Times are rounded to the millisecond."""
    cleaned = sorted([float(s), float(e)] for s, e in regions if float(e) > float(s))
    merged: List[List[float]] = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [[round(s, 3), round(e, 3)] for s, e in merged]


def vad_option_kwargs(options_class, threshold: float, min_speech_ms: int,
                      min_silence_ms: int, pad_ms: int) -> Dict[str, Any]:
    """VadOptions arguments for the installed faster-whisper. 1.2 calls the
    speech threshold ``threshold``; 1.0 and 1.1 (which setup.py allows) call it
    ``onset``, and passing ``threshold`` to them raised TypeError."""
    import inspect
    try:
        names = set(inspect.signature(options_class).parameters)
    except (TypeError, ValueError):
        names = {"threshold"}
    out = {"min_speech_duration_ms": min_speech_ms, "min_silence_duration_ms": min_silence_ms,
           "speech_pad_ms": pad_ms}
    out["threshold" if "threshold" in names or "onset" not in names else "onset"] = threshold
    return out


def silero_regions(path: str, *, threshold: float = 0.5, min_speech_ms: int = 250,
                   min_silence_ms: int = 300, pad_ms: int = 100) -> List[List[float]]:
    """Speech regions from faster-whisper's Silero VAD, in seconds."""
    try:
        from faster_whisper.audio import decode_audio
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError as e:
        raise VadError(_INSTALL_HINT) from e
    try:
        samples = decode_audio(path, sampling_rate=_SAMPLE_RATE)
    except Exception as e:  # noqa: BLE001 - re-raised with the filename
        raise VadError("Could not read audio from %s: %s" % (path, e)) from e
    options = VadOptions(**vad_option_kwargs(VadOptions, threshold, min_speech_ms,
                                             min_silence_ms, pad_ms))
    stamps = get_speech_timestamps(samples, options, sampling_rate=_SAMPLE_RATE)
    return merge_regions([(s["start"] / _SAMPLE_RATE, s["end"] / _SAMPLE_RATE)
                          for s in stamps])


def diarization_regions(path: str, **diarize_options: Any) -> List[List[float]]:
    """Speech regions from diarization turns: every turn, whoever spoke."""
    from .diarize import DiarizationError, diarize_file, is_available
    if not is_available():
        raise VadError(_INSTALL_HINT)
    try:
        turns = diarize_file(path, **diarize_options)
    except DiarizationError as e:
        raise VadError(str(e)) from e
    return merge_regions([(t["start"], t["end"]) for t in turns])


def speech_regions(path: str, backend: str = "auto",
                   **options: Any) -> Tuple[List[List[float]], str]:
    """``([[start, end], ...], backend used)`` for one audio or video file.

    ``options`` go to the Silero backend (threshold, min_speech_ms,
    min_silence_ms, pad_ms); the diarization backend takes its defaults.
    """
    if backend not in BACKENDS:
        raise VadError("backend must be one of %s, not %r" % (", ".join(BACKENDS), backend))
    if backend in ("auto", "silero") and (backend == "silero" or silero_available()):
        return silero_regions(path, **options), "silero"
    if backend == "silero":   # pragma: no cover - handled above
        raise VadError(_INSTALL_HINT)
    return diarization_regions(path), "diarization"
