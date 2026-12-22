"""
Build the synthetic genome and predictions for the gene-model-curation example.

    python examples/advanced/gene-model-curation/generate_data.py

Writes, under this folder:

* media/genome/synthetic.fa and its .fai: one 12 kb sequence holding two
  genes, both with GT-AG introns, an ATG start and a stop codon;
* media/predictions/braker.gff3 and helixer.gff3: two predictors' calls,
  which disagree on purpose (see below);
* media/evidence/junctions.bed: the introns RNA-seq would support;
* data/loci.json: three loci to curate.

What the predictors get wrong:

* gene A (+ strand, 4 exons): braker has it right; helixer moves exon 3's
  start 6 bases into the intron, off the AG, and misses exon 4's end.
* gene B (- strand, 3 exons, and an isoform skipping exon 2): braker has
  the long isoform only; helixer has both, but starts the CDS late.
* locus C: helixer calls a short single-exon gene in sequence with no
  start codon in frame; braker calls nothing. The answer is "no gene".

The sequence is random apart from the genes (seeded, so the files are the
same on every run).
"""

import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
rng = random.Random(20261222)
STOPS = {"TAA", "TAG", "TGA"}
SENSE = [a + b + c for a in "ACGT" for b in "ACGT" for c in "ACGT"
         if a + b + c not in STOPS and a + b + c != "ATG"]


def rand(n):
    return "".join(rng.choice("ACGT") for _ in range(n))


def complement(seq):
    return seq.translate(str.maketrans("ACGT", "TGCA"))[::-1]


def intron(n):
    return "GT" + rand(n - 4) + "AG"


def gene(utr5, cds_pieces, utr3, intron_lengths):
    """A plus-strand gene: the exons (5' UTR + first CDS piece, ...), each
    CDS piece's length in bases. Returns (sequence, exons, cds) in local
    1-based coordinates."""
    total = sum(cds_pieces)
    assert total % 3 == 0
    cds = "ATG" + "".join(rng.choice(SENSE) for _ in range(total // 3 - 2)) + "TGA"
    seq, exons, pos, used = "", [], 1, 0
    for i, piece in enumerate(cds_pieces):
        part = cds[used:used + piece]
        used += piece
        exon = (rand(utr5) if i == 0 else "") + part + (rand(utr3) if i == len(cds_pieces) - 1 else "")
        exons.append((pos, pos + len(exon) - 1))
        seq += exon
        pos += len(exon)
        if i < len(intron_lengths):
            seq += intron(intron_lengths[i])
            pos += intron_lengths[i]
    cds_start = exons[0][0] + utr5
    cds_end = exons[-1][1] - utr3
    return seq, exons, (cds_start, cds_end)


def gff_gene(source, gid, strand, isoforms):
    """GFF3 lines; *isoforms* is a list of (tid, exons, (cds_lo, cds_hi))."""
    lo = min(e[0] for _t, ex, _c in isoforms for e in ex)
    hi = max(e[1] for _t, ex, _c in isoforms for e in ex)
    out = [f"chr1\t{source}\tgene\t{lo}\t{hi}\t.\t{strand}\t.\tID={gid}"]
    for tid, exons, (clo, chi) in isoforms:
        out.append(f"chr1\t{source}\tmRNA\t{exons[0][0]}\t{exons[-1][1]}\t.\t{strand}\t.\t"
                   f"ID={tid};Parent={gid}")
        pieces = [(max(a, clo), min(b, chi)) for a, b in exons if a <= chi and b >= clo]
        order = pieces[::-1] if strand == "-" else pieces
        done, phases = 0, {}
        for a, b in order:
            phases[(a, b)] = (3 - done % 3) % 3
            done += b - a + 1
        for n, (a, b) in enumerate(exons, 1):
            out.append(f"chr1\t{source}\texon\t{a}\t{b}\t.\t{strand}\t.\tID={tid}.exon{n};Parent={tid}")
        for a, b in pieces:
            out.append(f"chr1\t{source}\tCDS\t{a}\t{b}\t.\t{strand}\t{phases[(a, b)]}\t"
                       f"ID={tid}.cds;Parent={tid}")
    return out


def shift(exons, offset):
    return [(a + offset, b + offset) for a, b in exons]


def main():
    # Gene A, plus strand, at 1001.
    a_seq, a_exons, a_cds = gene(40, [90, 120, 84, 66], 60, [180, 240, 150])
    # Gene B, built on the plus strand, then reverse-complemented.
    b_plus, b_exons_plus, b_cds_plus = gene(30, [99, 81, 120], 45, [200, 260])
    genome = rand(1000) + a_seq
    a_off = 1000
    genome += rand(4800 - len(genome))
    b_off = len(genome)
    genome += complement(b_plus)
    L = len(b_plus)
    b_exons = sorted((b_off + L - e + 1, b_off + L - s + 1) for s, e in b_exons_plus)
    b_cds = (b_off + L - b_cds_plus[1] + 1, b_off + L - b_cds_plus[0] + 1)
    genome += rand(9000 - len(genome))
    # Locus C: random sequence with no ATG for a while.
    c_start = len(genome) + 1
    c_seq = "".join(rng.choice([x for x in SENSE if x != "ATG"]) for _ in range(120))
    genome += c_seq + rand(12000 - len(genome) - len(c_seq))

    a_exons = shift(a_exons, a_off)
    a_cds = (a_cds[0] + a_off, a_cds[1] + a_off)

    os.makedirs(os.path.join(HERE, "media", "genome"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "media", "predictions"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "media", "evidence"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    fa = os.path.join(HERE, "media", "genome", "synthetic.fa")
    with open(fa, "w") as fh:
        fh.write(">chr1 synthetic\n")
        fh.write("".join(genome[i:i + 60] + "\n" for i in range(0, len(genome), 60)))
    with open(fa + ".fai", "w") as fh:
        fh.write(f"chr1\t{len(genome)}\t{len('>chr1 synthetic') + 1}\t60\t61\n")

    # B's isoform 2 skips exon 2 (the middle one): its CDS keeps the frame
    # because the middle CDS piece is 81 bases, whole codons.
    b_iso2 = [b_exons[0], b_exons[2]]
    braker = ["##gff-version 3"]
    braker += gff_gene("braker", "A", "+", [("A.t1", a_exons, a_cds)])
    braker += gff_gene("braker", "B", "-", [("B.t1", b_exons, b_cds)])
    helixer = ["##gff-version 3"]
    a_bad = list(a_exons)
    a_bad[2] = (a_bad[2][0] + 6, a_bad[2][1])
    a_bad[3] = (a_bad[3][0], a_bad[3][1] - 40)
    helixer += gff_gene("helixer", "Sp_chr1_000001", "+",
                        [("Sp_chr1_000001.1", a_bad, (a_cds[0], a_cds[1] - 40 - 1))])
    late = (b_cds[0], b_cds[1] - 30)            # minus strand: a later start is a lower end
    helixer += gff_gene("helixer", "Sp_chr1_000002", "-",
                        [("Sp_chr1_000002.1", b_exons, late),
                         ("Sp_chr1_000002.2", b_iso2, late)])
    helixer += gff_gene("helixer", "Sp_chr1_000003", "+",
                        [("Sp_chr1_000003.1", [(c_start + 10, c_start + 309)],
                          (c_start + 10, c_start + 309))])
    for name, lines in (("braker", braker), ("helixer", helixer)):
        with open(os.path.join(HERE, "media", "predictions", f"{name}.gff3"), "w") as fh:
            fh.write("\n".join(lines) + "\n")
    with open(os.path.join(HERE, "media", "evidence", "junctions.bed"), "w") as fh:
        for exons, name in ((a_exons, "A"), (b_exons, "B"), (b_iso2, "B.alt")):
            for (s1, e1), (s2, _e2) in zip(exons, exons[1:]):
                fh.write(f"chr1\t{e1}\t{s2 - 1}\t{name}_junction\t50\n")

    import json
    loci = [
        {"id": "locus_A", "locus": f"chr1:{a_exons[0][0] - 100}-{a_exons[-1][1] + 100}",
         "note": "Locus A. The predictors disagree on exons 3 and 4."},
        {"id": "locus_B", "locus": f"chr1:{b_exons[0][0] - 100}-{b_exons[-1][1] + 100}",
         "note": "Locus B, minus strand. Is there a second isoform, and where does the CDS start?"},
        {"id": "locus_C", "locus": f"chr1:{c_start - 200}-{c_start + 520}",
         "note": "Locus C. One predictor calls a gene here."},
    ]
    with open(os.path.join(HERE, "data", "loci.json"), "w") as fh:
        json.dump(loci, fh, indent=2)
        fh.write("\n")
    print("wrote", fa, "and predictions for", len(loci), "loci")


if __name__ == "__main__":
    main()
