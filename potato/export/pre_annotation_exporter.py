"""
Pre-annotation Exporter (``pre_annotation``)

Turns one study's answers into the ``pre_annotation.predictions_file`` of the
next, so a second stage opens each item with the first stage's answer already
filled in and reviews it::

    potato export --config stage1/config.yaml --format pre_annotation \\
        --output stage2/data/

writes ``predictions.json`` as ``{item_id: {schema: value}}`` and a
``README.txt`` with the stage-2 config block and what was left out.

The value written for each scheme is the shape the annotation page seeds the
form from (``render_page_with_annotations`` and
``_span_annotations_from_pre_annotations`` in ``flask_server.py``), not the
``user_state.json`` shape:

    radio, likert        the option name                       "positive"
    multiselect          the option names, in declared order   ["news", "sports"]
    slider, number       the number                            7
    text (one box)       the text                              "Fine as is."
    span                 the spans                             [{"start": 0, "end": 5,
                                                                 "name": "ORG"}]

A span carries ``attributes`` (a claim's stance) when the annotators who
marked it agree on them, by the same rule as ``source`` below; an attribute
they do not agree on is left off the span, and the span is still written.

Any other scheme is left out with a warning naming it.

Options (``--option key=value``):

    source     majority (default): the answer most annotators gave; for a
               slider or number, the median; for a multiselect, the options
               more than half of them ticked; for spans, the spans more than
               half of them marked.
               consensus: only answers given by at least
               ``agreement_threshold`` of the annotators, on items with at
               least ``min_classifiers`` of them (the ``consensus_aggregation``
               block, or the two options of those names).
               annotator:<user id>: that annotator's answers as they are.
    ties       skip (default) leaves out a tied answer. first takes the first
               of the tied answers in the scheme's label order (the lower
               middle value for a numeric median; for a multiselect option or
               a span, half the annotators counts as enough).
    schemas    comma-separated scheme names to export (default: every scheme
               this format can write). ``schemes`` is accepted too.

Every answer that is not written is counted, by scheme and reason, in the
result's warnings and in README.txt.
"""

from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult

#: annotation_type -> kind of value written. ``text`` is only supported
#: without ``labels`` (one box): the page seeds nothing into a multi-box text
#: scheme.
SUPPORTED_TYPES = {
    "radio": "single",
    "likert": "single",
    "multiselect": "multi",
    "slider": "numeric",
    "number": "numeric",
    "text": "text",
    "span": "span",
}

SOURCES = ("majority", "consensus")
TIES = ("skip", "first")
OPTION_NAMES = {"source", "ties", "schemas", "schemes", "agreement_threshold",
                "threshold", "min_classifiers"}

README_NAME = "README.txt"
PREDICTIONS_NAME = "predictions.json"


class _OptionError(ValueError):
    pass


def _number_out(value: float):
    """7.0 -> 7, so the page seeds "7" and not "7.0"."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _label_order(scheme: Mapping[str, Any]) -> List[str]:
    from potato.aggregation.questions import answer_order
    return answer_order(scheme)


def _span_key(span: Mapping[str, Any]) -> Optional[tuple]:
    try:
        start, end = int(span["start"]), int(span["end"])
    except (KeyError, TypeError, ValueError):
        return None
    name = span.get("name") or span.get("label")
    if not name:
        return None
    parts = span.get("additional_parts") or []
    parts_key = tuple(
        (int(p.get("start")), int(p.get("end")))
        for p in parts if isinstance(p, Mapping)
        and p.get("start") is not None and p.get("end") is not None)
    return (start, end, str(name), span.get("target_field") or None, parts_key)


def _span_out(key: tuple) -> Dict[str, Any]:
    start, end, name, target_field, parts = key
    out: Dict[str, Any] = {"start": start, "end": end, "name": name}
    if target_field:
        out["target_field"] = target_field
    if parts:
        out["additional_parts"] = [{"start": s, "end": e} for s, e in parts]
    return out


def _read(scheme: Mapping[str, Any], record: Mapping[str, Any]):
    """One annotator's answer to one scheme on one item, or None.

    single: the option name; multi: a frozenset of names; numeric: a float;
    text: the stripped text; span: a frozenset of span keys (empty when the
    annotator saved the item without marking any).
    """
    kind = SUPPORTED_TYPES[scheme["annotation_type"]]
    name = scheme["name"]
    if kind == "span":
        spans = (record.get("spans") or {}).get(name) or []
        keys = {_span_key(s) for s in spans if isinstance(s, Mapping)}
        keys.discard(None)
        return frozenset(keys)
    labels = (record.get("labels") or {}).get(name)
    if kind == "text":
        if not isinstance(labels, Mapping):
            return None
        value = labels.get("text_box")
        if not isinstance(value, str) or not value.strip():
            return None
        return value.strip()
    from potato.aggregation.questions import read_answer
    answer = read_answer(scheme, labels, record.get("_changes"))
    if kind == "multi" and answer is not None and not answer:
        return None
    return answer


class _Skips:
    """Answers not written, counted by scheme and reason."""

    def __init__(self):
        self.counts: Dict[Tuple[str, str], int] = Counter()

    def add(self, scheme: str, reason: str) -> None:
        self.counts[(scheme, reason)] += 1

    def total(self) -> int:
        return sum(self.counts.values())

    def lines(self) -> List[str]:
        return [f"{scheme}: {n} item(s) left out ({reason})"
                for (scheme, reason), n in sorted(self.counts.items())]


def _single(answers: List[Any], order: List[str], source: str, ties: str,
            threshold: float, min_n: int) -> Tuple[Any, str]:
    """(value, "") or (None, reason) for radio, likert and text."""
    n = len(answers)
    counts = Counter(answers)
    top = max(counts.values())
    leaders = [a for a, c in counts.items() if c == top]
    # Declared label order first, then the rest as given (text has no order).
    rank = {a: i for i, a in enumerate(order)}
    first_seen = {}
    for i, a in enumerate(answers):
        first_seen.setdefault(a, i)
    leaders.sort(key=lambda a: (rank.get(a, len(rank)), first_seen[a]))
    if source == "consensus":
        if n < min_n:
            return None, f"fewer than min_classifiers ({min_n}) annotators"
        if len(leaders) > 1:
            return None, "tie"
        if top / n < threshold - 1e-9:
            return None, f"below agreement_threshold ({threshold:g})"
        return leaders[0], ""
    if len(leaders) > 1 and ties == "skip":
        return None, "tie"
    return leaders[0], ""


def _numeric(answers: List[float], source: str, ties: str, threshold: float,
             min_n: int) -> Tuple[Any, str]:
    if source == "consensus":
        value, reason = _single(answers, [], source, ties, threshold, min_n)
        return (None, reason) if value is None else (_number_out(value), "")
    values = sorted(answers)
    n = len(values)
    mid = n // 2
    if n % 2:
        return _number_out(values[mid]), ""
    low, high = values[mid - 1], values[mid]
    if low == high:
        return _number_out(low), ""
    # The mean of the two middle values is an answer nobody gave, and on a
    # stepped slider possibly one nobody could give.
    if ties == "skip":
        return None, "tie (no single median)"
    return _number_out(low), ""


def _share_rule(count: int, n: int, source: str, ties: str,
                threshold: float) -> bool:
    """Whether an option ticked (or a span marked) by ``count`` of ``n``
    annotators is kept."""
    if source == "consensus":
        return count / n >= threshold - 1e-9
    if 2 * count > n:
        return True
    return ties == "first" and 2 * count == n


def _undecided_share(count: int, n: int, source: str, ties: str,
                     threshold: float) -> bool:
    """An option or span the rule can neither keep nor drop: exactly half
    under majority with ties=skip, or between 1-T and T under consensus."""
    if source == "consensus":
        share = count / n
        return not (share >= threshold - 1e-9 or 1 - share >= threshold - 1e-9)
    return ties == "skip" and 2 * count == n


def _multi_or_span(answers: List[frozenset], order: List[str], source: str,
                   ties: str, threshold: float, min_n: int,
                   kind: str) -> Tuple[Any, str]:
    n = len(answers)
    if source == "consensus" and n < min_n:
        return None, f"fewer than min_classifiers ({min_n}) annotators"
    counts: Counter = Counter()
    for answer in answers:
        counts.update(answer)
    if any(_undecided_share(c, n, source, ties, threshold) for c in counts.values()):
        if source == "consensus":
            return None, f"no agreement_threshold ({threshold:g}) agreement on every " + (
                "option" if kind == "multi" else "span")
        return None, "tie (" + ("an option" if kind == "multi" else "a span") + \
            " marked by exactly half)"
    kept = [a for a, c in counts.items() if _share_rule(c, n, source, ties, threshold)]
    if not kept:
        return None, ("no option ticked by enough annotators" if kind == "multi"
                      else "no span marked by enough annotators")
    if kind == "multi":
        rank = {a: i for i, a in enumerate(order)}
        return sorted(kept, key=lambda a: (rank.get(a, len(rank)), a)), ""
    return [_span_out(k) for k in sorted(kept, key=lambda k: (k[3] or "", k[0], k[1], k[2]))], ""


def _span_attributes(records: List[Mapping[str, Any]], name: str, key: tuple,
                     source: str, ties: str, threshold: float) -> Dict[str, Any]:
    """The attribute values written on one exported span.

    Read from the annotators who marked that span, with the export's rule:
    for each attribute, the value more than half of them gave (majority; with
    ``ties=first``, half is enough and the first of them wins), or at least
    ``agreement_threshold`` of them (consensus). One annotator's span keeps
    that annotator's values.
    """
    given: List[Dict[str, Any]] = []
    for record in records:
        for span in (record.get("spans") or {}).get(name) or []:
            if isinstance(span, Mapping) and _span_key(span) == key:
                attrs = span.get("attributes")
                given.append(dict(attrs) if isinstance(attrs, Mapping) else {})
                break
    if not given:
        return {}
    if source == "annotator":
        return given[0]
    n = len(given)
    out: Dict[str, Any] = {}
    for attr in sorted({a for g in given for a in g}):
        counts: Counter = Counter()
        first: Dict[str, Any] = {}
        for g in given:
            if attr in g:
                token = json.dumps(g[attr], sort_keys=True, default=str)
                counts[token] += 1
                first.setdefault(token, g[attr])
        top = max(counts.values())
        leaders = [t for t, c in counts.items() if c == top]
        if source == "consensus":
            if len(leaders) == 1 and top / n >= threshold - 1e-9:
                out[attr] = first[leaders[0]]
        elif 2 * top > n or (ties == "first" and 2 * top == n):
            out[attr] = first[leaders[0]]
    return out


def _with_span_attributes(spans: List[Dict[str, Any]], records: List[Mapping[str, Any]],
                          name: str, source: str, ties: str,
                          threshold: float) -> List[Dict[str, Any]]:
    for span in spans:
        attrs = _span_attributes(records, name, _span_key(span), source, ties, threshold)
        if attrs:
            span["attributes"] = attrs
    return spans


def _value_for_annotator(kind: str, answer: Any, order: List[str]):
    if kind == "multi":
        rank = {a: i for i, a in enumerate(order)}
        return sorted(answer, key=lambda a: (rank.get(a, len(rank)), a))
    if kind == "numeric":
        return _number_out(answer)
    if kind == "span":
        return [_span_out(k) for k in sorted(answer, key=lambda k: (k[3] or "", k[0], k[1], k[2]))]
    return answer


class PreAnnotationExporter(BaseExporter):
    format_name = "pre_annotation"
    description = ("One study's answers as the next study's "
                   "pre_annotation.predictions_file (consensus, majority or one "
                   "annotator), for a review stage")
    file_extensions = [".json"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not any(isinstance(s, Mapping) and s.get("annotation_type") in SUPPORTED_TYPES
                   for s in context.schemas or []):
            return False, ("No scheme this format can write: it writes radio, likert, "
                           "multiselect, slider, number, text (one box) and span "
                           "answers")
        if not context.annotations:
            return False, "No annotations to export"
        return True, ""

    # ------------------------------------------------------------------ options

    def _parse(self, context: ExportContext, options: Optional[dict]):
        options = dict(options or {})
        unknown = sorted(k for k in options if k not in OPTION_NAMES)
        if unknown:
            raise _OptionError(
                f"unknown pre_annotation option(s) {', '.join(unknown)}; known options "
                f"are {', '.join(sorted(OPTION_NAMES))}")
        source = str(options.get("source") or "majority").strip()
        annotator = None
        if source.startswith("annotator:"):
            annotator = source[len("annotator:"):].strip()
            if not annotator:
                raise _OptionError("source=annotator: needs a user id, e.g. "
                                   "source=annotator:alice")
            source = "annotator"
        elif source not in SOURCES:
            raise _OptionError(
                f"source must be majority, consensus or annotator:<user id>, "
                f"not {source!r}")
        ties = str(options.get("ties") or "skip").strip()
        if ties not in TIES:
            raise _OptionError(f"ties must be skip or first, not {ties!r}")

        threshold, min_n = 0.0, 1
        consensus_opts = {k: options[k] for k in ("agreement_threshold", "threshold",
                                                  "min_classifiers") if k in options}
        if consensus_opts and source != "consensus":
            raise _OptionError(
                f"{', '.join(sorted(consensus_opts))} only applies with source=consensus")
        if source == "consensus":
            from potato.aggregation.config import (ConsensusConfigError,
                                                   parse_consensus_config)
            try:
                settings = parse_consensus_config(context.config, consensus_opts)
            except ConsensusConfigError as exc:
                raise _OptionError(str(exc)) from None
            threshold, min_n = settings.agreement_threshold, settings.min_classifiers

        names = options.get("schemas") or options.get("schemes")
        wanted = None
        if names:
            wanted = [n.strip() for n in str(names).split(",") if n.strip()]
        return source, annotator, ties, threshold, min_n, wanted

    # ------------------------------------------------------------------ export

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        try:
            source, annotator, ties, threshold, min_n, wanted = self._parse(context, options)
        except _OptionError as exc:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=[str(exc)])

        declared = [s for s in context.schemas or [] if isinstance(s, Mapping)]
        by_name = {s.get("name"): s for s in declared}
        warnings: List[str] = []

        if wanted is not None:
            missing = [n for n in wanted if n not in by_name]
            if missing:
                return ExportResult(
                    success=False, format_name=self.format_name,
                    errors=["schemas names scheme(s) the project does not declare: "
                            + ", ".join(missing)])
            chosen = [by_name[n] for n in wanted]
        else:
            chosen = declared

        schemes, unsupported = [], []
        for scheme in chosen:
            atype = scheme.get("annotation_type")
            if atype not in SUPPORTED_TYPES:
                unsupported.append(f"{scheme.get('name')} ({atype})")
            elif atype == "text" and scheme.get("labels"):
                unsupported.append(f"{scheme.get('name')} (text with several boxes)")
            else:
                schemes.append(scheme)
        if unsupported:
            message = ("left out, a type this format cannot write as a pre-annotation: "
                       + ", ".join(unsupported))
            if wanted is not None:
                return ExportResult(success=False, format_name=self.format_name,
                                    errors=["schemas names scheme(s) " + message])
            warnings.append("Scheme(s) " + message)
        if not schemes:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=[self.can_export(context)[1] or
                                        "No scheme this format can write"],
                                warnings=warnings)
        if not context.annotations:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["No annotations to export"])

        records = context.annotations
        if source == "annotator":
            users = sorted({str(r.get("user_id")) for r in records})
            records = [r for r in records if str(r.get("user_id")) == annotator]
            if not records:
                return ExportResult(
                    success=False, format_name=self.format_name,
                    errors=[f"No annotations by {annotator!r}; annotators in this "
                            f"project: {', '.join(users)}"])

        by_item: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
        for record in records:
            by_item[str(record.get("instance_id"))].append(record)

        predictions: Dict[str, Dict[str, Any]] = {}
        skips = _Skips()
        written = Counter()
        for scheme in schemes:
            name = scheme["name"]
            kind = SUPPORTED_TYPES[scheme["annotation_type"]]
            order = _label_order(scheme)
            for item_id in sorted(by_item):
                answers = []
                for record in by_item[item_id]:
                    answer = _read(scheme, record)
                    if answer is not None:
                        answers.append(answer)
                if kind == "span" and not any(answers):
                    # Nobody marked a span: nothing to seed, and not a skip.
                    continue
                if not answers:
                    continue
                if source == "annotator":
                    value, reason = _value_for_annotator(kind, answers[0], order), ""
                elif kind in ("single", "text"):
                    value, reason = _single(answers, order, source, ties, threshold, min_n)
                elif kind == "numeric":
                    value, reason = _numeric(answers, source, ties, threshold, min_n)
                else:
                    value, reason = _multi_or_span(answers, order, source, ties,
                                                   threshold, min_n, kind)
                if reason:
                    skips.add(name, reason)
                    continue
                if kind == "span":
                    value = _with_span_attributes(value, by_item[item_id], name,
                                                  source, ties, threshold)
                predictions.setdefault(item_id, {})[name] = value
                written[name] += 1

        os.makedirs(output_path, exist_ok=True)
        pred_path = os.path.join(output_path, PREDICTIONS_NAME)
        with open(pred_path, "w", encoding="utf-8") as handle:
            json.dump(predictions, handle, indent=2, ensure_ascii=False, sort_keys=True)

        skip_lines = skips.lines()
        warnings.extend(skip_lines)
        source_label = f"annotator:{annotator}" if source == "annotator" else source
        readme_path = os.path.join(output_path, README_NAME)
        with open(readme_path, "w", encoding="utf-8") as handle:
            handle.write(_readme(source_label, ties, threshold, min_n, schemes,
                                 written, len(predictions), warnings))

        stats = {
            "source": source_label,
            "items": len(predictions),
            "answers_written": sum(written.values()),
            "answers_left_out": skips.total(),
            "stage_2_config": ("pre_annotation: {enabled: true, predictions_file: "
                               "<path to predictions.json, relative to task_dir>}"),
        }
        for scheme in schemes:
            stats[f"written.{scheme['name']}"] = written.get(scheme["name"], 0)
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=[pred_path, readme_path],
                            warnings=warnings, stats=stats)


def _readme(source: str, ties: str, threshold: float, min_n: int,
            schemes: List[Mapping[str, Any]], written: Mapping[str, int],
            n_items: int, notes: List[str]) -> str:
    rule = {"majority": "the answer most annotators gave (median for numbers)",
            "consensus": (f"answers given by at least {threshold:g} of the annotators, "
                          f"on items with at least {min_n}")}.get(
        source, f"the answers of {source.split(':', 1)[-1]}")
    lines = [
        "predictions.json holds one study's answers as pre-annotations for the next.",
        "",
        f"Source: {source} ({rule}); ties: {ties}.",
        f"Items: {n_items}.",
        "Answers written per scheme:",
    ]
    lines += [f"  {s['name']} ({s['annotation_type']}): {written.get(s['name'], 0)}"
              for s in schemes]
    lines += [
        "",
        "To show these answers in the next stage, copy predictions.json into that",
        "project and add to its config (the path is relative to its task_dir):",
        "",
        "  pre_annotation:",
        "    enabled: true",
        "    predictions_file: data/predictions.json",
        "    allow_modification: true",
        "",
        "The schemes there need the same names and labels as here.",
    ]
    if notes:
        lines += ["", "Left out:"] + [f"  {n}" for n in notes]
    return "\n".join(lines) + "\n"
