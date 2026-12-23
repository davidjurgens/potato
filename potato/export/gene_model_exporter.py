"""
Curated gene models out of Potato: GFF3 with provenance, and GAF for GO terms.

``gene_model_gff3``
    Every curator's answer on every locus as GFF3 genes, mRNAs, exons, CDS
    pieces (phases derived) and UTRs. The gene and each mRNA carry where the
    model came from, in column 9:

    ``curator``
        who drew it;
    ``decision``
        ``accepted`` (a predictor's model taken as it stands) or ``edited``;
    ``based_on``, ``source_predictor``, ``predictor_version``
        the candidate it started from, its predictor, and that predictor's
        version when given (``--option versions=braker:3.0.8,helixer:0.3.3``);
    ``edits``, ``last_edited``
        how many changes the curator made and when the last was;
    ``locus``
        the Potato item.

    A "no gene here" answer is a comment line, so the file says the locus
    was looked at. Options: ``layout=per_user`` (default, ``gene_models/
    <curator>.gff3``) or ``single`` (``gene_models.gff3``, every curator's
    genes); ``agreed_only=true`` writes, once, only the loci where every
    curator drew the same model (transcript-level F1 of 1 between each pair),
    with all of them as ``curator``.

``gaf``
    GO terms picked in ontology-backed schemes (``label_source``) as GAF 2.2,
    one line per term and gene. The gene is the curator's ``gene_model``
    answer on the same locus, with the IDs the GFF3 export writes for the
    same ``layout`` and ``agreed_only``; without a gene_model scheme the
    item id stands in (only the first gene_model scheme is read). Every GO
    term picked on a locus goes to every gene of the curator's answer there. Required options: ``reference`` (column 6,
    ``PMID:...`` or ``GO_REF:...``), ``evidence`` (column 7, the curators'
    evidence code) and ``taxon`` (``taxon:7227``). Optional: ``with``
    (column 8, required by GO for IC, ISS, ISO, ISA and others), ``db``
    (column 1 and assigned-by, default ``Potato``), ``object_type`` (default
    ``protein``). The aspect (P, F or C) comes from the term's namespace in
    the OBO file, and the relation from the aspect (``part_of`` for a
    protein-containing complex); a term without a namespace is left out and
    counted.

Answers that are not valid gene models are left out of both and counted.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult


def _gene_schemes(context: ExportContext) -> List[dict]:
    return [s for s in context.schemas or []
            if isinstance(s, dict) and s.get("annotation_type") == "gene_model"]


def _answer(record: dict, scheme_name: str) -> Any:
    raw = ((record.get("labels") or {}).get(scheme_name) or {}).get("_data")
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError:
            return "invalid"
    return raw


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _versions(option: Optional[str]) -> Dict[str, str]:
    out = {}
    for part in (option or "").split(","):
        name, sep, version = part.partition(":")
        if sep and name.strip() and version.strip():
            out[name.strip()] = version.strip()
    return out


def gene_prefix(user: str, scheme_name: str, layout: str, agreed: bool, multi: bool) -> str:
    """The prefix both exports put on gene IDs: the curator in a single file
    (unless the loci are agreed ones, written once), and the scheme when the
    project has several gene_model schemes."""
    prefix = f"{user}." if layout == "single" and not agreed else ""
    return prefix + (f"{scheme_name}." if multi else "")


_BREAKS = re.compile("[\r\n\t\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")


def _one_line(text: str) -> str:
    """Text for one cell or comment: no character any reader might take as
    a line or field break (\\r alone included, which universal newlines
    splits on)."""
    return _BREAKS.sub(" ", str(text))


def gene_groups(item_id: str, transcripts, prefix: str = "") -> List[Tuple[str, list]]:
    """The answer's transcripts grouped into genes, one per (seqid, strand),
    with the gene IDs both exports use: ``<prefix><item>.g1``, ``.g2``..."""
    groups: Dict[Tuple[str, str], list] = {}
    for t in transcripts:
        groups.setdefault((t.seqid, t.strand), []).append(t)
    return [(f"{prefix}{item_id}.g{n}", ts) for n, (_key, ts) in enumerate(sorted(groups.items()), 1)]


def _parse(answer: Any):
    """``(transcripts, decision)``, or ``(None, why)`` for an invalid answer."""
    from potato.genomics.editor import AnswerError, answer_transcripts
    if answer == "invalid" or not isinstance(answer, dict):
        return None, "not JSON"
    if answer.get("decision") is None and not answer.get("transcripts"):
        return None, "cleared"          # the curator removed everything: no answer
    if answer.get("decision") not in ("accepted", "edited", "no_gene"):
        return None, "no decision"
    if answer.get("based_on") is not None and not isinstance(answer.get("based_on"), str):
        return None, "based_on is not text"
    try:
        return answer_transcripts(answer), answer["decision"]
    except AnswerError as exc:
        return None, str(exc)


class GeneModelGFF3Exporter(BaseExporter):
    format_name = "gene_model_gff3"
    description = "Curated gene models as GFF3, with who curated them and from which predictor"
    file_extensions = [".gff3"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not _gene_schemes(context):
            return False, "No gene_model schema found in config"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.export.option_safety import safe_path_part
        from potato.genomics.gene_structure import loss
        from potato.genomics.gff import Gene, GFFFile, model_features, write_gff
        options = options or {}
        layout = options.get("layout") or "per_user"
        if layout not in ("per_user", "single"):
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["layout must be per_user or single"])
        agreed_only = _truthy(options.get("agreed_only", False))
        versions = _versions(options.get("versions"))
        schemes = _gene_schemes(context)
        multi = len(schemes) > 1

        # {(scheme, item): {user: (transcripts, decision, answer)}}
        answers: Dict[Tuple[str, str], Dict[str, tuple]] = {}
        invalid: Dict[str, int] = {}
        for rec in context.annotations or []:
            for scheme in schemes:
                answer = _answer(rec, scheme["name"])
                if answer is None:
                    continue
                txs, decision = _parse(answer)
                if txs is None:
                    if decision != "cleared":
                        invalid[decision] = invalid.get(decision, 0) + 1
                    continue
                answers.setdefault((scheme["name"], str(rec.get("instance_id"))), {})[
                    str(rec.get("user_id"))] = (txs, decision, answer)

        def provenance(users, decision, answer):
            edits = [e for e in (answer.get("edits") or []) if isinstance(e, dict)]
            based = answer.get("based_on") if isinstance(answer.get("based_on"), str) else ""
            source = based.split(":", 1)[0] if ":" in based else ""
            attrs = {"curator": sorted(users), "decision": [decision]}
            if based:
                attrs["based_on"] = [based]
            if source:
                attrs["source_predictor"] = [source]
                if source in versions:
                    attrs["predictor_version"] = [versions[source]]
            attrs["edits"] = [str(len(edits))]
            times = [e.get("at") for e in edits if isinstance(e.get("at"), str)]
            if times:
                attrs["last_edited"] = [max(times)]
            return attrs

        single_key = object()          # the single file; never a curator's name
        files: Dict[Any, List[object]] = {}
        n_genes = n_no_gene = n_disagree = n_clipped = 0
        for (scheme_name, item_id), per_user in sorted(answers.items()):
            entries: List[Tuple[List[str], tuple]]
            if agreed_only:
                states = list(per_user.items())
                same = all(loss(a[0], b[0]) == 0.0 for (_u, a), (_v, b)
                           in zip(states, states[1:]))
                if len(states) < 2 or not same:
                    n_disagree += 1
                    continue
                entries = [(sorted(per_user), states[0][1])]
            else:
                entries = [([user], value) for user, value in sorted(per_user.items())]
            for users, (txs, decision, answer) in entries:
                key = single_key if layout == "single" or agreed_only else users[0]
                lines = files.setdefault(key, [])
                where = f"{scheme_name}/{item_id}" if multi else item_id
                if decision == "no_gene" or not txs:
                    lines.append(_one_line(f"# {where}: no gene ({', '.join(users)})"))
                    n_no_gene += 1
                    continue
                n_clipped += sum(1 for t in txs if t.attributes.get("cds_clipped"))
                prefix = gene_prefix(users[0], scheme_name, layout, agreed_only, multi)
                for gene_id, ts in gene_groups(item_id, txs, prefix):
                    for n, t in enumerate(ts, 1):
                        t.id = f"{gene_id}.t{n}"
                    gene = Gene(gene_id, ts[0].seqid, ts[0].strand,
                                min(t.start for t in ts), max(t.end for t in ts), transcripts=ts)
                    extra = provenance(users, decision, answer)
                    extra["locus"] = [item_id]
                    lines.extend(model_features(gene, source="Potato", extra=extra))
                    n_genes += 1

        written = []
        folder = os.path.join(output_path, "gene_models")
        taken: Dict[str, int] = {}
        for key, lines in sorted(files.items(), key=lambda kv: "" if kv[0] is single_key
                                 else str(kv[0])):
            if key is single_key:
                path = os.path.join(output_path, "gene_models.gff3")
            else:
                # Case-insensitive file systems would merge "A" and "a".
                name = safe_path_part(key)
                n = taken[name.lower()] = taken.get(name.lower(), 0) + 1
                path = os.path.join(folder, f"{name}.gff3" if n == 1 else f"{name}_{n}.gff3")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            doc = GFFFile(lines=["##gff-version 3", "#!processor Potato"] + lines)
            write_gff(doc, path)
            written.append(path)
        warnings = []
        if invalid:
            shown = "; ".join(f"{n} {why}" for why, n in sorted(invalid.items(), key=lambda kv: -kv[1])[:3])
            warnings.append(f"{sum(invalid.values())} answer(s) are not gene models and were left out: "
                            f"{shown}")
        if n_clipped:
            warnings.append(f"{n_clipped} transcript(s) have a CDS that runs past their exons; "
                            "it is written cut to the exons")
        if agreed_only and n_disagree:
            warnings.append(f"{n_disagree} locus/loci left out: fewer than two curators, or they "
                            "drew different models")
        if not written:
            warnings.append("Nothing was exported: no gene_model answers.")
        return ExportResult(success=True, format_name=self.format_name, files_written=written,
                            warnings=warnings,
                            stats={"genes": n_genes, "no_gene": n_no_gene,
                                   "invalid": sum(invalid.values())})


_ASPECT = {"biological_process": "P", "molecular_function": "F", "cellular_component": "C"}
_RELATION = {"P": "involved_in", "F": "enables", "C": "located_in"}


class GAFExporter(BaseExporter):
    format_name = "gaf"
    description = "GO terms picked by curators as GAF 2.2, attached to their curated genes"
    file_extensions = [".gaf"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not any(isinstance(s.get("label_source"), dict) for s in context.schemas or []
                   if isinstance(s, dict)):
            return False, "No annotation scheme has a label_source"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.ontology.source import normalize_record, source_for_scheme
        options = options or {}
        db = str(options.get("db") or "Potato")
        taxon = str(options.get("taxon") or "")
        reference = str(options.get("reference") or "")
        evidence = str(options.get("evidence") or "").upper()
        with_from = str(options.get("with") or "")
        object_type = str(options.get("object_type") or "protein")
        layout = options.get("layout") or "per_user"
        agreed_only = _truthy(options.get("agreed_only", False))
        errors = []
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", db):
            errors.append("db must be a database abbreviation: letters, digits, _ . -")
        if not re.fullmatch(r"taxon:\d+(\|taxon:\d+)?", taxon):
            errors.append("taxon is required, as taxon:<NCBI id> (e.g. taxon:7227)")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*:[^\s|]+", reference):
            errors.append("reference is required, as DB:ID (PMID:123, GO_REF:0000xxx)")
        if not re.fullmatch(r"[A-Z]{2,4}", evidence):
            errors.append("evidence is required: the GO evidence code the curators worked from "
                          "(IDA, IMP, ISS, IC, ...)")
        if layout not in ("per_user", "single"):
            errors.append("layout must be per_user or single")
        if _BREAKS.search(with_from + object_type):
            errors.append("with and object_type must be one line")
        if errors:
            return ExportResult(success=False, format_name=self.format_name, errors=errors)
        today = datetime.date.today()
        go_schemes = [s for s in context.schemas or []
                      if isinstance(s, dict) and isinstance(s.get("label_source"), dict)
                      and s.get("annotation_type") in ("radio", "multiselect")]
        gene_schemes = _gene_schemes(context)
        multi = len(gene_schemes) > 1
        sources: Dict[str, Optional[Any]] = {}

        def ontology(scheme):
            if scheme["name"] not in sources:
                try:
                    sources[scheme["name"]] = source_for_scheme(scheme, context.config or {})
                except Exception:
                    sources[scheme["name"]] = None
            return getattr(sources[scheme["name"]], "ontology", None)

        complexes: Dict[str, set] = {}

        def relation(scheme, obo_id, aspect):
            # GAF 2.2: part_of for a protein-containing complex (GO:0032991
            # and below), located_in for the rest of the C aspect.
            if aspect != "C":
                return _RELATION[aspect]
            if scheme["name"] not in complexes:
                onto = ontology(scheme)
                try:
                    complexes[scheme["name"]] = onto.descendants("GO:0032991") if onto else set()
                except Exception:
                    complexes[scheme["name"]] = set()
            return "part_of" if obo_id in complexes[scheme["name"]] else "located_in"

        def namespace(scheme, obo_id):
            onto = ontology(scheme)
            term = onto.get(obo_id) if onto is not None else None
            return getattr(term, "namespace", "") if term is not None else ""

        # The curator's genes on each item, with the IDs the GFF3 export
        # writes for the same layout (gene_prefix, gene_groups).
        from potato.genomics.gene_structure import loss
        genes: Dict[Tuple[str, str], List[str]] = {}
        per_item: Dict[str, Dict[str, list]] = {}
        for rec in context.annotations or []:
            for scheme in gene_schemes[:1]:
                txs, _decision = _parse(_answer(rec, scheme["name"]))
                if txs is None:
                    continue
                user, item = str(rec.get("user_id")), str(rec.get("instance_id"))
                per_item.setdefault(item, {})[user] = txs
                if txs:
                    prefix = gene_prefix(user, scheme["name"], layout, agreed_only, multi)
                    genes[(user, item)] = [gid for gid, _ts in gene_groups(item, txs, prefix)]
        if agreed_only:
            for item, users in per_item.items():
                states = list(users.values())
                if len(states) < 2 or not all(loss(a, b) == 0.0 for a, b in zip(states, states[1:])):
                    for user in users:
                        genes.pop((user, item), None)

        rows = []
        seen = set()
        no_aspect = no_gene = 0
        for rec in context.annotations or []:
            user, item = str(rec.get("user_id")), str(rec.get("instance_id"))
            for scheme in go_schemes:
                for label_name, value in ((rec.get("labels") or {}).get(scheme["name"]) or {}).items():
                    record = normalize_record(value)
                    if record is None or record["obo_id"] != label_name \
                            or not record["obo_id"].startswith("GO:"):
                        continue
                    aspect = _ASPECT.get(namespace(scheme, record["obo_id"]))
                    if aspect is None:
                        no_aspect += 1
                        continue
                    targets = genes.get((user, item)) if gene_schemes else [item]
                    if not targets:
                        no_gene += 1
                        continue
                    for gene_id in targets:
                        # Column 10 (DB Object Name) is the gene's name, which
                        # a model does not have: left empty.
                        row = (db, gene_id, gene_id, relation(scheme, record["obo_id"], aspect),
                               record["obo_id"], reference, evidence, with_from, aspect, "",
                               "", object_type, taxon, today.strftime("%Y%m%d"), db, "", "")
                        if row not in seen:     # two curators, one gene ID, one term
                            seen.add(row)
                            rows.append(list(row))
        os.makedirs(output_path, exist_ok=True)
        path = os.path.join(output_path, "annotations.gaf")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("!gaf-version: 2.2\n!generated-by: Potato\n"
                     f"!date-generated: {today.isoformat()}\n")
            for row in rows:
                fh.write("\t".join(_one_line(c) for c in row) + "\n")
        warnings = []
        if evidence in ("IC", "ISS", "ISO", "ISA", "IPI", "IGI", "IGC", "RCA") and not with_from:
            warnings.append(f"Evidence {evidence} is expected to name what it was inferred from "
                            "in column 8: pass --option with=<DB:ID>")
        if no_aspect:
            warnings.append(f"{no_aspect} GO term(s) left out: no namespace in the ontology "
                            "(GAF needs the aspect; use an OBO file, not OLS4)")
        if no_gene:
            warnings.append(f"{no_gene} GO term(s) left out: the curator has no gene model on that "
                            "locus")
        return ExportResult(success=True, format_name=self.format_name, files_written=[path],
                            warnings=warnings, stats={"lines": len(rows)})
