"""Error text that is safe to send to a browser or API client.

Two helpers:

* :func:`public_error` keeps an exception's own message but turns absolute
  server paths into their file name. Use it where the message is the point
  (a decoder saying which file it could not read, a validation error naming
  the bad field).
* :func:`log_failure` is for a broad ``except Exception``: it logs the
  traceback and returns a fixed message that names the operation, so the
  response no longer carries library text (connection strings, file paths,
  provider error bodies) that the caller has no use for.
"""

from __future__ import annotations

import logging
import re

_ABS_PATH = re.compile(r"(?<![\w.])/(?:[^\s'\":,;()\[\]]+/)+([^\s'\":,;()\[\]]+)")

_default_logger = logging.getLogger("potato.errors")


def public_error(exc) -> str:
    """An error message fit for the browser: absolute server paths become
    their file name. A library error ("File /srv/data/ct/01.nii.gz is not a
    gzip file") otherwise shows the annotator where the server keeps its
    data (audit 95, V2)."""
    return _ABS_PATH.sub(lambda m: m.group(1), str(exc))


def log_failure(what: str, logger: logging.Logger | None = None) -> str:
    """Log the exception being handled and return ``"<what> failed; see the
    server log"``.

    Call it inside an ``except`` block: it logs with the active traceback.
    ``what`` names the operation in the caller's words ("Loading the
    dashboard overview"); it must not contain request data.
    """
    (logger or _default_logger).exception("%s failed", what)
    return f"{what} failed; see the server log"
