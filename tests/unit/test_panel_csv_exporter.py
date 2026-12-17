"""panel_csv: one row per item, every rater side by side, and the final label."""

import csv
import json
import os

import pytest

from potato.export.base import ExportContext
from potato.export.panel_csv_exporter import PanelCsvExporter
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SCHEMES = [{"annotation_type": "radio", "name": "stance",
            "labels": ["favor", "against", "none"]}]
MACHINE = {"kind": "llm", "id": "x"}


@pytest.fixture
def out():
    path = create_test_directory("panel_csv_exporter")
    yield path
    cleanup_test_directory(path)


def _record(user, item, label, machine=True):
    return {"user_id": user, "instance_id": item,
            "labels": {"stance": {label: label}},
            "_origin": dict(MACHINE, id=user) if machine else {"kind": "human"}}


def _export(out, records, decisions=(), consensus=None):
    os.makedirs(os.path.join(out, "adjudication"), exist_ok=True)
    with open(os.path.join(out, "adjudication", "decisions.json"), "w") as f:
        json.dump({"decisions": list(decisions)}, f)
    config = {"adjudication": {"consensus": consensus} if consensus else {}}
    context = ExportContext(config=config, annotations=records,
                            items={"p1": {}, "p2": {}, "p3": {}},
                            schemas=SCHEMES, output_dir=out)
    result = PanelCsvExporter().export(context, os.path.join(out, "export"))
    assert result.success
    with open(os.path.join(out, "export", "panel.csv")) as f:
        return {row["instance_id"]: row for row in csv.DictReader(f)}


def test_raters_sit_side_by_side_with_machines_first(out):
    rows = _export(out, [_record("gpt", "p1", "favor"),
                         _record("coder", "p1", "favor", machine=False)])
    header = list(rows["p1"])
    assert header[:3] == ["instance_id", "gpt:stance", "coder:stance"]
    assert rows["p1"]["final:stance"] == "favor"
    assert rows["p1"]["source:stance"] == "unanimous_mixed"


def test_a_decision_is_the_final_label(out):
    rows = _export(out, [_record("a", "p2", "favor"), _record("b", "p2", "against")],
                   decisions=[{"instance_id": "p2", "label_decisions": {"stance": "none"},
                               "audit": True}])
    assert rows["p2"]["final:stance"] == "none"
    assert rows["p2"]["source:stance"] == "adjudicated"
    assert rows["p2"]["audit"] == "true"


def test_majority_settles_only_when_configured(out):
    records = [_record("a", "p3", "favor"), _record("b", "p3", "favor"),
               _record("c", "p3", "against")]
    assert _export(out, records)["p3"]["source:stance"] == "unresolved"
    rows = _export(out, records, consensus="majority")
    assert rows["p3"]["final:stance"] == "favor"
    assert rows["p3"]["source:stance"] == "majority_machine"


def test_the_headers_load_back_as_a_panel_file(out):
    from potato.server_utils.prediction_files import read_prediction_records
    _export(out, [_record("gpt", "p1", "favor")])
    rows = read_prediction_records(os.path.join(out, "export", "panel.csv"))
    assert {(r["annotator"], r["schema"], r["label"]) for r in rows
            if r["annotator"] == "gpt"} == {("gpt", "stance", "favor")}


def test_a_split_on_one_question_leaves_the_item_unresolved(out):
    # The server settles an item whole: a radio 2-1 next to a split text
    # answer is queued, so the export must not call the radio settled.
    schemes = SCHEMES + [{"annotation_type": "text", "name": "note"}]

    def rec(user, label, note):
        return {"user_id": user, "instance_id": "p1", "_origin": dict(MACHINE, id=user),
                "labels": {"stance": {label: label}, "note": {"text_box": note}}}

    os.makedirs(os.path.join(out, "adjudication"), exist_ok=True)
    with open(os.path.join(out, "adjudication", "decisions.json"), "w") as f:
        json.dump({"decisions": []}, f)
    context = ExportContext(config={"adjudication": {"consensus": "majority"}},
                            annotations=[rec("a", "favor", "x"), rec("b", "favor", "y"),
                                         rec("c", "none", "x")],
                            items={"p1": {}}, schemas=schemes, output_dir=out)
    PanelCsvExporter().export(context, os.path.join(out, "export"))
    with open(os.path.join(out, "export", "panel.csv")) as f:
        row = next(csv.DictReader(f))
    assert row["source:stance"] == row["source:note"] == "unresolved"
    assert row["final:stance"] == ""
