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
* :func:`user_message` is for an ``except ValueError`` (or ``KeyError``,
  ``TypeError``, ``RuntimeError``) around code that also calls libraries.
  A message Potato raised itself ("12 labelled regions; min_labels is 100")
  is kept, through :func:`public_error`; one raised inside a library
  (scikit-learn, numpy, pydicom) is logged and replaced, as
  :func:`log_failure` does.
"""

from __future__ import annotations

import logging
import os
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


_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def raised_by_potato(exc: BaseException) -> bool:
    """Whether *exc* was raised by Potato's own code: the innermost Python
    frame of its traceback is in the ``potato`` package. A builtin called
    there (``float("x")``, ``d[key]``) has no frame of its own, so its error
    counts as Potato's; an exception never raised (no traceback) does too."""
    tb = exc.__traceback__
    if tb is None:
        return True
    while tb.tb_next is not None:
        tb = tb.tb_next
    filename = os.path.abspath(tb.tb_frame.f_code.co_filename)
    return filename.startswith(_PACKAGE_DIR + os.sep)


def user_message(exc: BaseException, what: str,
                 logger: logging.Logger | None = None) -> str:
    """*exc*'s message when Potato raised it, else a logged fixed message.

    Call it inside the ``except`` block, like :func:`log_failure`. ``what``
    names the operation and must not contain request data.
    """
    if raised_by_potato(exc):
        return public_error(exc)
    return log_failure(what, logger)
