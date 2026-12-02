"""The text an exported tier annotation carries (EAF, TextGrid).

A tier annotation stores a ``label`` and, on a ``value_type: text`` tier (or
from an imported transcript), a typed ``value``. Every exporter takes the
text from here so one malformed value cannot break a whole export.
"""

import re
from typing import Any, Dict, Optional

#: Characters XML 1.0 cannot hold (all C0 controls but tab, newline, return).
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def clean(text: Any) -> str:
    """``text`` as a string with characters XML cannot hold removed."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    return _INVALID_XML.sub("", text)


def annotation_text(ann: Dict[str, Any], tier_def: Optional[Dict[str, Any]] = None) -> str:
    """The annotation's text: its value, or on a label tier its label when it
    has no value. A text tier's empty value stays empty; writing the tier's
    own name (its default label) in its place would read as a gloss."""
    value = ann.get("value")
    if tier_def and tier_def.get("value_type") == "text":
        return clean(value)
    return clean(value if value not in (None, "") else ann.get("label", ""))
