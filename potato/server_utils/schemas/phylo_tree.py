"""
Phylogenetic tree annotation (``annotation_type: phylo_tree``).

The item holds a tree in Newick form. The annotator gives branches labels
from ``branch_labels``, for instance the foreground branches of a
branch-site selection test, or clades to keep or drop. The tree is drawn by
phylotree.js (``static/vendor/phylotree-2.7.0``, MIT, with d3 bundled; it
needs underscore, ``static/vendor/underscore-1.13.9``, MIT), loaded only on a
page with this scheme. A list of tips and clades with a menu each sets the
same labels from the keyboard.

The answer is one JSON value in a hidden ``.annotation-data-input``::

    {"branches": {"Human": "Foreground", "{Chimp,Human}": "Foreground"},
     "tagged_newick": "((Human{Foreground}:0.1,Chimp:0.12){Foreground}:0.05,...);"}

A branch is keyed by the name of the node below it when that name is unique
in the tree, and otherwise by the sorted names of the tips under it in
braces. ``tagged_newick`` is the tree with each labelled branch marked
``{label}``, the form HyPhy reads.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any, Dict, List

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

TREE_LAYOUTS = ("linear", "radial")
TEXT_KEYS = (
    "loading", "no_tree", "label", "list", "tips", "clades", "tip", "clade",
    "unlabeled", "canvas", "select_prompt", "labelled", "unlabelled", "toggle_hint",
    "unreadable", "too_small", "filter",
)
#: Characters that would break the Newick written with the labels in it.
NEWICK_RESERVED = set("{}[]():;,'\"")
PALETTE = ("#e15759", "#4e79a7", "#59a14f", "#f28e2b", "#b07aa1", "#76b7b2", "#edc948",
           "#ff9da7", "#9c755f", "#bab0ac")


def _attr_json(obj: Any) -> str:
    """JSON for an HTML attribute, braces as entities so a ``{{`` cannot
    reach Jinja when the layout is rendered as a template."""
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("pt_" + k) for k in TEXT_KEYS}


def label_list(raw: Any) -> List[Dict[str, str]]:
    """``[{name, color}]`` from strings or ``{name, color}`` entries."""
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


def generate_phylo_tree_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    layout = annotation_scheme.get("tree_layout", "linear")
    cfg = {
        "schema": name,
        "treeField": str(annotation_scheme.get("tree_field", "tree")),
        "labels": label_list(annotation_scheme.get("branch_labels")),
        "radial": layout == "radial",
        "alignTips": bool(annotation_scheme.get("align_tips", False)),
        "branchLengths": bool(annotation_scheme.get("show_branch_lengths", True)),
        # Without a set height, the drawing grows with the number of tips.
        "autoHeight": not annotation_scheme.get("height"),
        "height": int(annotation_scheme.get("height", 0) or 0) or 460,
        "texts": texts,
    }
    t = {k: escape_html_content(v) for k, v in texts.items()}
    height = cfg["height"]
    instructions = annotation_scheme.get("instructions", "")
    html_out = f"""
<div class="phylo-tree-container annotation-form" data-annotation-type="phylo_tree"
     data-schema-name="{esc}" data-pt-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="pt-fieldset">
        <legend class="pt-title">{escape_html_content(annotation_scheme["description"])}</legend>
        {f'<p class="pt-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <div class="pt-palette" role="group" aria-label="{t['label']}"></div>
        <p class="pt-hint">{t['toggle_hint']}</p>
        <div class="pt-stage" style="height: {height}px" role="img" aria-label="{t['canvas']}">
            <p class="pt-loading" role="status">{t['loading']}</p>
        </div>
        <p class="pt-status" role="status" aria-live="polite">{t['select_prompt']}</p>
        <details class="pt-list">
            <summary>{t['list']}</summary>
            <input type="search" class="pt-filter" aria-label="{t['filter']}" placeholder="{t['filter']}">
            <div class="pt-list-body"></div>
        </details>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []


#: Above this many tips the page still works, but warns: names need
#: scrolling and the list is long.
LARGE_TREE = 500


def strip_comments(text: str) -> str:
    """Newick without its ``[...]`` comments (NHX and the like); quoted
    names keep their brackets. Mirrors stripComments() in phylo-tree.js."""
    out, quote, depth = [], False, 0
    for c in text:
        if quote:
            out.append(c)
            quote = c != "'"
        elif depth:
            depth += 1 if c == "[" else -1 if c == "]" else 0
        elif c == "[":
            depth = 1
        else:
            quote = c == "'"
            out.append(c)
    return "".join(out)


def tip_names(text: str) -> List[str]:
    """The tip names of a Newick string, in order. Raises ValueError when
    the string is not Newick (unbalanced parentheses, an unclosed quote,
    text after the closing ';')."""
    text = strip_comments(text).strip()
    if text.endswith(";"):
        text = text[:-1]
    if ";" in text.replace("';'", ""):
        raise ValueError("text after the ';'")
    tips, depth, i, n = [], 0, 0, len(text)
    expect_name = True          # at the start of a node: a tip if no '(' follows
    while i < n:
        c = text[i]
        if c == "(":
            depth += 1
            expect_name = True
            i += 1
        elif c in ",)":
            if c == ")":
                depth -= 1
                if depth < 0:
                    raise ValueError("a ')' with no '('")
                expect_name = False
            else:
                expect_name = True
            i += 1
        elif c.isspace():
            i += 1
        else:
            # A name (quoted or not), then {tag} and :length, up to , ) or end.
            name = ""
            if c == "'":
                j = i + 1
                while True:
                    k = text.find("'", j)
                    if k < 0:
                        raise ValueError("an unclosed quote")
                    if k + 1 < n and text[k + 1] == "'":
                        j = k + 2
                        continue
                    break
                name = text[i + 1:k].replace("''", "'")
                i = k + 1
            else:
                j = i
                while j < n and text[j] not in ",():{;" and not text[j].isspace():
                    j += 1
                name = text[i:j]
                i = j
            while i < n and text[i] not in ",()":
                i += 1
            if expect_name:
                tips.append(name)
            expect_name = False
    if depth != 0:
        raise ValueError("unbalanced parentheses")
    return tips


def tree_problems(raw: Any) -> List[str]:
    """What the page will refuse, or do quietly, with one item's tree."""
    if not isinstance(raw, str) or not raw.strip():
        return ["no Newick string"]
    out = []
    if strip_comments(raw) != raw:
        out.append("[...] comments (such as NHX) are dropped")
    try:
        tips = tip_names(raw)
    except ValueError as exc:
        return out + [f"could not be read: {exc}"]
    if len(tips) < 2:
        return out + ["fewer than two tips, so there is no branch to label"]
    counts: Dict[str, int] = {}
    for t in tips:
        counts[t] = counts.get(t, 0) + 1
    repeated = sorted(t for t, c in counts.items() if c > 1)
    if repeated:
        shown = ", ".join(repeated[:5]) + (" ..." if len(repeated) > 5 else "")
        out.append(f"repeated tip names ({shown}); such tips are keyed name#1, name#2 in tree order")
    if len(tips) > LARGE_TREE:
        out.append(f"{len(tips)} tips; the drawing is tall and the list long, so use its filter")
    return out


def answered(blob: Dict[str, Any]) -> bool:
    """A labelled branch, or a tree the page could not show (it records why)."""
    return bool(blob.get("branches")) or bool(blob.get("unreadable"))


def check_items(config: dict, ism, limit: int = 5) -> List[str]:
    """Boot warnings: a tree_field no item fills, and trees the page will
    refuse or change."""
    notes = []
    for s in (config or {}).get("annotation_schemes") or []:
        if not (isinstance(s, dict) and s.get("annotation_type") == "phylo_tree"):
            continue
        field = str(s.get("tree_field", "tree"))
        seen, bad = False, []
        for iid in ism.get_instance_ids():
            try:
                data = ism.get_item(iid).get_data()
            except Exception:
                continue
            if not isinstance(data, dict) or data.get(field) is None:
                continue
            seen = True
            problems = tree_problems(data[field])
            if problems:
                bad.append((iid, problems))
        if not seen:
            notes.append(f"phylo_tree: no item has a Newick string in '{field}', so no tree will be drawn")
        for iid, problems in bad[:limit]:
            notes.append(f"phylo_tree '{s.get('name')}', item {iid}: " + "; ".join(problems))
        if len(bad) > limit:
            notes.append(f"phylo_tree '{s.get('name')}': {len(bad) - limit} more item(s) with problems")
    for note in notes:
        logger.warning(note)
    return notes
