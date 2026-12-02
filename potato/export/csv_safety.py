"""Keep annotator-written text in a CSV from running as a spreadsheet formula.

Excel, LibreOffice and Google Sheets treat a cell that starts with ``=``,
``+``, ``-``, ``@``, a tab or a carriage return as a formula. An id or label
an annotator typed can therefore run when a researcher opens the export
(CSV injection). ``spreadsheet_safe`` prefixes such text with an apostrophe,
which the spreadsheet hides and does not evaluate.

Numbers are left alone, so ``-5`` stays a number; apply this only to text
columns that annotators or posted answers control.
"""

from typing import Any

FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def spreadsheet_safe(value: Any) -> Any:
    """``value`` with a leading apostrophe when it is text a spreadsheet would
    run as a formula; anything else unchanged."""
    if not isinstance(value, str) or not value.startswith(FORMULA_STARTS):
        return value
    try:
        float(value)
        return value            # a number written as text, such as "-5"
    except ValueError:
        return "'" + value
