"""
Corpus queries for qualitative analysis: keyword in context, word
frequency, and the matches auto-coding codes.

Every offset here indexes the text a span's offsets index (the browser's
normalised, sanitised text; see ExportContext._span_anchor_text), so a
match found here can be written as a span and land on the same words the
annotator sees.

Scope
-----
Item text is for the participants who may read the item. An admin or
adjudicator reads the whole corpus. An annotator reads the items in their
queue, and the whole corpus only where search-and-claim is on (search
already shows them every item's snippet there).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from potato.codebook.segments import _ItemText



def _word_tokens(text: str):
    """Words of any script. ``\\w+`` split "किला" at its vowel signs."""
    from potato.server_utils.unicode_names import word_class
    return re.findall(f"[{word_class()}]+", text)

#: Common English function words, left out of word frequency by default.
#: Deliberately short: a qualitative coder wants "never" and "not" kept.
STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because been
before being below between both but by can could did do does doing down during
each few for from further had has have having he her here hers herself him
himself his how i if in into is it its itself just me more most my myself no
nor of off on once only or other our ours ourselves out over own same she
should so some such than that the their theirs them themselves then there
these they this those through to too under until up very was we were what
when where which while who whom why will with would you your yours yourself
yourselves s t d ll m re ve
""".split())

#: A transcript turn: optional "[n] " numbering, a speaker, a colon, the turn.
#: The name starts with a non-space, so the leading [ \t]* cannot trade
#: characters with it: a line of spaces used to backtrack quadratically
#: (6,000 spaces took 2 s per call, on item text no query controls).
_TURN = re.compile(
    r"^[ \t]*(?:\[\d+\][ \t]*)?(?P<speaker>[^\s:][^\n:]{0,59}?)[ \t]*:[ \t]+(?P<utt>\S[^\n]*)$",
    re.MULTILINE)


def phrase_pattern(query: str) -> Optional[re.Pattern]:
    """A case-insensitive pattern for ``query`` with the search box's
    semantics: each word matches as a prefix ("commut" finds "commute"),
    the words in order, separated by anything that is not a word
    character. Matches start at a word boundary and end at one."""
    from potato.server_utils.unicode_names import unspaced_weight, word_class, word_edges
    word = f"[{word_class()}]"
    # Words of any script, combining marks included: \w+ split "किला" at its
    # vowel signs, and \b never let "猫" match inside a Chinese sentence.
    tokens = re.findall(word + "+", query or "")
    if not tokens:
        return None
    # Each word matches as a prefix, except in a script without spaces, where
    # the "rest of the word" would be the rest of the sentence.
    body = f"[^{word_class()}]+".join(
        re.escape(t) + ("" if unspaced_weight(t[-1]) else word + "*") for t in tokens)
    return re.compile(word_edges(tokens[0])[0] + body, re.IGNORECASE | re.UNICODE)


def find_phrase(text: str, pattern: re.Pattern) -> List[Tuple[int, int]]:
    return [(m.start(), m.end()) for m in pattern.finditer(text or "")]


def find_turns(text: str, speaker: str) -> List[Tuple[int, int]]:
    """The utterances of ``speaker`` in a transcript whose lines read
    ``Speaker: words`` (a dialogue field renders this way too). Speaker
    names compare case-insensitively; the match covers the words after the
    colon, not the name."""
    wanted = (speaker or "").strip().casefold()
    if not wanted:
        return []
    out = []
    for m in _TURN.finditer(text or ""):
        if m.group("speaker").strip().casefold() == wanted:
            end = m.end("utt")
            while end > m.start("utt") and text[end - 1].isspace():
                end -= 1
            out.append((m.start("utt"), end))
    return out


def speakers(texts: Iterable[str], limit: int = 100) -> List[Tuple[str, int]]:
    """Speaker names and their turn counts, most frequent first."""
    counts: Counter = Counter()
    shown: Dict[str, str] = {}
    for text in texts:
        for m in _TURN.finditer(text or ""):
            name = m.group("speaker").strip()
            key = name.casefold()
            shown.setdefault(key, name)
            counts[key] += 1
    return [(shown[k], n) for k, n in counts.most_common(limit)]


# ------------------------------------------------------------------ scope


def readable_items(config: dict, username: Optional[str], privileged: bool) -> List[str]:
    """Item ids this caller may read text from (see module docstring)."""
    from potato.item_state_management import get_item_state_manager
    from potato.search.service import search_settings
    ism = get_item_state_manager()
    every = [str(i) for i in ism.get_instance_ids()]
    if privileged:
        return every
    if not username:
        return []
    from potato.server_utils.item_access import participant_problem
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state(username)
    # Screened out, failed training, blocked, or not yet at the items: no
    # item text, whether or not claiming would otherwise open the corpus.
    if participant_problem(state) is not None:
        return []
    if search_settings(config).get("annotator_claim"):
        return every
    assigned = {str(i) for i in state.get_assigned_instance_ids()}
    return [i for i in every if i in assigned]


def candidate_items(config: dict, query: str, allowed: Sequence[str]) -> List[str]:
    """Items that may contain ``query``: the full-text index's hits when
    search is on (cheap), else every allowed item. Matches are always
    re-measured on the span-basis text, so the index only narrows."""
    allowed_set = set(allowed)
    try:
        from potato.search.service import get_search
        backend = get_search()
    except Exception:  # noqa: BLE001
        backend = None
    if backend is None:
        return list(allowed)
    # The index is ranked over the whole corpus, so a limit the size of the
    # caller's own share let other items fill it and hid theirs. Ask for
    # every hit, then keep the allowed ones.
    from potato.item_state_management import get_item_state_manager
    corpus = len(get_item_state_manager().get_instance_ids())
    hits = {h.instance_id for h in backend.query(query, limit=max(1, corpus))}
    # In corpus order, not rank order: a concordance and an auto-code
    # preview read down the corpus.
    return [i for i in allowed if i in hits]


# --------------------------------------------------------------- queries


def keyword_in_context(config: dict, query: str, items: Sequence[str], *,
                       context_chars: int = 60, limit: int = 500,
                       ) -> Dict[str, object]:
    """Every occurrence of ``query`` in ``items``, with the words around it,
    in item order."""
    pattern = phrase_pattern(query)
    if pattern is None:
        return {"query": query, "total": 0, "lines": [], "items": 0}
    texts = _ItemText(config)
    lines, total, items_hit = [], 0, 0
    for iid in candidate_items(config, query, items):
        text = texts.anchor(iid, None) or ""
        found = find_phrase(text, pattern)
        if found:
            items_hit += 1
        for start, end in found:
            total += 1
            if len(lines) < limit:
                lines.append({
                    "instance_id": iid, "start": start, "end": end,
                    "text": text[start:end],
                    "before": text[max(0, start - context_chars):start],
                    "after": text[end:end + context_chars],
                })
    return {"query": query, "total": total, "lines": lines, "items": items_hit,
            "truncated": total > len(lines)}


def without_speakers(text: str) -> str:
    """A transcript with each ``Speaker: words`` line reduced to its words:
    speaker names are layout, and counted they top every frequency list."""
    return _TURN.sub(lambda m: m.group("utt"), text or "")


def word_frequency(config: dict, items: Sequence[str], *,
                   stopwords: bool = True, min_length: int = 2,
                   limit: int = 100,
                   spans: Optional[Dict[str, List[Tuple[int, int]]]] = None,
                   ) -> Dict[str, object]:
    """The most frequent words in ``items``. With ``spans`` (item ->
    ranges), only the words inside those ranges count: the vocabulary of
    one code's passages. ``documents`` is how many items each word occurs
    in. Speaker labels of transcript lines are not counted."""
    texts = _ItemText(config)
    counts: Counter = Counter()
    docs: Counter = Counter()
    tokens = 0
    for iid in items:
        text = texts.anchor(iid, None) or ""
        if spans is not None:
            ranges = spans.get(iid)
            if not ranges:
                continue
            pieces = [text[s:e] for s, e in ranges]
        else:
            pieces = [without_speakers(text)]
        seen = set()
        for piece in pieces:
            for word in _word_tokens(piece.lower()):
                if len(word) < min_length or word.isdigit():
                    continue
                if stopwords and word in STOPWORDS:
                    continue
                counts[word] += 1
                tokens += 1
                seen.add(word)
        docs.update(seen)
    return {
        "words": [{"word": w, "count": n, "documents": docs[w]}
                  for w, n in counts.most_common(limit)],
        "tokens": tokens,
        "distinct": len(counts),
    }
