"""Curated gene models as GFF3 with provenance, and GO terms as GAF
(potato/export/gene_model_exporter.py)."""

import json
import os

import pytest

from potato.export.base import ExportContext
from potato.export.gene_model_exporter import GAFExporter, GeneModelGFF3Exporter
from potato.genomics.gff import gene_models, read_gff

TX = {"id": "A.t1", "seqid": "chr1", "strand": "+", "exons": [[1001, 1130], [1311, 1430]],
      "cds": [1041, 1400]}
ANSWER = {"decision": "edited", "based_on": "braker:A", "transcripts": [TX],
          "edits": [{"op": "move_edge", "by": "ann1", "at": "2026-12-22T10:00:00Z"},
                    {"op": "set_cds", "by": "ann1", "at": "2026-12-22T10:05:00Z"}]}


def record(user, item, answer=None, go=None):
    labels = {}
    if answer is not None:
        labels["gm"] = {"_data": json.dumps(answer)}
    if go:
        labels["go_terms"] = {gid: json.dumps({"obo_id": gid, "label": name, "iri": "",
                                               "ontology_version": "go/2026"})
                              for gid, name in go}
    return {"instance_id": item, "user_id": user, "labels": labels}


def context(tmp_path, annotations, extra_schemes=()):
    schemes = [{"annotation_type": "gene_model", "name": "gm"}] + list(extra_schemes)
    return ExportContext(config={"task_dir": str(tmp_path)}, schemas=schemes,
                         output_dir=str(tmp_path), items={}, annotations=annotations)


class TestGFF3:
    def test_each_curator_gets_a_file_with_provenance(self, tmp_path):
        ctx = context(tmp_path, [record("ann1", "locus_A", ANSWER),
                                 record("ann2", "locus_A", {"decision": "no_gene", "transcripts": []}),
                                 record("ann2", "locus_B", {"transcripts": "junk", "decision": "edited"})])
        result = GeneModelGFF3Exporter().export(ctx, str(tmp_path / "out"),
                                                {"versions": "braker:3.0.8"})
        assert result.success and result.stats == {"genes": 1, "no_gene": 1, "invalid": 1}
        text = (tmp_path / "out" / "gene_models" / "ann1.gff3").read_text()
        (gene,) = gene_models(read_gff(text))
        assert gene.id == "locus_A.g1"
        attrs = gene.attributes
        assert attrs["curator"] == ["ann1"] and attrs["decision"] == ["edited"]
        assert attrs["source_predictor"] == ["braker"] and attrs["predictor_version"] == ["3.0.8"]
        assert attrs["edits"] == ["2"] and attrs["last_edited"] == ["2026-12-22T10:05:00Z"]
        (t,) = gene.transcripts
        assert t.exons == [(1001, 1130), (1311, 1430)]
        assert [c[:2] for c in t.cds] == [(1041, 1130), (1311, 1400)]
        assert "# locus_A: no gene (ann2)" in (tmp_path / "out" / "gene_models" / "ann2.gff3").read_text()
        assert any("not gene models" in w for w in result.warnings)

    def test_agreed_only_writes_a_locus_once(self, tmp_path):
        other = dict(TX, exons=[[1001, 1130], [1320, 1430]])
        ctx = context(tmp_path, [record("a", "L1", ANSWER), record("b", "L1", ANSWER),
                                 record("a", "L2", ANSWER),
                                 record("b", "L2", dict(ANSWER, transcripts=[other]))])
        result = GeneModelGFF3Exporter().export(ctx, str(tmp_path / "out"), {"agreed_only": "true"})
        genes = gene_models(read_gff((tmp_path / "out" / "gene_models.gff3").read_text()))
        assert [g.id for g in genes] == ["L1.g1"] and genes[0].attributes["curator"] == ["a", "b"]
        assert any("left out" in w for w in result.warnings)

    def test_single_layout_keeps_ids_unique(self, tmp_path):
        ctx = context(tmp_path, [record("a", "L1", ANSWER), record("b", "L1", ANSWER)])
        GeneModelGFF3Exporter().export(ctx, str(tmp_path / "out"), {"layout": "single"})
        ids = [g.id for g in gene_models(read_gff((tmp_path / "out" / "gene_models.gff3").read_text()))]
        assert ids == ["a.L1.g1", "b.L1.g1"]


OBO = """format-version: 1.2
data-version: go/2026-12-01
ontology: go

[Term]
id: GO:0005515
name: protein binding
namespace: molecular_function

[Term]
id: GO:0005634
name: nucleus
namespace: cellular_component
"""


GAF_OPTIONS = {"db": "TestDB", "taxon": "taxon:7227", "reference": "PMID:1", "evidence": "IDA"}


def test_gaf_lines_attach_go_terms_to_the_curated_gene(tmp_path):
    (tmp_path / "go.obo").write_text(OBO)
    go_scheme = {"annotation_type": "multiselect", "name": "go_terms", "labels": [],
                 "label_source": {"ontology": "go", "service": "file", "file": "go.obo"}}
    ctx = context(tmp_path, [
        record("ann1", "locus_A", ANSWER, go=[("GO:0005515", "protein binding"),
                                              ("GO:0005634", "nucleus")]),
        record("ann2", "locus_A", {"decision": "no_gene", "transcripts": []},
               go=[("GO:0005515", "protein binding")])], [go_scheme])
    result = GAFExporter().export(ctx, str(tmp_path / "out"), GAF_OPTIONS)
    lines = (tmp_path / "out" / "annotations.gaf").read_text().splitlines()
    assert lines[0] == "!gaf-version: 2.2"
    rows = sorted(l.split("\t") for l in lines if not l.startswith("!"))
    assert len(rows) == 2 and all(len(r) == 17 for r in rows)
    assert [(r[1], r[3], r[4], r[6], r[7], r[8], r[9], r[12]) for r in rows] == [
        ("locus_A.g1", "enables", "GO:0005515", "IDA", "", "F", "", "taxon:7227"),
        ("locus_A.g1", "located_in", "GO:0005634", "IDA", "", "C", "", "taxon:7227")]
    assert any("no gene model" in w for w in result.warnings)


def go_scheme(tmp_path, obo=OBO):
    (tmp_path / "go.obo").write_text(obo)
    return {"annotation_type": "multiselect", "name": "go_terms", "labels": [],
            "label_source": {"ontology": "go", "service": "file", "file": "go.obo"}}


class TestReviewFindings:
    def test_a_line_break_in_a_name_cannot_add_a_gff_line(self, tmp_path):
        ctx = context(tmp_path, [record("a\nb", "L1\nchr9\t.\tgene\t1\t9\t.\t+\t.\tID=x",
                                        {"decision": "no_gene", "transcripts": []})])
        GeneModelGFF3Exporter().export(ctx, str(tmp_path / "out"), {"layout": "single"})
        text = (tmp_path / "out" / "gene_models.gff3").read_text()
        assert all(l.startswith("#") for l in text.splitlines())
        assert gene_models(read_gff(text)) == []

    def test_gaf_ids_match_the_gff3_ids_for_the_same_layout(self, tmp_path):
        ctx = context(tmp_path, [record("a", "L1", ANSWER, go=[("GO:0005515", "protein binding")]),
                                 record("b", "L1", ANSWER, go=[("GO:0005515", "protein binding")])],
                      [go_scheme(tmp_path)])
        GeneModelGFF3Exporter().export(ctx, str(tmp_path / "g"), {"layout": "single"})
        GAFExporter().export(ctx, str(tmp_path / "g"), dict(GAF_OPTIONS, layout="single"))
        gff_ids = {g.id for g in gene_models(read_gff((tmp_path / "g" / "gene_models.gff3").read_text()))}
        gaf_ids = {l.split("\t")[1] for l in (tmp_path / "g" / "annotations.gaf").read_text().splitlines()
                   if not l.startswith("!")}
        assert gaf_ids == gff_ids == {"a.L1.g1", "b.L1.g1"}
        # per_user: one ID for both curators, and one GAF line, not two.
        GAFExporter().export(ctx, str(tmp_path / "p"), GAF_OPTIONS)
        rows = [l for l in (tmp_path / "p" / "annotations.gaf").read_text().splitlines()
                if not l.startswith("!")]
        assert len(rows) == 1

    @pytest.mark.parametrize("bad,needle", [
        ({"evidence": None}, "evidence is required"),
        ({"reference": None}, "reference is required"),
        ({"taxon": "banana"}, "taxon"),
        ({"db": "My DB|x"}, "db must"),
    ])
    def test_gaf_options_are_checked(self, tmp_path, bad, needle):
        ctx = context(tmp_path, [record("a", "L1", ANSWER, go=[("GO:0005515", "x")])],
                      [go_scheme(tmp_path)])
        options = {k: v for k, v in dict(GAF_OPTIONS, **bad).items() if v is not None}
        result = GAFExporter().export(ctx, str(tmp_path / "o"), options)
        assert not result.success and any(needle in e for e in result.errors)

    def test_ic_without_with_warns_and_a_complex_is_part_of(self, tmp_path):
        obo = OBO + """
[Term]
id: GO:0032991
name: protein-containing complex
namespace: cellular_component

[Term]
id: GO:0005840
name: ribosome
namespace: cellular_component
is_a: GO:0032991
"""
        ctx = context(tmp_path, [record("a", "L1", ANSWER, go=[("GO:0005840", "ribosome"),
                                                                ("GO:0005634", "nucleus")])],
                      [go_scheme(tmp_path, obo)])
        result = GAFExporter().export(ctx, str(tmp_path / "o"), dict(GAF_OPTIONS, evidence="IC"))
        rows = {l.split("\t")[4]: l.split("\t")[3] for l in
                (tmp_path / "o" / "annotations.gaf").read_text().splitlines() if not l.startswith("!")}
        assert rows == {"GO:0005840": "part_of", "GO:0005634": "located_in"}
        assert any("with=" in w for w in result.warnings)

    def test_a_non_text_based_on_is_counted_not_a_crash(self, tmp_path):
        ctx = context(tmp_path, [record("a", "L1", dict(ANSWER, based_on=5))])
        result = GeneModelGFF3Exporter().export(ctx, str(tmp_path / "o"))
        assert result.stats["invalid"] == 1

    def test_a_cds_past_the_exons_is_flagged(self, tmp_path):
        from potato.genomics import editor
        clipped = dict(TX, exons=[[1001, 1130]], cds=[1001, 1500])
        (c,) = editor.check_answer({"decision": "edited", "transcripts": [clipped]}, None)["transcripts"]
        assert any("past the ends of the exons" in i["text"] for i in c["issues"])
        ctx = context(tmp_path, [record("a", "L1", dict(ANSWER, transcripts=[clipped]))])
        result = GeneModelGFF3Exporter().export(ctx, str(tmp_path / "o"))
        assert any("cut to the exons" in w for w in result.warnings)

    def test_a_curator_named_like_the_single_file_and_case_twins(self, tmp_path):
        ctx = context(tmp_path, [record("gene_models", "L1", ANSWER), record("A", "L1", ANSWER),
                                 record("a", "L1", ANSWER)])
        result = GeneModelGFF3Exporter().export(ctx, str(tmp_path / "o"))
        names = sorted(os.path.basename(p) for p in result.files_written)
        assert not (tmp_path / "o" / "gene_models.gff3").exists()
        assert len({n.lower() for n in names}) == 3


class TestReviewRound2:
    @pytest.mark.parametrize("bad", [{"evidence": "IC\n"}, {"db": "DB\n"}, {"taxon": "taxon:1\n"},
                                     {"reference": "PMID:1\n"}, {"with": "GO:1\rX"}])
    def test_a_trailing_or_bare_line_break_is_refused(self, tmp_path, bad):
        ctx = context(tmp_path, [record("a", "L1", ANSWER, go=[("GO:0005515", "x")])],
                      [go_scheme(tmp_path)])
        assert not GAFExporter().export(ctx, str(tmp_path / "o"), dict(GAF_OPTIONS, **bad)).success

    def test_a_bare_carriage_return_in_an_id_stays_in_its_cell(self, tmp_path):
        ctx = context(tmp_path, [record("a", "L\rx", ANSWER, go=[("GO:0005515", "x")])],
                      [go_scheme(tmp_path)])
        GAFExporter().export(ctx, str(tmp_path / "o"), GAF_OPTIONS)
        with open(tmp_path / "o" / "annotations.gaf", encoding="utf-8") as fh:   # universal newlines
            rows = [l for l in fh.read().splitlines() if not l.startswith("!")]
        assert len(rows) == 1 and len(rows[0].split("\t")) == 17
