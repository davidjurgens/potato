"""
An image's header (size, mode, TIFF tags) without decoding its pixels and
without Pillow's decompression-bomb check, which guards decoding, not
reading a header: an orthomosaic or aerial tile can be gigapixels.

:func:`Image.open` runs the check, and switching it off means changing
``Image.MAX_IMAGE_PIXELS``, a process-wide setting that another thread
decoding a picture at the same moment would lose. This module opens the file
with the format plugin's own class instead, as ``Image.open`` does inside,
and never touches that setting.
"""

from __future__ import annotations

import contextlib
import struct
from typing import Iterator, Optional, Tuple


@contextlib.contextmanager
def open_header(path) -> Iterator["object"]:
    """The opened (not loaded) image; raises OSError when no format reads it.
    Do not call ``load()`` on it: that would decode without the guard."""
    from PIL import Image
    Image.preinit()
    fp = open(path, "rb")
    try:
        prefix = fp.read(16)
        for attempt in (0, 1):
            if attempt:
                Image.init()          # the less common plugins, as Image.open does
            for fmt in list(Image.ID):
                factory, accept = Image.OPEN.get(fmt, (None, None))
                if factory is None:
                    continue
                fp.seek(0)
                try:
                    if accept is not None:
                        verdict = accept(prefix)
                        if not verdict or isinstance(verdict, str):
                            continue
                    img = factory(fp, str(path))
                except (SyntaxError, IndexError, TypeError, ValueError, OSError, EOFError,
                        struct.error):
                    continue
                try:
                    yield img
                finally:
                    img.close()
                return
        raise OSError(f"cannot identify image file {path!s}")
    finally:
        fp.close()


def header_size(path) -> Optional[Tuple[int, int]]:
    """``(width, height)`` from the header, or None when it cannot be read."""
    try:
        with open_header(path) as img:
            return img.size
    except Exception:  # noqa: BLE001 - not a picture, or Pillow is missing
        return None
