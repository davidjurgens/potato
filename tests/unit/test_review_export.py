"""A person's review of a machine answer reaches every tabular export.

The MCP review form stores `instance_id_to_review` on the machine's user
state. CSV and TSV carried it in `_review_status` and `_review` columns, but
the JSONL exporter built its record field by field and left it out.
"""

import csv
import json
import os

import pytest

from potato.export.base import ExportContext
from potato.export.cli import load_annotations_from_output_dir
from potato.export.tabular_exporter import CSVExporter, JSONLExporter

SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "mixed"]}]
REVIEW = {"status": "corrected", "reviewed_at": "2026-11-30T00:00:00+00:00",
          "proposed": {"sentiment": "positive"}, "proposed_rationale": "upbeat"}


@pytest.fixture
def context(tmp_path):
    out = tmp_path / "annotation_output"
    for user, review in (("bot", {"i1": REVIEW}), ("alice", {})):
        (out / user).mkdir(parents=True)
        (out / user / "user_state.json").write_text(json.dumps({
            "user_id": user,
            "instance_id_to_label_to_value": {
                "i1": [[{"schema": "sentiment", "name": "mixed"}, "mixed"]]},
            "instance_id_to_span_to_value": {},
            "instance_id_to_review": review,
        }))
    config = {"annotation_schemes": SCHEMES, "output_annotation_dir": str(out),
              "item_properties": {"id_key": "id", "text_key": "text"}}
    anns = load_annotations_from_output_dir(str(out), SCHEMES, config)
    return ExportContext(config=config, annotations=anns, items={},
                         schemas=SCHEMES, output_dir=str(out)), tmp_path


def test_jsonl_carries_the_review(context):
    ctx, tmp = context
    assert JSONLExporter().export(ctx, str(tmp / "jsonl")).success
    with open(tmp / "jsonl" / "annotations.jsonl") as f:
        records = {r["user_id"]: r for r in map(json.loads, f)}
    assert records["bot"]["review"] == REVIEW
    assert "review" not in records["alice"]


def test_csv_carries_the_review(context):
    ctx, tmp = context
    assert CSVExporter().export(ctx, str(tmp / "csv")).success
    path = next(p for p in (tmp / "csv").iterdir() if p.suffix == ".csv")
    with open(path) as f:
        rows = {r["user_id"]: r for r in csv.DictReader(f)}
    assert rows["bot"]["_review_status"] == "corrected"
    assert json.loads(rows["bot"]["_review"]) == REVIEW
    assert not rows["alice"].get("_review_status")
