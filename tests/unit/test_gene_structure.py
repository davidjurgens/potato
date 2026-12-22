"""gffcompare-style comparison of gene models (potato/genomics/gene_structure.py),
against hand-worked loci."""

import pytest

from potato.genomics.gene_structure import compare, loss
from potato.genomics.gff import Transcript


def tx(exons, strand="+", seqid="chr1", tid="t"):
    return Transcript(tid, "g", seqid, strand, exons=list(exons))


THREE = [(100, 200), (300, 400), (500, 600)]


def test_identical_models_agree_at_every_level():
    out = compare([tx(THREE)], [tx(THREE)])
    for level in ("base", "exon", "intron", "intron_chain", "transcript", "locus"):
        assert (out[level]["sensitivity"], out[level]["precision"]) == (1.0, 1.0), level


def test_a_moved_internal_boundary_breaks_the_chain_but_not_the_bases():
    moved = [(100, 200), (310, 400), (500, 600)]       # acceptor moved 10 bp
    out = compare([tx(THREE)], [tx(moved)])
    # Bases: 303 reference, 293 query, all 293 shared.
    assert out["base"]["sensitivity"] == pytest.approx(293 / 303)
    assert out["base"]["precision"] == 1.0
    # Exons: the first and last match (inner ends unchanged), the middle not.
    assert out["exon"]["matched_reference"] == 2 and out["exon"]["n_reference"] == 3
    # Introns: 201-299 vs 201-309 differ, 401-499 matches.
    assert out["intron"]["sensitivity"] == 0.5
    assert out["intron_chain"]["sensitivity"] == 0.0
    assert out["transcript"]["f1"] == 0.0 and out["locus"]["f1"] == 0.0


def test_the_ends_of_a_transcript_are_not_held_to_one_base():
    longer_utrs = [(50, 200), (300, 400), (500, 700)]
    out = compare([tx(THREE)], [tx(longer_utrs)])
    assert out["exon"]["sensitivity"] == 1.0 and out["transcript"]["f1"] == 1.0


def test_single_exon_genes_match_on_80_percent_overlap():
    assert compare([tx([(100, 199)])], [tx([(110, 199)])])["transcript"]["f1"] == 1.0   # 90%
    assert compare([tx([(100, 199)])], [tx([(150, 199)])])["transcript"]["f1"] == 0.0   # 50%


def test_strand_and_sequence_must_agree():
    assert compare([tx(THREE)], [tx(THREE, strand="-")])["base"]["sensitivity"] == 0.0
    assert compare([tx(THREE)], [tx(THREE, seqid="chr2")])["locus"]["sensitivity"] == 0.0


def test_an_extra_isoform_costs_precision_not_sensitivity():
    iso = [(100, 200), (500, 600)]                      # skips exon 2
    out = compare([tx(THREE)], [tx(THREE, tid="a"), tx(iso, tid="b")])
    assert out["transcript"]["sensitivity"] == 1.0 and out["transcript"]["precision"] == 0.5
    assert out["locus"]["sensitivity"] == 1.0 and out["locus"]["precision"] == 1.0


def test_no_gene_here_from_both_is_agreement():
    out = compare([], [])
    assert out["agree_empty"] and out["transcript"]["f1"] is None
    assert loss([], []) == 0.0 and loss([tx(THREE)], []) == 1.0
    assert loss([tx(THREE)], [tx(THREE)]) == 0.0


def test_a_terminal_exon_end_may_move_100_bases_and_no_further():
    near = [(100, 200), (300, 400), (500, 700)]
    far = [(100, 200), (300, 400), (500, 5600)]
    assert compare([tx(THREE)], [tx(near)])["exon"]["sensitivity"] == 1.0
    out = compare([tx(THREE)], [tx(far)])
    assert out["exon"]["matched_reference"] == 2


def test_a_single_exon_never_matches_part_of_a_multi_exon_model():
    out = compare([tx(THREE)], [tx([(200, 200)])])
    assert out["exon"]["matched_reference"] == 0 and out["exon"]["matched_query"] == 0


def test_touching_exons_are_one_exon():
    out = compare([tx([(1, 10), (11, 20)])], [tx([(1, 20)])])
    assert out["intron"]["n_reference"] == 0 and out["transcript"]["f1"] == 1.0


def test_an_empty_transcript_is_skipped_and_counted():
    out = compare([tx(THREE), Transcript("e", "g", "chr1", "+")], [tx(THREE)])
    assert out["skipped_empty"] == 1 and out["transcript"]["f1"] == 1.0


def test_the_base_level_on_a_long_exon_is_quick():
    import time
    t0 = time.perf_counter()
    out = compare([tx([(1, 2_000_000)])], [tx([(1_000_001, 3_000_000)])])
    assert time.perf_counter() - t0 < 0.5
    assert out["base"]["matched_reference"] == 1_000_000


def test_a_transcript_listed_under_two_genes_counts_once():
    t = tx(THREE)
    out = compare([t, t], [tx(THREE)])
    assert out["transcript"]["n_reference"] == 1 and out["intron_chain"]["n_reference"] == 1
