"""
Three defects in the QDA import/export path, found while auditing QDPX fidelity.

1. ``seed_label`` created every code at the top level, ignoring a label's
   ``parent``. A QDPX import writes a nested source codebook as flat labels
   with ``parent:``, so the tree went flat as soon as ``codebook: true`` was on.
2. The QDPX exporter wrote one TextSource per item from ``text_key`` and put
   every span on it, including spans drawn on another field (``target_field``).
   Their offsets then pointed at the wrong words.
3. The exporter copied a code's colour verbatim. REFI-QDA's colour type is
   hex (``#RGB`` or ``#RRGGBB``); a CSS name or ``rgb()`` is an invalid
   attribute.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from potato.codebook.codebook import Codebook
from potato.codebook.store import ROOT
from potato.codebook.schema_bridge import (
    apply_codebook_to_schemes,
    order_for_seeding,
)
from potato.export.base import ExportContext
from potato.export.qdpx_exporter import QDPXExporter, _refi_colour

PROJECT = "seed_tree"


def _config(labels, task_dir):
    return {
        "annotation_task_name": PROJECT,
        "task_dir": task_dir,
        "annotation_schemes": [{
            "annotation_type": "span",
            "name": "codes",
            "description": "codes",
            "codebook": True,
            "labels": labels,
        }],
    }


def _by_name(task_dir):
    codes = Codebook.load(str(task_dir), PROJECT)._codes
    return {c["name"]: c for c in codes}


# ------------------------------------------------------------ 1. seeding


def test_seeded_child_sits_under_its_parent(tmp_path):
    apply_codebook_to_schemes(_config([
        {"name": "Barriers"},
        {"name": "Cost", "parent": "Barriers"},
        {"name": "Time", "parent": "Barriers"},
        {"name": "Enablers"},
    ], str(tmp_path)), task_dir=str(tmp_path))

    codes = _by_name(tmp_path)
    assert codes["Cost"]["parent_id"] == codes["Barriers"]["id"]
    assert codes["Time"]["parent_id"] == codes["Barriers"]["id"]
    assert codes["Barriers"]["parent_id"] == ROOT
    assert codes["Enablers"]["parent_id"] == ROOT


def test_child_listed_before_its_parent_still_nests(tmp_path):
    apply_codebook_to_schemes(_config([
        {"name": "Grandchild", "parent": "Child"},
        {"name": "Child", "parent": "Top"},
        {"name": "Top"},
    ], str(tmp_path)), task_dir=str(tmp_path))

    codes = _by_name(tmp_path)
    assert codes["Child"]["parent_id"] == codes["Top"]["id"]
    assert codes["Grandchild"]["parent_id"] == codes["Child"]["id"]


def test_missing_parent_keeps_the_code_at_top_level(tmp_path):
    apply_codebook_to_schemes(_config([
        {"name": "Orphan", "parent": "Nowhere"},
    ], str(tmp_path)), task_dir=str(tmp_path))

    codes = _by_name(tmp_path)
    assert "Orphan" in codes
    assert codes["Orphan"]["parent_id"] == ROOT


def test_seeding_twice_creates_nothing_new(tmp_path):
    labels = [{"name": "A"}, {"name": "B", "parent": "A"}]
    apply_codebook_to_schemes(_config(labels, str(tmp_path)), task_dir=str(tmp_path))
    before = len(Codebook.load(str(tmp_path), PROJECT)._codes)
    from potato.codebook.schema_bridge import seed_label
    for entry in order_for_seeding(labels):
        assert seed_label(str(tmp_path), PROJECT, entry, created_by="t") is None
    assert len(Codebook.load(str(tmp_path), PROJECT)._codes) == before


def test_order_for_seeding_survives_a_cycle():
    entries = [{"name": "A", "parent": "B"}, {"name": "B", "parent": "A"},
               {"name": "C"}]
    ordered = order_for_seeding(entries)
    assert sorted(e["name"] for e in ordered) == ["A", "B", "C"]
    assert ordered[0]["name"] == "C"


def test_codebook_cli_nests_children(tmp_path):
    import yaml
    from potato.codebook_cli import init_codebook

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "d.json").write_text('{"id": "1", "text": "x"}\n')
    config = _config([
        {"name": "Leaf", "parent": "Root code"},
        {"name": "Root code"},
    ], ".")
    config.update({"data_files": ["data/d.json"], "output_annotation_dir": "out",
                   "item_properties": {"id_key": "id", "text_key": "text"}})
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))

    init_codebook(str(path))
    codes = _by_name(tmp_path)
    assert codes["Leaf"]["parent_id"] == codes["Root code"]["id"]


# ------------------------------------------------- 2. target_field sources


def _export(tmp_path, context):
    result = QDPXExporter().export(context, str(tmp_path))
    assert result.success, result.errors
    with zipfile.ZipFile(result.files_written[0]) as archive:
        root = ET.fromstring(archive.read("project.qde"))
        payloads = {name: archive.read(name).decode("utf-8")
                    for name in archive.namelist() if name.endswith(".txt")}
    return root, payloads, result


def _local(element):
    return element.tag.rsplit("}", 1)[-1]


def _sources(root):
    return [e for e in root.iter() if _local(e) == "TextSource"]


def _selections(source):
    return [e for e in source if _local(e) == "PlainTextSelection"]


def _payload(source, payloads):
    member = source.get("plainTextPath").replace("internal://", "")
    return next(v for k, v in payloads.items() if k.endswith(member))


def _multi_field_context():
    return ExportContext(
        config={"annotation_task_name": "Multi",
                "item_properties": {"text_key": "question"}},
        annotations=[{
            "instance_id": "i1",
            "user_id": "alice",
            "labels": {},
            "spans": {"codes": [
                {"name": "Q", "start": 0, "end": 4},
                {"name": "A", "start": 4, "end": 9, "target_field": "answer"},
            ]},
        }],
        items={"i1": {"id": "i1", "question": "Why did you leave?",
                      "answer": "The commute was too long."}},
        schemas=[{"annotation_type": "span", "name": "codes",
                  "description": "codes",
                  "labels": [{"name": "Q"}, {"name": "A"}]}],
        output_dir="",
    )


def test_span_on_another_field_gets_its_own_source(tmp_path):
    root, payloads, _ = _export(tmp_path, _multi_field_context())
    sources = {s.get("name"): s for s in _sources(root)}
    assert set(sources) == {"i1", "i1 / answer"}

    main, answer = sources["i1"], sources["i1 / answer"]
    assert [s.get("name") for s in _selections(main)] == ["Why "]
    # The selection's text is what the offsets cover in the answer field,
    # not in the question.
    sel = _selections(answer)
    assert [s.get("name") for s in sel] == ["commu"]
    text = _payload(answer, payloads)
    assert text == "The commute was too long."
    start, end = int(sel[0].get("startPosition")), int(sel[0].get("endPosition"))
    assert text[start:end + 1] == "commu"


def test_whole_item_codes_go_on_the_main_source_only(tmp_path):
    context = _multi_field_context()
    context.schemas.append({"annotation_type": "radio", "name": "topic",
                            "description": "topic",
                            "labels": [{"name": "Work"}]})
    context.annotations[0]["labels"] = {"topic": {"Work": "Work"}}
    root, _, _ = _export(tmp_path, context)
    sources = {s.get("name"): s for s in _sources(root)}
    codings = lambda s: [e for e in s if _local(e) == "Coding"]
    assert len(codings(sources["i1"])) == 1
    assert codings(sources["i1 / answer"]) == []


def test_single_field_export_is_unchanged(tmp_path):
    """No target_field: one source per item, same GUIDs as before the fix."""
    context = _multi_field_context()
    context.annotations[0]["spans"]["codes"] = [{"name": "Q", "start": 0, "end": 4}]
    root, _, _ = _export(tmp_path, context)
    assert [s.get("name") for s in _sources(root)] == ["i1"]


# --------------------------------------------------------------- 3. colours


@pytest.mark.parametrize("raw,expected", [
    ("#4682b4", "#4682B4"),
    ("#abc", "#AABBCC"),
    ("#4682b4cc", "#4682B4"),
    ("red", "#FF0000"),
    ("rgb(70, 130, 180)", "#4682B4"),
    ("rgba(70, 130, 180, 0.8)", "#4682B4"),
    ("(70, 130, 180)", "#4682B4"),
    ([70, 130, 180], "#4682B4"),
    ("not-a-colour", None),
    ("rgb(300, 0, 0)", None),
    ("", None),
])
def test_refi_colour(raw, expected):
    assert _refi_colour(raw) == expected


def test_exported_code_colour_is_hex(tmp_path):
    context = _multi_field_context()
    context.schemas[0]["labels"] = [
        {"name": "Q", "color": "rgba(34, 197, 94, 0.8)"},
        {"name": "A", "color": "bogus"},
    ]
    root, _, result = _export(tmp_path, context)
    codes = {c.get("name"): c for c in root.iter() if _local(c) == "Code"}
    assert codes["Q"].get("color") == "#22C55E"
    assert codes["A"].get("color") is None
    assert any("bogus" in w for w in result.warnings)


def test_ambiguous_parent_name_is_warned(tmp_path, caplog):
    from potato.codebook import create_code
    a = create_code(str(tmp_path), project=PROJECT, name="A", created_by="t")
    b = create_code(str(tmp_path), project=PROJECT, name="B", created_by="t")
    create_code(str(tmp_path), project=PROJECT, name="Other", created_by="t", parent_id=a["id"])
    create_code(str(tmp_path), project=PROJECT, name="Other", created_by="t", parent_id=b["id"])
    from potato.codebook.schema_bridge import seed_label
    with caplog.at_level("WARNING"):
        seed_label(str(tmp_path), PROJECT, {"name": "Child", "parent": "Other"}, created_by="t")
    assert any("2 codes are named 'Other'" in r.getMessage() for r in caplog.records)
