"""
Build a gene-model curation project from a genome and its predictors.

    potato gene-loci --reference genome.fa \\
        --predictions braker=braker.gff3 helixer=helixer.gff3 \\
        [--junctions rnaseq=SJ.out.tab] [--busco full_table.tsv] \\
        [--curators 2] [--flank 200] [--limit 500] -o project/

Every predictor's genes are clustered into loci (genes that overlap on a
sequence, from any predictor and either strand, are one locus), and each
locus becomes an item. Items are written most-needing-a-curator first, which
is the order Potato's default assignment hands them out in:

* **disagreement**: the mean, over pairs of predictors, of 1 - transcript-
  level F1 (``genomics/gene_structure.py``), a predictor with no gene at the
  locus counting as "no gene";
* **AED**: the highest annotation edit distance (MAKER's ``_AED``, or
  ``AED``) of a transcript at the locus, when the files carry one;
* **BUSCO**: with ``--busco`` (a ``full_table.tsv`` from a genome-mode run,
  which has coordinates), a conserved gene that some predictor has no gene
  over is pushed up, and one that every predictor missed becomes a locus of
  its own with no candidates.

Each item carries ``priority`` and ``reasons`` (what put it where it is),
so the order can be explained to the curators. Item ids come from the
locus's coordinates (``chr1_1001_2030``), so a re-run that only re-ranks the
loci keeps the answers given on them; a new prediction that widens or merges
a locus changes its id, so rebuild into a fresh project, or before anyone
annotates. The files are copied into the project's media folder
(``--link`` hard-links them instead, which saves the space and shares later
edits to the originals), and the reference gets a ``.fai`` when it has none.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import re
import shutil
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .gff import GFFError, gene_models, read_gff, write_fai

#: How much each signal adds to an item's priority. Disagreement is 0..1;
#: a BUSCO gene missed by every predictor outranks any disagreement.
BUSCO_MISSED_BY_SOME = 0.5
BUSCO_MISSED_BY_ALL = 2.0
AED_WEIGHT = 0.5


def _aed(t) -> Optional[float]:
    for key in ("_AED", "AED", "aed"):
        values = t.attributes.get(key)
        if values:
            try:
                value = float(values[0])
            except ValueError:
                continue
            if math.isfinite(value):
                return value
    return None


def read_busco(path: str, warnings: List[str],
               sequences: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
    """BUSCO hits with coordinates (genome mode): ``{id, status, seqid,
    start, end}``. Missing BUSCOs have no coordinates and are counted. With
    ``sequences`` (name -> length), a hit on a sequence the genome does not
    have is skipped: that is how a BUSCO v3 table, whose third column is
    ``chr1:2000-2100``, shows."""
    out = []
    missing = no_coords = unknown = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            cols = line.rstrip("\r\n").split("\t")
            status = cols[1] if len(cols) > 1 else ""
            if status == "Missing":
                missing += 1
                continue
            try:
                a, b = int(cols[3]), int(cols[4])
            except (IndexError, ValueError):
                no_coords += 1
                continue
            if sequences is not None and cols[2] not in sequences:
                unknown += 1
                continue
            out.append({"id": cols[0], "status": status, "seqid": cols[2],
                        "start": min(a, b), "end": max(a, b)})
    if no_coords:
        warnings.append(f"{no_coords} BUSCO row(s) have no genome coordinates (a protein-mode "
                        "run?) and were not placed")
    if missing:
        warnings.append(f"{missing} BUSCO(s) are missing from the genome itself and were skipped")
    if unknown:
        warnings.append(f"{unknown} BUSCO row(s) name a sequence the genome does not have and "
                        "were skipped. BUSCO v3 writes the location as one column "
                        "(chr1:2000-2100); give a v4 or v5 full_table.tsv")
    return out


def cluster(genes_by_source: Dict[str, list]) -> List[Dict[str, Any]]:
    """Loci: ``{seqid, start, end, genes: {source: [Gene]}}``, overlapping
    genes from any source and strand merged, in genome order."""
    flat = sorted(((g.seqid, g.start, g.end, src, g)
                   for src, genes in genes_by_source.items() for g in genes),
                  key=lambda x: (x[0], x[1], x[2]))
    loci: List[Dict[str, Any]] = []
    for seqid, start, end, src, g in flat:
        if loci and loci[-1]["seqid"] == seqid and start <= loci[-1]["end"]:
            cur = loci[-1]
            cur["end"] = max(cur["end"], end)
        else:
            cur = {"seqid": seqid, "start": start, "end": end, "genes": {}}
            loci.append(cur)
        cur["genes"].setdefault(src, []).append(g)
    return loci


def score(loci: List[Dict[str, Any]], sources: Sequence[str],
          busco: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Priority and reasons for each locus; BUSCO hits outside every locus
    become loci of their own."""
    from .gene_structure import loss
    by_seqid: Dict[str, List[Dict[str, Any]]] = {}
    for locus in loci:
        by_seqid.setdefault(locus["seqid"], []).append(locus)
    extra: List[Dict[str, Any]] = []
    for hit in sorted(busco, key=lambda h: (h["seqid"], h["start"], h["end"])):
        hits = [l for l in by_seqid.get(hit["seqid"], [])
                if l["start"] <= hit["end"] and l["end"] >= hit["start"]]
        for l in hits:
            l.setdefault("busco", []).append(hit)
        if hits:
            continue
        # BUSCO hits no predictor covers: overlapping ones (a Duplicated row,
        # the same gene twice) are one locus.
        last = extra[-1] if extra else None
        if last and last["seqid"] == hit["seqid"] and hit["start"] <= last["end"]:
            last["end"] = max(last["end"], hit["end"])
            last["busco"].append(hit)
        else:
            extra.append({"seqid": hit["seqid"], "start": hit["start"], "end": hit["end"],
                          "genes": {}, "busco": [hit]})
    out = []
    for locus in loci + extra:
        txs = {src: [t for g in locus["genes"].get(src, []) for t in g.transcripts
                     if t.start is not None] for src in sources}
        pairs = list(itertools.combinations(sources, 2))
        disagreement = (sum(loss(txs[a], txs[b]) for a, b in pairs) / len(pairs)) if pairs else 0.0
        reasons = []
        priority = disagreement
        if pairs and disagreement > 0:
            reasons.append(f"predictors disagree ({disagreement:.2f})")
        absent = [s for s in sources if not txs[s]]
        if absent and len(absent) < len(sources):
            reasons.append("no gene from " + ", ".join(absent))
        aeds = [a for ts in txs.values() for t in ts for a in [_aed(t)] if a is not None]
        if aeds:
            priority += AED_WEIGHT * max(aeds)
            reasons.append(f"AED {max(aeds):.2f}")
        for hit in locus.get("busco", []):
            missed = [s for s in sources
                      if not any(t.seqid == hit["seqid"] and t.start <= hit["end"]
                                 and t.end >= hit["start"] for t in txs[s])]
            if missed and len(missed) == len(sources):
                priority += BUSCO_MISSED_BY_ALL
                reasons.append(f"BUSCO {hit['id']} ({hit['status']}) has no predicted gene")
            elif missed:
                priority += BUSCO_MISSED_BY_SOME
                reasons.append(f"BUSCO {hit['id']} missed by " + ", ".join(missed))
        out.append(dict(locus, priority=round(priority, 4), disagreement=round(disagreement, 4),
                        max_aed=max(aeds) if aeds else None, reasons=reasons))
    out.sort(key=lambda l: (-l["priority"], l["seqid"], l["start"]))
    return out


def _place(src: str, dest: str, link: bool = False) -> None:
    """Copy *src* to *dest* (hard-link it with *link*, falling back to a
    copy). Written under a temporary name and moved into place, and never
    when *dest* already is *src*: removing the destination first would
    delete an input that sits where the project puts it."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest) and os.path.samefile(src, dest):
        return
    tmp = dest + ".potato-tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    if link:
        try:
            os.link(src, tmp)
        except OSError:
            shutil.copy2(src, tmp)
    else:
        shutil.copy2(src, tmp)
    os.replace(tmp, dest)


_NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*$")


def _named(values: Iterable[str], what: str) -> List[Tuple[str, str]]:
    out = []
    for v in values or []:
        name, sep, path = v.partition("=")
        if not sep:
            name, path = os.path.splitext(os.path.basename(v))[0], v
        if not name or not path:
            raise ValueError(f"{what} {v!r}: give NAME=PATH")
        # The name becomes a file name in the project: letters, digits, _ - .
        if not _NAME.match(name):
            raise ValueError(f"{what} name {name!r}: use letters, digits, _, - and . only")
        out.append((name, path))
    names = [n.lower() for n, _p in out]
    if len(set(names)) != len(names):
        # Case-insensitive: on macOS and Windows A.gff3 and a.gff3 are one file.
        raise ValueError(f"{what}: each name once, ignoring case "
                         f"({', '.join(n for n, _p in out)})")
    return out


def _lengths(reference: str) -> Optional[Dict[str, int]]:
    from potato.server_utils.displays.genome_locus_display import fai_lengths
    try:
        return fai_lengths(reference + ".fai")
    except (OSError, ValueError):
        return None


def build(reference: str, predictions: Sequence[Tuple[str, str]], out_dir: str, *,
          junctions: Sequence[Tuple[str, str]] = (), busco: Optional[str] = None,
          curators: int = 1, flank: int = 200, limit: Optional[int] = None,
          title: str = "Gene model curation", link: bool = False,
          force: bool = False) -> Dict[str, Any]:
    """Write the project; returns ``{"items", "warnings", "config"}``."""
    import yaml
    warnings: List[str] = []
    if os.path.isdir(out_dir) and os.listdir(out_dir) and not force:
        raise ValueError(f"{out_dir} is not empty; give a new folder, or --force to write "
                         "over its config and data (annotation_output is kept)")
    if not predictions:
        raise ValueError("give at least one --predictions NAME=FILE")
    genes = {}
    for name, path in predictions:
        try:
            genes[name] = gene_models(read_gff(path))
        except (GFFError, OSError) as exc:
            raise ValueError(f"{name}: {exc}") from None
        if not genes[name]:
            warnings.append(f"{name}: no genes in {path}")
    media = os.path.join(out_dir, "media")
    ref_name = os.path.basename(reference)
    ref_dest = os.path.join(media, "genome", ref_name)
    _place(reference, ref_dest, link)
    if os.path.exists(reference + ".fai"):
        _place(reference + ".fai", ref_dest + ".fai", link)
    else:
        write_fai(ref_dest)
    lengths = _lengths(ref_dest)

    hits = read_busco(busco, warnings, lengths) if busco else []
    loci = score(cluster(genes), [n for n, _p in predictions], hits)
    if limit is not None:
        loci = loci[:limit]
    candidate_files = {}
    for name, path in predictions:
        rel = f"predictions/{name}{os.path.splitext(path)[1] or '.gff3'}"
        _place(path, os.path.join(media, rel), link)
        candidate_files[name] = rel
    junction_files = {}
    for name, path in junctions:
        rel = f"evidence/{name}{os.path.splitext(path)[1] or '.bed'}"
        _place(path, os.path.join(media, rel), link)
        junction_files[name] = rel

    items = []
    used: Dict[str, int] = {}
    for locus in loci:
        start, end = max(1, locus["start"] - flank), locus["end"] + flank
        if lengths and locus["seqid"] in lengths:
            end = min(end, lengths[locus["seqid"]])
        sources = sorted(locus["genes"])
        # From the coordinates, not the queue position: a re-run that only
        # re-ranks the loci keeps the answers, which are kept by item id.
        base = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{locus['seqid']}_{locus['start']}_{locus['end']}")
        used[base] = used.get(base, 0) + 1
        item_id = base if used[base] == 1 else f"{base}_{used[base]}"
        items.append({
            "id": item_id,
            "locus": f"{locus['seqid']}:{start}-{end}",
            "note": (f"{locus['seqid']}:{start:,}-{end:,}. "
                     + ("; ".join(locus["reasons"]) if locus["reasons"] else "the predictors agree")
                     + "."),
            "priority": locus["priority"], "disagreement": locus["disagreement"],
            "max_aed": locus["max_aed"], "predicted_by": sources,
            "busco": [h["id"] for h in locus.get("busco", [])],
            "reasons": locus["reasons"]})
    os.makedirs(os.path.join(out_dir, "data"), exist_ok=True)
    with open(os.path.join(out_dir, "data", "loci.jsonl"), "w", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(i) + "\n" for i in items))

    tracks = [{"name": name, "url": rel} for name, rel in junction_files.items()]
    tracks += [{"name": name, "url": rel} for name, rel in candidate_files.items()]
    scheme: Dict[str, Any] = {
        "annotation_type": "gene_model", "name": "gene_model",
        "description": "What is the gene at this locus?",
        "reference": {"fasta": f"genome/{ref_name}"},
        "candidate_files": candidate_files, "locus_field": "locus", "sync_viewer": "locus",
        "label_requirement": {"required": True}}
    if junction_files:
        scheme["junction_files"] = junction_files
    config: Dict[str, Any] = {
        "annotation_task_name": title, "task_dir": ".", "media_directory": "media",
        "output_annotation_dir": "annotation_output", "data_files": ["data/loci.jsonl"],
        "item_properties": {"id_key": "id", "text_key": "note"},
        "instance_display": {"fields": [
            {"key": "note", "type": "text", "label": "Locus"},
            {"key": "locus", "type": "genome_locus", "label": "Evidence",
             "display_options": {"reference": {"fasta": f"genome/{ref_name}"},
                                 "select_features": False, "tracks": tracks}}]},
        "user_config": {"allow_all_users": True},
        "annotation_schemes": [scheme]}
    if curators > 1:
        config["max_annotations_per_item"] = int(curators)
    path = os.path.join(out_dir, "config.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# Built by `potato gene-loci`: loci are listed most-needing-a-curator first.\n")
        yaml.safe_dump(config, fh, sort_keys=False)
    return {"items": items, "warnings": warnings, "config": path}


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="potato gene-loci",
        description="Build a gene-model curation project: cluster several predictors' genes "
                    "into loci and queue them by how much the predictors disagree.")
    parser.add_argument("--reference", required=True, help="The genome FASTA")
    parser.add_argument("--predictions", nargs="+", required=True, metavar="NAME=GFF",
                        help="Each predictor's GFF3 or GTF, e.g. braker=braker.gff3")
    parser.add_argument("--junctions", nargs="*", default=[], metavar="NAME=FILE",
                        help="RNA-seq junctions, BED or STAR SJ.out.tab")
    parser.add_argument("--busco", help="BUSCO full_table.tsv from a genome-mode run")
    parser.add_argument("--curators", type=int, default=1,
                        help="Curators per locus (2 or more for agreement; default 1)")
    parser.add_argument("--flank", type=int, default=200,
                        help="Bases either side of each locus (default 200)")
    parser.add_argument("--limit", type=int, help="Keep only the first N loci in the queue")
    parser.add_argument("--title", default="Gene model curation", help="The task name")
    parser.add_argument("--link", action="store_true",
                        help="Hard-link the files into the project instead of copying them "
                             "(saves space; later edits to the originals show in the project)")
    parser.add_argument("--force", action="store_true",
                        help="Write into a folder that is not empty")
    parser.add_argument("-o", "--output", required=True, help="The project folder to write")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        predictions = _named(args.predictions, "--predictions")
        junctions = _named(args.junctions, "--junctions")
        for _n, p in predictions + junctions + [("reference", args.reference)]:
            if not os.path.isfile(p):
                raise ValueError(f"{p} is not a file")
        if args.curators < 1 or args.flank < 0 or (args.limit is not None and args.limit < 1):
            raise ValueError("--curators and --limit must be 1 or more, --flank 0 or more")
        result = build(args.reference, predictions, args.output, junctions=junctions,
                       busco=args.busco, curators=args.curators, flank=args.flank,
                       limit=args.limit, title=args.title, link=args.link, force=args.force)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for w in result["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    items = result["items"]
    flagged = sum(1 for i in items if i["reasons"])
    print(f"Wrote {len(items)} loci ({flagged} flagged) to {args.output}; start the project with "
          f"potato start {result['config']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
