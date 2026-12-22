"""
GFF3 and GTF, read and written without a dependency, and the gene models in
them.

A GFF3 file is a list of features (one per line, nine tab-separated columns)
linked into trees by ``ID`` and ``Parent``: a gene has mRNAs, an mRNA has
exons, CDS pieces and UTRs. :func:`read_gff` keeps every line, comments and
directives included, so :func:`write_gff` gives back the same file when
nothing changed: an unedited feature line is written back exactly as read
(escapes, attribute order, line ending, a trailing tab), and the file keeps
its byte-order mark, its CRLF or LF line ends and its last newline or lack
of one. A feature counts as edited once any of its columns or attributes
differs from what was read.

:func:`gene_models` builds :class:`Transcript` objects from the features:
exons in order, introns between them, the CDS with each piece's phase, and
the protein when a reference sequence is given. GTF (``gene_id "x";``
attributes, no ``ID``/``Parent``) is read into the same objects, keyed by
``gene_id`` and ``transcript_id``.

Coordinates are GFF's: 1-based, both ends inclusive.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote

#: Feature types read as a transcript.
TRANSCRIPT_TYPES = ("mRNA", "transcript", "ncRNA", "lnc_RNA", "lncRNA", "tRNA",
                    "rRNA", "snRNA", "snoRNA", "miRNA", "pseudogenic_transcript",
                    "primary_transcript")
GENE_TYPES = ("gene", "pseudogene", "ncRNA_gene", "protein_coding_gene")
EXON_TYPES = ("exon", "pseudogenic_exon")
CDS_TYPES = ("CDS",)
UTR_TYPES = ("five_prime_UTR", "three_prime_UTR", "UTR", "5'UTR", "3'UTR")
STOP_TYPES = ("stop_codon",)

#: Characters GFF3 column 9 escapes (spec, "Column 9").
_RESERVED = ";=&,\t\n\r%"


class GFFError(ValueError):
    """A line that is not GFF3/GTF, with its line number."""


@dataclass
class Feature:
    seqid: str
    source: str
    type: str
    start: int
    end: int
    score: str
    strand: str
    phase: str
    #: Parsed column 9, values unescaped and split on commas.
    attributes: Dict[str, List[str]] = field(default_factory=dict)
    #: Column 9 exactly as read.
    raw_attributes: str = ""
    line_no: int = 0
    edited: bool = False
    #: The whole line as read (without its newline), and the columns it was
    #: read as: written back unchanged while they still match.
    raw_line: Optional[str] = None
    _as_read: Optional[tuple] = field(default=None, repr=False, compare=False)

    def _columns(self) -> tuple:
        return (self.seqid, self.source, self.type, self.start, self.end, self.score,
                self.strand, self.phase,
                tuple((k, tuple(v)) for k, v in self.attributes.items()))

    def is_edited(self) -> bool:
        return self.edited or self.raw_line is None or self._as_read != self._columns()

    @property
    def id(self) -> Optional[str]:
        values = self.attributes.get("ID")
        return values[0] if values else None

    @property
    def parents(self) -> List[str]:
        return list(self.attributes.get("Parent") or [])

    def attr(self, key: str) -> Optional[str]:
        values = self.attributes.get(key)
        return values[0] if values else None

    def set_attr(self, key: str, value) -> None:
        # Edited or not is decided by comparing with what was read, so
        # setting a value back restores the raw line.
        self.attributes[key] = list(value) if isinstance(value, (list, tuple)) else [str(value)]

    def __len__(self) -> int:
        return self.end - self.start + 1


@dataclass
class GFFFile:
    #: In file order: a Feature, or the raw text of a comment, directive or
    #: blank line.
    lines: List[object] = field(default_factory=list)
    gtf: bool = False
    #: ``##FASTA`` and what follows, kept as text.
    fasta: str = ""
    #: How the file was written, so it is written back the same way.
    bom: bool = False
    crlf: bool = False
    final_newline: bool = True

    @property
    def features(self) -> List[Feature]:
        return [x for x in self.lines if isinstance(x, Feature)]


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------

def _parse_gff3_attributes(text: str, line_no: int) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    text = text.strip()
    if text in ("", "."):
        return out
    for part in text.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            # Seen in the wild (a bare flag); kept as a key with no value.
            out[unquote(part)] = []
            continue
        key, value = part.split("=", 1)
        # A key written twice (Parent=a;Parent=b) keeps both values.
        out.setdefault(unquote(key.strip()), []).extend(unquote(v) for v in value.split(","))
    return out


_GTF_ATTR = re.compile(r'\s*([^\s;]+)\s+(?:"((?:[^"\\]|\\.)*)"|([^;]*?))\s*(?:;|$)')


def _parse_gtf_attributes(text: str, line_no: int) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    pos = 0
    text = text.strip()
    if text and not re.search(r"\s", text) and ";" not in text:
        # A bare id (BRAKER's gene and transcript lines): kept, not refused.
        return {"_id": [text]}
    while pos < len(text):
        m = _GTF_ATTR.match(text, pos)
        if not m or m.end() == pos:
            raise GFFError(f"line {line_no}: unreadable GTF attributes near "
                           f"{text[pos:pos + 40]!r}")
        value = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        out.setdefault(m.group(1), []).append(value.replace('\\"', '"'))
        pos = m.end()
    return out


def looks_like_gtf(lines: Iterable[str]) -> bool:
    """True when a feature line carries GTF's ``gene_id "x";`` attributes.
    Any line, not the first: BRAKER's GTF starts with gene and transcript
    lines whose column 9 is a bare id."""
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        cols = line.rstrip("\n").split("\t")
        if len(cols) == 9 and re.search(r'\b(gene_id|transcript_id)\s+"', cols[8]):
            return True
    return False


_WHOLE = re.compile(r"^[0-9]+$")


def read_gff(source, gtf: Optional[bool] = None) -> GFFFile:
    """A GFF3 or GTF file: a path, a file object, or the text itself."""
    if hasattr(source, "read"):
        text = source.read()
    elif isinstance(source, os.PathLike) or (
            isinstance(source, str) and "\n" not in source and os.path.isfile(source)):
        with open(source, encoding="utf-8", newline="") as f:
            text = f.read()
    else:
        text = str(source)
    out = GFFFile()
    if text.startswith("\ufeff"):
        out.bom, text = True, text[1:]
    out.final_newline = text.endswith("\n") or not text
    out.crlf = "\r\n" in text
    lines = text.split("\n")
    if out.final_newline and lines and lines[-1] == "":
        lines.pop()
    if gtf is None:
        gtf = looks_like_gtf(line.rstrip("\r") for line in lines[:2000])
    out.gtf = gtf
    parse_attrs = _parse_gtf_attributes if gtf else _parse_gff3_attributes
    for n, raw in enumerate(lines, 1):
        line = raw[:-1] if raw.endswith("\r") else raw
        if line.startswith("##FASTA"):
            out.fasta = "\n".join(lines[n - 1:]) + ("\n" if out.final_newline else "")
            break
        if not line.strip() or line.startswith("#"):
            out.lines.append(raw)
            continue
        cols = line.split("\t")
        if len(cols) == 10 and cols[9] == "":
            cols.pop()                  # a trailing tab, which some tools write
        if len(cols) != 9:
            raise GFFError(f"line {n}: {len(cols)} columns, a feature has 9")
        if not (_WHOLE.match(cols[3]) and _WHOLE.match(cols[4])):
            raise GFFError(f"line {n}: start and end must be whole numbers")
        start, end = int(cols[3]), int(cols[4])
        if start < 1 or end < start:
            raise GFFError(f"line {n}: start {start} and end {end} are not a range "
                           "(1-based, end at or after start)")
        if cols[6] not in ("+", "-", ".", "?"):
            raise GFFError(f"line {n}: strand {cols[6]!r} is not +, -, . or ?")
        if cols[7] not in ("0", "1", "2", "."):
            raise GFFError(f"line {n}: phase {cols[7]!r} is not 0, 1, 2 or .")
        feat = Feature(
            seqid=cols[0] if gtf else unquote(cols[0]), source=cols[1], type=cols[2],
            start=start, end=end, score=cols[5], strand=cols[6], phase=cols[7],
            attributes=parse_attrs(cols[8], n), raw_attributes=cols[8], line_no=n,
            raw_line=raw)
        feat._as_read = feat._columns()
        out.lines.append(feat)
    return out


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

def _escape(value: str) -> str:
    return "".join(quote(c, safe="") if c in _RESERVED else c for c in str(value))


def format_attributes(attributes: Dict[str, List[str]], gtf: bool = False) -> str:
    if gtf:
        parts = []
        for key, values in attributes.items():
            for v in values or [""]:
                parts.append(f'{key} "{str(v).replace(chr(34), chr(92) + chr(34))}";')
        return " ".join(parts)
    if not attributes:
        return "."
    # ID and Parent first, as the spec's examples and most tools write them.
    order = [k for k in ("ID", "Name", "Alias", "Parent") if k in attributes]
    order += [k for k in attributes if k not in order]
    return ";".join(_escape(k) if not attributes[k] else
                    f"{_escape(k)}={','.join(_escape(v) for v in attributes[k])}"
                    for k in order)


def format_feature(f: Feature, gtf: bool = False, crlf: bool = False) -> str:
    if not f.is_edited():
        return f.raw_line
    col9 = format_attributes(f.attributes, gtf)
    seqid = f.seqid if gtf else "".join(
        quote(c, safe="") if c in "\t\n\r%" or ord(c) < 32 else c for c in f.seqid)
    return "\t".join([seqid, f.source or ".", f.type, str(f.start), str(f.end),
                      f.score or ".", f.strand or ".", f.phase or ".", col9]) + \
        ("\r" if crlf else "")


def write_gff(doc: GFFFile, out=None) -> str:
    """The file as text (also written to *out*, a path or file object, when
    given). Untouched features are written byte for byte as read."""
    parts = [x if isinstance(x, str) else format_feature(x, doc.gtf, doc.crlf)
             for x in doc.lines]
    text = "\n".join(parts)
    if parts and (doc.final_newline or doc.fasta):
        text += "\n"
    text = ("\ufeff" if doc.bom else "") + text + (doc.fasta or "")
    if out is not None:
        if hasattr(out, "write"):
            out.write(text)
        else:
            with open(out, "w", encoding="utf-8", newline="") as f:
                f.write(text)
    return text


# --------------------------------------------------------------------------
# Gene models
# --------------------------------------------------------------------------

@dataclass
class Transcript:
    id: str
    gene_id: Optional[str]
    seqid: str
    strand: str
    type: str = "mRNA"
    #: (start, end), 1-based inclusive, sorted by start.
    exons: List[Tuple[int, int]] = field(default_factory=list)
    #: (start, end, phase), sorted by start; phase as written, or derived.
    cds: List[Tuple[int, int, Optional[int]]] = field(default_factory=list)
    source: str = ""
    attributes: Dict[str, List[str]] = field(default_factory=dict)
    #: ``stop_codon`` features, kept apart: GTF from Ensembl and GENCODE
    #: leaves the stop codon out of the CDS, AUGUSTUS keeps it in.
    stop_codons: List[Tuple[int, int]] = field(default_factory=list)

    def spans(self) -> List[Tuple[int, int]]:
        """The exons merged (touching or overlapping ones joined), or the
        CDS pieces when there are no exons."""
        return _merge(self.exons or [(a, b) for a, b, _p in self.cds])

    @property
    def start(self) -> Optional[int]:
        spans = self.spans()
        return spans[0][0] if spans else None

    @property
    def end(self) -> Optional[int]:
        spans = self.spans()
        return spans[-1][1] if spans else None

    @property
    def introns(self) -> List[Tuple[int, int]]:
        ex = self.spans()
        return [(ex[i][1] + 1, ex[i + 1][0] - 1) for i in range(len(ex) - 1)]

    @property
    def coding(self) -> bool:
        return bool(self.cds)

    def coding_pieces(self) -> List[Tuple[int, int, Optional[int]]]:
        """The CDS with any stop codon written apart from it (Ensembl and
        GENCODE GTF) added, sorted by start; the 5' piece keeps its written
        phase. A stop already inside the CDS (AUGUSTUS) changes nothing."""
        if not self.cds:
            return []
        spans = [(a, b) for a, b, _p in self.cds]
        spans += [(a, b) for a, b in self.stop_codons
                  if not any(c <= a and b <= d for c, d in spans)]
        merged = _merge(spans)
        first = self.cds_in_transcript_order()[0]
        five = merged[-1] if self.strand == "-" else merged[0]
        return [(a, b, first[2] if (a, b) == five else None) for a, b in merged]

    def cds_in_transcript_order(self) -> List[Tuple[int, int, Optional[int]]]:
        return sorted(self.cds, key=lambda c: c[0], reverse=self.strand == "-")

    def derived_phases(self) -> List[int]:
        """Each CDS piece's phase from the pieces before it (5' to 3'): the
        number of bases to drop before the first whole codon. Assumes the
        first piece starts on a codon unless its written phase says not."""
        pieces = self.cds_in_transcript_order()
        out, done = [], None
        for a, b, written in pieces:
            if done is None:
                phase = written if written is not None else 0
                done = -phase
            else:
                phase = (3 - done % 3) % 3
            out.append(phase)
            done += b - a + 1
        return out

    def cds_length(self) -> int:
        return sum(b - a + 1 for a, b, _p in self.cds)


@dataclass
class Gene:
    id: str
    seqid: str
    strand: str
    start: int
    end: int
    transcripts: List[Transcript] = field(default_factory=list)
    source: str = ""
    attributes: Dict[str, List[str]] = field(default_factory=dict)


def _phase(text: str) -> Optional[int]:
    return int(text) if text in ("0", "1", "2") else None


def gene_models(doc: GFFFile) -> List[Gene]:
    """Genes with their transcripts, in file order. A transcript without a
    gene feature becomes its own gene; exons are taken from CDS and UTR
    pieces when a transcript lists none (many predictors write only CDS).

    A feature written over several lines with one ID (GFF3's discontinuous
    features) is one gene or transcript; a transcript with several parents
    (``Parent=g1,g2``) is listed under each of them."""
    feats = doc.features
    if doc.gtf:
        return _gtf_models(feats)
    genes: Dict[str, Gene] = {}
    tx: Dict[str, Transcript] = {}
    order: List[str] = []
    for f in feats:
        if f.type in GENE_TYPES and f.id:
            g = genes.get(f.id)
            if g is None:
                genes[f.id] = Gene(f.id, f.seqid, f.strand, f.start, f.end,
                                   source=f.source, attributes=dict(f.attributes))
                order.append(f.id)
            else:
                g.start, g.end = min(g.start, f.start), max(g.end, f.end)
    for f in feats:
        if f.type not in TRANSCRIPT_TYPES or not f.id or f.id in tx:
            continue
        parents = [p for p in f.parents if p in genes]
        t = Transcript(f.id, parents[0] if parents else f.id, f.seqid, f.strand, type=f.type,
                       source=f.source, attributes=dict(f.attributes))
        tx[f.id] = t
        if not parents:
            genes[f.id] = Gene(f.id, f.seqid, f.strand, f.start, f.end, source=f.source)
            order.append(f.id)
            parents = [f.id]
        for p in parents:
            genes[p].transcripts.append(t)
    utr: Dict[str, List[Tuple[int, int]]] = {}
    for f in feats:
        for p in dict.fromkeys(f.parents):
            t = tx.get(p)
            if t is None:
                continue
            if f.type in EXON_TYPES:
                t.exons.append((f.start, f.end))
            elif f.type in CDS_TYPES:
                t.cds.append((f.start, f.end, _phase(f.phase)))
            elif f.type in UTR_TYPES:
                utr.setdefault(p, []).append((f.start, f.end))
            elif f.type in STOP_TYPES:
                t.stop_codons.append((f.start, f.end))
    for tid, t in tx.items():
        t.cds.sort()
        if not t.exons:
            t.exons = _merge([(a, b) for a, b, _p in t.cds] + utr.get(tid, []))
        t.exons.sort()
    return [genes[g] for g in order]


def _merge(spans: Sequence[Tuple[int, int]]) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _gtf_models(feats: Sequence[Feature]) -> List[Gene]:
    genes: Dict[str, Gene] = {}
    tx: Dict[str, Transcript] = {}
    order: List[str] = []
    for f in feats:
        gid, tid = f.attr("gene_id"), f.attr("transcript_id")
        if not gid:
            continue
        if gid not in genes:
            genes[gid] = Gene(gid, f.seqid, f.strand, f.start, f.end, source=f.source)
            order.append(gid)
        g = genes[gid]
        g.start, g.end = min(g.start, f.start), max(g.end, f.end)
        if not tid:
            continue
        if tid not in tx:
            tx[tid] = Transcript(tid, gid, f.seqid, f.strand, source=f.source)
            g.transcripts.append(tx[tid])
        t = tx[tid]
        if f.type in EXON_TYPES:
            t.exons.append((f.start, f.end))
        elif f.type in CDS_TYPES:
            t.cds.append((f.start, f.end, _phase(f.phase)))
        elif f.type in STOP_TYPES:
            t.stop_codons.append((f.start, f.end))
    for t in tx.values():
        t.exons.sort()
        t.cds.sort()
        if not t.exons:
            t.exons = _merge([(a, b) for a, b, _p in t.cds])
    return [genes[g] for g in order]


# --------------------------------------------------------------------------
# Sequence
# --------------------------------------------------------------------------

_COMPLEMENT = str.maketrans("ACGTURYKMBVDHNSWacgturykmbvdhnsw",
                            "TGCAAYRMKVBHDNSWtgcaayrmkvbhdnsw")
#: IUPAC codes, for codons a single amino acid still covers (GGN is G).
_IUPAC = {"A": "A", "C": "C", "G": "G", "T": "T", "R": "AG", "Y": "CT", "S": "CG",
          "W": "AT", "K": "GT", "M": "AC", "B": "CGT", "D": "AGT", "H": "ACT", "V": "ACG",
          "N": "ACGT"}

_CODONS = {}
for _i, _aa in enumerate("FFLLSSSSYY**CC*WLLLLPPPPHHQQRRRRIIIMTTTTNNKKSSRRVVVVAAAADDEEGGGG"):
    _CODONS["TCAG"[_i // 16] + "TCAG"[(_i // 4) % 4] + "TCAG"[_i % 4]] = _aa


def reverse_complement(seq: str) -> str:
    return seq.translate(_COMPLEMENT)[::-1]


def _codon(codon: str) -> str:
    aa = _CODONS.get(codon)
    if aa:
        return aa
    try:
        options = {_CODONS[a + b + c] for a in _IUPAC[codon[0]] for b in _IUPAC[codon[1]]
                   for c in _IUPAC[codon[2]]}
    except KeyError:
        return "X"
    return options.pop() if len(options) == 1 else "X"


def translate(cds: str) -> str:
    """The standard code. A codon with IUPAC ambiguity codes translates when
    every reading gives one amino acid (GGN is G, TAR a stop), else X; RNA's
    U reads as T."""
    cds = cds.upper().replace("U", "T")
    return "".join(_codon(cds[i:i + 3]) for i in range(0, len(cds) - 2, 3))


def cds_sequence(t: Transcript, fetch: Callable[[str, int, int], str]) -> str:
    """The coding sequence, 5' to 3', minus the first piece's phase.
    ``fetch(seqid, start, end)`` returns the reference bases (1-based,
    inclusive), as an indexed FASTA reader does."""
    pieces = t.cds_in_transcript_order()
    seq = "".join(fetch(t.seqid, a, b) for a, b, _p in t.coding_pieces())
    if t.strand == "-":
        seq = reverse_complement(seq)
    first_phase = pieces[0][2] if pieces and pieces[0][2] is not None else 0
    return seq[first_phase:]


def protein(t: Transcript, fetch) -> str:
    return translate(cds_sequence(t, fetch))


def splice_sites(t: Transcript, fetch) -> List[Dict[str, object]]:
    """Each intron's donor and acceptor dinucleotides, 5' to 3' on the
    transcript's strand, and whether they are the canonical GT-AG (GC-AG and
    AT-AC are noted as known minor forms)."""
    out = []
    for a, b in t.introns:
        left, right = fetch(t.seqid, a, a + 1).upper(), fetch(t.seqid, b - 1, b).upper()
        if t.strand == "-":
            donor, acceptor = reverse_complement(right), reverse_complement(left)
        else:
            donor, acceptor = left, right
        kind = {("GT", "AG"): "canonical", ("GC", "AG"): "minor",
                ("AT", "AC"): "minor"}.get((donor, acceptor), "non-canonical")
        out.append({"intron": (a, b), "donor": donor, "acceptor": acceptor, "kind": kind})
    return out


def coding_checks(t: Transcript, fetch) -> Dict[str, object]:
    """What a curator wants to know about a coding model: start and stop
    codons, internal stops, a length that is not whole codons, and the
    splice sites."""
    if not t.cds:
        return {"coding": False, "splice_sites": splice_sites(t, fetch)}
    seq = cds_sequence(t, fetch).upper()
    prot = translate(seq)
    body = prot[:-1] if prot.endswith("*") else prot
    return {"coding": True,
            "starts_with_atg": seq[:3] == "ATG",
            "ends_with_stop": prot.endswith("*"),
            "internal_stops": [i + 1 for i, aa in enumerate(body) if aa == "*"],
            "whole_codons": len(seq) % 3 == 0,
            "protein_length": len(body),
            "splice_sites": splice_sites(t, fetch)}


# --------------------------------------------------------------------------
# Writing models
# --------------------------------------------------------------------------

def model_features(gene: Gene, source: str = "Potato",
                   extra: Optional[Dict[str, List[str]]] = None) -> List[Feature]:
    """A gene and its transcripts as GFF3 features: gene, then per transcript
    the mRNA (or its type), exons, CDS pieces with their phases (derived
    5' to 3'), and the UTRs between the exons and the CDS. ``extra`` adds
    attributes to the gene and each transcript (provenance)."""
    def feature(ftype, start, end, strand, phase, attrs):
        f = Feature(gene.seqid, source, ftype, start, end, ".", strand, phase,
                    attributes=attrs, edited=True)
        return f
    extra = extra or {}
    out = [feature("gene", gene.start, gene.end, gene.strand, ".",
                   dict({"ID": [gene.id]}, **extra))]
    for t in gene.transcripts:
        if t.start is None:
            continue                    # nothing to place
        out.append(feature(t.type or "mRNA", t.start, t.end, t.strand, ".",
                           dict({"ID": [t.id], "Parent": [gene.id]}, **extra)))
        for n, (a, b) in enumerate(t.exons, 1):
            out.append(feature("exon", a, b, t.strand, ".",
                               {"ID": [f"{t.id}.exon{n}"], "Parent": [t.id]}))
        if t.cds:
            # GFF3 keeps the stop codon inside the CDS; a GTF read leaves it
            # apart, so it is folded back in before phases and UTRs.
            coding = Transcript(t.id, t.gene_id, t.seqid, t.strand, cds=t.coding_pieces())
            phases = dict(zip([(a, b) for a, b, _p in coding.cds_in_transcript_order()],
                              coding.derived_phases()))
            for a, b, _p in coding.cds:
                out.append(feature("CDS", a, b, t.strand, str(phases[(a, b)]),
                                   {"ID": [f"{t.id}.cds"], "Parent": [t.id]}))
            lo, hi = coding.cds[0][0], coding.cds[-1][1]
            five, three = ("five_prime_UTR", "three_prime_UTR") if t.strand != "-" \
                else ("three_prime_UTR", "five_prime_UTR")
            for a, b in t.exons:
                if a < lo:
                    out.append(feature(five, a, min(b, lo - 1), t.strand, ".",
                                       {"Parent": [t.id]}))
                if b > hi:
                    out.append(feature(three, max(a, hi + 1), b, t.strand, ".",
                                       {"Parent": [t.id]}))
    return out


# --------------------------------------------------------------------------
# Reference sequence
# --------------------------------------------------------------------------

class IndexedFasta:
    """Random access to a FASTA file through its ``.fai`` index (samtools
    faidx's: name, length, offset, bases per line, bytes per line).
    ``fetch(seqid, start, end)`` returns the bases, 1-based inclusive, as
    :func:`cds_sequence` expects."""

    def __init__(self, fasta: str, index: Optional[str] = None):
        self.path = fasta
        self.index: Dict[str, Tuple[int, int, int, int]] = {}
        with open(index or fasta + ".fai", encoding="utf-8") as fh:
            for line in fh:
                cols = line.rstrip("\n").split("\t")
                if len(cols) < 5:
                    continue
                name, length, offset, bases, width = cols[:5]
                self.index[name] = (int(length), int(offset), int(bases), int(width))

    def fetch(self, seqid: str, start: int, end: int) -> str:
        if seqid not in self.index:
            raise KeyError(f"{seqid} is not in {os.path.basename(self.path)}.fai")
        length, offset, bases, width = self.index[seqid]
        start, end = max(1, start), min(length, end)
        if end < start:
            return ""
        first = offset + (start - 1) // bases * width + (start - 1) % bases
        last = offset + (end - 1) // bases * width + (end - 1) % bases
        with open(self.path, "rb") as fh:
            fh.seek(first)
            chunk = fh.read(last - first + 1)
        return chunk.decode("ascii", "replace").replace("\n", "").replace("\r", "")

    __call__ = fetch


def write_fai(fasta: str) -> str:
    """Write ``<fasta>.fai`` for a FASTA file (as ``samtools faidx`` would)
    and return its path. Within a sequence every line but the last must be
    the same length, with no blank line before more sequence; anything else
    cannot be indexed, and raises ValueError, as samtools does."""
    entries = []
    with open(fasta, "rb") as fh:
        name, length, offset, bases, width, pos = None, 0, 0, 0, 0, 0
        short = False               # a line shorter than the first was seen
        for n, raw in enumerate(fh, 1):
            if raw.startswith(b">"):
                if name is not None:
                    entries.append((name, length, offset, bases, width))
                words = raw[1:].split()
                if not words:
                    raise ValueError(f"{fasta} line {n}: a header without a name")
                name = words[0].decode("utf-8", "replace")
                length, offset, bases, width, short = 0, pos + len(raw), 0, 0, False
            elif name is None:
                if raw.strip():
                    raise ValueError(f"{fasta} line {n}: sequence before the first header")
            else:
                stripped = raw.rstrip(b"\r\n")
                if stripped:
                    if short:
                        raise ValueError(f"{fasta} line {n}: lines of different lengths in "
                                         f"{name}; reformat it (e.g. samtools faidx)")
                    if not bases:
                        bases, width = len(stripped), len(raw)
                    elif len(stripped) > bases or (len(stripped) == bases and raw.endswith(b"\n")
                                                   and len(raw) != width):
                        raise ValueError(f"{fasta} line {n}: lines of different lengths in "
                                         f"{name}; reformat it (e.g. samtools faidx)")
                    elif len(stripped) < bases:
                        short = True
                    length += len(stripped)
                else:
                    short = True
            pos += len(raw)
        if name is not None:
            entries.append((name, length, offset, bases, width))
    out = fasta + ".fai"
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("".join(f"{n}\t{l}\t{o}\t{b}\t{w}\n" for n, l, o, b, w in entries))
    return out
