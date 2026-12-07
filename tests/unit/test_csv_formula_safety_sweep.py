"""CSV writers keep annotator text from running as a spreadsheet formula.

Each test drives a real exporter or writer with a record whose text cells
start with ``=``, ``@`` or ``+`` and reads the file back: those cells must come
out with a leading apostrophe (see ``potato/export/csv_safety.py``), while a
number such as ``-5`` stays a number.

The last test covers a format left unescaped on purpose: BIDS ``events.tsv``
is read back by ``parse_bids_events``, so an escaped label would not
survive the round trip.
"""

import csv
import json
import os

from potato.export.base import ExportContext
from tests.helpers.test_utils import create_test_directory

FORMULA = '=HYPERLINK("http://x")'
AT_ID = "@SUM(1)"


def _rows(path, delimiter=","):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def _context(schemas, annotations=None, items=None, config=None, output_dir=""):
    return ExportContext(config=config or {"item_properties": {"text_key": "text"}},
                         annotations=annotations or [], items=items or {},
                         schemas=schemas, output_dir=output_dir)


def test_quotation_report_escapes_span_text_code_and_coder():
    from potato.export.quotation_report_exporter import QuotationReportExporter
    out = create_test_directory("csv_safety_quotation")
    schemas = [{"name": "themes", "annotation_type": "span", "labels": [FORMULA]}]
    annotations = [{"instance_id": AT_ID, "user_id": "+cmd", "spans": {"themes": [
        {"label": FORMULA, "text": FORMULA, "start": 0, "end": 5}]}}]
    result = QuotationReportExporter().export(_context(schemas, annotations), out)
    assert result.success
    row = _rows(result.files_written[0])[0]
    assert row["text"] == "'" + FORMULA
    assert row["code"] == "'" + FORMULA
    assert row["instance_id"] == "'" + AT_ID
    assert row["coder"] == "'+cmd"
    assert row["start"] == "0"


def test_codebook_escapes_a_code_and_keeps_counts_numeric():
    from potato.export.codebook_exporter import CodebookExporter
    out = create_test_directory("csv_safety_codebook")
    schemas = [{"name": "s", "annotation_type": "radio", "labels": [FORMULA, "ok"]}]
    annotations = [{"instance_id": "i1", "labels": {"s": {FORMULA: 1}}}]
    result = CodebookExporter().export(_context(schemas, annotations), out)
    assert result.success
    rows = {r["code"]: r for r in _rows(result.files_written[0])}
    assert "'" + FORMULA in rows and FORMULA not in rows
    assert rows["'" + FORMULA]["n_uses"] == "1"
    assert rows["ok"]["code"] == "ok"


def test_interval_export_escapes_ids_and_labels_not_times():
    from potato.export.signal_exporter import IntervalLabelExporter
    out = create_test_directory("csv_safety_intervals")
    schemes = [{"annotation_type": "interval_label", "name": "stage", "description": "d",
                "signal_field": "sig", "labels": [FORMULA, "N1"]}]
    answer = {"intervals": [{"start": 0, "end": 30, "label": FORMULA, "channel": None}],
              "events": []}
    anns = [{"user_id": AT_ID, "instance_id": FORMULA,
             "labels": {"stage": {"stage": json.dumps(answer)}}}]
    result = IntervalLabelExporter().export(
        ExportContext(config={}, annotations=anns, items={}, schemas=schemes, output_dir=""), out)
    assert result.success, result.errors
    row = _rows(os.path.join(out, "intervals.csv"))[0]
    assert row["user_id"] == "'" + AT_ID
    assert row["instance_id"] == "'" + FORMULA
    assert row["label"] == "'" + FORMULA
    assert row["start"] == "0.0" and row["end"] == "30.0"


def test_lextale_escapes_a_username():
    from potato.export.lextale_exporter import LexTALEExporter
    scheme = {"annotation_type": "radio", "name": "lex", "description": "Is this a word?",
              "labels": ["yes", "no"],
              "lextale": {"answer_field": "is_word", "word": "yes", "nonword": "no"}}
    items = {"w1": {"id": "w1", "text": "platery", "is_word": "no"},
             "w2": {"id": "w2", "text": "denial", "is_word": "yes"}}
    anns = [{"user_id": AT_ID, "instance_id": "w1", "labels": {"lex": {"no": "no"}}},
            {"user_id": AT_ID, "instance_id": "w2", "labels": {"lex": {"yes": "yes"}}}]
    out = create_test_directory("csv_safety_lextale")
    result = LexTALEExporter().export(
        ExportContext(config={"annotation_schemes": [scheme]}, annotations=anns, items=items,
                      schemas=[scheme], output_dir=out), out)
    assert result.success
    row = _rows(os.path.join(out, "lextale.csv"))[0]
    assert row["user_id"] == "'" + AT_ID
    assert row["lextale_score"] == "100.0"


def test_bws_scores_escape_item_text_and_keep_a_negative_score():
    from potato.bws_scoring import write_scores
    out = create_test_directory("csv_safety_bws")
    path = os.path.join(out, "bws_scores.tsv")
    write_scores({AT_ID: {"score": -5, "best_count": 0, "worst_count": 5,
                          "appearances": 5, "text": FORMULA}}, path)
    row = _rows(path, delimiter="\t")[0]
    assert row["item_id"] == "'" + AT_ID
    assert row["text"] == "'" + FORMULA
    assert row["score"] == "-5.000000"


def test_paper_table_csv_escapes_text_and_keeps_numbers():
    from potato.paper.latex import _write_csv
    out = create_test_directory("csv_safety_paper")
    path = os.path.join(out, "annotators.csv")
    _write_csv(path, ["annotator", "items", "delta"], [[FORMULA, -5, "-5"]])
    row = _rows(path)[0]
    assert row == {"annotator": "'" + FORMULA, "items": "-5", "delta": "-5"}


def test_adjudicated_csv_escapes_the_final_value_and_ids():
    from potato.export.adjudication_exporter import AdjudicationExporter
    project = create_test_directory("csv_safety_adjudication")
    os.makedirs(os.path.join(project, "adjudication"), exist_ok=True)
    with open(os.path.join(project, "adjudication", "decisions.json"), "w") as f:
        json.dump({"decisions": [{
            "instance_id": AT_ID, "adjudicator_id": "-adj", "timestamp": "T",
            "label_decisions": {"decision": FORMULA}, "span_decisions": [],
            "source": {"decision": "adjudicator"}, "confidence": -5,
        }]}, f)
    ctx = ExportContext(config={"output_annotation_dir": project,
                                "adjudication": {"enabled": True}},
                        annotations=[], items={}, schemas=[{"name": "decision"}],
                        output_dir=project)
    out = os.path.join(project, "out")
    result = AdjudicationExporter().export(ctx, out)
    assert result.success, result.errors
    row = _rows(os.path.join(out, "adjudicated.csv"))[0]
    assert row["instance_id"] == "'" + AT_ID
    assert row["value"] == "'" + FORMULA
    assert row["adjudicator_id"] == "'-adj"
    assert row["confidence"] == "-5"


def test_video_points_csv_escapes_ids_and_labels():
    from potato.export.registry import export_registry
    out = create_test_directory("csv_safety_video_points")
    data = {"video_metadata": {}, "segments": [], "keyframes": [], "tracking": {}, "tracks": {},
            "frame_annotations": {"f1": {"id": "f1", "frame": 2, "time": 2 / 30,
                                         "label": FORMULA, "color": "#f00",
                                         "x": 0.25, "y": 0.5}}}
    record = {"instance_id": AT_ID, "user_id": "u", "labels": {"vid": {"_data": json.dumps(data)}}}
    schema = {"annotation_type": "video_annotation", "name": "vid", "description": "Mark",
              "labels": [FORMULA], "mode": "combined", "point_marks": True,
              "tracking_options": {"tools": ["point"]}}
    result = export_registry.export("video_points", _context([schema], [record]), out)
    assert result.success, result.errors
    row = _rows(os.path.join(out, "video_points.csv"))[0]
    assert row["instance_id"] == "'" + AT_ID
    assert row["label"] == "'" + FORMULA
    assert row["x"] == "0.25"
    # The JSON beside it is a machine format and keeps the value as typed.
    with open(os.path.join(out, "video_points.json"), encoding="utf-8") as f:
        assert json.load(f)[0]["label"] == FORMULA


def test_bids_events_are_left_unescaped_so_they_round_trip():
    from potato.science.converters.bids_events import parse_bids_events, write_bids_events
    out = create_test_directory("csv_safety_bids")
    path = os.path.join(out, "events.tsv")
    write_bids_events({"intervals": [{"start": 0, "end": 1, "label": "=x"}], "events": []}, path)
    with open(path, encoding="utf-8") as f:
        parsed = parse_bids_events(f.read())
    assert parsed["intervals"][0]["label"] == "=x"


def test_a_stored_schema_name_cannot_run_as_a_header_formula(tmp_path):
    """Names stored before /updateinstance checked them still reach the
    header row of the main CSV export; the header gets the cell protection."""
    import csv as _csv
    import json as _json

    from potato.export.base import ExportContext
    from potato.export.cli import load_annotations_from_output_dir
    from potato.export.tabular_exporter import CSVExporter

    schemes = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
                "labels": ["positive"]}]
    out = tmp_path / "annotation_output"
    (out / "alice").mkdir(parents=True)
    (out / "alice" / "user_state.json").write_text(_json.dumps({
        "user_id": "alice",
        "instance_id_to_label_to_value": {"i1": [
            [{"schema": "sentiment", "name": "positive"}, "positive"],
            [{"schema": "=HYPERLINK(1)", "name": "x"}, "y"]]},
        "instance_id_to_span_to_value": {},
    }))
    config = {"annotation_schemes": schemes, "output_annotation_dir": str(out),
              "item_properties": {"id_key": "id", "text_key": "text"}}
    anns = load_annotations_from_output_dir(str(out), schemes, config)
    ctx = ExportContext(config=config, annotations=anns, items={}, schemas=schemes,
                        output_dir=str(out))
    assert CSVExporter().export(ctx, str(tmp_path / "csv")).success
    path = next(p for p in (tmp_path / "csv").iterdir() if p.suffix == ".csv")
    with open(path, newline="") as f:
        header = next(_csv.reader(f))
    assert not any(h.startswith("=") for h in header), header
    assert "sentiment.positive" in header and "'=HYPERLINK(1).x" in header
