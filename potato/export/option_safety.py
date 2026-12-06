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
