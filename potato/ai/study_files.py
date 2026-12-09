"""Files an assistance feature keeps for a study under
``<task_dir>/.potato/<directory>/``, named after a scheme.

A scheme name is config, but the routes that use these files also take it
from a request (``?scheme=``) and check it against the config only before
the call. The guard here does not rely on that: a name that is not a plain
file name, or a path that resolves outside the directory, is refused.
"""

from __future__ import annotations

import os
from typing import Any, Dict


def study_file(config: Dict[str, Any], directory: str, name: Any, suffix: str) -> str:
    """``<task_dir>/.potato/<directory>/<name>.<suffix>``, resolved.

    Raises ValueError for a name that is empty, starts with a dot, or holds
    a path separator or NUL, and for a result outside the directory.
    """
    name = str(name or "")
    if (not name or name.startswith(".")
            or any(c in name for c in ("/", "\\", "\x00", os.sep))):
        raise ValueError(f"{name!r} cannot name a file")
    base = os.path.realpath(os.path.join(str((config or {}).get("task_dir") or "."),
                                         ".potato", directory))
    path = os.path.realpath(os.path.join(base, f"{name}.{suffix}"))
    if os.path.commonpath([base, path]) != base:
        raise ValueError(f"{name!r} cannot name a file")
    return path
