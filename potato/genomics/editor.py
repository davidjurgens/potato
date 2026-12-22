"""
The server half of the ``gene_model`` scheme: the candidate models an item
offers, the reference bases around it, and the checks a curator sees while
editing.

Candidates come from two places, both GFF3 or GTF:

* ``candidate_files`` on the scheme, ``{source: path}``: one genome-wide
  file per predictor (BRAKER, Helixer, a previous release), read once and
  cut to each item's locus;
* ``candidates_field`` on the item (default ``gene_models``): GFF3 or GTF
  text, a path to a file, a ``{source: text-or-path}`` mapping, or a list of
  ``{"source": ..., "gff": ...}``.

Each gene in the locus is one candidate. RNA-seq junctions, for snapping
exon edges to, come from ``junction_files`` on the scheme (``{name: path}``)
and ``junctions_field`` on the item: BED (an intron per line, 0-based start,
the score column as read support; or TopHat/regtools' two-block lines, where
the intron lies between the blocks) or STAR's ``SJ.out.tab``.

The stored answer is JSON::

    {"decision": "accepted" | "edited" | "no_gene",
     "based_on": "braker:g12" | null,
     "transcripts": [{"id": "t1", "seqid": "chr2", "strand": "+",
                      "exons": [[100, 220], [400, 515]],
                      "cds": [130, 480] | null}],
     "edits": [{"op": "move_edge", "by": "ann1", "at": "2026-12-22T17:01:02Z", ...}]}

``edits`` is the history of the answer: one entry per change, with who made
it and when. The browser records it, so it is a working history for the
people curating, not an audit trail: a client can write anything there.

``cds`` is the coding region's first and last base on the genome (lowest
and highest coordinate, whatever the strand); its pieces are the exons cut
to that range, with phases derived 5' to 3'.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .gff import (GFFError, IndexedFasta, Transcript, cds_sequence, gene_models, read_gff,
                  reverse_complement, splice_sites, translate)

logger = logging.getLogger(__name__)

#: Limits on one answer, so a check request stays cheap.
MAX_TRANSCRIPTS = 50
MAX_EXONS = 500
#: Reference bases sent to the page for splice-site snapping.
MAX_SEQUENCE_WINDOW = 300_000
#: Flank around the candidates when the item names no locus.
DEFAULT_FLANK = 500
#: The longest protein returned by a check.
MAX_PROTEIN = 20_000
#: Exon bases in one transcript, at most: the spliced transcript is built
#: base by base for the reading-frame search. The longest known human
#: transcripts are around 100 kb of exon.
MAX_TRANSCRIPT_BASES = 2_000_000
#: Candidate genes sent for an item with no locus (each is drawn).
MAX_CANDIDATES = 200

DECISIONS = ("accepted", "edited", "no_gene")


class AnswerError(ValueError):
    """A stored or posted answer that is not a gene model."""


# --------------------------------------------------------------------------
# The answer
# --------------------------------------------------------------------------

def _span(value, what: str) -> Tuple[int, int]:
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in value)):
        raise AnswerError(f"{what} must be [start, end], whole numbers")
    a, b = value
    if a < 1 or b < a:
        raise AnswerError(f"{what} [{a}, {b}] is not a range (1-based, end at or after start)")
    return a, b


def transcript_from_json(d: Dict[str, Any], n: int = 1) -> Transcript:
    """A stored transcript as a :class:`~potato.genomics.gff.Transcript`."""
    if not isinstance(d, dict):
        raise AnswerError(f"transcript {n} must be an object")
    strand = d.get("strand")
    if strand not in ("+", "-"):
        raise AnswerError(f"transcript {n}: strand must be + or -")
    exons = d.get("exons")
    if not isinstance(exons, list) or not exons:
        raise AnswerError(f"transcript {n} has no exons")
    if len(exons) > MAX_EXONS:
        raise AnswerError(f"transcript {n} has more than {MAX_EXONS} exons")
    spans = sorted(_span(e, f"transcript {n} exon") for e in exons)
    if sum(b - a + 1 for a, b in spans) > MAX_TRANSCRIPT_BASES:
        raise AnswerError(f"transcript {n} has more than {MAX_TRANSCRIPT_BASES:,} exon bases")
    t = Transcript(str(d.get("id") or f"t{n}"), None, str(d.get("seqid") or ""), strand,
                   exons=spans)
    if d.get("cds") is not None:
        lo, hi = _span(d["cds"], f"transcript {n} cds")
        t.cds = [(max(a, lo), min(b, hi), None) for a, b in spans if a <= hi and b >= lo]
        if t.cds and (lo < spans[0][0] or hi > spans[-1][1]):
            t.attributes["cds_clipped"] = [str(lo), str(hi)]
        if not t.cds:
            # Kept visible to the checks rather than dropped: the curator
            # set a coding region, and it misses every exon.
            t.attributes["cds_outside"] = [str(lo), str(hi)]
    return t


def answer_transcripts(answer: Any) -> List[Transcript]:
    """The transcripts of a stored answer (a dict or its JSON text). A "no
    gene" answer has none."""
    if isinstance(answer, str):
        import json
        try:
            answer = json.loads(answer) if answer.strip() else {}
        except ValueError as exc:
            raise AnswerError(f"the answer is not JSON: {exc}") from None
    if not isinstance(answer, dict):
        raise AnswerError("the answer must be an object")
    if answer.get("decision") not in (None,) + DECISIONS:
        raise AnswerError(f"decision must be one of {', '.join(DECISIONS)}")
    if answer.get("decision") == "no_gene":
        return []
    raw = answer.get("transcripts") or []
    if not isinstance(raw, list):
        raise AnswerError("transcripts must be a list")
    if len(raw) > MAX_TRANSCRIPTS:
        raise AnswerError(f"at most {MAX_TRANSCRIPTS} transcripts")
    out = [transcript_from_json(d, n) for n, d in enumerate(raw, 1)]
    if sum(b - a + 1 for t in out for a, b in t.exons) > MAX_TRANSCRIPT_BASES:
        raise AnswerError(f"the answer has more than {MAX_TRANSCRIPT_BASES:,} exon bases in all")
    return out


def transcript_to_json(t: Transcript) -> Dict[str, Any]:
    out: Dict[str, Any] = {"id": t.id, "seqid": t.seqid, "strand": t.strand,
                           "exons": [list(e) for e in t.spans()]}
    pieces = [(a, b) for a, b, _p in t.cds]
    # The stop codon, when written apart from the CDS (Ensembl GTF), is part
    # of the coding region a curator edits.
    pieces += [(a, b) for a, b in t.stop_codons]
    out["cds"] = [min(a for a, _b in pieces), max(b for _a, b in pieces)] if t.cds else None
    if t.source:
        out["source"] = t.source
    return out


# --------------------------------------------------------------------------
# Candidates
# --------------------------------------------------------------------------

_FILE_CACHE: Dict[str, Tuple[float, int, list]] = {}
_FILE_LOCK = threading.Lock()
#: Parsed files kept, per cache: a study names a few predictor and junction
#: files; a long-running server that has seen many keeps the latest.
_CACHE_FILES = 8


def _remember(cache: Dict[str, Any], path: str, value) -> None:
    """Store under the lock, dropping the oldest entry past the limit."""
    cache.pop(path, None)
    cache[path] = value
    while len(cache) > _CACHE_FILES:
        cache.pop(next(iter(cache)))


class _GeneIndex(list):
    """A file's genes, with a per-sequence index by start for cutting a
    locus out of a genome-wide file without scanning every gene."""

    def __init__(self, genes):
        super().__init__(genes)
        import bisect
        self._bisect = bisect
        self._order = {id(g): n for n, g in enumerate(genes)}
        self.by_seqid: Dict[str, Tuple[List[int], list, int]] = {}
        groups: Dict[str, list] = {}
        for g in genes:
            groups.setdefault(g.seqid, []).append(g)
        for seqid, gs in groups.items():
            gs.sort(key=lambda g: g.start)
            longest = max(g.end - g.start + 1 for g in gs)
            self.by_seqid[seqid] = ([g.start for g in gs], gs, longest)

    def overlapping(self, seqid: str, start: int, end: int) -> list:
        """Genes overlapping ``[start, end]``, in file order."""
        hit = self.by_seqid.get(seqid)
        if not hit:
            return []
        starts, gs, longest = hit
        lo = self._bisect.bisect_left(starts, start - longest)
        hi = self._bisect.bisect_right(starts, end)
        hits = [g for g in gs[lo:hi] if g.end >= start]
        return sorted(hits, key=lambda g: self._order[id(g)])


def _genes_from_file(path: str) -> "_GeneIndex":
    """Genes of a GFF3/GTF file, parsed and indexed once per change of the
    file."""
    st = os.stat(path)
    with _FILE_LOCK:
        hit = _FILE_CACHE.get(path)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
    genes = _GeneIndex(gene_models(read_gff(path)))
    with _FILE_LOCK:
        _remember(_FILE_CACHE, path, (st.st_mtime, st.st_size, genes))
    return genes


def _resolve(config, ref: str, what: str) -> Optional[str]:
    from potato.media.paths import resolve_media_path, resolve_media_url
    from potato.server_utils.item_files import is_sensitive_file
    try:
        path = resolve_media_url(config, ref, context=what)
        if not path:
            _root, path = resolve_media_path(config, ref.lstrip("/"), context=what)
    except (ValueError, OSError):
        return None
    if not path or not os.path.isfile(path) or is_sensitive_file(path, config):
        return None
    return path


def _genes_from_value(config, value) -> list:
    """A GFF value from an item: text, or a path to a file."""
    if not isinstance(value, str) or not value.strip():
        return []
    if "\t" in value:
        return gene_models(read_gff(value if value.endswith("\n") else value + "\n"))
    path = _resolve(config, value.strip(), "gene_model candidates")
    if path is None:
        raise GFFError(f"{value.strip()!r} is not GFF text or a file in the media directory")
    return _genes_from_file(path)


def item_sources(scheme: Dict[str, Any], item: Dict[str, Any]) -> List[Tuple[str, Any]]:
    """``(source name, GFF text or path)`` pairs for an item, the scheme's
    genome-wide files first."""
    out: List[Tuple[str, Any]] = [(str(k), v) for k, v in
                                  (scheme.get("candidate_files") or {}).items()]
    value = (item or {}).get(scheme.get("candidates_field") or "gene_models")
    if isinstance(value, dict):
        out += [(str(k), v) for k, v in value.items()]
    elif isinstance(value, list):
        for n, entry in enumerate(value, 1):
            if isinstance(entry, dict):
                out.append((str(entry.get("source") or f"set{n}"), entry.get("gff")))
    elif value is not None:
        out.append(("candidates", value))
    return out


def _overlaps(gene, seqid: str, start: int, end: int) -> bool:
    return gene.seqid == seqid and gene.start <= end and gene.end >= start


def file_sequences(config, scheme: Dict[str, Any], source: str) -> Optional[set]:
    """The sequences a ``candidate_files`` source has any gene on, or None
    when it cannot be read. A locus on another sequence was never looked at
    by that predictor, which is not the same as it finding no gene there."""
    ref = (scheme.get("candidate_files") or {}).get(source)
    path = _resolve(config, str(ref), "gene_model candidates") if isinstance(ref, str) else None
    if path is None:
        return None
    try:
        return set(_genes_from_file(path).by_seqid)
    except (GFFError, OSError):
        return None


def item_locus(scheme, item) -> Optional[Tuple[str, Optional[int], Optional[int]]]:
    from potato.server_utils.displays.genome_locus_display import parse_locus
    value = (item or {}).get(scheme.get("locus_field") or "locus")
    if not value:
        return None
    try:
        return parse_locus(value)
    except ValueError:
        return None


def candidates(config, scheme: Dict[str, Any], item: Dict[str, Any],
               warnings: Optional[List[str]] = None) -> Dict[str, Any]:
    """The locus and the candidate models for an item: ``{"locus": {seqid,
    start, end}, "candidates": [{id, source, gene_id, transcripts}]}``."""
    warnings = warnings if warnings is not None else []
    locus = item_locus(scheme, item)
    found = []
    for source, value in item_sources(scheme, item):
        try:
            genes = _genes_from_value(config, value)
        except (GFFError, OSError) as exc:
            warnings.append(f"{source}: {exc}")
            continue
        if locus and locus[1] is not None and isinstance(genes, _GeneIndex):
            genes = genes.overlapping(locus[0], locus[1], locus[2] or locus[1])
        for g in genes:
            if locus and locus[1] is not None and not _overlaps(
                    g, locus[0], locus[1], locus[2] or locus[1]):
                continue
            if locus and locus[1] is None and g.seqid != locus[0]:
                continue
            txs = [transcript_to_json(t) for t in g.transcripts if t.start is not None]
            if txs:
                found.append({"id": f"{source}:{g.id}", "source": source, "gene_id": g.id,
                              "seqid": g.seqid, "strand": g.strand, "transcripts": txs})
    if not (locus and locus[1] is not None) and len(found) > MAX_CANDIDATES:
        warnings.append(f"{len(found)} candidate genes and no locus to cut them to; showing "
                        f"the first {MAX_CANDIDATES}. Give each item a locus (locus_field).")
        found = found[:MAX_CANDIDATES]
    if locus and locus[1] is not None:
        seqid, start, end = locus[0], locus[1], locus[2] or locus[1]
        if found:
            start = min([start] + [e[0] for c in found for t in c["transcripts"]
                                   for e in t["exons"]])
            end = max([end] + [e[1] for c in found for t in c["transcripts"]
                               for e in t["exons"]])
    elif found:
        seqid = found[0]["seqid"]
        spans = [e for c in found if c["seqid"] == seqid for t in c["transcripts"]
                 for e in t["exons"]]
        start = max(1, min(a for a, _b in spans) - DEFAULT_FLANK)
        end = max(b for _a, b in spans) + DEFAULT_FLANK
    else:
        return {"locus": None, "candidates": []}
    return {"locus": {"seqid": seqid, "start": start, "end": end}, "candidates": found}


# --------------------------------------------------------------------------
# Reference and checks
# --------------------------------------------------------------------------

_FASTA_CACHE: Dict[str, IndexedFasta] = {}


def reference(config, scheme: Dict[str, Any]) -> Optional[IndexedFasta]:
    """The scheme's reference FASTA, read through its ``.fai``."""
    ref = scheme.get("reference")
    fasta = ref.get("fasta") if isinstance(ref, dict) else ref
    if not fasta:
        return None
    path = _resolve(config, str(fasta), "gene_model reference")
    if path is None:
        return None
    index = None
    if isinstance(ref, dict) and ref.get("index"):
        index = _resolve(config, str(ref["index"]), "gene_model reference index")
    key = f"{path}|{index}"
    if key not in _FASTA_CACHE:
        _FASTA_CACHE[key] = IndexedFasta(path, index)
    return _FASTA_CACHE[key]


def window_sequence(fasta: Optional[IndexedFasta], locus) -> Optional[Dict[str, Any]]:
    """The bases of the locus (and a margin) for snapping, when small enough."""
    if fasta is None or not locus:
        return None
    start, end = max(1, locus["start"] - 2), locus["end"] + 2
    if end - start + 1 > MAX_SEQUENCE_WINDOW:
        return None
    try:
        bases = fasta.fetch(locus["seqid"], start, end)
    except (KeyError, OSError):
        return None
    return {"start": start, "bases": bases.upper()}


def _mrna(t: Transcript, fetch) -> Tuple[str, List[int]]:
    """The spliced transcript 5' to 3', and each base's genome coordinate."""
    coords = [x for a, b in t.spans() for x in range(a, b + 1)]
    seq = "".join(fetch(t.seqid, a, b) for a, b in t.spans()).upper()
    if t.strand == "-":
        return reverse_complement(seq), coords[::-1]
    return seq, coords


def longest_orf(t: Transcript, fetch, min_codons: int = 30) -> Optional[List[int]]:
    """``[lo, hi]`` genome coordinates of the longest ATG-to-stop reading
    frame in the spliced transcript (the stop included), or None."""
    seq, coords = _mrna(t, fetch)
    if len(coords) > 2_000_000:
        return None
    best = None
    stops = ("TAA", "TAG", "TGA")
    for frame in range(3):
        start = None
        for i in range(frame, len(seq) - 2, 3):
            codon = seq[i:i + 3]
            if start is None and codon == "ATG":
                start = i
            elif start is not None and codon in stops:
                # The longest; of equal lengths, the one starting first.
                if best is None or (i + 3 - start, -start) > (best[1] - best[0], -best[0]):
                    best = (start, i + 3)
                start = None
    if best is None or (best[1] - best[0]) // 3 < min_codons:
        return None
    ends = (coords[best[0]], coords[best[1] - 1])
    return [min(ends), max(ends)]


def _text(key: str, **values) -> str:
    """A UI string in the study's ``ui_language`` (``gm_<key>``)."""
    from potato.server_utils.i18n import ui_text
    return ui_text("gm_" + key, **values)


def check_transcript(t: Transcript, fetch: Optional[Callable] = None,
                     locus: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What a curator should look at in one transcript, as ``issues``
    (``{level: error | warning | info, label, text}``), and the protein."""
    issues: List[Dict[str, str]] = []

    def say(level, key, **values):
        issues.append({"level": level, "label": _text("level_" + level),
                       "text": _text("issue_" + key, **values)})
    raw = sorted(t.exons)
    for i in range(len(raw) - 1):
        if raw[i + 1][0] <= raw[i][1] + 1:
            say("error", "overlap", a=i + 1, b=i + 2)
    if locus and t.seqid and t.seqid != locus.get("seqid"):
        say("error", "seqid", seqid=t.seqid, locus=locus.get("seqid"))
    if t.attributes.get("cds_outside"):
        say("error", "cds_outside")
    if t.attributes.get("cds_clipped"):
        say("warning", "cds_clipped")
    out: Dict[str, Any] = {"id": t.id, "issues": issues, "coding": bool(t.cds)}
    if t.cds:
        lo = min(a for a, _b, _p in t.cds)
        hi = max(b for _a, b, _p in t.cds)
        out["cds"] = [lo, hi]
    if fetch is None:
        return out
    try:
        sites = splice_sites(t, fetch)
    except (KeyError, OSError):
        say("error", "no_sequence", seqid=t.seqid)
        return out
    for n, site in enumerate(sites, 1):
        pair = f"{site['donor']}-{site['acceptor']}"
        if site["kind"] == "non-canonical":
            say("warning", "splice", n=n, pair=pair)
        elif site["kind"] == "minor":
            say("info", "minor", n=n, pair=pair)
    if t.cds:
        try:
            seq = cds_sequence(t, fetch).upper()
        except (KeyError, OSError):
            say("error", "no_sequence", seqid=t.seqid)
            return out
        prot = translate(seq)
        body = prot[:-1] if prot.endswith("*") else prot
        if seq[:3] != "ATG":
            say("warning", "start", codon=seq[:3] or "-")
        if not prot.endswith("*"):
            say("warning", "no_stop")
        stops = [i + 1 for i, aa in enumerate(body) if aa == "*"]
        if stops:
            shown = ", ".join(str(s) for s in stops[:5]) + (" ..." if len(stops) > 5 else "")
            say("error", "internal_stop", codons=shown)
        if len(seq) % 3:
            say("warning", "frame", n=len(seq))
        out["protein"] = prot[:MAX_PROTEIN]
        out["protein_length"] = len(body)
    try:
        out["longest_orf"] = longest_orf(t, fetch)
    except (KeyError, OSError):
        out["longest_orf"] = None
    return out


def check_answer(answer: Any, fasta: Optional[IndexedFasta],
                 locus: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Checks for every transcript of an answer; ``locus`` (``{seqid}``) is
    the item's, which every transcript should be on."""
    transcripts = answer_transcripts(answer)
    fetch = fasta.fetch if fasta is not None else None
    return {"transcripts": [check_transcript(t, fetch, locus) for t in transcripts],
            "reference": fasta is not None}


# --------------------------------------------------------------------------
# RNA-seq junctions
# --------------------------------------------------------------------------

_JUNCTION_CACHE: Dict[str, Tuple[float, int, list]] = {}

#: Junctions sent to the page at most, the best supported first.
MAX_JUNCTIONS = 2000


class _JunctionIndex(list):
    """A file's junctions, indexed per sequence by intron start."""

    def __init__(self, rows):
        super().__init__(rows)
        import bisect
        self._bisect = bisect
        self.by_seqid: Dict[str, Tuple[List[int], list, int]] = {}
        groups: Dict[str, list] = {}
        for j in rows:
            groups.setdefault(j["seqid"], []).append(j)
        for seqid, js in groups.items():
            js.sort(key=lambda j: j["start"])
            longest = max(j["end"] - j["start"] + 1 for j in js)
            self.by_seqid[seqid] = ([j["start"] for j in js], js, longest)

    def overlapping(self, seqid: str, start: int, end: int) -> list:
        hit = self.by_seqid.get(seqid)
        if not hit:
            return []
        starts, js, longest = hit
        lo = self._bisect.bisect_left(starts, start - longest)
        hi = self._bisect.bisect_right(starts, end)
        return [j for j in js[lo:hi] if j["end"] >= start]


def _bed_introns(cols: List[str]) -> List[Tuple[int, int]]:
    """1-based inclusive introns of a BED junction line. A BED12 line with
    blocks (TopHat and regtools write two, the read anchors) has an intron in
    each gap between consecutive blocks. A plain line is the intron itself."""
    start0, end0 = int(cols[1]), int(cols[2])
    if len(cols) >= 12 and int(cols[9]) >= 2:
        n = int(cols[9])
        sizes = [int(x) for x in cols[10].strip(",").split(",")][:n]
        offsets = [int(x) for x in cols[11].strip(",").split(",")][:n]
        if len(sizes) != n or len(offsets) != n:
            raise ValueError("blockSizes and blockStarts do not match blockCount")
        return [(start0 + offsets[i] + sizes[i] + 1, start0 + offsets[i + 1])
                for i in range(n - 1)]
    return [(start0 + 1, end0)]


def read_junctions(path: str) -> "_JunctionIndex":
    """Introns from a BED file or STAR's ``SJ.out.tab``, as ``{seqid, start,
    end, strand, score}`` with 1-based inclusive intron coordinates."""
    st = os.stat(path)
    with _FILE_LOCK:
        hit = _JUNCTION_CACHE.get(path)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
    star = path.endswith(".tab")
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip() or line.startswith(("#", "track", "browser")):
                continue
            cols = line.rstrip("\r\n").split("\t")
            try:
                if star:
                    # chrom, intron start, intron end (1-based), strand
                    # (0 undefined, 1 +, 2 -), motif, annotated, unique reads.
                    introns = [(int(cols[1]), int(cols[2]))]
                    strand = {"1": "+", "2": "-"}.get(cols[3] if len(cols) > 3 else "", ".")
                    score = float(cols[6]) if len(cols) > 6 else 0.0
                else:
                    introns = _bed_introns(cols)
                    strand = cols[5] if len(cols) > 5 and cols[5] in ("+", "-") else "."
                    score = float(cols[4]) if len(cols) > 4 and cols[4] not in ("", ".") else 0.0
            except (IndexError, ValueError):
                continue
            for start, end in introns:
                if end >= start >= 1:
                    out.append({"seqid": cols[0], "start": start, "end": end, "strand": strand,
                                "score": score})
    index = _JunctionIndex(out)
    with _FILE_LOCK:
        _remember(_JUNCTION_CACHE, path, (st.st_mtime, st.st_size, index))
    return index


def junctions(config, scheme: Dict[str, Any], item: Dict[str, Any], locus,
              warnings: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """The junctions inside the locus from the scheme's files and the item's."""
    warnings = warnings if warnings is not None else []
    if not locus:
        return []
    sources = [(str(k), v) for k, v in (scheme.get("junction_files") or {}).items()]
    field = scheme.get("junctions_field")
    value = (item or {}).get(field) if field else None
    if isinstance(value, str):
        sources.append(("junctions", value))
    elif isinstance(value, dict):
        sources += [(str(k), v) for k, v in value.items()]
    elif value is not None:
        warnings.append(f"{field}: a junction file path or {{name: path}}, not "
                        f"{type(value).__name__}")
    found = []
    for name, ref in sources:
        path = _resolve(config, str(ref), "gene_model junctions") if isinstance(ref, str) else None
        if path is None:
            warnings.append(f"{name}: {ref!r} is not a junction file in the media directory")
            continue
        try:
            rows = read_junctions(path)
        except OSError as exc:
            warnings.append(f"{name}: {exc}")
            continue
        for j in rows.overlapping(locus["seqid"], locus["start"], locus["end"]):
            found.append(dict(j, source=name))
    found.sort(key=lambda j: -j["score"])
    return found[:MAX_JUNCTIONS]
