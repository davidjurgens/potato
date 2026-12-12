"""
REFI-QDA fidelity beyond codes and text codings: notes, cases, variables,
and who coded what.

Import used to drop every <Note>, <Case> and <Variable>, flatten all coders'
codings into one shared pre-annotation layer, and generate a plain span
project. Export wrote neither memos nor cases. These tests build a small
.qdpx by hand, import it, write the project, export it again, and read the
XML attribute values directly.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest
import yaml

from potato.export.base import ExportContext
from potato.export.qdpx_exporter import QDPXExporter
from potato.importers.text.project import write_project
from potato.importers.text.qdpx_importer import QDPXImporter

NS = "urn:QDA-XML:project:1.0"
T1 = "I moved because the rent doubled."
T2 = "The clinic is two buses away."


def _el(tag, attrs=None, *children, text=None):
    e = ET.Element(f"{{{NS}}}{tag}", attrs or {})
    for c in children:
        e.append(c)
    if text is not None:
        e.text = text
    return e


def _sel(guid, text, phrase, user, code, *extra):
    start = text.index(phrase)
    return _el("PlainTextSelection", {
        "guid": guid, "name": phrase, "startPosition": str(start),
        "endPosition": str(start + len(phrase) - 1), "creatingUser": user},
        _el("Coding", {"guid": guid + "-c"}, _el("CodeRef", {"targetGUID": code})),
        *extra)


def build_qdpx(path: Path) -> Path:
    project = _el(
        "Project", {"name": "Fidelity"},
        _el("Users", {}, _el("User", {"guid": "u-a", "name": "Alice"}),
            _el("User", {"guid": "u-b", "name": "Bob"})),
        _el("CodeBook", {}, _el("Codes", {},
            _el("Code", {"guid": "c-money", "name": "Money", "isCodable": "true"},
                _el("NoteRef", {"targetGUID": "n-code"}),
                _el("Code", {"guid": "c-rent", "name": "Rent", "isCodable": "true"})),
            _el("Code", {"guid": "c-travel", "name": "Travel", "isCodable": "true"}))),
        _el("Variables", {},
            _el("Variable", {"guid": "v-site", "name": "site", "typeOfVariable": "Text"}),
            _el("Variable", {"guid": "v-age", "name": "age", "typeOfVariable": "Integer"}),
            _el("Variable", {"guid": "v-mode", "name": "mode", "typeOfVariable": "Text"})),
        _el("Cases", {},
            _el("Case", {"guid": "k1", "name": "P1"},
                _el("VariableValue", {}, _el("VariableRef", {"targetGUID": "v-site"}),
                    _el("TextValue", text="rural")),
                _el("VariableValue", {}, _el("VariableRef", {"targetGUID": "v-age"}),
                    _el("IntegerValue", text="41")),
                _el("SourceRef", {"targetGUID": "s1"})),
            _el("Case", {"guid": "k2", "name": "P2"},
                _el("VariableValue", {}, _el("VariableRef", {"targetGUID": "v-site"}),
                    _el("TextValue", text="urban")),
                _el("SelectionRef", {"targetGUID": "sel-3"}))),
        _el("Sources", {},
            _el("TextSource", {"guid": "s1", "name": "interview-1"},
                _el("PlainTextContent", text=T1),
                _sel("sel-1", T1, "the rent doubled", "u-a", "c-rent",
                     _el("NoteRef", {"targetGUID": "n-sel"})),
                _sel("sel-2", T1, "rent doubled", "u-b", "c-rent"),
                _el("Coding", {"guid": "doc-1", "creatingUser": "u-b"},
                    _el("CodeRef", {"targetGUID": "c-money"}),
                    _el("NoteRef", {"targetGUID": "n-coding"})),
                _el("NoteRef", {"targetGUID": "n-src"}),
                _el("VariableValue", {}, _el("VariableRef", {"targetGUID": "v-mode"}),
                    _el("TextValue", text="phone"))),
            _el("TextSource", {"guid": "s2", "name": "interview-2"},
                _el("PlainTextContent", text=T2),
                _sel("sel-3", T2, "two buses away", "u-a", "c-travel"))),
        _el("Notes", {},
            _el("Note", {"guid": "n-sel", "name": "Rent shock", "creatingUser": "u-a"},
                _el("PlainTextContent", text="Second interviewee to say this.")),
            _el("Note", {"guid": "n-src", "creatingUser": "u-b"},
                _el("PlainTextContent", text="Recorded by phone; audio is poor.")),
            _el("Note", {"guid": "n-coding"},
                _el("PlainTextContent", text="Coded at document level on purpose.")),
            _el("Note", {"guid": "n-code"},
                _el("PlainTextContent", text="Money: anything about cost.")),
            _el("Note", {"guid": "n-proj"},
                _el("PlainTextContent", text="Project-wide reflection."))),
        _el("NoteRef", {"targetGUID": "n-proj"}),
    )
    path = path / "fidelity.qdpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("project.qde", ET.tostring(project, encoding="utf-8",
                                                    xml_declaration=True))
    return path


@pytest.fixture
def imported(tmp_path):
    return QDPXImporter().parse_path(build_qdpx(tmp_path), {})


def _doc(result, name):
    return next(d for d in result.documents if d.instance_id == name)


# ------------------------------------------------------------------ import


def test_notes_become_memos_on_the_right_target(imported):
    memos = {(m["instance_id"], json.dumps(m["anchor"]), m["body"].splitlines()[0])
             for m in imported.memos}
    start = T1.index("the rent doubled")
    assert ("interview-1", json.dumps({"start": start, "end": start + 16}),
            "Rent shock") in memos
    assert ("interview-1", "null", "Recorded by phone; audio is poor.") in memos
    assert ("interview-1", "null", "Coded at document level on purpose.") in memos
    by_body = {m["body"].splitlines()[0]: m for m in imported.memos}
    assert by_body["Rent shock"]["author"] == "Alice"
    assert by_body["Rent shock"]["body"] == "Rent shock\n\nSecond interviewee to say this."
    assert len([m for m in imported.memos if m.get("instance_id")]) == 3


def test_a_note_on_a_code_becomes_a_memo_about_the_code(imported):
    (code_memo,) = [m for m in imported.memos if m.get("code")]
    assert code_memo["code"] == "Money"
    assert code_memo["body"] == "Money: anything about cost."


def test_notes_with_nowhere_to_go_are_counted(imported):
    assert "notes on codes" not in imported.skipped
    assert imported.skipped["notes on the project"] == 1
    assert any("notes on the project" in w for w in imported.warnings)


def test_cases_and_variables_become_item_fields(imported):
    one, two = _doc(imported, "interview-1"), _doc(imported, "interview-2")
    assert one.extra["case_id"] == "P1" and one.extra["site"] == "rural"
    assert one.extra["age"] == "41"
    # A source-level variable stays on its source.
    assert one.extra["mode"] == "phone"
    # Membership through a selection counts.
    assert two.extra["case_id"] == "P2" and two.extra["site"] == "urban"
    assert imported.case_key == "case_id"
    assert imported.case_attributes == ["site", "age"]


def test_coders_are_kept_per_coding(imported):
    one = _doc(imported, "interview-1")
    assert sorted((s.annotator, s.text) for s in one.spans) == [
        ("Alice", "the rent doubled"), ("Bob", "rent doubled")]
    assert one.label_coders["document_codes"] == {"Bob": ["Money"]}


# --------------------------------------------------------- project writing


def _write(tmp_path, result, keep):
    out = tmp_path / ("keep" if keep else "plain")
    write_project(result, str(out), "codes", source="fidelity.qdpx",
                  keep_annotators=keep)
    config = yaml.safe_load((out / "config.yaml").read_text())
    rows = [json.loads(line) for line in (out / "data" / "fidelity.json").read_text().splitlines()]
    return out, config, {r["id"]: r for r in rows}


def test_generated_config_is_qda_ready(tmp_path, imported):
    _, config, _ = _write(tmp_path, imported, keep=False)
    assert config["qda_mode"] == {"enabled": True}
    schemes = {s["name"]: s for s in config["annotation_schemes"]}
    assert schemes["codes"]["codebook"] is True
    assert schemes["document_codes"]["codebook"] is True
    assert config["cases"]["key"] == "case_id"
    assert config["cases"]["attributes"] == ["site", "age"]
    # The tree survives into the labels the codebook is seeded from.
    labels = {l["name"]: l for l in schemes["codes"]["labels"]}
    assert labels["Rent"]["parent"] == "Money"


def test_without_keep_annotators_codings_are_shared_predictions(tmp_path, imported):
    out, config, rows = _write(tmp_path, imported, keep=False)
    assert len(rows["interview-1"]["predictions"]["codes"]) == 2
    assert not (out / "annotation_output").exists()
    assert config["user_config"]["allow_all_users"] is True


def test_keep_annotators_writes_each_coders_own_work(tmp_path, imported):
    out, config, rows = _write(tmp_path, imported, keep=True)
    assert config["user_config"] == {"allow_all_users": False, "users": ["Alice", "Bob"]}
    assert config["require_password"] is False
    # Attributed codings are not also shared pre-annotations.
    assert "predictions" not in rows["interview-1"]
    alice = json.loads((out / "annotation_output" / "Alice" / "user_state.json").read_text())
    bob = json.loads((out / "annotation_output" / "Bob" / "user_state.json").read_text())
    a_spans = alice["instance_id_to_span_to_value"]
    assert [s[0]["name"] for s in a_spans["interview-1"]] == ["Rent"]
    assert set(a_spans) == {"interview-1", "interview-2"}
    assert bob["instance_id_to_label_to_value"]["interview-1"] == [
        [{"schema": "document_codes", "name": "Money"}, "Money"]]
    roster = (out / "annotation_output" / "user_config.json").read_text()
    assert '"Alice"' in roster and '"Bob"' in roster


def test_memos_are_written_to_the_project_database(tmp_path, imported):
    out, config, _ = _write(tmp_path, imported, keep=False)
    from potato.memos import store
    memos = store.list_for_instance(str(out), config["annotation_task_name"], "interview-1")
    assert len(memos) == 3
    assert {m["visibility"] for m in memos} == {"shared"}
    assert {m["created_by"] for m in memos} == {"Alice", "Bob", "import"}
    # The code memo names the id the codebook seed will give "Money".
    from potato.codebook.schema_bridge import deterministic_code_id
    from potato.codebook.store import ROOT
    money = deterministic_code_id(config["annotation_task_name"], ROOT, "Money")
    (code_memo,) = store.list_for_code(str(out), config["annotation_task_name"], money)
    assert code_memo["body"] == "Money: anything about cost." and code_memo["instance_id"] == ""


def test_imported_code_memo_matches_the_seeded_code(tmp_path, imported):
    """Start-up seeding gives the nested code the same id the memo names."""
    out, config, _ = _write(tmp_path, imported, keep=False)
    from potato.codebook.codebook import Codebook
    from potato.codebook.schema_bridge import apply_codebook_to_schemes
    config["task_dir"] = str(out)
    apply_codebook_to_schemes(config, task_dir=str(out))
    ids = Codebook.load(str(out), config["annotation_task_name"]).label_to_id()
    from potato.memos import store
    assert store.list_for_code(str(out), config["annotation_task_name"], ids["Money"])
    rent = [c for c in Codebook.load(str(out), config["annotation_task_name"])._codes
            if c["name"] == "Rent"][0]
    assert rent["parent_id"] == ids["Money"]


# ------------------------------------------------------------------ export


def _local(e):
    return e.tag.rsplit("}", 1)[-1]


def _export(tmp_path, task_dir, options=None, memo_visibility="shared"):
    """A project with two coded items, a memo on a passage, a memo on an
    item, a private memo, and two cases with an attribute."""
    from potato.cases import service as cases
    from potato.memos.service import create_memo
    project = "Fidelity export"
    create_memo(task_dir, project=project, instance_id="i1",
                body="About the rent.", created_by="alice",
                anchor={"start": 19, "end": 33}, visibility=memo_visibility)
    create_memo(task_dir, project=project, instance_id="i1",
                body="Whole interview note.", created_by="carol", visibility="shared")
    create_memo(task_dir, project=project, instance_id="i2",
                body="Private thought.", created_by="alice", visibility="private")
    for name, member, site in (("P1", "i1", "rural"), ("P2", "i2", "urban")):
        case = cases.get_or_create_case(task_dir, project=project, name=name)
        cases.set_attribute(task_dir, case["id"], "site", site)
        cases.assign_instance(task_dir, project=project, instance_id=member,
                              case_id=case["id"])
    context = ExportContext(
        config={"annotation_task_name": project, "task_dir": task_dir,
                "item_properties": {"text_key": "text"}},
        annotations=[{"instance_id": "i1", "user_id": "alice", "labels": {},
                      "spans": {"codes": [{"name": "Rent", "start": 19, "end": 33}]}}],
        items={"i1": {"id": "i1", "text": T1}, "i2": {"id": "i2", "text": T2}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "labels": [{"name": "Rent"}]}],
        output_dir="")
    result = QDPXExporter().export(context, str(tmp_path / "out"), options)
    assert result.success, result.errors
    with zipfile.ZipFile(result.files_written[0]) as archive:
        return ET.fromstring(archive.read("project.qde")), result


def test_export_child_order_follows_the_xsd(tmp_path):
    root, _ = _export(tmp_path, str(tmp_path))
    order = [_local(c) for c in root]
    assert order == ["Users", "CodeBook", "Variables", "Cases", "Sources", "Notes"]
    source = next(e for e in root.iter() if _local(e) == "TextSource" and e.get("name") == "i1")
    kinds = [_local(c) for c in source]
    # Selections, then codings, then note references.
    assert kinds == sorted(kinds, key=["PlainTextSelection", "Coding", "NoteRef"].index)


def test_export_writes_memos_as_notes(tmp_path):
    root, result = _export(tmp_path, str(tmp_path))
    notes = {n.get("guid"): n for n in root.iter() if _local(n) == "Note"}
    texts = sorted(next(c for c in n if _local(c) == "PlainTextContent").text
                   for n in notes.values())
    assert texts == ["About the rent.", "Whole interview note."]
    source = next(e for e in root.iter() if _local(e) == "TextSource" and e.get("name") == "i1")
    memo_sel = [s for s in source if _local(s) == "PlainTextSelection"
                and any(_local(c) == "NoteRef" for c in s)]
    assert len(memo_sel) == 1
    assert memo_sel[0].get("startPosition") == "19" and memo_sel[0].get("endPosition") == "32"
    assert [_local(c) for c in memo_sel[0]] == ["NoteRef"]
    assert sum(1 for c in source if _local(c) == "NoteRef") == 1
    users = {u.get("name") for u in root.iter() if _local(u) == "User"}
    assert "carol" in users           # a memo author who coded nothing
    assert any("private" in w for w in result.warnings)


def test_private_memos_only_on_request(tmp_path):
    root, _ = _export(tmp_path, str(tmp_path), {"include_private_memos": "true"})
    texts = {next(c for c in n if _local(c) == "PlainTextContent").text
             for n in root.iter() if _local(n) == "Note"}
    assert "Private thought." in texts


def test_export_writes_cases_and_variables(tmp_path):
    root, _ = _export(tmp_path, str(tmp_path))
    variables = [v for v in root.iter() if _local(v) == "Variable"]
    assert [(v.get("name"), v.get("typeOfVariable")) for v in variables] == [("site", "Text")]
    cases = {c.get("name"): c for c in root.iter() if _local(c) == "Case"}
    assert set(cases) == {"P1", "P2"}
    p1 = cases["P1"]
    assert [_local(c) for c in p1] == ["VariableValue", "SourceRef"]
    assert next(e for e in p1.iter() if _local(e) == "TextValue").text == "rural"
    sources = {s.get("guid"): s.get("name") for s in root.iter() if _local(s) == "TextSource"}
    assert sources[next(c for c in p1 if _local(c) == "SourceRef").get("targetGUID")] == "i1"


def test_export_without_a_project_database_creates_none(tmp_path):
    context = ExportContext(
        config={"annotation_task_name": "x", "task_dir": str(tmp_path / "td"),
                "item_properties": {"text_key": "text"}},
        annotations=[], items={"i1": {"id": "i1", "text": T1}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "labels": [{"name": "Rent"}]}], output_dir="")
    (tmp_path / "td").mkdir()
    assert QDPXExporter().export(context, str(tmp_path / "out")).success
    assert not (tmp_path / "td" / "project.sqlite").exists()


def test_round_trip_keeps_memos_and_case_attributes(tmp_path):
    root, result = _export(tmp_path, str(tmp_path))
    back = QDPXImporter().parse_path(Path(result.files_written[0]), {})
    bodies = sorted(m["body"] for m in back.memos)
    assert bodies == ["About the rent.", "Whole interview note."]
    rent = next(m for m in back.memos if m["body"] == "About the rent.")
    assert rent["anchor"] == {"start": 19, "end": 33}
    docs = {d.instance_id: d for d in back.documents}
    assert docs["i1"].extra["case_id"] == "P1" and docs["i1"].extra["site"] == "rural"
    assert docs["i2"].extra["site"] == "urban"


# ------------------------------------------------- review findings (audit)


def _project(path, body):
    path.write_text(f'<?xml version="1.0" encoding="utf-8"?>\n'
                    f'<Project xmlns="{NS}" name="p">{body}</Project>', encoding="utf-8")
    return path


def test_a_variable_named_id_or_text_cannot_replace_the_item(tmp_path):
    src = _project(tmp_path / "p.qde", """
      <Variables><Variable guid="v1" name="id" typeOfVariable="Text"/>
                 <Variable guid="v2" name="text" typeOfVariable="Text"/></Variables>
      <Cases><Case guid="k" name="P1">
        <VariableValue><VariableRef targetGUID="v1"/><TextValue>HIJACK</TextValue></VariableValue>
        <VariableValue><VariableRef targetGUID="v2"/><TextValue>other words</TextValue></VariableValue>
        <SourceRef targetGUID="s1"/></Case></Cases>
      <Sources><TextSource guid="s1" name="Doc"><PlainTextContent>real text</PlainTextContent></TextSource></Sources>""")
    result = QDPXImporter().parse_path(src, {})
    doc = result.documents[0]
    assert doc.extra["variable_id"] == "HIJACK" and doc.extra["variable_text"] == "other words"
    assert any("imported as 'variable_id'" in w for w in result.warnings)
    out = tmp_path / "out"
    write_project(result, str(out), "codes", source="p.qde")
    row = json.loads((out / "data" / "p.json").read_text().splitlines()[0])
    assert row["id"] == "Doc" and row["text"] == "real text"


def test_same_named_codes_under_different_parents_stay_distinct(tmp_path):
    src = _project(tmp_path / "p.qde", """
      <CodeBook><Codes>
        <Code guid="a" name="A" isCodable="true"><Code guid="ao" name="Other" isCodable="true">
          <Code guid="c1" name="C1" isCodable="true"/></Code></Code>
        <Code guid="b" name="B" isCodable="true"><Code guid="bo" name="Other" isCodable="true">
          <Code guid="c2" name="C2" isCodable="true"/></Code></Code>
      </Codes></CodeBook>
      <Sources><TextSource guid="s1" name="Doc"><PlainTextContent>some words here</PlainTextContent>
        <PlainTextSelection guid="x" startPosition="0" endPosition="3">
          <Coding guid="xc"><CodeRef targetGUID="bo"/></Coding></PlainTextSelection>
      </TextSource></Sources>""")
    result = QDPXImporter().parse_path(src, {})
    labels = {l["name"]: l.get("parent", "") for l in result.labels}
    assert len(labels) == 6
    assert labels["Other"] == "A" and labels["B > Other"] == "B"
    assert labels["C1"] == "Other" and labels["C2"] == "B > Other"
    assert [s.label for s in result.documents[0].spans] == ["B > Other"]
    assert any("Two codes are named 'Other'" in w for w in result.warnings)


def test_export_strips_characters_xml_cannot_hold(tmp_path):
    from potato.memos.service import create_memo
    text = "bad\x0bchar here"
    create_memo(str(tmp_path), project="p", instance_id="i1",
                body="note\x0bwith a control char", created_by="a", visibility="shared")
    context = ExportContext(
        config={"annotation_task_name": "p", "task_dir": str(tmp_path),
                "item_properties": {"text_key": "text"}},
        annotations=[{"instance_id": "i1", "user_id": "a", "labels": {},
                      "spans": {"codes": [{"name": "C\x0b1", "start": 0, "end": 8}]}}],
        items={"i1": {"id": "i1", "text": text}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "labels": [{"name": "C\x0b1"}]}], output_dir="")
    result = QDPXExporter().export(context, str(tmp_path / "out"))
    with zipfile.ZipFile(result.files_written[0]) as archive:
        root = ET.fromstring(archive.read("project.qde"))      # parses
        source_text = next(archive.read(n).decode() for n in archive.namelist()
                           if n.endswith(".txt"))
    assert source_text == text                                 # offsets intact
    sel = next(e for e in root.iter() if _local(e) == "PlainTextSelection" and
               any(_local(c) == "Coding" for c in e))
    assert sel.get("name") == "badchar" and sel.get("endPosition") == "7"
    assert any("control character" in w for w in result.warnings)


def test_memo_on_a_field_without_codings_is_reported(tmp_path):
    from potato.memos.service import create_memo
    create_memo(str(tmp_path), project="p", instance_id="i1", body="On the answer.",
                created_by="a", anchor={"start": 0, "end": 3, "field": "answer"},
                visibility="shared")
    context = ExportContext(
        config={"annotation_task_name": "p", "task_dir": str(tmp_path),
                "item_properties": {"text_key": "text"}},
        annotations=[], items={"i1": {"id": "i1", "text": T1, "answer": "Yes."}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "labels": [{"name": "C"}]}], output_dir="")
    result = QDPXExporter().export(context, str(tmp_path / "out"))
    assert any("field 'answer'" in w for w in result.warnings)


def test_colliding_coder_names_get_distinct_accounts(tmp_path):
    src = _project(tmp_path / "p.qde", """
      <Users><User guid="u1" name="Ann Lee"/><User guid="u2" name="Ann_Lee"/></Users>
      <CodeBook><Codes><Code guid="c" name="C" isCodable="true"/></Codes></CodeBook>
      <Sources><TextSource guid="s1" name="Doc"><PlainTextContent>some words</PlainTextContent>
        <PlainTextSelection guid="x" startPosition="0" endPosition="3" creatingUser="u1">
          <Coding guid="xc"><CodeRef targetGUID="c"/></Coding></PlainTextSelection>
        <PlainTextSelection guid="y" startPosition="5" endPosition="9" creatingUser="u2">
          <Coding guid="yc"><CodeRef targetGUID="c"/></Coding></PlainTextSelection>
      </TextSource></Sources>""")
    result = QDPXImporter().parse_path(src, {})
    out = tmp_path / "out"
    write_project(result, str(out), "codes", source="p.qde", keep_annotators=True)
    config = yaml.safe_load((out / "config.yaml").read_text())
    assert config["user_config"]["users"] == ["Ann_Lee", "Ann_Lee_2"]
    users = sorted(p.name for p in (out / "annotation_output").iterdir() if p.is_dir())
    assert users == ["Ann_Lee", "Ann_Lee_2"]


def test_duplicate_source_guid_and_empty_case_are_reported(tmp_path):
    src = _project(tmp_path / "p.qde", """
      <Cases><Case guid="k1" name="P1"><SourceRef targetGUID="s1"/></Case>
             <Case guid="k2" name="Empty"/></Cases>
      <Sources><TextSource guid="s1" name="First"><PlainTextContent>one</PlainTextContent></TextSource>
               <TextSource guid="s1" name="Second"><PlainTextContent>two</PlainTextContent></TextSource>
      </Sources>""")
    result = QDPXImporter().parse_path(src, {})
    docs = {d.instance_id: d for d in result.documents}
    assert docs["First"].extra.get("case_id") == "P1"
    assert "case_id" not in docs["Second"].extra
    assert any("share the guid s1" in w for w in result.warnings)
    assert result.skipped["cases with no text source"] == 1


def test_a_memo_about_a_code_exports_on_that_code(tmp_path):
    from potato.codebook import create_code
    from potato.memos.service import create_memo
    project = "Code memos"
    code = create_code(str(tmp_path), project=project, name="Rent", created_by="a",
                       color=None)
    create_memo(str(tmp_path), project=project, code_id=code["id"],
                body="Rent means housing cost only.", created_by="alice", visibility="shared")
    context = ExportContext(
        config={"annotation_task_name": project, "task_dir": str(tmp_path),
                "item_properties": {"text_key": "text"}},
        annotations=[], items={"i1": {"id": "i1", "text": T1}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "codebook": True, "labels": [{"name": "Rent", "description": "d"}]}],
        output_dir="")
    result = QDPXExporter().export(context, str(tmp_path / "out"))
    with zipfile.ZipFile(result.files_written[0]) as archive:
        root = ET.fromstring(archive.read("project.qde"))
    code_el = next(e for e in root.iter() if _local(e) == "Code" and e.get("name") == "Rent")
    kinds = [_local(c) for c in code_el]
    # CodeType: Description?, NoteRef*, Code*. This code has no definition.
    assert kinds == ["NoteRef"]
    note = next(n for n in root.iter() if _local(n) == "Note"
                and n.get("guid") == code_el[0].get("targetGUID"))
    assert next(c for c in note if _local(c) == "PlainTextContent").text == "Rent means housing cost only."


def test_a_code_memo_follows_the_codes_description(tmp_path):
    from potato.codebook.schema_bridge import seed_label
    from potato.memos.service import create_memo
    project = "Code memo order"
    code = seed_label(str(tmp_path), project, {"name": "Rent", "description": "Housing cost."},
                      created_by="config")
    create_memo(str(tmp_path), project=project, code_id=code["id"],
                body="A memo.", created_by="alice", visibility="shared")
    context = ExportContext(
        config={"annotation_task_name": project, "task_dir": str(tmp_path),
                "item_properties": {"text_key": "text"}},
        annotations=[], items={"i1": {"id": "i1", "text": T1}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "codebook": True, "labels": [{"name": "Rent"}]}], output_dir="")
    result = QDPXExporter().export(context, str(tmp_path / "out"))
    with zipfile.ZipFile(result.files_written[0]) as archive:
        root = ET.fromstring(archive.read("project.qde"))
    code_el = next(e for e in root.iter() if _local(e) == "Code" and e.get("name") == "Rent")
    assert [_local(c) for c in code_el] == ["Description", "NoteRef"]


def test_same_named_codes_keep_their_own_memos(tmp_path):
    """The codebook allows one name under two parents. Keyed by name, the
    export merged them: one Dup carried the other's memo and the second Dup
    was missing."""
    from potato.codebook import create_code
    from potato.memos.service import create_memo
    project = "Dup memos"
    task = str(tmp_path)
    a = create_code(task, project=project, name="A", created_by="x", color=None)
    b = create_code(task, project=project, name="B", created_by="x", color=None)
    dup_a = create_code(task, project=project, name="Dup", parent_id=a["id"],
                        created_by="x", color=None)
    dup_b = create_code(task, project=project, name="Dup", parent_id=b["id"],
                        created_by="x", color=None)
    create_memo(task, project=project, code_id=dup_a["id"], body="about A's Dup",
                created_by="alice", visibility="shared")
    create_memo(task, project=project, code_id=dup_b["id"], body="about B's Dup",
                created_by="alice", visibility="shared")
    context = ExportContext(
        config={"annotation_task_name": project, "task_dir": task,
                "item_properties": {"text_key": "text"}},
        annotations=[], items={"i1": {"id": "i1", "text": T1}},
        schemas=[{"annotation_type": "span", "name": "codes", "description": "c",
                  "codebook": True, "labels": ["A", "Dup", "B"]}], output_dir="")
    result = QDPXExporter().export(context, str(tmp_path / "out"))
    with zipfile.ZipFile(result.files_written[0]) as archive:
        root = ET.fromstring(archive.read("project.qde"))
    notes = {n.get("guid"): next(c for c in n if _local(c) == "PlainTextContent").text
             for n in root.iter() if _local(n) == "Note"}

    def memo_under(parent):
        parent_el = next(e for e in root.iter() if _local(e) == "Code" and e.get("name") == parent)
        dup = next(c for c in parent_el if _local(c) == "Code" and c.get("name") == "Dup")
        return [notes[r.get("targetGUID")] for r in dup if _local(r) == "NoteRef"]
    assert memo_under("A") == ["about A's Dup"]
    assert memo_under("B") == ["about B's Dup"]
    guids = [e.get("guid") for e in root.iter() if _local(e) == "Code"]
    assert len(guids) == len(set(guids)) == 4
    assert any("more than one code" in w for w in result.warnings)


def test_deleting_a_code_deletes_the_memos_about_it(tmp_path):
    from potato.codebook import create_code
    from potato.codebook.service import delete_code
    from potato.memos import store as memo_store
    from potato.memos.service import create_memo
    project = "Delete memos"
    task = str(tmp_path)
    parent = create_code(task, project=project, name="Parent", created_by="x", color=None)
    child = create_code(task, project=project, name="Child", parent_id=parent["id"],
                        created_by="x", color=None)
    keep = create_code(task, project=project, name="Keep", created_by="x", color=None)
    for code in (parent, child, keep):
        create_memo(task, project=project, code_id=code["id"], body=code["name"],
                    created_by="alice", visibility="shared")
    delete_code(task, parent["id"], project=project)
    assert memo_store.list_for_code(task, project, parent["id"]) == []
    assert memo_store.list_for_code(task, project, child["id"]) == []
    assert [m["body"] for m in memo_store.list_for_code(task, project, keep["id"])] == ["Keep"]
