"""
Multiple sequence alignment annotation (``annotation_type: sequence_alignment``).

The item holds an alignment, as FASTA or Stockholm text, or as a list of
``{"name": ..., "sequence": ...}``. The page draws it with Nightingale's
``<nightingale-msa>`` (EMBL-EBI, MIT; ``static/vendor/nightingale-msa-5.12.0``,
the esm.sh bundle of the npm package, which carries Lit, d3 and lodash-es
under their own licences, beside it), loaded only on a page with this scheme.
The annotator marks rectangular regions, a range of sequences by a range of
alignment columns, with labels from ``region_labels``: a conserved motif, a
misaligned block, a domain boundary. A list of the regions, with menus to add
one, does the same from the keyboard.

The answer is one JSON value in a hidden ``.annotation-data-input``::

    {"regions": [{"id": "reg-1", "rows": [0, 2], "sequences": ["human", "fly"],
                  "columns": [3, 8], "label": "motif"}],
     "next_id": 2}

``rows`` are 0-based indices into the alignment and ``sequences`` the names
of the first and last of them; ``columns`` are 1-based alignment columns,
both ends included. An item whose alignment cannot be read is stored with
``"unreadable"`` set, which counts as answered.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

#: <nightingale-msa> colour schemes (its README).
COLOR_SCHEMES = (
    "aliphatic", "aromatic", "buried", "buried_index", "charged", "cinema", "clustal2", "clustal",
    "helix", "helix_propensity", "hydro", "lesk", "mae", "negative", "nucleotide", "polar",
    "positive", "purine", "purine_pyrimidine", "serine_threonine", "strand", "strand_propensity",
    "taylor", "turn", "turn_propensity", "zappo", "conservation",
)
TEXT_KEYS = (
    "loading", "unreadable", "label", "pick_start", "pick_end", "region_added", "regions",
    "none_yet", "delete", "add_row", "first_seq", "last_seq", "first_col", "last_col", "add",
    "columns_shown", "prev", "next", "canvas", "unlabeled", "cancelled", "load_failed",
)
PALETTE = ("#e15759", "#4e79a7", "#59a14f", "#f28e2b", "#b07aa1", "#76b7b2", "#edc948",
           "#ff9da7", "#9c755f", "#bab0ac")
#: Above this many sequences or columns the boot log suggests trimming.
LARGE_ROWS, LARGE_COLUMNS = 2000, 20000


def _attr_json(obj: Any) -> str:
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("sa_" + k) for k in TEXT_KEYS}


def label_list(raw: Any) -> List[Dict[str, str]]:
    out = []
    for i, entry in enumerate(raw or []):
        if isinstance(entry, dict):
            name = str(entry.get("name", "")).strip()
            color = str(entry.get("color") or "").strip()
        else:
            name, color = str(entry).strip(), ""
        if name:
            out.append({"name": name, "color": color or PALETTE[i % len(PALETTE)]})
    return out


def generate_sequence_alignment_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    scheme_colour = annotation_scheme.get("color_scheme", "clustal2")
    cfg = {
        "schema": name,
        "alignmentField": str(annotation_scheme.get("alignment_field", "alignment")),
        "labels": label_list(annotation_scheme.get("region_labels")),
        "colorScheme": scheme_colour if scheme_colour in COLOR_SCHEMES else "clustal2",
        "tileHeight": int(annotation_scheme.get("tile_height", 0) or 0) or 20,
        "labelWidth": int(annotation_scheme["label_width"]) if annotation_scheme.get("label_width") is not None else 140,
        "texts": texts,
    }
    t = {k: escape_html_content(v) for k, v in texts.items()}
    instructions = annotation_scheme.get("instructions", "")
    html_out = f"""
<div class="sequence-alignment-container annotation-form" data-annotation-type="sequence_alignment"
     data-schema-name="{esc}" data-sa-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="sa-fieldset">
        <legend class="sa-title">{escape_html_content(annotation_scheme["description"])}</legend>
        {f'<p class="sa-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <div class="sa-palette" role="group" aria-label="{t['label']}"></div>
        <div class="sa-window">
            <button type="button" class="sa-btn" data-sa-action="prev">{t['prev']}</button>
            <span class="sa-shown" aria-live="polite"></span>
            <button type="button" class="sa-btn" data-sa-action="next">{t['next']}</button>
        </div>
        <div class="sa-stage" role="img" aria-label="{t['canvas']}">
            <p class="sa-loading" role="status">{t['loading']}</p>
        </div>
        <p class="sa-status" role="status" aria-live="polite"></p>
        <div class="sa-add"></div>
        <h4 class="sa-list-title">{t['regions']}</h4>
        <div class="sa-list"><p class="sa-empty">{t['none_yet']}</p></div>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []


# --------------------------------------------------------------- alignments

def parse_alignment(raw: Any) -> Tuple[List[Dict[str, str]], List[str]]:
    """``([{name, sequence}], problems)`` from FASTA, Stockholm or a list.
    Mirrors parseAlignment() in static/sequence-alignment.js."""
    if isinstance(raw, list):
        seqs = []
        for i, entry in enumerate(raw):
            if isinstance(entry, dict) and isinstance(entry.get("sequence"), str):
                seqs.append({"name": str(entry.get("name") or f"seq{i + 1}"), "sequence": entry["sequence"]})
            else:
                return [], [f"entry {i + 1} is not {{name, sequence}}"]
        return seqs, []
    if not isinstance(raw, str) or not raw.strip():
        return [], ["no alignment"]
    text = raw.lstrip("\ufeff").replace("\r\n", "\n").strip()
    if text.startswith("# STOCKHOLM"):
        order, parts = [], {}
        for line in text.split("\n")[1:]:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line == "//":
                break
            bits = line.split()
            if len(bits) != 2:
                return [], [f"Stockholm line is not 'name sequence': {line[:40]!r}"]
            if bits[0] not in parts:
                order.append(bits[0])
                parts[bits[0]] = []
            parts[bits[0]].append(bits[1])
        seqs = [{"name": n, "sequence": "".join(parts[n])} for n in order]
    elif text.startswith(">"):
        seqs, cur = [], None
        for line in text.split("\n"):
            line = line.strip()
            if line.startswith(">"):
                cur = {"name": line[1:].strip().split()[0] if line[1:].strip() else f"seq{len(seqs) + 1}",
                       "sequence": ""}
                seqs.append(cur)
            elif line and cur is not None:
                cur["sequence"] += "".join(line.split())
    else:
        return [], ["neither FASTA (starting '>') nor Stockholm ('# STOCKHOLM')"]
    return seqs, []


def alignment_problems(raw: Any) -> List[str]:
    seqs, problems = parse_alignment(raw)
    if problems:
        return problems
    if len(seqs) < 1 or not any(s["sequence"] for s in seqs):
        return ["no sequences"]
    out = []
    lengths = {len(s["sequence"]) for s in seqs}
    if len(lengths) > 1:
        out.append(f"sequences of different lengths ({min(lengths)} to {max(lengths)}); "
                   f"an alignment pads them with '-'")
    names = [s["name"] for s in seqs]
    if len(set(names)) != len(names):
        out.append("repeated sequence names; regions also store row numbers, which tell them apart")
    if len(seqs) > LARGE_ROWS or max(lengths) > LARGE_COLUMNS:
        out.append(f"{len(seqs)} sequences by {max(lengths)} columns; the page shows a window "
                   f"of columns at a time")
    return out


def answered(blob: Dict[str, Any]) -> bool:
    """A labelled region, or an alignment the page could not read."""
    if blob.get("unreadable"):
        return True
    return any(isinstance(r, dict) and str(r.get("label") or "").strip() for r in blob.get("regions") or [])


def check_items(config: dict, ism, limit: int = 5) -> List[str]:
    notes = []
    for s in (config or {}).get("annotation_schemes") or []:
        if not (isinstance(s, dict) and s.get("annotation_type") == "sequence_alignment"):
            continue
        field = str(s.get("alignment_field", "alignment"))
        seen, bad = False, []
        for iid in ism.get_instance_ids():
            try:
                data = ism.get_item(iid).get_data()
            except Exception:
                continue
            if not isinstance(data, dict) or data.get(field) is None:
                continue
            seen = True
            problems = alignment_problems(data[field])
            if problems:
                bad.append((iid, problems))
        if not seen:
            notes.append(f"sequence_alignment '{s.get('name')}': no item has an alignment in '{field}'")
        for iid, problems in bad[:limit]:
            notes.append(f"sequence_alignment '{s.get('name')}', item {iid}: " + "; ".join(problems))
        if len(bad) > limit:
            notes.append(f"sequence_alignment '{s.get('name')}': {len(bad) - limit} more item(s) with problems")
    for note in notes:
        logger.warning(note)
    return notes
