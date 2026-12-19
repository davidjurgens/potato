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


def safe_path_part(name, default: str = "item") -> str:
    """``name`` (an item id, user id, sequence name ...) as ONE file or folder
    name inside an export.

    Item ids and fields can come from outside senders (the trace webhook, MCP
    add_items, data sources), so an id such as ``../../x`` or ``/etc/x`` must
    not leave the export folder. Characters other than letters, digits, ``.``,
    ``_`` and ``-`` become ``_``, leading and trailing dots and underscores
    go, and when that changed anything a short hash of the original is added,
    so two ids never share a file. A clean name comes back unchanged.
    """
    import hashlib
    import re
    text = str(name if name is not None else "")
    # \w keeps letters of every script ("über", "文档1"); separators go.
    cleaned = re.sub(r"[^\w.-]+", "_", text).strip("._") or default
    if cleaned != text:
        cleaned += "_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return cleaned


def safe_user_part(user, default: str = "_") -> str:
    """A user id as one folder name, keeping the characters usernames use
    (``a.b@lab.org`` stays as it is). Separators become ``_``, and the
    names ``.`` and ``..`` and the empty name, which would point at the
    export folder or above it, become ``default``. Registration refuses such
    usernames today; this keeps an export safe without relying on that."""
    import hashlib
    import re
    text = str(user if user is not None else "")
    cleaned = re.sub(r"[^\w.@+-]+", "_", text)
    if cleaned in ("", ".", ".."):
        cleaned = default
    if cleaned != text:
        # "a/b" and "a_b" must not share a folder.
        cleaned += "_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return cleaned
