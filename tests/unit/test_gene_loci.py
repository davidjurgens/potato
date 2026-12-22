"""`potato gene-loci`: clustering predictors' genes into loci, queueing them
by disagreement, AED and BUSCO, and writing a project that loads."""

import json
import os

import pytest
import yaml

from potato.genomics.loci import build, cluster, main, score
from potato.genomics.gff import Gene, Transcript

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "..", "examples", "advanced",
                       "gene-model-curation", "media")


def gene(gid, seqid, a, b, exons, strand="+", aed=None):
    t = Transcript(f"{gid}.t", gid, seqid, strand, exons=exons)
    if aed is not None:
        t.attributes["_AED"] = [str(aed)]
    return Gene(gid, seqid, strand, a, b, transcripts=[t])


def test_overlapping_genes_from_any_predictor_are_one_locus():
    loci = cluster({"p": [gene("a", "chr1", 100, 300, [(100, 300)]),
                          gene("c", "chr2", 100, 200, [(100, 200)])],
                    "q": [gene("b", "chr1", 250, 500, [(250, 500)], strand="-")]})
    assert [(l["seqid"], l["start"], l["end"], sorted(l["genes"])) for l in loci] == \
        [("chr1", 100, 500, ["p", "q"]), ("chr2", 100, 200, ["p"])]


def test_the_queue_puts_disagreement_aed_and_busco_first():
    same = [(100, 200), (300, 400)]
    loci = cluster({
        "p": [gene("agree", "chr1", 100, 400, same), gene("differ", "chr1", 1000, 1400, [(1000, 1100), (1300, 1400)]),
              gene("aed", "chr1", 5000, 5400, [(5000, 5400)], aed=0.8)],
        "q": [gene("agree2", "chr1", 100, 400, same), gene("differ2", "chr1", 1000, 1400, [(1000, 1150), (1300, 1400)]),
              gene("aed2", "chr1", 5000, 5400, [(5000, 5400)])]})
    busco = [{"id": "B1", "status": "Complete", "seqid": "chr1", "start": 9000, "end": 9500},
             {"id": "B2", "status": "Complete", "seqid": "chr1", "start": 100, "end": 400}]
    out = score(loci, ["p", "q"], busco)
    order = [(l["start"], l["priority"]) for l in out]
    # BUSCO B1 has no predicted gene: a locus of its own, first. Then the
    # disagreeing locus (loss 1), then AED 0.8 (0.4), then the agreeing one
    # that holds BUSCO B2 (found by both, so no push).
    assert [s for s, _p in order] == [9000, 1000, 5000, 100]
    assert out[0]["reasons"] == ["BUSCO B1 (Complete) has no predicted gene"]
    assert out[1]["disagreement"] == 1.0 and out[2]["max_aed"] == 0.8
    assert out[3]["reasons"] == []


def test_the_project_is_written_and_loads(tmp_path):
    from potato.server_utils.config_module import _validate_gene_model
    busco = tmp_path / "full_table.tsv"
    busco.write_text("# Busco id\tStatus\tSequence\tGene Start\tGene End\tStrand\tScore\tLength\n"
                     "B9\tComplete\tchr1\t10500\t10900\t+\t100\t300\n"
                     "B8\tMissing\n")
    out = tmp_path / "proj"
    assert main(["--reference", os.path.join(EXAMPLE, "genome", "synthetic.fa"),
                 "--predictions", f"braker={EXAMPLE}/predictions/braker.gff3",
                 f"helixer={EXAMPLE}/predictions/helixer.gff3",
                 "--junctions", f"rnaseq={EXAMPLE}/evidence/junctions.bed",
                 "--busco", str(busco), "--curators", "2", "-o", str(out)]) == 0
    config = yaml.safe_load((out / "config.yaml").read_text())
    scheme = config["annotation_schemes"][0]
    _validate_gene_model(scheme, "annotation_schemes[0]")
    assert config["max_annotations_per_item"] == 2
    assert scheme["candidate_files"] == {"braker": "predictions/braker.gff3",
                                         "helixer": "predictions/helixer.gff3"}
    for rel in ("genome/synthetic.fa", "genome/synthetic.fa.fai", "predictions/braker.gff3",
                "evidence/rnaseq.bed"):
        assert (out / "media" / rel).is_file()
    items = [json.loads(l) for l in (out / "data" / "loci.jsonl").read_text().splitlines()]
    # The BUSCO hit no predictor covers comes first, with no candidates.
    assert items[0]["busco"] == ["B9"] and items[0]["predicted_by"] == []
    # Ids from coordinates: stable when a re-run re-ranks the queue.
    assert items[0]["id"] == "chr1_10500_10900"
    assert [i["priority"] for i in items] == sorted((i["priority"] for i in items), reverse=True)
    assert {tuple(i["predicted_by"]) for i in items} >= {("braker", "helixer"), ("helixer",)}


def test_bad_arguments_are_refused(tmp_path, capsys):
    assert main(["--reference", str(tmp_path / "nope.fa"), "--predictions", "x=y.gff3",
                 "-o", str(tmp_path / "o")]) == 2
    assert "not a file" in capsys.readouterr().err
    (tmp_path / "a.gff3").write_text("")
    (tmp_path / "g.fa").write_text(">c\nACGT\n")
    assert main(["--reference", str(tmp_path / "g.fa"), "--predictions",
                 f"a={tmp_path}/a.gff3", f"a={tmp_path}/a.gff3", "-o", str(tmp_path / "o")]) == 2


GFF_A = ("chr1\tp\tgene\t100\t300\t.\t+\t.\tID=a\n"
         "chr1\tp\tmRNA\t100\t300\t.\t+\t.\tID=a.t;Parent=a{aed}\n"
         "chr1\tp\texon\t100\t300\t.\t+\t.\tParent=a.t\n")


def small_project(tmp_path, aed=""):
    src = tmp_path / "in"
    src.mkdir()
    (src / "g.fa").write_text(">chr1\n" + "ACGT" * 100 + "\n>chr2\n" + "A" * 200 + "\n")
    (src / "a.gff3").write_text(GFF_A.format(aed=aed))
    return src


class TestReviewFindings:
    def test_inputs_inside_the_output_are_not_deleted(self, tmp_path):
        proj = tmp_path / "p"
        (proj / "media" / "genome").mkdir(parents=True)
        (proj / "media" / "predictions").mkdir(parents=True)
        (proj / "media" / "genome" / "g.fa").write_text(">chr1\n" + "A" * 400 + "\n")
        (proj / "media" / "predictions" / "A.gff3").write_text(GFF_A.format(aed=""))
        args = ["--reference", str(proj / "media/genome/g.fa"),
                "--predictions", f"A={proj}/media/predictions/A.gff3", "-o", str(proj)]
        assert main(args) == 2                          # not empty: refused
        assert main(args + ["--force"]) == 0
        assert (proj / "media/genome/g.fa").read_text().startswith(">chr1")
        assert "ID=a" in (proj / "media/predictions/A.gff3").read_text()

    @pytest.mark.parametrize("name", ["../../escaped", "a/b", ".hidden"])
    def test_a_name_cannot_leave_the_project(self, tmp_path, name):
        src = small_project(tmp_path)
        assert main(["--reference", str(src / "g.fa"), "--predictions", f"{name}={src}/a.gff3",
                     "-o", str(tmp_path / "o")]) == 2
        assert not (tmp_path / "escaped.gff3").exists()

    def test_names_differing_only_in_case_are_refused(self, tmp_path):
        src = small_project(tmp_path)
        assert main(["--reference", str(src / "g.fa"), "--predictions", f"A={src}/a.gff3",
                     f"a={src}/a.gff3", "-o", str(tmp_path / "o")]) == 2

    def test_the_flank_stops_at_the_end_of_the_sequence(self, tmp_path):
        src = small_project(tmp_path)
        out = build(str(src / "g.fa"), [("p", str(src / "a.gff3"))], str(tmp_path / "o"),
                    flank=5000)
        assert out["items"][0]["locus"] == "chr1:1-400"

    @pytest.mark.parametrize("aed,expected", [(";_AED=nan", None), (";_AED=bad;AED=0.9", 0.9)])
    def test_aed_must_be_a_finite_number(self, tmp_path, aed, expected):
        src = small_project(tmp_path, aed)
        out = build(str(src / "g.fa"), [("p", str(src / "a.gff3"))], str(tmp_path / "o"))
        assert out["items"][0]["max_aed"] == expected
        json.loads((tmp_path / "o" / "data" / "loci.jsonl").read_text().splitlines()[0])

    def test_busco_hits_and_sanitised_names_never_share_an_id(self, tmp_path):
        src = small_project(tmp_path)
        (src / "g.fa").write_text(">chr1\n" + "A" * 400 + "\n>ctg 1\n" + "A" * 400
                                  + "\n>ctg_1\n" + "A" * 400 + "\n")
        (src / "b.gff3").write_text("".join(
            f"{s}\tp\tgene\t10\t50\t.\t+\t.\tID={i}\n{s}\tp\tmRNA\t10\t50\t.\t+\t.\tID={i}.t;Parent={i}\n"
            f"{s}\tp\texon\t10\t50\t.\t+\t.\tParent={i}.t\n" for s, i in (("ctg 1", "x"), ("ctg_1", "y"))))
        busco = tmp_path / "full_table.tsv"
        busco.write_text("B1\tComplete\tchr1\t320\t380\t+\t1\t1\n"
                         "B2\tDuplicated\tchr1\t320\t380\t+\t1\t1\n"
                         "B2\tDuplicated\tchr1\t350\t390\t+\t1\t1\n")
        out = build(str(src / "g.fa"), [("p", str(src / "b.gff3"))], str(tmp_path / "o"),
                    busco=str(busco))
        ids = [i["id"] for i in out["items"]]
        assert len(ids) == len(set(ids))
        busco_items = [i for i in out["items"] if i["busco"]]
        assert len(busco_items) == 1 and busco_items[0]["busco"] == ["B1", "B2", "B2"]

    def test_a_busco_v3_table_is_named_not_misread(self, tmp_path):
        src = small_project(tmp_path)
        busco = tmp_path / "v3.tsv"
        busco.write_text("b1\tComplete\tchr1:2000-2100\t100\t400\n")
        out = build(str(src / "g.fa"), [("p", str(src / "a.gff3"))], str(tmp_path / "o"),
                    busco=str(busco))
        assert not any(i["busco"] for i in out["items"])
        assert any("v3" in w for w in out["warnings"])

    def test_files_are_copied_unless_linked(self, tmp_path):
        src = small_project(tmp_path)
        build(str(src / "g.fa"), [("p", str(src / "a.gff3"))], str(tmp_path / "o"))
        assert not os.path.samefile(src / "a.gff3", tmp_path / "o/media/predictions/p.gff3")
        build(str(src / "g.fa"), [("p", str(src / "a.gff3"))], str(tmp_path / "l"), link=True)
        assert os.path.samefile(src / "a.gff3", tmp_path / "l/media/predictions/p.gff3")
