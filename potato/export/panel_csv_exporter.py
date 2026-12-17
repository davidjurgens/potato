"""
Panel CSV Exporter (``panel_csv``)

One row per item, with every rater's answer side by side and the final label
beside them: the spreadsheet a study coding items with several models and
people (and adjudicating where they split) usually builds by hand.

``panel.csv`` columns:

    instance_id
    <rater>:<scheme>      one per rater and scheme, machine raters first, in
                          the same ``coder:scheme`` form a machine
                          annotator's predictions_file and
                          human_annotations_file read, so the file loads back
    final:<scheme>        the adjudicated label, or the label agreement settled
    source:<scheme>       adjudicated, unanimous(_machine/_mixed),
                          majority(_machine/_mixed) under
                          ``adjudication.consensus: majority``, or
                          unresolved. The item is settled as a whole, as the
                          server settles it (potato/consensus.py); a scheme
                          only one rater answered is left blank
    audit                 true when the item was decided as an audit of
                          agreement

Labels a multiselect answer ticks are joined with ``|``.
"""

from __future__ import annotations

import csv
import os
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .csv_safety import spreadsheet_safe

def _kind(origin: Any) -> str:
    kind = origin.get("kind") if isinstance(origin, dict) else None
    return "human" if kind in (None, "", "human") else "machine"


class PanelCsvExporter(BaseExporter):
    format_name = "panel_csv"
    description = ("One row per item with every rater's answer side by side, "
                   "the final label and where it came from")
    file_extensions = [".csv"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not context.annotations:
            return False, "No annotations to export"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.consensus import NOTHING, answer_key
        from .adjudication_exporter import _load_decisions

        schemes = [s for s in context.schemas
                   if isinstance(s, dict) and s.get("name")]
        by_name = {s["name"]: s for s in schemes}
        majority = ((context.config.get("adjudication") or {})
                    .get("consensus") == "majority")

        # {item: {rater: {scheme: answer key}}}, keyed as consensus.settle
        # takes them, so the server and this file settle items alike.
        votes: Dict[str, Dict[str, Dict[str, str]]] = {}
        kinds: Dict[str, str] = {}
        for record in context.annotations:
            rater, iid = str(record.get("user_id")), str(record.get("instance_id"))
            labels = record.get("labels") or {}
            nothing = set(record.get("_nothing_here") or ())
            for scheme in schemes:
                name = scheme["name"]
                key = answer_key(scheme, labels.get(name)) if name in labels else ""
                if not key and name in nothing:
                    key = NOTHING
                if key:
                    votes.setdefault(iid, {}).setdefault(rater, {})[name] = key
                    kinds[rater] = _kind(record.get("_origin"))

        decisions = {str(d.get("instance_id")): d for d in _load_decisions(context)}
        raters = sorted(kinds, key=lambda r: (kinds[r] != "machine", r))
        columns = ["instance_id"]
        for scheme in schemes:
            columns += [f"{r}:{scheme['name']}" for r in raters]
            columns += [f"final:{scheme['name']}", f"source:{scheme['name']}"]
        has_audit = any(d.get("audit") for d in decisions.values())
        if has_audit:
            columns.append("audit")

        item_ids = list(context.items) or sorted(votes)
        item_ids += [i for i in sorted(votes) if i not in context.items]
        rows: List[Dict[str, Any]] = []
        counts: Counter = Counter()
        for iid in item_ids:
            given = votes.get(iid, {})
            decision = decisions.get(iid)
            if not given and decision is None:
                continue
            row: Dict[str, Any] = {"instance_id": iid}
            for rater, answers in given.items():
                for name, key in answers.items():
                    row[f"{rater}:{name}"] = "" if key == NOTHING else key
            finals = self._finals(by_name, given, kinds, decision, majority)
            for scheme in schemes:
                final, source = finals.get(scheme["name"], ("", ""))
                row[f"final:{scheme['name']}"] = final
                row[f"source:{scheme['name']}"] = source
                if source:
                    counts[source] += 1
            if has_audit:
                row["audit"] = "true" if decision and decision.get("audit") else ""
            rows.append(row)

        os.makedirs(output_path, exist_ok=True)
        path = os.path.join(output_path, "panel.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: spreadsheet_safe(row.get(k, "")) for k in columns})
        return ExportResult(
            success=True, format_name=self.format_name, files_written=[path],
            stats={"n_items": len(rows), "n_raters": len(raters),
                   **{f"n_{k}": v for k, v in counts.items()}})

    @staticmethod
    def _finals(schemes: Dict[str, Dict[str, Any]],
                votes: Dict[str, Dict[str, str]], kinds: Dict[str, str],
                decision: Optional[dict], majority: bool
                ) -> Dict[str, Tuple[str, str]]:
        """``{scheme: (final label, source)}`` for one item.

        A decided item takes the decision. Otherwise the item is settled as a
        whole, by ``consensus.settle``, or not at all, as the server settles
        it: a scheme split on an item that is not settled is unresolved even
        where another scheme agreed.
        """
        from potato.consensus import NOTHING, answer_key, settle, source_name

        out: Dict[str, Tuple[str, str]] = {}
        if decision is not None:
            decided = decision.get("label_decisions") or {}
            for name, value in decided.items():
                if name in schemes:
                    out[name] = (answer_key(schemes[name], value), "adjudicated")
            for name in decision.get("nothing_here") or []:
                out[name] = ("", "adjudicated")
            return out
        answered = {n for a in votes.values() for n in a}
        settled, rule = settle(votes, schemes, "unanimous"), "unanimous"
        if settled is None and majority:
            settled, rule = settle(votes, schemes, "majority"), "majority"
        if settled is None:
            return {name: ("", "unresolved") for name in answered}
        labels, voters = settled
        source = source_name(rule, {kinds.get(u, "human") for u in voters})
        for name, key in labels.items():
            out[name] = ("" if key == NOTHING else key, source)
        return out
