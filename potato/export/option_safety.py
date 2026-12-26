"""Export options that a caller over the network may set.

An exporter takes ``options`` as a plain dict, and some options name paths
on the server: ``corpus_dir`` and ``write_into_corpus`` (convokit) write
into any directory, ``synonyms`` (cultural domain) reads any file, and a
``filename`` with a folder in it (camera trap) writes JSON anywhere the
process can. ``potato export`` on the server is the place for those. The MCP
tools filtered them; ``POST /admin/api/export``, open to any role holding
``export_data`` (adjudicators among them), passed them straight through.
Both now ask :func:`export_options_problem`.
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Optional

from potato.server_utils.unicode_names import clean_name

#: Options that name a path on the server. Refused from every remote caller.
PATH_OPTIONS = ("corpus_dir", "write_into_corpus", "synonyms")


def export_options_problem(options: Any,
                           refused: Iterable[str] = PATH_OPTIONS) -> Optional[str]:
    """Why these options cannot be taken from a remote caller, or None."""
    if options is None:
        return None
    if not isinstance(options, dict):
        return "options must be an object"
    refused = set(refused)
    bad = sorted(str(k) for k in options if str(k).startswith("_") or k in refused)
    if bad:
        return (f"These export options can't be set remotely: {', '.join(bad)}. "
                f"They name a path or a credential; run `potato export` on the "
                f"server for them.")
    for key, value in options.items():
        if isinstance(value, dict) or (isinstance(value, list) and any(
                isinstance(v, (dict, list)) for v in value)):
            return f"Export option '{key}' must be a value or a list of values."
    name = options.get("filename")
    if name is not None and (not isinstance(name, str) or not name
                             or os.path.basename(name) != name
                             or name in (".", "..")):
        return "filename must be a file name, with no folder."
    return None


#: Longest readable part of a name, in UTF-8 bytes. A file name may be 255
#: bytes, and callers join two parts and a suffix ("<item>__<scheme>.dcm"); a
#: Chinese character takes three bytes, so a 90-character id would not fit.
_MAX_PART_BYTES = 100


def _finish(text: str, cleaned: str) -> str:
    """``cleaned``, cut to :data:`_MAX_PART_BYTES`, with a short hash of
    ``text`` added when it differs from ``text`` so two names never meet."""
    import hashlib
    if len(cleaned.encode("utf-8")) > _MAX_PART_BYTES:
        cut = cleaned.encode("utf-8")[:_MAX_PART_BYTES].decode("utf-8", "ignore")
        # Windows refuses a file name ending in a dot.
        cleaned = cut.rstrip(".") or cut
    if cleaned != text:
        cleaned += "_" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return cleaned


def safe_path_part(name, default: str = "item") -> str:
    """``name`` (an item id, user id, sequence name ...) as ONE file or folder
    name inside an export.

    Item ids and fields can come from outside senders (the trace webhook, MCP
    add_items, data sources), so an id such as ``../../x`` or ``/etc/x`` must
    not leave the export folder. Characters other than letters, digits,
    combining marks, ``.``, ``_`` and ``-`` become ``_``, leading and trailing
    dots and underscores go, and when that changed anything a short hash of
    the original is added, so two ids never share a file. A name that is not
    in Unicode NFC form counts as changed: macOS treats "café" written with
    and without a combining accent as one file name. Long names are cut. A
    clean name comes back unchanged.
    """
    import unicodedata
    text = str(name if name is not None else "")
    cleaned = clean_name(unicodedata.normalize("NFC", text), "_.-").strip("._") or default
    return _finish(text, cleaned)


def safe_user_part(user, default: str = "_") -> str:
    """A user id as one folder name, keeping the characters usernames use
    (``a.b@lab.org`` stays as it is). Separators become ``_``, and the
    names ``.`` and ``..`` and the empty name, which would point at the
    export folder or above it, become ``default``. Registration refuses such
    usernames today; this keeps an export safe without relying on that.
    Names not in NFC form and long names get a hash, as in
    :func:`safe_path_part`."""
    import unicodedata
    text = str(user if user is not None else "")
    cleaned = clean_name(unicodedata.normalize("NFC", text), "_.@+-")
    if cleaned in ("", ".", ".."):
        cleaned = default
    # "a/b" and "a_b" must not share a folder.
    return _finish(text, cleaned)


def name_key(name: str) -> str:
    """The form under which macOS and Windows compare file names: Unicode
    NFC, case folded. "Rec1.txt" and "rec1.txt" are one file there."""
    import unicodedata
    return unicodedata.normalize("NFC", str(name)).casefold()


class DistinctNames:
    """File names for one export that never land on each other.

    ``take(name)`` returns ``name`` the first time and ``<stem>_2<ext>``,
    ``_3`` ... for a later, different file whose name is already taken,
    comparing names as macOS and Windows do (:func:`name_key`). Exporters
    whose names join several parts with ``_`` need it: item "a_b" with
    scheme "c" and item "a" with scheme "b_c" both made ``a_b_c``.
    """

    def __init__(self):
        self._taken = set()

    def take(self, name: str) -> str:
        stem, ext = os.path.splitext(name)
        candidate, n = name, 1
        while name_key(candidate) in self._taken:
            n += 1
            candidate = f"{stem}_{n}{ext}"
        self._taken.add(name_key(candidate))
        return candidate


def case_collisions(paths: Iterable[str]) -> list:
    """Groups of written paths that differ only in case or Unicode form,
    which macOS and Windows store as one file."""
    groups = {}
    for path in paths:
        groups.setdefault(name_key(os.path.normpath(str(path))), []).append(str(path))
    return [sorted(set(g)) for g in groups.values() if len(set(g)) > 1]
