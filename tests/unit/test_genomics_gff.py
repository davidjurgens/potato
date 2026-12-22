"""GFF3/GTF reading and writing, gene models, the indexed FASTA reader,
translation and splice-site checks (potato/genomics/gff.py)."""

import pytest

from potato.genomics.gff import (GFFError, IndexedFasta, gene_models, model_features,
                                 protein, read_gff, splice_sites, coding_checks, translate,
                                 write_fai, write_gff, reverse_complement)

# BRAKER3's GFF3 shape: gene, mRNA, then exon/CDS/intron and codon features.
BRAKER = """##gff-version 3
# BRAKER3 v3.0.8
chr1\tAUGUSTUS\tgene\t11\t60\t0.9\t+\t.\tID=g1;
chr1\tAUGUSTUS\tmRNA\t11\t60\t0.9\t+\t.\tID=g1.t1;Parent=g1;
chr1\tAUGUSTUS\tstart_codon\t11\t13\t.\t+\t0\tParent=g1.t1;
chr1\tAUGUSTUS\texon\t11\t25\t.\t+\t.\tParent=g1.t1;
chr1\tAUGUSTUS\tCDS\t11\t25\t0.95\t+\t0\tID=g1.t1.cds;Parent=g1.t1;
chr1\tAUGUSTUS\tintron\t26\t45\t1\t+\t.\tParent=g1.t1;
chr1\tAUGUSTUS\texon\t46\t60\t.\t+\t.\tParent=g1.t1;
chr1\tAUGUSTUS\tCDS\t46\t60\t0.95\t+\t0\tID=g1.t1.cds;Parent=g1.t1;
chr1\tAUGUSTUS\tstop_codon\t58\t60\t.\t+\t0\tParent=g1.t1;
"""

# Helixer's shape: UTRs and CDS under the mRNA, no exon lines here.
HELIXER = """##gff-version 3
chr2\tHelixer\tgene\t100\t400\t.\t-\t.\tID=Sp_chr2_000001
chr2\tHelixer\tmRNA\t100\t400\t.\t-\t.\tID=Sp_chr2_000001.1;Parent=Sp_chr2_000001
chr2\tHelixer\tthree_prime_UTR\t100\t149\t.\t-\t.\tID=Sp_chr2_000001.1.3UTR;Parent=Sp_chr2_000001.1
chr2\tHelixer\tCDS\t150\t200\t.\t-\t1\tID=Sp_chr2_000001.1.CDS.2;Parent=Sp_chr2_000001.1
chr2\tHelixer\tCDS\t301\t360\t.\t-\t0\tID=Sp_chr2_000001.1.CDS.1;Parent=Sp_chr2_000001.1
chr2\tHelixer\tfive_prime_UTR\t361\t400\t.\t-\t.\tID=Sp_chr2_000001.1.5UTR;Parent=Sp_chr2_000001.1
"""

BRAKER_GTF = """chr1\tAUGUSTUS\tgene\t11\t60\t.\t+\t.\tg1
chr1\tAUGUSTUS\ttranscript\t11\t60\t.\t+\t.\tg1.t1
chr1\tAUGUSTUS\texon\t11\t25\t.\t+\t.\ttranscript_id "g1.t1"; gene_id "g1";
chr1\tAUGUSTUS\tCDS\t11\t25\t.\t+\t0\ttranscript_id "g1.t1"; gene_id "g1";
chr1\tAUGUSTUS\texon\t46\t60\t.\t+\t.\ttranscript_id "g1.t1"; gene_id "g1";
chr1\tAUGUSTUS\tCDS\t46\t60\t.\t+\t0\ttranscript_id "g1.t1"; gene_id "g1";
"""


class TestRoundTrip:
    @pytest.mark.parametrize("text", [BRAKER, HELIXER, BRAKER_GTF])
    def test_an_untouched_file_comes_back_byte_for_byte(self, text):
        assert write_gff(read_gff(text)) == text

    def test_column_nine_escapes_survive_and_an_edit_rewrites_only_that_line(self):
        text = ("chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a;Note=one%3B two%2C three;Dbxref=GO:1,GO:2\n"
                "chr1\tx\tgene\t20\t29\t.\t+\t.\tID=b\n")
        doc = read_gff(text)
        a, b = doc.features
        assert a.attributes["Note"] == ["one; two, three"]
        assert a.attributes["Dbxref"] == ["GO:1", "GO:2"]
        b.set_attr("curator", "ann=1;x")
        out = write_gff(doc).splitlines()
        assert out[0] == text.splitlines()[0]
        assert out[1].endswith("ID=b;curator=ann%3D1%3Bx")

    def test_fasta_section_and_comments_are_kept(self):
        text = "##gff-version 3\n#c\nchr1\tx\tgene\t1\t9\t.\t+\t.\tID=a\n##FASTA\n>chr1\nACGT\n"
        assert write_gff(read_gff(text)) == text

    @pytest.mark.parametrize("line,needle", [
        ("chr1\tx\tgene\t9\t1\t.\t+\t.\tID=a", "not a range"),
        ("chr1\tx\tgene\t1\t9\t.\t*\t.\tID=a", "strand"),
        ("chr1\tx\tgene\t1\t9\t.\t+\t3\tID=a", "phase"),
        ("chr1\tx\tgene\t1\t9", "columns"),
    ])
    def test_bad_lines_name_the_problem(self, line, needle):
        with pytest.raises(GFFError, match=needle):
            read_gff(line + "\n")


class TestModels:
    def test_braker_gff3(self):
        (gene,) = gene_models(read_gff(BRAKER))
        (t,) = gene.transcripts
        assert t.exons == [(11, 25), (46, 60)] and t.introns == [(26, 45)]
        assert t.cds == [(11, 25, 0), (46, 60, 0)] and t.derived_phases() == [0, 0]

    def test_helixer_exons_come_from_cds_and_utrs_on_the_minus_strand(self):
        (gene,) = gene_models(read_gff(HELIXER))
        (t,) = gene.transcripts
        assert t.exons == [(100, 200), (301, 400)]
        # 5' to 3' on the minus strand: 301-360 (60 bases, phase 0), then
        # 150-200: 60 is whole codons, so it starts on a codon too.
        assert t.derived_phases() == [0, 0]

    def test_braker_gtf_reads_into_the_same_model(self):
        assert gene_models(read_gff(BRAKER_GTF))[0].transcripts[0].exons == [(11, 25), (46, 60)]

    def test_writing_a_model_and_reading_it_back(self):
        (gene,) = gene_models(read_gff(HELIXER))
        feats = model_features(gene, extra={"curator": ["ann1"]})
        from potato.genomics.gff import GFFFile
        again = gene_models(read_gff(write_gff(GFFFile(lines=feats))))[0]
        (t, u) = gene.transcripts[0], again.transcripts[0]
        assert (u.exons, [c[:2] for c in u.cds]) == (t.exons, [c[:2] for c in t.cds])
        assert again.attributes["curator"] == ["ann1"]
        kinds = [f.type for f in feats]
        assert kinds.count("five_prime_UTR") == 1 and kinds.count("three_prime_UTR") == 1


def fasta(tmp_path, seq, width=10):
    path = tmp_path / "ref.fa"
    path.write_text(">chr1 test\n" + "\n".join(seq[i:i + width]
                                              for i in range(0, len(seq), width)) + "\n")
    write_fai(str(path))
    return IndexedFasta(str(path))


class TestSequence:
    def test_the_index_reads_across_line_breaks(self, tmp_path):
        seq = "".join("ACGT"[i % 4] for i in range(95))
        ref = fasta(tmp_path, seq)
        assert ref.fetch("chr1", 8, 23) == seq[7:23]
        assert ref.fetch("chr1", 90, 200) == seq[89:]
        with pytest.raises(KeyError):
            ref.fetch("chr9", 1, 2)

    def test_a_two_exon_gene_on_each_strand(self, tmp_path):
        # Exon 1: ATG AAA (6), intron GT...AG (8), exon 2: TTT TGA (6).
        plus = "CC" + "ATGAAA" + "GTCCCCAG" + "TTTTGA" + "CC"
        ref = fasta(tmp_path, plus + reverse_complement(plus))
        gff = ("chr1\tt\tmRNA\t3\t22\t.\t+\t.\tID=p\n"
               "chr1\tt\tCDS\t3\t8\t.\t+\t0\tParent=p\n"
               "chr1\tt\tCDS\t17\t22\t.\t+\t0\tParent=p\n"
               # The same gene, reverse-complemented, at 25-48 on the minus strand.
               "chr1\tt\tmRNA\t27\t46\t.\t-\t.\tID=m\n"
               "chr1\tt\tCDS\t27\t32\t.\t-\t0\tParent=m\n"
               "chr1\tt\tCDS\t41\t46\t.\t-\t0\tParent=m\n")
        genes = gene_models(read_gff(gff))
        p, m = genes[0].transcripts[0], genes[1].transcripts[0]
        assert protein(p, ref.fetch) == "MKF*" == protein(m, ref.fetch)
        for t in (p, m):
            (site,) = splice_sites(t, ref.fetch)
            assert (site["donor"], site["acceptor"], site["kind"]) == ("GT", "AG", "canonical")
        checks = coding_checks(p, ref.fetch)
        assert checks["starts_with_atg"] and checks["ends_with_stop"]
        assert checks["internal_stops"] == [] and checks["whole_codons"]

    def test_an_internal_stop_is_reported(self):
        assert translate("ATGTAAGGGTGA") == "M*G*"

    def test_a_non_canonical_splice_site(self, tmp_path):
        ref = fasta(tmp_path, "CCATGAAAATCCCCACTTTTGACC")
        (t,) = gene_models(read_gff("chr1\tt\tmRNA\t3\t22\t.\t+\t.\tID=p\n"
                                    "chr1\tt\texon\t3\t8\t.\t+\t.\tParent=p\n"
                                    "chr1\tt\texon\t17\t22\t.\t+\t.\tParent=p\n"))[0].transcripts
        assert splice_sites(t, ref.fetch)[0]["kind"] == "minor"     # AT-AC


class TestReviewFindings:
    @pytest.mark.parametrize("text", [
        "chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a\r\nchr1\tx\tgene\t5\t9\t.\t+\t.\tID=b\r\n",
        "chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a",                       # no final newline
        "﻿##gff-version 3\nchr1\tx\tgene\t1\t9\t.\t+\t.\t\n",   # BOM, empty column 9
        "a%3Bb\tx\tgene\t1\t9\t.\t+\t.\tID=a\na%b\tx\tgene\t1\t9\t.\t+\t.\tID=b\n",
        "chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a\t\n",                    # trailing tab
        "chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a\r\n##FASTA\r\n>chr1\r\nACGT",
    ])
    def test_every_byte_comes_back(self, text):
        assert write_gff(read_gff(text)) == text

    def test_a_path_round_trip_keeps_crlf(self, tmp_path):
        path = tmp_path / "a.gff3"
        path.write_bytes(b"chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a\r\n")
        out = tmp_path / "b.gff3"
        write_gff(read_gff(path), out)
        assert out.read_bytes() == path.read_bytes()

    def test_an_edit_on_a_crlf_file_keeps_crlf_and_a_moved_end_counts_as_an_edit(self):
        doc = read_gff("chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a\r\n")
        doc.features[0].end = 20
        assert write_gff(doc) == "chr1\tx\tgene\t1\t20\t.\t+\t.\tID=a\r\n"

    def test_a_coordinate_with_an_underscore_is_refused(self):
        with pytest.raises(GFFError, match="whole numbers"):
            read_gff("chr1\tx\tgene\t1_0\t20\t.\t+\t.\tID=a\n")

    def test_a_repeated_id_is_one_transcript_and_two_parents_list_it_twice(self):
        text = ("chr1\tx\tgene\t1\t100\t.\t+\t.\tID=g1\n"
                "chr1\tx\tgene\t1\t100\t.\t+\t.\tID=g2\n"
                "chr1\tx\tmRNA\t1\t50\t.\t+\t.\tID=t1;Parent=g1,g2\n"
                "chr1\tx\tmRNA\t60\t100\t.\t+\t.\tID=t1;Parent=g1,g2\n"
                "chr1\tx\texon\t1\t50\t.\t+\t.\tParent=t1\n"
                "chr1\tx\texon\t60\t100\t.\t+\t.\tParent=t1\n")
        g1, g2 = gene_models(read_gff(text))
        assert len(g1.transcripts) == 1 and g1.transcripts[0] is g2.transcripts[0]
        assert g1.transcripts[0].exons == [(1, 50), (60, 100)]

    def test_a_key_written_twice_keeps_both_values(self):
        (f,) = read_gff("chr1\tx\texon\t1\t9\t.\t+\t.\tParent=a;Parent=b\n").features
        assert f.parents == ["a", "b"]

    def test_touching_exons_have_no_intron_and_an_empty_transcript_has_no_span(self):
        from potato.genomics.gff import Transcript
        assert Transcript("t", "g", "c", "+", exons=[(1, 10), (11, 20), (15, 30)]).introns == []
        assert Transcript("t", "g", "c", "+").start is None

    def test_a_gtf_stop_codon_outside_the_cds_is_translated(self, tmp_path):
        # Ensembl/GENCODE GTF: the CDS stops before TGA; stop_codon holds it.
        ref = fasta(tmp_path, "CCATGAAATTTTGACC")
        gtf = ('chr1\tx\tCDS\t3\t11\t.\t+\t0\tgene_id "g"; transcript_id "t";\n'
               'chr1\tx\tstop_codon\t12\t14\t.\t+\t0\tgene_id "g"; transcript_id "t";\n')
        (t,) = gene_models(read_gff(gtf))[0].transcripts
        assert protein(t, ref.fetch) == "MKF*"
        # AUGUSTUS keeps the stop inside the CDS: not added twice.
        t.cds = [(3, 14, 0)]
        assert protein(t, ref.fetch) == "MKF*"

    def test_ambiguity_codes_and_rna(self):
        assert translate("GGNTARAUG") == "G*M"
        assert translate("NNN") == "X"
        assert reverse_complement("AUG") == "CAT"

    @pytest.mark.parametrize("text", [">\nACGT\n", ">x\nACGT\n\nACGT\n", ">x\nACGT\nAC\nACGT\n",
                                      ">x\nACGT\nACGTA\n", "ACGT\n>x\nAC\n"])
    def test_a_fasta_that_cannot_be_indexed_is_refused(self, tmp_path, text):
        path = tmp_path / "bad.fa"
        path.write_text(text)
        with pytest.raises(ValueError):
            write_fai(str(path))

    def test_a_fasta_whose_last_line_has_no_newline_is_indexed(self, tmp_path):
        path = tmp_path / "ok.fa"
        path.write_text(">x\nACGT\nACGT")
        write_fai(str(path))
        assert IndexedFasta(str(path)).fetch("x", 3, 6) == "GTAC"


def test_a_gtf_stop_codon_is_written_inside_the_gff3_cds_on_both_strands():
    from potato.genomics.gff import GFFFile
    for strand, cds, stop in (("+", (1, 9), (10, 12)), ("-", (4, 12), (1, 3))):
        gtf = (f'chr1\tx\texon\t1\t20\t.\t{strand}\t.\tgene_id "g"; transcript_id "t";\n'
               f'chr1\tx\tCDS\t{cds[0]}\t{cds[1]}\t.\t{strand}\t0\tgene_id "g"; transcript_id "t";\n'
               f'chr1\tx\tstop_codon\t{stop[0]}\t{stop[1]}\t.\t{strand}\t0\tgene_id "g"; '
               'transcript_id "t";\n')
        feats = model_features(gene_models(read_gff(gtf))[0])
        cds_lines = [(f.start, f.end) for f in feats if f.type == "CDS"]
        assert cds_lines == [(1, 12)], strand
        utr = [(f.start, f.end) for f in feats if "UTR" in f.type]
        assert utr == ([(13, 20)] if strand == "+" else [(13, 20)])


def test_setting_a_value_back_restores_the_raw_line():
    text = "chr1\tx\tgene\t1\t9\t.\t+\t.\tID=a;Note=x%2Cy\n"
    doc = read_gff(text)
    f = doc.features[0]
    f.set_attr("Note", "z")
    assert write_gff(doc) != text
    f.set_attr("Note", "x,y")
    assert write_gff(doc) == text
