"""
Intercoder agreement per code, and a two-coder coding comparison.

The project-wide IAA report scores a span scheme as a whole. A qualitative
team needs the number per code (NVivo's coding comparison, MAXQDA's
intercoder agreement): which codes the coders apply the same way, and which
they don't.

Units
-----
For a span code the unit is the character. Each character of an item field
is "coded X" or not, by each coder who saved the item. Characters, not
tokens, because that is what a span covers and what NVivo reports. For a
whole-item code (a codebook-backed radio / multiselect / select scheme) the
unit is the item.

Only coders who saved an item take part on that item. An item one coder
never opened is not a disagreement.

Statistics, per code
--------------------
``kappa``
    Cohen's kappa for each coder pair, over every item both saved, averaged
    over the pairs (Light's kappa). With two coders it is their Cohen's
    kappa. Pooling every pair into one table would make the number depend
    on which coder of each pair counts as "first", which is only a matter
    of how they are named.
``alpha``
    Krippendorff's alpha (nominal, binary), over all coders at once.
``percent_agreement``
    Share of pair-units, pooled over pairs, on which the pair agree.
    Inflated when a code
    covers little of the text, since most characters are "not coded" by
    both; read it next to ``overlap``.
``overlap``
    Coded by both / coded by either (Jaccard), over the pooled pairs.

A statistic is ``None`` when it is undefined: no pair compared, or chance
agreement is total (neither coder ever applied the code, or both always
did).

Counting is done on intervals, not per character, so a long transcript
costs the number of span boundaries on it rather than its length.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from potato.codebook.segments import _all_rows, _ItemText, segment_schemes


# ---------------------------------------------------------------- intervals


def _merge(intervals: Iterable[Tuple[int, int]]) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    for start, end in sorted(intervals):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _pieces(length: int, coverage: Dict[str, List[Tuple[int, int]]]):
    """Split [0, length) at every interval boundary. Yields
    ``(start, end, {coder: covered?})`` for each piece of positive width."""
    cuts = {0, length}
    for intervals in coverage.values():
        for start, end in intervals:
            cuts.add(max(0, min(length, start)))
            cuts.add(max(0, min(length, end)))
    cuts = sorted(cuts)
    pointers = {c: 0 for c in coverage}
    for left, right in zip(cuts, cuts[1:]):
        if right <= left:
            continue
        state = {}
        for coder, intervals in coverage.items():
            i = pointers[coder]
            while i < len(intervals) and intervals[i][1] <= left:
                i += 1
            pointers[coder] = i
            state[coder] = i < len(intervals) and intervals[i][0] <= left
        yield left, right, state


# --------------------------------------------------------------- statistics


def _cohen(n11: float, n10: float, n01: float, n00: float) -> Optional[float]:
    total = n11 + n10 + n01 + n00
    if not total:
        return None
    po = (n11 + n00) / total
    pa = (n11 + n10) / total
    pb = (n11 + n01) / total
    pe = pa * pb + (1 - pa) * (1 - pb)
    return None if pe >= 1 else (po - pe) / (1 - pe)


class _Tally:
    """Per-pair 2x2 tables plus Krippendorff coincidences for one code."""

    def __init__(self):
        self.n11 = self.n10 = self.n01 = self.n00 = 0
        self.pairs: Dict[Tuple[str, str], List[float]] = {}
        self.o01 = 0.0          # coincidences of (0, 1); o10 is equal
        self.n_one = 0.0        # pairable values of 1
        self.n_zero = 0.0       # pairable values of 0
        self.items = set()
        self.coders = set()

    def add(self, width: int, state: Dict[str, bool]) -> None:
        m = len(state)
        if m < 2 or width <= 0:
            return
        k = sum(1 for v in state.values() if v)
        self.n_one += k * width
        self.n_zero += (m - k) * width
        self.o01 += width * k * (m - k) / (m - 1)
        for a, b in combinations(sorted(state), 2):
            va, vb = state[a], state[b]
            table = self.pairs.setdefault((a, b), [0, 0, 0, 0])
            if va and vb:
                self.n11 += width
                table[0] += width
            elif va:
                self.n10 += width
                table[1] += width
            elif vb:
                self.n01 += width
                table[2] += width
            else:
                self.n00 += width
                table[3] += width

    def stats(self) -> Dict[str, Optional[float]]:
        total = self.n11 + self.n10 + self.n01 + self.n00
        kappa = percent = overlap = alpha = None
        # Cohen's kappa is symmetric in its two coders, so each pair's value
        # does not depend on which is "a"; averaging over pairs keeps that.
        per_pair = [k for k in (_cohen(*t) for t in self.pairs.values()) if k is not None]
        if per_pair:
            kappa = sum(per_pair) / len(per_pair)
        if total:
            percent = (self.n11 + self.n00) / total
            either = self.n11 + self.n10 + self.n01
            if either:
                overlap = self.n11 / either
        n = self.n_one + self.n_zero
        if self.n_one and self.n_zero and n > 1:
            alpha = 1 - (n - 1) * self.o01 / (self.n_one * self.n_zero)
        return {
            "kappa": _round(kappa), "alpha": _round(alpha),
            "percent_agreement": _round(percent), "overlap": _round(overlap),
        }


def _round(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 4)


# -------------------------------------------------------------- gathering


def _annotated(usernames: Sequence[str]) -> Dict[str, set]:
    """instance_id -> coders who saved it."""
    from potato.user_state_management import get_user_state_manager
    usm = get_user_state_manager()
    out: Dict[str, set] = {}
    for username in usernames:
        state = usm.get_user_state(username)
        if state is None:
            continue
        try:
            for iid in state.get_annotated_instance_ids():
                out.setdefault(str(iid), set()).add(username)
        except Exception:  # noqa: BLE001
            continue
    return out


def _code_name(row: dict) -> str:
    return f"{row['schema']}::{row['name']}"


def _scheme_codes(config: dict, schema: Optional[str]) -> Dict[str, str]:
    """Every configured code of the code-bearing schemes, ``code -> kind``,
    so a code no one applied still gets a row."""
    span, item = segment_schemes(config)
    out: Dict[str, str] = {}
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict):
            continue
        name = scheme.get("name")
        if schema and name != schema:
            continue
        kind = "span" if name in span else "item" if name in item else None
        if not kind:
            continue
        for label in scheme.get("labels") or []:
            label_name = label.get("name") if isinstance(label, dict) else label
            if label_name:
                out[f"{name}::{label_name}"] = kind
    return out


class _Data:
    """Rows for the coders in play, indexed once."""

    def __init__(self, config: dict, usernames: Sequence[str],
                 schema: Optional[str]):
        self.config = config
        self.texts = _ItemText(config)
        self.coders_by_item = _annotated(usernames)
        text_key = (config.get("item_properties", {}) or {}).get("text_key", "text")
        rows = []
        for r in _all_rows(config, list(usernames)):
            if schema and r["schema"] != schema:
                continue
            # A span that names the text field is on the main text, the
            # same field as a span that names none.
            if r["field"] == text_key:
                r = dict(r, field="")
            rows.append(r)
        self.rows = rows
        self.kinds = _scheme_codes(config, schema)
        # (code, item, field) -> coder -> intervals
        self.spans: Dict[Tuple[str, str, str], Dict[str, list]] = {}
        # item -> fields with spans
        self.item_fields: Dict[str, set] = {}
        # (code, item) -> coders who applied a whole-item code
        self.item_codes: Dict[Tuple[str, str], set] = {}
        for r in rows:
            code = _code_name(r)
            # Only the schemes' own codes: the save path stores any label
            # name a page posts, and every invented name was a row of the
            # table and a pass over every shared item.
            if code not in self.kinds:
                continue
            iid = r["instance_id"]
            if r["kind"] == "span":
                field = r["field"] or ""
                self.spans.setdefault((code, iid, field), {}).setdefault(
                    r["coder"], []).append((r["start"], r["end"]))
                self.item_fields.setdefault(iid, set()).add(field)
            else:
                self.item_codes.setdefault((code, iid), set()).add(r["coder"])

    def span_coverage(self, code: str, instance_id: str, field: str,
                      coders: Iterable[str]) -> Dict[str, List[Tuple[int, int]]]:
        marks = self.spans.get((code, instance_id, field), {})
        return {c: _merge(marks.get(c, [])) for c in coders}

    def fields(self, instance_id: str) -> List[str]:
        return sorted({""} | self.item_fields.get(instance_id, set()))

    def length(self, instance_id: str, field: str) -> int:
        text = self.texts.anchor(instance_id, field or None)
        return len(text) if text else 0


# ------------------------------------------------------------------ public


def code_agreement(config: dict, *, usernames: Sequence[str],
                   schema: Optional[str] = None,
                   coders: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Agreement per code over the items two or more of ``coders`` saved.

    ``coders`` narrows the comparison (two names gives that pair's numbers);
    by default every coder in ``usernames`` takes part.
    """
    pool = list(coders) if coders else list(usernames)
    pool = [c for c in pool if c in set(usernames)]
    data = _Data(config, pool, schema)
    shared = {iid: cs for iid, cs in data.coders_by_item.items() if len(cs) >= 2}

    tallies: Dict[str, _Tally] = {code: _Tally() for code in data.kinds}

    span_codes = [c for c, k in data.kinds.items() if k == "span"]
    for iid, coders_here in shared.items():
        if not span_codes:
            break
        for field in data.fields(iid):
            length = data.length(iid, field)
            if not length:
                continue
            for code in span_codes:
                coverage = data.span_coverage(code, iid, field, coders_here)
                tally = tallies[code]
                for left, right, state in _pieces(length, coverage):
                    tally.add(right - left, state)
                if any(coverage.values()):
                    tally.items.add(iid)
                    tally.coders.update(c for c, v in coverage.items() if v)

    for code, kind in data.kinds.items():
        if kind != "item":
            continue
        tally = tallies[code]
        for iid, answered in shared.items():
            # Every coder who saved the item takes part, as for span codes:
            # saving it with nothing chosen is "not this code".
            applied = data.item_codes.get((code, iid), set())
            state = {c: c in applied for c in answered}
            tally.add(1, state)
            if any(state.values()):
                tally.items.add(iid)
                tally.coders.update(c for c, v in state.items() if v)

    codes = []
    for code in sorted(tallies):
        tally = tallies[code]
        row = {"code": code, "kind": data.kinds[code],
               "items_coded": len(tally.items),
               "coders": sorted(tally.coders)}
        row.update(tally.stats())
        row["unit"] = "character" if data.kinds[code] == "span" else "item"
        codes.append(row)

    return {
        "codes": codes,
        "coders": sorted({c for cs in shared.values() for c in cs}),
        "n_items_compared": len(shared),
        "schema": schema,
    }


def _states(data: _Data, code: str, iid: str, field: str, a: str, b: str):
    """Pieces of one field for one code, labelled both / a / b."""
    length = data.length(iid, field)
    coverage = data.span_coverage(code, iid, field, (a, b))
    out = []
    counts = {"both": 0, "a": 0, "b": 0}
    for left, right, state in _pieces(length, coverage):
        va, vb = state[a], state[b]
        if not (va or vb):
            continue
        tag = "both" if va and vb else "a" if va else "b"
        counts[tag] += right - left
        if out and out[-1]["state"] == tag and out[-1]["end"] == left:
            out[-1]["end"] = right
        else:
            out.append({"start": left, "end": right, "state": tag})
    return out, counts


def coding_comparison(config: dict, *, coder_a: str, coder_b: str,
                      schema: Optional[str] = None,
                      instance_id: Optional[str] = None) -> Dict[str, Any]:
    """Where two coders differ.

    Without ``instance_id``: every item both saved, with the characters each
    coded alone and the codes on which they differ, most different first.
    With it: that item's text per field and, per code, the ranges marked
    ``both``, ``a`` (coder A only) or ``b`` (coder B only), plus whole-item
    codes each applied.
    """
    data = _Data(config, [coder_a, coder_b], schema)
    both_saved = sorted(iid for iid, cs in data.coders_by_item.items()
                        if coder_a in cs and coder_b in cs)
    span_codes = sorted(c for c, k in data.kinds.items() if k == "span")
    item_codes = sorted(c for c, k in data.kinds.items() if k == "item")

    def whole_item(iid):
        out = []
        for code in item_codes:
            who = data.item_codes.get((code, iid), set())
            if who:
                out.append({"code": code, "a": coder_a in who, "b": coder_b in who})
        return out

    if instance_id is None:
        items = []
        for iid in both_saved:
            only_a = only_b = shared = 0
            differing = []
            for field in data.fields(iid):
                for code in span_codes:
                    _, counts = _states(data, code, iid, field, coder_a, coder_b)
                    only_a += counts["a"]
                    only_b += counts["b"]
                    shared += counts["both"]
                    if (counts["a"] or counts["b"]) and code not in differing:
                        differing.append(code)
            for entry in whole_item(iid):
                if entry["a"] != entry["b"] and entry["code"] not in differing:
                    differing.append(entry["code"])
            items.append({"instance_id": iid, "a_only": only_a, "b_only": only_b,
                          "both": shared, "codes_differing": differing})
        items.sort(key=lambda it: (-(it["a_only"] + it["b_only"]
                                     + 1000 * len([c for c in it["codes_differing"]
                                                   if c in item_codes])),
                                   it["instance_id"]))
        return {"coder_a": coder_a, "coder_b": coder_b, "items": items}

    if instance_id not in both_saved:
        return {"coder_a": coder_a, "coder_b": coder_b,
                "instance_id": instance_id, "error": "Both coders must have saved this item"}

    fields = []
    for field in data.fields(instance_id):
        text = data.texts.anchor(instance_id, field or None)
        if not text:
            continue
        codes = []
        for code in span_codes:
            ranges, counts = _states(data, code, instance_id, field, coder_a, coder_b)
            if ranges:
                codes.append({"code": code, "ranges": ranges, **counts})
        fields.append({"field": field, "text": text, "codes": codes})
    return {"coder_a": coder_a, "coder_b": coder_b, "instance_id": instance_id,
            "fields": fields, "item_codes": whole_item(instance_id)}
