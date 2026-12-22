"""
Gene model curation (``annotation_type: gene_model``).

An item is a locus. The annotator sees the candidate models for it (from
genome-wide predictor files and from the item itself) and answers with a
model of their own: one candidate accepted as it stands, a candidate edited
(exon boundaries moved with splice-site snapping, exons added, deleted,
split or joined, the coding region set, isoforms added), or "no gene here".
Checks run as they edit: splice-site dinucleotides, the start and stop
codons, stops inside the coding region, the reading frame and the protein.

The answer is one JSON value in a hidden ``.annotation-data-input`` (see
:mod:`potato.genomics.editor` for its shape), saved and restored like the
other single-value schemes. The page asks the server for the candidates and
the reference bases (``/api/gene_model/models``) and for the checks
(``/api/gene_model/check``).

A ``genome_locus`` display on the same page (its ``field`` given as
``sync_viewer``) follows the editor's view, so read alignments, RNA-seq
coverage and protein evidence sit above the model being edited.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any, Dict

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

#: UI strings, by key suffix (``gm_<suffix>`` in ui_language).
TEXT_KEYS = (
    "candidates", "use", "your_model", "no_gene", "no_gene_set", "add_exon", "delete_exon",
    "split_exon", "join_exon", "find_cds", "clear_cds", "add_isoform", "delete_isoform",
    "flip_strand", "undo", "redo", "zoom_in", "zoom_out", "isoform", "exon_status",
    "checks", "checks_none", "checks_failed", "protein", "loading", "no_candidates",
    "help", "no_reference", "orf_none", "edge_start", "edge_end", "overlap_new", "terminal_edge",
)


def _attr_json(obj: Any) -> str:
    """JSON for an HTML attribute, braces as entities so a ``{{`` cannot
    reach Jinja when the layout is rendered as a template."""
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("gm_" + k) for k in TEXT_KEYS}


def generate_gene_model_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    cfg = {
        "schema": name,
        "syncViewer": annotation_scheme.get("sync_viewer"),
        "allowNoGene": bool(annotation_scheme.get("allow_no_gene", True)),
        "snap": bool(annotation_scheme.get("snap", True)),
        "texts": texts,
    }
    instructions = annotation_scheme.get("instructions", "")
    height = int(annotation_scheme.get("height", 0) or 0)
    style = f' style="min-height: {height}px"' if height > 0 else ""
    t = {k: escape_html_content(v) for k, v in texts.items()}
    no_gene = (f'<button type="button" class="gm-btn" data-gm-action="no_gene" aria-pressed="false">'
               f'{t["no_gene"]}</button>') if cfg["allowNoGene"] else ""
    html_out = f"""
<div class="gene-model-container annotation-form" data-annotation-type="gene_model"
     data-schema-name="{esc}" data-gm-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="gm-fieldset">
        <legend class="gm-title">{escape_html_content(annotation_scheme["description"])}</legend>
        {f'<p class="gm-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <div class="gm-toolbar" role="toolbar" aria-label="{t['your_model']}">
            <button type="button" class="gm-btn" data-gm-action="add_exon">{t['add_exon']}</button>
            <button type="button" class="gm-btn" data-gm-action="delete_exon">{t['delete_exon']}</button>
            <button type="button" class="gm-btn" data-gm-action="split_exon">{t['split_exon']}</button>
            <button type="button" class="gm-btn" data-gm-action="join_exon">{t['join_exon']}</button>
            <span class="gm-sep" aria-hidden="true"></span>
            <button type="button" class="gm-btn" data-gm-action="find_cds">{t['find_cds']}</button>
            <button type="button" class="gm-btn" data-gm-action="clear_cds">{t['clear_cds']}</button>
            <button type="button" class="gm-btn" data-gm-action="flip_strand">{t['flip_strand']}</button>
            <span class="gm-sep" aria-hidden="true"></span>
            <button type="button" class="gm-btn" data-gm-action="add_isoform">{t['add_isoform']}</button>
            <button type="button" class="gm-btn" data-gm-action="delete_isoform">{t['delete_isoform']}</button>
            <span class="gm-sep" aria-hidden="true"></span>
            <button type="button" class="gm-btn" data-gm-action="undo">{t['undo']}</button>
            <button type="button" class="gm-btn" data-gm-action="redo">{t['redo']}</button>
            <button type="button" class="gm-btn" data-gm-action="zoom_in" aria-label="{t['zoom_in']}">+</button>
            <button type="button" class="gm-btn" data-gm-action="zoom_out" aria-label="{t['zoom_out']}">&minus;</button>
            {no_gene}
        </div>
        <div class="gm-isoforms" role="group" aria-label="{t['your_model']}"></div>
        <div class="gm-stage" tabindex="0" role="application"
             aria-label="{t['your_model']}. {t['help']}"{style}>
            <p class="gm-loading" role="status">{t['loading']}</p>
        </div>
        <p class="gm-status" role="status" aria-live="polite"></p>
        <section class="gm-checks" aria-live="polite" hidden>
            <h4 class="gm-checks-title">{t['checks']}</h4>
            <div class="gm-checks-body"></div>
        </section>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []
