"""
Chord and key symbols, as MIR datasets write them.

Chords use the syntax of Harte et al. (ISMIR 2005), as extended by mir_eval and
JAMS: ``N`` (no chord), ``X`` (unknown), or a root with an optional quality
shorthand, an optional list of added or removed degrees, and an optional bass
degree::

    C           C major (the shorthand defaults to maj)
    A:min7      A minor seventh
    G:maj(6)/5  G major with an added sixth, fifth in the bass
    Bb:(1,b3,5) a chord given by its degrees alone
    D:7(*5)     D seventh with the fifth left out

Keys use JAMS's ``key_mode`` namespace: ``N``, or a tonic with an optional
mode, such as ``C``, ``F#:minor`` or ``D:dorian``. ``maj`` and ``min`` are
accepted for ``major`` and ``minor`` and normalised.

The checks here need no third-party library, so a chord tier works without the
``music`` extra; mir_eval is used only for scoring (:mod:`potato.music.metrics`).
"""

from __future__ import annotations

import re
from typing import Optional

#: The quality shorthands mir_eval can both parse and score
#: (``mir_eval.chord.QUALITIES``; its label pattern also admits ``aug7`` and
#: ``maj11``, which it then cannot score, so they are left out here).
QUALITIES = (
    "maj", "min", "aug", "dim", "sus4", "sus2", "7", "maj7", "min7", "minmaj7",
    "maj6", "min6", "dim7", "hdim7", "maj9", "min9", "9", "min11", "11",
    "maj13", "min13", "13", "1", "5",
)
MODES = ("major", "minor", "ionian", "dorian", "phrygian", "lydian",
         "mixolydian", "aeolian", "locrian")

_ROOT = r"[A-G](?:b+|#+)?"
_DEGREE = r"(?:b+|#+)?(?:1[0-3]|[1-9])"
_CHORD = re.compile(
    rf"^(?P<root>{_ROOT})"
    rf"(?::(?P<quality>{'|'.join(re.escape(q) for q in sorted(QUALITIES, key=len, reverse=True))})?"
    rf"(?:\((?P<degrees>\*?{_DEGREE}(?:,\*?{_DEGREE})*)\))?)?"
    rf"(?:/(?P<bass>{_DEGREE}))?$")
_KEY = re.compile(rf"^(?P<tonic>[A-G][b#]?)(?::(?P<mode>[a-z]+))?$")


def chord_problem(symbol: str) -> Optional[str]:
    """Why *symbol* is not a chord in Harte syntax, or None."""
    if not isinstance(symbol, str):
        return "a chord must be text"
    # Checked as stored, not stripped: "C " would pass a stripped check and
    # then fail every scorer. The page trims what is typed before it saves.
    text = symbol
    if text != text.strip():
        return f"{text!r} has spaces or other blank characters before or after it"
    if text in ("N", "X"):
        return None
    if not text:
        return "a chord cannot be empty"
    match = _CHORD.match(text)
    if not match:
        return (f"'{text}' is not a chord in Harte syntax: write a root A-G with "
                f"b or #, then optionally :quality, (degrees) and /bass, "
                f"as in C, A:min7 or G:maj(6)/5. N is no chord")
    if ":" in text and not match.group("quality") and not match.group("degrees"):
        return f"'{text}' has a colon with no quality or degrees after it"
    return None


def normalize_key(symbol: str) -> str:
    """*symbol* stripped, with ``maj``/``min`` spelled out."""
    text = (symbol or "").strip()
    if ":" in text:
        tonic, mode = text.split(":", 1)
        mode = {"maj": "major", "min": "minor"}.get(mode, mode)
        return f"{tonic}:{mode}"
    return text


def key_problem(symbol: str) -> Optional[str]:
    """Why *symbol* is not a key in JAMS key_mode syntax, or None."""
    if not isinstance(symbol, str):
        return "a key must be text"
    if symbol != symbol.strip():
        return f"{symbol!r} has spaces or other blank characters before or after it"
    text = normalize_key(symbol)
    if text == "N":
        return None
    match = _KEY.match(text)
    if not match or (match.group("mode") and match.group("mode") not in MODES):
        return (f"'{symbol.strip()}' is not a key: write a tonic A-G with an optional "
                f"b or #, then optionally :major, :minor or a mode name, as in "
                f"C:major or F#:minor. N is no key")
    return None


#: What a chord or key tier offers as the annotator types, so the common
#: symbols are a few keystrokes away. Any other valid symbol may still be typed.
_ROOTS = ("C", "C#", "Db", "D", "Eb", "E", "F", "F#", "Gb", "G", "Ab", "A", "Bb", "B")
CHORD_SUGGESTIONS = ["N"] + [f"{r}:{q}" for r in _ROOTS
                             for q in ("maj", "min", "7", "maj7", "min7")]
KEY_SUGGESTIONS = ["N"] + [f"{r}:{m}" for r in _ROOTS for m in ("major", "minor")]
SEGMENT_LABELS = ["intro", "verse", "pre-chorus", "chorus", "bridge",
                  "instrumental", "solo", "outro", "silence"]


_PITCH = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def key_pitch_class(symbol: str):
    """``(pitch class 0-11, mode)`` of a key, so Db:major and C#:major are the
    same key; None for ``N`` or a symbol that is not a key."""
    text = normalize_key(symbol)
    if text == "N" or key_problem(text):
        return None
    tonic, _, mode = text.partition(":")
    pc = _PITCH[tonic[0]] + sum(1 if c == "#" else -1 for c in tonic[1:])
    return pc % 12, mode or "major"
