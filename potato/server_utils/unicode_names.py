"""Names built from user text (usernames, item ids, labels, scheme names) in
any script.

Python's ``\\w`` leaves out combining marks, and the ``[A-Za-z0-9]`` cleaners
this replaces left out every letter that is not Latin, so "علي" and "زينب"
both became the fallback name, and "हिंदी" became "ह_द_". These helpers keep
letters, digits and combining marks of every script.
"""

from __future__ import annotations

import unicodedata
from urllib.parse import quote

#: ZERO WIDTH NON-JOINER and JOINER, part of how Persian and Indic words are
#: spelled ("می‌خواهم"). Unicode files them as format characters.
JOINERS = "‌‍"


def is_name_char(ch: str) -> bool:
    """A letter, digit or combining mark of any script, or a joiner."""
    return unicodedata.category(ch)[0] in "LMN" or ch in JOINERS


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
