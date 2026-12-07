"""
Quotation Report Exporter

Exports one row per coded text span ("quotation") with full provenance, suitable
for qualitative-research deliverables and audit trails.

Output columns:
    schema           annotation_scheme name
    code             label applied to the span
    text             quoted span text
    start            character offset (inclusive)
    end              character offset (exclusive). Potato's own convention;
                     the REFI-QDA `endPosition` in a .qdpx names the LAST
                     character, so it is one lower for the same span.
    field            display field key (for multi-field instances)
    instance_id      source item id
    source_doc       text_key value or item id, for cross-reference
    coder            user id

Option:
    include_memos=true   Also append one row per memo (schema="(memo)",
                         code=<visibility>, text=<memo body>, offsets from
                         the memo anchor when span-anchored). Useful for
                         audit trails and qualitative deliverables.
"""

import csv
import logging
import os
from typing import Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .csv_safety import spreadsheet_safe

logger = logging.getLogger(__name__)


class QuotationReportExporter(BaseExporter):
    format_name = "quotation_report"
    description = "Per-span CSV report with code, text, offsets, source, and coder"
    file_extensions = [".csv"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        has_span_schema = any(
            s.get("annotation_type") == "span" for s in context.schemas
        )
        if not has_span_schema:
            return False, "No span annotation schema found in config"
        return True, ""

    @staticmethod
    def _truthy(v) -> bool:
        return str(v).strip().lower() in ("1", "true", "yes", "on")

    def _memo_rows(self, context: ExportContext, default_text_key: str) -> list:
        """One row per memo. Reads the universal project.sqlite via the
        memos store. No-op (returns []) when the DB or memos package is
        absent — never breaks the core span export."""
        task_dir = context.config.get("task_dir", ".")
        db_path = os.path.join(task_dir, "project.sqlite")
        if not os.path.exists(db_path):
            return []
        try:
            from potato.memos import store as memo_store
        except Exception:
            return []
        project = context.config.get("annotation_task_name") or "default"
        out = []
        for instance_id, item in (context.items or {}).items():
            try:
                memos = memo_store.list_for_instance(task_dir, project, instance_id)
            except Exception as e:
                logger.warning(f"Skipping memos for {instance_id}: {e}")
                continue
            source_doc = (item or {}).get(default_text_key, "") or instance_id
            # A reply follows its thread's visibility, including a later
            # change to it, so it is reported with the root's.
            roots = {m["id"]: m for m in memos if not m.get("parent_id")}
            for m in memos:
                anchor = m.get("anchor") or {}
                root = roots.get(m.get("parent_id")) if m.get("parent_id") else m
                if m.get("parent_id"):
                    schema = "(memo reply)"
                elif m.get("status"):
                    schema = f"(issue: {m['status']})"
                else:
                    schema = "(memo)"
                out.append({
                    "schema": schema,
                    "code": (root or m).get("visibility", ""),
                    "text": m.get("body", ""),
                    "start": anchor.get("start", ""),
                    "end": anchor.get("end", ""),
                    "field": anchor.get("field", ""),
                    "instance_id": instance_id,
                    "source_doc": (source_doc[:200]
                                   if isinstance(source_doc, str) else source_doc),
                    "coder": m.get("created_by", ""),
                })
        logger.info(f"Quotation report including {len(out)} memo rows")
        return out

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        options = options or {}
        os.makedirs(output_path, exist_ok=True)
        out_file = os.path.join(output_path, "quotations.csv")

        item_props = context.config.get("item_properties", {})
        default_text_key = item_props.get("text_key", "text")

        rows = []
        for ann in context.annotations:
            instance_id = ann.get("instance_id", "")
            coder = ann.get("user_id", "")
            item = context.items.get(instance_id, {}) or {}
            source_doc = item.get(default_text_key, "") or instance_id

            spans = ann.get("spans", {}) or {}
            for schema_name, span_list in spans.items():
                for span in span_list or []:
                    # A stored span is
                    # {schema, name, title, start, end, target_field}: the
                    # code is under `name`, and there is no `text` -- the
                    # words are sliced out of the item by offset. Reading
                    # `label`/`annotation` gave every row an empty code and an
                    # empty quotation, which in a *quotation report* is both
                    # columns anyone opens it for. The qdpx exporter, on the
                    # same spans, wrote both.
                    label = (
                        span.get("name")
                        or span.get("label")
                        or span.get("annotation")
                        or span.get("category")
                        or ""
                    )
                    text = span.get("text") or context.covered_text(instance_id, span)
                    start = span.get("start") if span.get("start") is not None else span.get("start_offset", "")
                    end = span.get("end") if span.get("end") is not None else span.get("end_offset", "")
                    field = span.get("field") or span.get("target_field") or ""
                    rows.append({
                        "schema": schema_name,
                        "code": label,
                        "text": text,
                        "start": start,
                        "end": end,
                        "field": field,
                        "instance_id": instance_id,
                        "source_doc": (source_doc[:200] if isinstance(source_doc, str) else source_doc),
                        "coder": coder,
                    })

        if self._truthy(options.get("include_memos")):
            rows.extend(self._memo_rows(context, default_text_key))

        fieldnames = [
            "schema", "code", "text", "start", "end", "field",
            "instance_id", "source_doc", "coder",
        ]
        with open(out_file, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: spreadsheet_safe(v) for k, v in r.items()})

        logger.info(f"Quotation report exported to {out_file}: {len(rows)} quotations")
        return ExportResult(
            success=True,
            format_name=self.format_name,
            files_written=[out_file],
            stats={"quotations_exported": len(rows)},
        )
