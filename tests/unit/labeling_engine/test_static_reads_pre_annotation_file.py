"""
A migrated ``pre_annotation.predictions_file`` must still feed the engine.

``potato label migrate-config`` turned ``pre_annotation.predictions_file`` into
a static source pointing at the same file, but the static source read only
JSON Lines rows of ``{"id", "schema", "label"}``. The two shapes
``pre_annotation`` accepts -- ``{item_id: {schema: value}}`` and records with
``{schema: value}`` under ``field`` -- failed to parse, or loaded with no
scheme and abstained on every item. Each test here migrates a config, runs the
static source, and checks it against what ``pre_annotation`` seeds.
"""

import json
import os
import shutil

import pytest

from potato.labeling_engine.config import parse_engine_config
from potato.labeling_engine.config.translate import translate
from potato.labeling_engine.items import ItemView
from potato.labeling_engine.runtime import Runner
from potato.labeling_engine.schemes import SchemeSpec
from potato.labeling_engine.sources import build_source
from potato.labeling_engine.store import EngineStore
from potato.persistence import clear_db_cache
from tests.helpers.test_utils import create_test_directory

SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "negative", "neutral"]}]
ITEMS = {"i1": {"id": "i1", "text": "Great."},
         "i2": {"id": "i2", "text": "Awful."},
         "i3": {"id": "i3", "text": "Fine."}}


@pytest.fixture
def root():
    path = create_test_directory("static_reads_pre_annotation")
    clear_db_cache()
    yield path
    clear_db_cache()
    shutil.rmtree(path, ignore_errors=True)


def engine_values(root, pre_annotation, items=ITEMS):
    """Migrate a config with this pre_annotation block and run the static
    source it becomes. Returns {item_id: value or None (abstain)}."""
    cfg = {"annotation_schemes": SCHEMES, "pre_annotation": pre_annotation}
    block, _ = translate(cfg)
    app = {**cfg, "task_dir": root, "annotation_task_name": "migrated"}
    eng = parse_engine_config({**app, "labeling_engine": {**block, "enabled": True}})
    source = build_source(eng.source("preannotations"), app, eng)
    views = [ItemView(i, d["text"], data=d) for i, d in items.items()]
    run = Runner(EngineStore(root), app, eng).predict(
        source, SchemeSpec.from_scheme(SCHEMES[0]), views)
    assert run.status != "failed", run.message
    got = EngineStore(root).current_predictions("sentiment", run.source_version_id)
    return {i: (p.value if p.status != "abstain" else None) for i, p in got.items()}


def seeded_values(root, pre_annotation, items=ITEMS):
    """What pre_annotation checks on the radio for each item."""
    from potato.flask_server import _prelabel_names
    from potato.quality_control import QualityControlManager
    manager = QualityControlManager(
        {"annotation_schemes": SCHEMES, "pre_annotation": pre_annotation}, root)
    out = {}
    for item_id, data in items.items():
        seeds = manager.extract_pre_annotations(item_id, dict(data)) or {}
        names = [n for n in _prelabel_names(seeds.get("sentiment"))
                 if n in SCHEMES[0]["labels"]]
        out[item_id] = names[0] if names else None
    return out


def write(root, name, content):
    with open(os.path.join(root, name), "w") as f:
        f.write(content)


def test_the_mapping_shape(root):
    write(root, "preds.json", json.dumps({
        "i1": {"sentiment": "positive"},
        "i2": {"sentiment": {"label": "negative", "confidence": 0.8}}}, indent=2))
    block = {"enabled": True, "predictions_file": "preds.json"}
    expected = {"i1": "positive", "i2": "negative", "i3": None}
    assert seeded_values(root, block) == expected
    assert engine_values(root, block) == expected


def test_the_record_shape_under_a_named_field(root):
    write(root, "preds.jsonl", "\n".join(json.dumps(r) for r in [
        {"id": "i1", "preds": {"sentiment": "neutral"}},
        {"instance_id": "i3", "preds": {"sentiment": "positive"}}]) + "\n")
    block = {"enabled": True, "field": "preds", "predictions_file": "preds.jsonl"}
    expected = {"i1": "neutral", "i2": None, "i3": "positive"}
    assert seeded_values(root, block) == expected
    assert engine_values(root, block) == expected


def test_the_record_shape_as_a_json_list(root):
    write(root, "preds.json", json.dumps(
        [{"id": "i2", "predictions": {"sentiment": "negative"}}]))
    block = {"enabled": True, "predictions_file": "preds.json"}
    expected = {"i1": None, "i2": "negative", "i3": None}
    assert seeded_values(root, block) == expected
    assert engine_values(root, block) == expected


def test_an_item_the_file_does_not_cover_is_read_from_its_field(root):
    write(root, "preds.json", json.dumps({"i1": {"sentiment": "positive"}}))
    items = {**ITEMS, "i2": {**ITEMS["i2"], "predictions": {"sentiment": "negative"}}}
    block = {"enabled": True, "predictions_file": "preds.json"}
    expected = {"i1": "positive", "i2": "negative", "i3": None}
    assert seeded_values(root, block, items) == expected
    assert engine_values(root, block, items) == expected


def test_engine_rows_still_read(root):
    write(root, "rows.jsonl", json.dumps(
        {"id": "i1", "schema": "sentiment", "label": "negative", "confidence": 0.6}) + "\n")
    block = {"enabled": True, "predictions_file": "rows.jsonl"}
    assert engine_values(root, block)["i1"] == "negative"


def test_the_pre_annotation_export_is_a_static_source(root):
    """The export format's predictions.json works for the engine as it is."""
    from potato.export.base import ExportContext
    from potato.export.cli import load_annotations_from_output_dir
    from potato.export.registry import export_registry
    from tests.unit.test_pre_annotation_exporter import write_annotation_output

    out_dir = os.path.join(root, "annotation_output")
    label = lambda v: [{"schema": "sentiment", "name": v}, v]  # noqa: E731
    write_annotation_output(out_dir, {
        "u1": {"i1": ([label("positive")], []), "i2": ([label("negative")], [])},
        "u2": {"i1": ([label("positive")], []), "i2": ([label("negative")], [])}})
    config = {"annotation_schemes": SCHEMES}
    context = ExportContext(
        config=config, items=ITEMS, schemas=SCHEMES, output_dir=out_dir,
        annotations=load_annotations_from_output_dir(out_dir, SCHEMES, config))
    assert export_registry.export("pre_annotation", context,
                                  os.path.join(root, "data"), {}).success
    block = {"enabled": True, "predictions_file": "data/predictions.json"}
    expected = {"i1": "positive", "i2": "negative", "i3": None}
    assert seeded_values(root, block) == expected
    assert engine_values(root, block) == expected


def test_a_one_line_record_file_is_one_record(root):
    """A JSON Lines file with one line parses as a single object; read as an
    {item_id: ...} map it named an item "id" and gave i1 nothing."""
    write(root, "one.jsonl",
          json.dumps({"id": "i1", "predictions": {"sentiment": "negative"}}) + "\n")
    block = {"enabled": True, "predictions_file": "one.jsonl"}
    assert engine_values(root, block) == {"i1": "negative", "i2": None, "i3": None}


def test_item_ids_named_schema_and_label_read_as_a_map(root):
    """`schema` and `label` as item ids made the map look like a row, and the
    dict under `schema` raised TypeError as a key."""
    write(root, "odd.json", json.dumps({
        "schema": {"sentiment": "positive"}, "label": {"sentiment": "neutral"}}))
    block = {"enabled": True, "predictions_file": "odd.json"}
    items = {k: {"id": k, "text": "x"} for k in ("schema", "label")}
    assert engine_values(root, block, items) == {"schema": "positive", "label": "neutral"}
