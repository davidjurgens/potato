"""Names built from user text (usernames, item ids, labels, scheme names) in
any script.

Python's ``\\w`` leaves out combining marks, and the ``[A-Za-z0-9]`` cleaners
this replaces left out every letter that is not Latin, so "علي" and "زينب"
both became the fallback name, and "हिंदी" became "ह_द_". These helpers keep
letters, digits and combining marks of every script.
"""

from __future__ import annotations

import functools
import sys
import unicodedata
from urllib.parse import quote

#: ZERO WIDTH NON-JOINER and JOINER, part of how Persian and Indic words are
#: spelled ("می‌خواهم"). Unicode files them as format characters.
JOINERS = "‌‍"


def is_name_char(ch: str) -> bool:
    """A letter, digit or combining mark of any script, or a joiner."""
    return unicodedata.category(ch)[0] in "LMN" or ch in JOINERS


def is_config_name(text, *, first: str = "", extra: str = "_-", max_len: int = 64) -> bool:
    """True for a name a config may give a question, field or tier: 1 to
    ``max_len`` characters, each :func:`is_name_char` or in ``extra``.

    The first character must be a letter of any script, or one of ``first``
    (``first="_"`` allows a leading underscore; ``first=None`` takes any
    allowed character). This is the Unicode form of ``[A-Za-z][A-Za-z0-9_-]*``:
    an ASCII name passes exactly when it passed that pattern. A joiner cannot
    start a name."""
    if not isinstance(text, str) or not 0 < len(text) <= max_len:
        return False
    if not all(is_name_char(ch) or ch in extra for ch in text):
        return False
    head = text[0]
    if first is None:
        return head not in JOINERS
    return unicodedata.category(head)[0] == "L" or head in first


class NameCheck:
    """:func:`is_config_name` with fixed settings, used where a compiled
    pattern's ``.match(name)`` was."""

    def __init__(self, *, first: str = "", extra: str = "_-", max_len: int = 64):
        self.first, self.extra, self.max_len = first, extra, max_len

    def match(self, text) -> bool:
        return is_config_name(text, first=self.first, extra=self.extra, max_len=self.max_len)


def clean_name(text, keep: str = "_", replacement: str = "_") -> str:
    """``text`` with every run of characters that are neither
    :func:`is_name_char` nor in ``keep`` replaced by one ``replacement``.

    ASCII text comes out as ``re.sub(r"[^A-Za-z0-9<keep>]+", replacement,
    text)`` would give it, so names that were already Latin do not change."""
    out, gap = [], False
    for ch in str(text if text is not None else ""):
        if ch in keep or is_name_char(ch):
            out.append(ch)
            gap = False
        elif not gap:
            out.append(replacement)
            gap = True
    return "".join(out)


def attachment_header(filename: str) -> str:
    """A ``Content-Disposition`` value that downloads as ``filename``.

    A header must be Latin-1, so a raw "دراسة.tar.gz" fails in the WSGI
    server. The UTF-8 name goes in ``filename*`` (RFC 6266), which every
    current browser reads, and an ASCII spelling in ``filename`` for the rest,
    as Werkzeug's ``send_file`` does."""
    name = str(filename)
    ascii_name = (unicodedata.normalize("NFKD", name).encode("ascii", "ignore")
                  .decode("ascii").replace("\\", "").replace('"', ""))
    ascii_name = "".join(ch for ch in ascii_name if ch.isprintable()) or "download"
    if ascii_name == name:
        return f'attachment; filename="{name}"'
    return (f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(name, safe='')}")


#: Scripts written without spaces between words, as (first, last, spoken
#: words per letter). The weights are for video_annotation.spoken_words; a
#: word boundary means nothing inside these scripts.
UNSPACED_RANGES = (
    (0x3040, 0x30FF, 0.5), (0x31F0, 0x31FF, 0.5), (0x3400, 0x4DBF, 0.5),
    (0x4E00, 0x9FFF, 0.5), (0xF900, 0xFAFF, 0.5), (0xFF66, 0xFF9F, 0.5),
    (0x20000, 0x2FA1F, 0.5),
    (0x0E00, 0x0EFF, 1 / 3), (0x1000, 0x109F, 1 / 3), (0x1780, 0x17FF, 1 / 3),
)


def unspaced_weight(ch: str) -> float:
    """The :data:`UNSPACED_RANGES` weight of ``ch``, or 0."""
    cp = ord(ch)
    for lo, hi, weight in UNSPACED_RANGES:
        if lo <= cp <= hi:
            return weight
    return 0.0


@functools.lru_cache(maxsize=1)
def word_class() -> str:
    """The inside of a regex character class matching a word character of
    any script: ``\\w`` plus every combining mark and the joiners.

    Python's ``re`` has no ``\\p{M}``, and ``\\w`` leaves marks out, so
    ``\\b`` falls inside "किला" (before its last vowel sign) and a keyword
    ending in one never matched."""
    ranges, start, prev = [], None, None
    for cp in range(sys.maxunicode + 1):
        if unicodedata.category(chr(cp))[0] == "M":
            if start is None:
                start = cp
            prev = cp
        elif start is not None:
            ranges.append((start, prev))
            start = None
    if start is not None:
        ranges.append((start, prev))
    marks = "".join(f"\\U{a:08x}" if a == b else f"\\U{a:08x}-\\U{b:08x}" for a, b in ranges)
    return r"\w" + marks + r"\u200c\u200d"


def word_edges(word: str):
    """Lookarounds that make a pattern for ``word`` match whole words:
    ``(before, after)``. An edge gets a guard only when the word's character
    there is a word character of a script written with spaces. Chinese,
    Japanese and Thai have no spaces between words, so "猫" is found inside
    "我的猫很可爱", where ``\\b`` never matched."""
    def guarded(ch):
        return is_name_char(ch) or ch == "_"
    cls = word_class()
    before = f"(?<![{cls}])" if word and guarded(word[0]) and not unspaced_weight(word[0]) else ""
    after = f"(?![{cls}])" if word and guarded(word[-1]) and not unspaced_weight(word[-1]) else ""
    return before, after


def browser_length(text: str) -> int:
    """The length a browser's ``maxlength`` gives ``text``: UTF-16 code units
    (an emoji is 2), with each line break 1. A form posts a textarea's line
    breaks as CR LF, so ``len()`` of the posted value counted every line break
    twice and refused answers the page had accepted."""
    text = str(text or "").replace("\r\n", "\n")
    return len(text.encode("utf-16-le")) // 2
