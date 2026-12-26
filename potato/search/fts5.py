"""
SQLite FTS5 lexical search backend (universal).

Stores a standalone `instance_fts` virtual table in the shared
`<task_dir>/project.sqlite` (same DB as memos; different table). The
table is created lazily so a SQLite build without FTS5 simply reports
``available() == False`` instead of erroring at import/migration time.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, List, Tuple

from potato.persistence import get_db

from .backend import Hit, SearchBackend

logger = logging.getLogger(__name__)

_TOKEN_RE = None


def _token_re():
    """Runs of anything but word characters of any script. ``[^\\w]+``
    also split at combining marks, so the Hindi query "किला" became the
    separate prefixes "क" and "ल" and found "लड़का"."""
    global _TOKEN_RE
    if _TOKEN_RE is None:
        from potato.server_utils.unicode_names import word_class
        _TOKEN_RE = re.compile(f"[^{word_class()}]+")
    return _TOKEN_RE

# Snippet match delimiters. We use the STX/ETX control characters as
# sentinels instead of visible punctuation ('[' / ']'): they never occur
# in real instance text, survive JSON transport, and let the frontend
# escape the snippet first (XSS-safe) and only then swap the sentinels for
# a <mark> highlight. Visible brackets would read as literal typos.
SNIPPET_OPEN = "\x02"
SNIPPET_CLOSE = "\x03"


#: Put between characters of scripts written without spaces (Chinese,
#: Japanese, Thai ...) and declared a separator to the tokenizer, so each such
#: character is a word of its own. unicode61 read a whole Chinese clause as
#: one word, so "猫" was never found inside "我的猫很可爱". INVISIBLE SEPARATOR
#: does not occur in ordinary text, and snippets drop it again.
SPLIT = "\u2063"
#: Combining marks (M*) count as part of a word. unicode61's default
#: categories make them separators, so Thai and Hindi lost their vowel signs
#: on both sides: กิน found กน, and कुल found किला.
_TOKENIZER = f"unicode61 separators '{SPLIT}' categories 'L* N* Co M*'"


def _split_unspaced(text: str) -> str:
    from potato.server_utils.unicode_names import unspaced_weight
    return "".join(f"{SPLIT}{ch}{SPLIT}" if unspaced_weight(ch) else ch for ch in text)


def _snippet_tokens(q: str) -> int:
    """How many tokens of context a snippet shows. Twelve words of English;
    in Chinese, Japanese or Thai, where each character is a token, twelve
    would be twelve characters, so those queries get forty."""
    from potato.server_utils.unicode_names import unspaced_weight
    return 40 if any(unspaced_weight(ch) for ch in q or "") else 12


def _tidy_snippet(snip: str) -> str:
    """``snip`` without SPLIT, and with each highlight's end moved past the
    combining marks after it: unicode61 ends a word at a Hindi vowel sign, so
    "किला" came back highlighted as "किल" + "ा"."""
    import unicodedata
    out = list(snip.replace(SPLIT, ""))
    i = 0
    while i < len(out) - 1:
        if out[i] == SNIPPET_CLOSE and unicodedata.category(out[i + 1])[0] == "M":
            out[i], out[i + 1] = out[i + 1], out[i]
        i += 1
    return "".join(out)


def _to_match_query(q: str) -> str:
    """Turn arbitrary user input into a safe FTS5 MATCH expression.

    FTS5 MATCH has its own syntax; raw punctuation/quotes raise errors.
    We tokenize, drop empties, and AND the tokens as quoted prefix terms
    so partial words still match and nothing is interpreted as syntax.
    """
    tokens = [t for t in _token_re().split(q or "") if t]
    if not tokens:
        return ""
    # A token in an unspaced script becomes a phrase of its characters, which
    # is how the body was indexed (see SPLIT).
    return " ".join(f'"{_split_unspaced(t)}"*' for t in tokens)


class FTS5Backend(SearchBackend):
    name = "fts5"

    def __init__(self, task_dir: str):
        self.task_dir = task_dir
        self._available = None  # lazy-detected, then cached

    # -- internals ---------------------------------------------------------

    def _conn(self):
        return get_db(self.task_dir)

    def _ensure_table(self, conn) -> bool:
        try:
            row = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'instance_fts'").fetchone()
            if row is not None and _TOKENIZER not in (row[0] or ""):
                # Built with another tokenizer, by an earlier release. The index is
                # rebuilt from the items at every start, so dropping it only
                # costs the rows until then.
                conn.execute("DROP TABLE instance_fts")
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS instance_fts "
                f"USING fts5(instance_id UNINDEXED, body, tokenize=\"{_TOKENIZER}\")"
            )
            return True
        except Exception as e:
            logger.warning(f"FTS5 unavailable, search disabled: {e}")
            return False

    # -- SearchBackend -----------------------------------------------------

    def available(self) -> bool:
        if self._available is None:
            self._available = self._ensure_table(self._conn())
        return self._available

    def index(self, rows: Iterable[Tuple[str, str]]) -> int:
        conn = self._conn()
        if not self._ensure_table(conn):
            return 0
        conn.execute("DELETE FROM instance_fts")
        n = 0
        for instance_id, text in rows:
            conn.execute(
                "INSERT INTO instance_fts (instance_id, body) VALUES (?, ?)",
                (str(instance_id), _split_unspaced(text or "")),
            )
            n += 1
        conn.commit()
        logger.info(f"FTS5 indexed {n} instances for {self.task_dir}")
        return n

    def query(self, q: str, limit: int = 50) -> List[Hit]:
        match = _to_match_query(q)
        if not match:
            return []
        conn = self._conn()
        if not self._ensure_table(conn):
            return []
        try:
            cur = conn.execute(
                """SELECT instance_id,
                          snippet(instance_fts, 1, ?, ?, '…', ?) AS snip,
                          rank AS r
                   FROM instance_fts
                   WHERE instance_fts MATCH ?
                   ORDER BY rank
                   LIMIT ?""",
                (SNIPPET_OPEN, SNIPPET_CLOSE, _snippet_tokens(q), match, int(limit)),
            )
            return [Hit(instance_id=row["instance_id"],
                        snippet=_tidy_snippet(row["snip"] or ""),
                        score=float(row["r"])) for row in cur.fetchall()]
        except Exception as e:
            logger.warning(f"FTS5 query failed for {q!r}: {e}")
            return []
