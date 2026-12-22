"""The gene_model scheme: candidates for an item, the stored answer, the
checks, config validation, and the generated layout (potato/genomics/editor.py,
potato/server_utils/schemas/gene_model.py)."""

import json

import pytest

from potato.genomics import editor
from potato.genomics.gff import reverse_complement, write_fai

# Exon 1: ATG AAA (6), intron GT...AG (8), exon 2: TTT TGA (6), at 3-22.
GENE = "CC" + "ATGAAA" + "GTCCCCAG" + "TTTTGA" + "CC"
PLUS_GFF = ("chr1\tbraker\tgene\t3\t22\t.\t+\t.\tID=g1\n"
            "chr1\tbraker\tmRNA\t3\t22\t.\t+\t.\tID=g1.t1;Parent=g1\n"
            "chr1\tbraker\tCDS\t3\t8\t.\t+\t0\tParent=g1.t1\n"
            "chr1\tbraker\tCDS\t17\t22\t.\t+\t0\tParent=g1.t1\n")


@pytest.fixture
def project(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    seq = GENE + "A" * 200 + reverse_complement(GENE)
    (media / "ref.fa").write_text(">chr1\n" + "\n".join(seq[i:i + 60]
                                                        for i in range(0, len(seq), 60)) + "\n")
    write_fai(str(media / "ref.fa"))
    (media / "braker.gff3").write_text(PLUS_GFF)
    config = {"task_dir": str(tmp_path), "media_directory": str(media)}
    return config, media


def answer(exons, cds=None, strand="+", decision="edited"):
    return {"decision": decision, "based_on": None,
            "transcripts": [{"id": "t1", "seqid": "chr1", "strand": strand,
                             "exons": exons, "cds": cds}]}


class TestAnswer:
    def test_cds_pieces_are_the_exons_cut_to_the_range(self):
        (t,) = editor.answer_transcripts(answer([[3, 8], [17, 22]], [5, 20]))
        assert [c[:2] for c in t.cds] == [(5, 8), (17, 20)]

    def test_no_gene_has_no_transcripts_and_json_text_is_read(self):
        assert editor.answer_transcripts(json.dumps({"decision": "no_gene"})) == []

    @pytest.mark.parametrize("bad,needle", [
        (answer([[8, 3]]), "not a range"),
        (answer([[3, 8]], strand="?"), "strand"),
        (answer([]), "no exons"),
        (answer([[3, 8.5]]), "whole numbers"),
        ({"transcripts": "x"}, "must be a list"),
    ])
    def test_a_bad_answer_names_the_problem(self, bad, needle):
        with pytest.raises(editor.AnswerError, match=needle):
            editor.answer_transcripts(bad)

    def test_the_answered_rule(self):
        from potato.server_utils.annotation_values import ANSWER_KEYS
        rule = ANSWER_KEYS["gene_model"]
        assert rule({"decision": "no_gene", "transcripts": []})
        assert rule(answer([[3, 8]]))
        assert not rule({"decision": None, "transcripts": []})


class TestCandidates:
    def test_genome_wide_files_and_the_item_field_cut_to_the_locus(self, project):
        config, media = project
        scheme = {"candidate_files": {"braker": "braker.gff3"}}
        far = ("chr1\thelixer\tgene\t5000\t6000\t.\t+\t.\tID=far\n"
               "chr1\thelixer\tmRNA\t5000\t6000\t.\t+\t.\tID=far.1;Parent=far\n"
               "chr1\thelixer\texon\t5000\t6000\t.\t+\t.\tParent=far.1\n")
        item = {"locus": "chr1:1-100",
                "gene_models": {"helixer": PLUS_GFF.replace("braker", "helixer") + far}}
        out = editor.candidates(config, scheme, item)
        assert [c["id"] for c in out["candidates"]] == ["braker:g1", "helixer:g1"]
        (t,) = out["candidates"][0]["transcripts"]
        assert t["exons"] == [[3, 8], [17, 22]] and t["cds"] == [3, 22]
        assert out["locus"] == {"seqid": "chr1", "start": 1, "end": 100}

    def test_without_a_locus_the_view_is_the_candidates_and_a_flank(self, project):
        config, _media = project
        out = editor.candidates(config, {"candidate_files": {"b": "braker.gff3"}}, {})
        assert out["locus"] == {"seqid": "chr1", "start": 1, "end": 22 + editor.DEFAULT_FLANK}

    def test_a_path_outside_the_media_folder_is_a_warning_not_a_read(self, project, tmp_path):
        config, _media = project
        (tmp_path / "secret.gff3").write_text(PLUS_GFF)
        warnings = []
        out = editor.candidates(config, {}, {"gene_models": "../secret.gff3"}, warnings)
        assert out["candidates"] == [] and warnings


class TestChecks:
    def test_a_good_model_on_each_strand(self, project):
        config, _media = project
        fasta = editor.reference(config, {"reference": {"fasta": "ref.fa"}})
        offset = len(GENE) + 200
        plus = editor.check_answer(answer([[3, 8], [17, 22]], [3, 22]), fasta)["transcripts"][0]
        lo, hi = offset + 3, offset + 22
        minus = editor.check_answer(answer([[lo, lo + 5], [hi - 5, hi]], [lo, hi], strand="-"),
                                    fasta)["transcripts"][0]
        for c in (plus, minus):
            assert c["issues"] == [] and c["protein"] == "MKF*" and c["protein_length"] == 3

    def test_problems_are_reported(self, project):
        config, _media = project
        fasta = editor.reference(config, {"reference": "ref.fa"})
        # Acceptor moved by one: the intron reads GT..GT? no: ends CA, and the
        # CDS loses a base, so the frame breaks and the start moves.
        c = editor.check_answer(answer([[3, 8], [18, 22]], [4, 22]), fasta)["transcripts"][0]
        texts = " | ".join(i["text"] for i in c["issues"])
        assert "not GT-AG" in texts and "not ATG" in texts and "whole number of codons" in texts
        assert all(i["label"] for i in c["issues"])
        overlap = editor.check_answer(answer([[3, 10], [9, 22]]), None)["transcripts"][0]
        assert overlap["issues"][0]["level"] == "error"

    def test_longest_orf_is_found_in_the_spliced_transcript(self, project):
        config, _media = project
        fasta = editor.reference(config, {"reference": "ref.fa"})
        (t,) = editor.answer_transcripts(answer([[1, 8], [17, 24]]))
        assert editor.longest_orf(t, fasta.fetch, min_codons=1) == [3, 22]


class TestScheme:
    def test_the_layout(self):
        from potato.server_utils.schemas.gene_model import generate_gene_model_layout
        import html as html_lib
        import re
        html, keys = generate_gene_model_layout(
            {"annotation_type": "gene_model", "name": "model", "description": "Curate",
             "sync_viewer": "{{x}}"})
        assert keys == []
        assert 'data-annotation-type="gene_model"' in html
        assert 'class="annotation-data-input"' in html and 'name="model"' in html
        # The config attribute carries no template syntax for Jinja to read,
        # and decodes back to the config.
        attr = re.search(r'data-gm-config="([^"]*)"', html).group(1)
        assert "{" not in attr and "}" not in attr
        cfg = json.loads(html_lib.unescape(attr))
        assert cfg["syncViewer"] == "{{x}}" and cfg["texts"]["isoform"] == "Isoform {n}"

    @pytest.mark.parametrize("scheme,needle", [
        ({"reference": {"fasta": "a.fa", "fai": "x"}}, "unknown key"),
        ({"reference": {}}, "reference.fasta"),
        ({"candidate_files": ["a.gff3"]}, "candidate_files"),
        ({"snap": "yes"}, "true or false"),
        ({"locus_field": ""}, "field name"),
    ])
    def test_config_validation(self, scheme, needle):
        from potato.server_utils.config_module import ConfigValidationError, _validate_gene_model
        with pytest.raises(ConfigValidationError, match=needle):
            _validate_gene_model(scheme, "annotation_schemes[0]")

    def test_a_good_config_passes(self):
        from potato.server_utils.config_module import _validate_gene_model
        _validate_gene_model({"reference": {"fasta": "g.fa"}, "candidate_files": {"b": "b.gff3"},
                              "snap": True, "height": 300}, "s")


class TestJunctions:
    def test_bed_and_star_read_to_the_same_introns(self, project):
        config, media = project
        # The intron 9-16 (1-based) as BED (0-based start) and as STAR.
        (media / "j.bed").write_text("track name=j\nchr1\t8\t16\tj1\t12\t+\n"
                                     "chr1\t5000\t5100\tfar\t3\t+\n")
        (media / "SJ.out.tab").write_text("chr1\t9\t16\t1\t1\t0\t30\t2\t40\n")
        locus = {"seqid": "chr1", "start": 1, "end": 100}
        out = editor.junctions(config, {"junction_files": {"bed": "j.bed"}},
                               {"j": "SJ.out.tab"}, locus)
        assert [(j["start"], j["end"], j["strand"]) for j in out] == [(9, 16, "+")]
        out = editor.junctions(config, {"junction_files": {"bed": "j.bed"},
                                        "junctions_field": "j"}, {"j": "SJ.out.tab"}, locus)
        assert [(j["source"], j["start"], j["end"], j["score"]) for j in out] == \
            [("junctions", 9, 16, 30.0), ("bed", 9, 16, 12.0)]       # best supported first

    def test_a_missing_or_outside_file_is_a_warning(self, project):
        config, _media = project
        warnings = []
        assert editor.junctions(config, {"junction_files": {"x": "../nope.bed"}}, {},
                                {"seqid": "chr1", "start": 1, "end": 9}, warnings) == []
        assert warnings


class TestReviewFindings:
    def test_a_huge_transcript_is_refused_before_any_work(self):
        import time
        t0 = time.perf_counter()
        with pytest.raises(editor.AnswerError, match="exon bases"):
            editor.answer_transcripts(answer([[1, 10 ** 30]]))
        assert time.perf_counter() - t0 < 0.1

    def test_an_unknown_seqid_with_a_cds_is_an_issue_not_a_crash(self, project):
        config, _media = project
        fasta = editor.reference(config, {"reference": "ref.fa"})
        # One exon, so no intron's splice-site lookup meets the bad name first.
        bad = answer([[3, 22]], [3, 22])
        bad["transcripts"][0]["seqid"] = "nochr"
        (c,) = editor.check_answer(bad, fasta)["transcripts"]
        assert any("no sequence named nochr" in i["text"] for i in c["issues"])

    def test_a_cds_outside_the_exons_and_another_sequence_are_reported(self, project):
        config, _media = project
        out = editor.check_answer(answer([[3, 8]], [100, 120]), None, {"seqid": "chr2"})
        texts = " | ".join(i["text"] for i in out["transcripts"][0]["issues"])
        assert "outside every exon" in texts and "on chr1, but the locus is on chr2" in texts

    def test_an_unknown_decision_is_refused(self):
        with pytest.raises(editor.AnswerError, match="decision"):
            editor.answer_transcripts({"decision": "maybe", "transcripts": []})

    def test_orf_ties_go_to_the_leftmost(self, tmp_path):
        from potato.genomics.gff import IndexedFasta, write_fai
        # Two equal ORFs, ATG AAA TAA, in frames 1 and 0: the leftmost wins
        # whatever its frame.
        seq = "C" + "ATGAAATAA" + "CC" + "ATGAAATAA" + "C"
        (tmp_path / "o.fa").write_text(">chr1\n" + seq + "\n")
        write_fai(str(tmp_path / "o.fa"))
        (t,) = editor.answer_transcripts(answer([[1, len(seq)]]))
        assert editor.longest_orf(t, IndexedFasta(str(tmp_path / "o.fa")).fetch,
                                  min_codons=1) == [2, 10]

    def test_without_a_locus_the_candidates_are_capped(self, project, monkeypatch):
        config, media = project
        monkeypatch.setattr(editor, "MAX_CANDIDATES", 2)
        gff = "".join(f"chr1\tp\tgene\t{100 * n + 1}\t{100 * n + 50}\t.\t+\t.\tID=g{n}\n"
                      f"chr1\tp\tmRNA\t{100 * n + 1}\t{100 * n + 50}\t.\t+\t.\tID=t{n};Parent=g{n}\n"
                      f"chr1\tp\texon\t{100 * n + 1}\t{100 * n + 50}\t.\t+\t.\tParent=t{n}\n"
                      for n in range(5))
        warnings = []
        out = editor.candidates(config, {}, {"gene_models": gff}, warnings)
        assert len(out["candidates"]) == 2 and "locus" in warnings[0]


class TestJunctionFormats:
    def test_a_tophat_blocked_bed_line_reads_the_intron_between_the_blocks(self, project):
        config, media = project
        (media / "th.bed").write_text(
            "chr1\t999\t1500\tJUNC1\t10\t+\t999\t1500\t255,0,0\t2\t50,50\t0,451\n")
        (j,) = editor.junctions(config, {"junction_files": {"tophat": "th.bed"}}, {},
                                {"seqid": "chr1", "start": 900, "end": 1600})
        assert (j["start"], j["end"]) == (1050, 1450)

    def test_a_star_line_without_a_strand_column_and_a_list_field(self, project):
        config, media = project
        (media / "s.tab").write_text("chr1\t9\t16\n")
        warnings = []
        (j,) = editor.junctions(config, {"junction_files": {"s": "s.tab"}, "junctions_field": "j"},
                                {"j": ["x"]}, {"seqid": "chr1", "start": 1, "end": 50}, warnings)
        assert (j["start"], j["end"], j["strand"]) == (9, 16, ".")
        assert warnings and "not list" in warnings[0]


class TestReviewRound3:
    def test_a_bed12_line_with_three_blocks_has_two_introns(self, project):
        config, media = project
        (media / "b3.bed").write_text(
            "chr1\t999\t1500\tJ\t5\t+\t999\t1500\t0\t3\t50,50,50,\t0,200,451,\n")
        out = editor.junctions(config, {"junction_files": {"b": "b3.bed"}}, {},
                               {"seqid": "chr1", "start": 900, "end": 1600})
        assert sorted((j["start"], j["end"]) for j in out) == [(1050, 1199), (1250, 1450)]

    def test_the_base_cap_is_for_the_whole_answer(self, monkeypatch):
        monkeypatch.setattr(editor, "MAX_TRANSCRIPT_BASES", 100)
        two = {"decision": "edited", "transcripts": [
            {"id": f"t{n}", "seqid": "chr1", "strand": "+", "exons": [[1, 60]]} for n in range(2)]}
        with pytest.raises(editor.AnswerError, match="in all"):
            editor.answer_transcripts(two)
