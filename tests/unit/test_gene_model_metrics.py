"""Gene models in agreement and model validation: curator against curator
(iaa/gene_models.py), predictors as runs scored against curators
(model_validation/runs.py, labeling_engine/families.GeneModel), and the
interval index that cuts a genome-wide file to a locus."""

import json
import random

import pytest

from potato.labeling_engine.families import SchemeSpec, family_for
from potato.server_utils.iaa.gene_models import gene_model_report

THREE = [[100, 200], [300, 400], [500, 600]]
MOVED = [[100, 200], [310, 400], [500, 600]]


def answer(exons=None, decision="edited", strand="+"):
    if decision == "no_gene":
        return json.dumps({"decision": "no_gene", "transcripts": []})
    return json.dumps({"decision": decision, "transcripts": [
        {"id": "t1", "seqid": "chr1", "strand": strand, "exons": exons, "cds": None}]})


class TestAgreement:
    def test_identical_curators_agree_fully(self):
        out = gene_model_report({"l1": {"a": answer(THREE), "b": {"_data": answer(THREE)}}})
        assert out["mean_agreement"] == 1.0 and out["gene_presence"] == 1.0
        assert all(v["f1"] == 1.0 for v in out["levels"].values())
        assert out["n_items"] == 1 and out["n_pairs"] == 1

    def test_a_moved_acceptor_and_no_gene_against_a_gene(self):
        out = gene_model_report({
            "l1": {"a": answer(THREE), "b": answer(MOVED)},
            "l2": {"a": answer(decision="no_gene"), "b": answer(THREE)},
            "l3": {"a": answer(decision="no_gene"), "b": answer(decision="no_gene")},
        })
        assert out["n_pairs"] == 3 and out["n_both_no_gene"] == 1 and "both answered" in out["note"]
        # Both "no gene" agrees on presence, and has no structure to score.
        assert out["gene_presence"] == pytest.approx(2 / 3)
        # Transcript F1 per pair: 0 (chain broken), 0 (gene vs none).
        assert out["levels"]["transcript"]["f1"] == 0.0 and out["mean_agreement"] == 0.0
        # Introns: pair 1 shares 1 of 2 (F1 0.5), pair 2 none.
        assert out["levels"]["intron"]["f1"] == pytest.approx(0.25)
        # Flat copies for the agreement page, which shows top-level numbers.
        assert out["intron_f1"] == out["levels"]["intron"]["f1"]
        from potato.server_utils.iaa.presentation import metric_scale
        assert {metric_scale(k) for k in ("transcript_f1", "intron_chain_f1", "gene_presence")} == {"raw"}

    def test_unanswered_and_single_curators_are_not_pairs(self):
        out = gene_model_report({"l1": {"a": answer(THREE), "b": json.dumps({"decision": None})},
                                 "l2": {"a": answer(THREE)}})
        assert out["n_pairs"] == 0 and "note" in out

    def test_the_dispatcher_classifies_gene_model(self):
        from potato.server_utils.iaa.dispatcher import SchemaKind, classify_schema
        assert classify_schema({"annotation_type": "gene_model", "name": "g"}) == SchemaKind.GENE_MODEL


class TestFamily:
    def fam(self):
        return family_for(SchemeSpec(name="g", annotation_type="gene_model"))

    def test_payloads_and_loss(self):
        fam = self.fam()
        assert fam.kind == "gene_model"
        gff = ("chr1\tp\tmRNA\t100\t600\t.\t+\t.\tID=t\n"
               + "".join(f"chr1\tp\texon\t{a}\t{b}\t.\t+\t.\tParent=t\n" for a, b in THREE))
        human = fam.human_value({"_data": answer(THREE)})
        for payload in (gff, json.loads(answer(THREE)), json.loads(answer(THREE))["transcripts"]):
            pred = fam.from_payload(payload)
            assert pred.problem is None and fam.correct(pred.value, human)
        moved = fam.from_payload(json.loads(answer(MOVED))).value
        assert fam.loss(moved, human) == 1.0 and not fam.correct(moved, human)
        none = fam.from_payload({"decision": "no_gene", "transcripts": []}).value
        assert none == [] and fam.loss(none, fam.human_value(answer(decision="no_gene"))) == 0.0

    def test_an_unreadable_payload_names_the_problem(self):
        pred = self.fam().from_payload({"transcripts": [{"strand": "+", "exons": [[9, 1]]}]})
        assert pred.value is None and "not a range" in pred.problem

    def test_the_report_levels(self):
        from potato.labeling_engine.families import Predicted
        from potato.model_validation.report import _gene_levels
        fam = self.fam()
        rec = {"pred": Predicted(fam.human_value(answer(MOVED))),
               "humans": {"a": fam.human_value(answer(THREE)),
                          "b": fam.human_value(answer(THREE))}}
        out = _gene_levels([rec])
        assert out["levels"]["exon"]["sensitivity"] == pytest.approx(2 / 3)
        # 2 people x 2 introns, each person weighted 1/2: the item counts once.
        assert out["levels"]["intron"]["n_reference"] == 2
        assert out["people_levels"]["transcript"]["f1"] == 1.0
        assert out["gene_presence"] == 1.0


class _Item:
    def __init__(self, data):
        self.data = data

    def get_data(self):
        return self.data


class _ISM:
    def __init__(self, items):
        self.items = items

    def get_instance_ids(self):
        return list(self.items)

    def get_item(self, iid):
        return _Item(self.items[iid])


def test_predictors_become_runs(tmp_path):
    from potato.model_validation.runs import list_runs, load_run
    media = tmp_path / "media"
    media.mkdir()
    (media / "p.gff3").write_text(
        "chr1\tp\tgene\t100\t600\t.\t+\t.\tID=g\n"
        "chr1\tp\tmRNA\t100\t600\t.\t+\t.\tID=g.t;Parent=g\n"
        + "".join(f"chr1\tp\texon\t{a}\t{b}\t.\t+\t.\tParent=g.t\n" for a, b in THREE))
    config = {"task_dir": str(tmp_path), "media_directory": str(media),
              "annotation_schemes": [{"annotation_type": "gene_model", "name": "g",
                                      "candidate_files": {"pred": "p.gff3"}}]}
    item_gff = ("chr1\tx\tgene\t5000\t5100\t.\t+\t.\tID=x\n"
                "chr1\tx\tmRNA\t5000\t5100\t.\t+\t.\tID=x.t;Parent=x\n"
                "chr1\tx\texon\t5000\t5100\t.\t+\t.\tParent=x.t\n")
    ism = _ISM({"l1": {"locus": "chr1:50-700"},
                "l2": {"locus": "chr1:4000-6000", "gene_models": {"item_pred": item_gff}}})
    keys = {r["key"] for r in list_runs(config, ism)}
    assert {"gene_model:g:pred", "gene_model:g:item_pred"} <= keys
    run = load_run(config, ism, "gene_model:g:pred")
    # Genome-wide: l1 has its gene, l2 has none of its genes, which is "no gene".
    assert run.payloads[("l1", "g")]["transcripts"][0]["exons"] == THREE
    assert run.payloads[("l2", "g")] == {"decision": "no_gene", "transcripts": []}
    item_run = load_run(config, ism, "gene_model:g:item_pred")
    assert set(item_run.payloads) == {("l2", "g")}          # only the item that names it
    with pytest.raises(ValueError):
        load_run(config, ism, "gene_model:g:nobody")
    # A locus on a sequence the file has no gene on at all is not predicted,
    # nor is an item with no locus range to cut the file to.
    ism.items["l3"] = {"locus": "chrX:1-500"}
    ism.items["l4"] = {}
    run = load_run(config, ism, "gene_model:g:pred")
    assert ("l3", "g") not in run.payloads and any("chrX" in n for n in run.notes)
    assert ("l4", "g") not in run.payloads and any("no locus" in n for n in run.notes)


def test_the_index_finds_what_a_scan_finds():
    from potato.genomics.editor import _GeneIndex
    from potato.genomics.gff import Gene
    rng = random.Random(7)
    genes = []
    for n in range(400):
        a = rng.randint(1, 100_000)
        genes.append(Gene(f"g{n}", rng.choice(["chr1", "chr2"]), "+", a, a + rng.randint(0, 5000)))
    index = _GeneIndex(genes)
    for _ in range(300):
        seqid = rng.choice(["chr1", "chr2", "chr3"])
        a = rng.randint(1, 105_000)
        b = a + rng.randint(0, 3000)
        brute = [g for g in genes if g.seqid == seqid and g.start <= b and g.end >= a]
        assert index.overlapping(seqid, a, b) == brute


class TestReviewRound2:
    def test_mostly_empty_loci_do_not_make_a_strong_headline(self):
        rows = {f"e{n}": {"a": answer(decision="no_gene"), "b": answer(decision="no_gene")}
                for n in range(95)}
        rows.update({f"d{n}": {"a": answer(THREE), "b": answer(MOVED)} for n in range(5)})
        out = gene_model_report(rows)
        assert out["mean_agreement"] == 0.0 and out["n_both_no_gene"] == 95
        assert out["levels"]["transcript"]["pooled_f1"] == 0.0

    def test_a_level_neither_side_has_is_not_a_pair(self):
        single = [[100, 200]]
        out = gene_model_report({"s": {"a": answer(single), "b": answer(single)},
                                 "m": {"a": answer(THREE), "b": answer(MOVED)}})
        # Intron chains exist only on the multi-exon locus, where they differ.
        assert out["levels"]["intron_chain"]["f1"] == 0.0
        assert out["levels"]["intron_chain"]["n_pairs"] == 1
        assert out["levels"]["intron_chain"]["pooled_f1"] == 0.0

    def test_each_item_weighs_the_same_whatever_its_people(self):
        from potato.labeling_engine.families import Predicted
        from potato.model_validation.report import _gene_levels
        fam = TestFamily().fam()
        right = fam.human_value(answer(THREE))
        wrong = fam.human_value(answer(MOVED))
        recs = [{"pred": Predicted(right), "humans": {f"p{n}": right for n in range(5)}},
                {"pred": Predicted(wrong), "humans": {"q": right}}]
        assert _gene_levels(recs)["levels"]["transcript"]["f1"] == pytest.approx(0.5)

    def test_gff_text_with_no_transcripts_is_not_a_no_gene_answer(self):
        pred = TestFamily().fam().from_payload("##gff-version 3\nchr1\tp\tregion\t1\t9\t.\t+\t.\tID=r\n")
        assert pred.value is None and "no transcript" in pred.problem
