"""
Retrieval-Relevance Schema.

Annotators judge the documents a RAG agent retrieved, one at a time: is this
item relevant to the search? The labels become the relevance judgements the
retrieval metrics score against (``set_precision``, ``set_recall``,
``ndcg_at_k``, ``mrr``), so a team can grade retrieval without writing labels
by hand.

The items come from the item's ``retrieval`` field, which the trace
converters fill from OpenTelemetry retriever spans and LangSmith retriever
runs (see ``potato/trace_converter/retrieval.py``)::

    - annotation_type: retrieval_relevance
      name: doc_relevance
      description: "Does each document help answer the question?"
      retrieval_key: retrieval           # item field holding the sets (default)
      grades: [Not relevant, Relevant]   # ordinal; the first is grade 0

A label belongs to an item id, not to a row: chunks of one document share
its id, so judging one judges all of them, the way the metrics count it.

Stored as one hidden-input JSON value::

    {"v": 1, "kind": "retrieval_relevance",
     "relevance": {"doc-warranty": 1, "doc-faq": 0}}

Only judged items are stored. The metrics treat an unjudged item as not
relevant (the usual convention for pooled judgements), so leaving items
unjudged lowers precision rather than being skipped.
"""

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from potato.server_utils.i18n import ui_text
from .collab_rebuild import collab_rebuild_js
from .identifier_utils import (
    escape_html_content, generate_element_identifier, generate_layout_attributes,
    generate_validation_attribute, safe_generate_layout,
)

logger = logging.getLogger(__name__)

#: Most grades a scale may have (0 .. MAX_GRADES-1).
MAX_GRADES = 5
#: Most items one answer may judge.
MAX_JUDGED = 2000


def grade_names(scheme: Dict[str, Any]) -> List[str]:
    grades = scheme.get("grades")
    if isinstance(grades, list) and grades:
        return [str(g) for g in grades]
    return [ui_text("retrel_grade_not_relevant"), ui_text("retrel_grade_relevant")]


def settings_problem(scheme: Dict[str, Any]) -> Optional[str]:
    """Why the scheme's settings are unusable, or None."""
    grades = scheme.get("grades")
    if grades is not None:
        if not isinstance(grades, list) or not 2 <= len(grades) <= MAX_GRADES:
            return f"grades must be a list of 2 to {MAX_GRADES} names, lowest first"
        names = [str(g).strip() for g in grades]
        if not all(names):
            return "each grade needs a name"
        if len(set(names)) != len(names):
            return "grade names must be unique"
    key = scheme.get("retrieval_key", "retrieval")
    if not isinstance(key, str) or not key:
        return "retrieval_key must name an item field"
    return None


def answer_problem(scheme: Dict[str, Any], value: Any,
                   item_data: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why a saved retrieval_relevance answer cannot be stored, or None."""
    from potato.trace_converter.retrieval import (
        RELEVANCE_ANSWER_KIND, item_ids, retrieval_sets,
    )
    try:
        answer = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return "a retrieval_relevance answer must be JSON"
    if not isinstance(answer, dict) or answer.get("kind") != RELEVANCE_ANSWER_KIND \
            or not isinstance(answer.get("relevance"), dict):
        return "a retrieval_relevance answer must be an object with a relevance map"
    extra = sorted(set(answer) - {"v", "kind", "relevance"})
    if extra:
        return f"a retrieval_relevance answer has unknown keys {extra}"
    grades = answer["relevance"]
    if len(grades) > MAX_JUDGED:
        return f"a retrieval_relevance answer judges at most {MAX_JUDGED} items"
    top = len(grade_names(scheme)) - 1
    for item_id, grade in grades.items():
        if isinstance(grade, bool) or not isinstance(grade, int) or not 0 <= grade <= top:
            return f"each grade must be a whole number from 0 to {top}"
    if isinstance(item_data, dict):
        key = scheme.get("retrieval_key", "retrieval")
        known = set(item_ids(retrieval_sets({"retrieval": item_data.get(key)})
                             if isinstance(item_data.get(key), list) else None))
        unknown = sorted(str(i) for i in grades if str(i) not in known)
        if unknown:
            return (f"the answer judges {len(unknown)} item(s) this item did not "
                    f"retrieve, e.g. {unknown[0]!r}")
    return None


def generate_retrieval_relevance_layout(annotation_scheme: Dict[str, Any]
                                        ) -> Tuple[str, List[Tuple[str, str]]]:
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _js_value(value: Any) -> str:
    """A JSON literal safe to put inside a <script> element."""
    return json.dumps(value).replace("</", "<\\/")


def _generate_internal(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    schema_name = annotation_scheme["name"]
    description = annotation_scheme["description"]
    esc_schema = escape_html_content(schema_name)
    layout_attrs = generate_layout_attributes(annotation_scheme)
    validation = generate_validation_attribute(annotation_scheme)
    identifiers = generate_element_identifier(schema_name, schema_name, "hidden")
    config = {
        "key": annotation_scheme.get("retrieval_key", "retrieval"),
        "grades": grade_names(annotation_scheme),
        "text": {
            "search": ui_text("retrel_search"),
            "not_recorded": ui_text("retrel_not_recorded"),
            "no_items": ui_text("retrel_no_items"),
            "show_text": ui_text("retrel_show_text"),
            "no_text": ui_text("retrel_no_text"),
            "progress": ui_text("retrel_progress"),
            "group_label": ui_text("retrel_group_label"),
        },
    }

    html = f"""
    <form id="{esc_schema}" class="annotation-form retrieval-relevance-container"
          action="javascript:void(0)" data-annotation-type="retrieval_relevance"
          data-schema-name="{esc_schema}" {layout_attrs}>
        <fieldset schema="{esc_schema}">
            <legend class="rr-title">{escape_html_content(description)}</legend>
            <div class="rr-progress" aria-live="polite"></div>
            <div class="rr-sets"></div>
            <div class="rr-empty" hidden>{escape_html_content(ui_text("retrel_none"))}</div>
            <input type="hidden" class="annotation-input retrieval-relevance-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{validation}" value="">
        </fieldset>
    </form>

    <script>
    (function() {{
        var SCHEMA = {_js_value(schema_name)};
        var CONFIG = {_js_value(config)};
        // Keyed by document id, which comes from trace data: an id such as
        // "__proto__" or "hasOwnProperty" must be a plain key, so every map
        // here has no prototype and membership goes through has().
        function dict() {{ return Object.create(null); }}
        function has(obj, key) {{ return Object.prototype.hasOwnProperty.call(obj, key); }}
        var _grades = dict();

        function form() {{ return document.getElementById(SCHEMA); }}
        function hidden() {{ var f = form(); return f && f.querySelector('.retrieval-relevance-input'); }}

        function instanceData() {{
            try {{
                var el = document.querySelector('[data-instance-json]');
                if (el) return JSON.parse(el.getAttribute('data-instance-json')) || {{}};
            }} catch (e) {{}}
            return {{}};
        }}

        function sets() {{
            var raw = instanceData()[CONFIG.key];
            if (!Array.isArray(raw)) return [];
            return raw.filter(function(s) {{ return s && typeof s === 'object'; }});
        }}

        // Seed from the server-restored hidden value, never from defaults:
        // a page that starts from {{}} and saves would erase the stored labels.
        function restore(known) {{
            var out = dict();
            var h = hidden();
            if (!h || !h.value) return out;
            try {{
                var parsed = JSON.parse(h.value);
                var rel = parsed && parsed.relevance;
                if (rel && typeof rel === 'object') {{
                    Object.keys(rel).forEach(function(id) {{
                        if (has(known, id) && has(rel, id) && typeof rel[id] === 'number') out[id] = rel[id];
                    }});
                }}
            }} catch (e) {{}}
            return out;
        }}

        function fmt(template, values) {{
            return String(template).replace(/\\{{(\\w+)\\}}/g, function(m, k) {{
                return has(values, k) ? values[k] : m;
            }});
        }}

        function el(tag, cls, text) {{
            var node = document.createElement(tag);
            if (cls) node.className = cls;
            if (text !== undefined && text !== null) node.textContent = String(text);
            return node;
        }}

        function build() {{
            var f = form();
            if (!f) return;
            var box = f.querySelector('.rr-sets');
            var empty = f.querySelector('.rr-empty');
            box.textContent = '';
            var all = sets();
            var known = dict();
            all.forEach(function(s) {{
                (s.items || []).forEach(function(it) {{
                    if (it && it.id !== undefined && it.id !== null && it.id !== '') known[String(it.id)] = true;
                }});
            }});
            _grades = restore(known);
            empty.hidden = all.length > 0;

            all.forEach(function(s, si) {{
                var section = el('section', 'rr-set');
                var head = el('div', 'rr-set-head');
                head.appendChild(el('span', 'rr-set-name', fmt(CONFIG.text.search, {{n: si + 1}})));
                if (s.query) head.appendChild(el('span', 'rr-query', '\\u201c' + s.query + '\\u201d'));
                var meta = [s.stage, s.kind].filter(Boolean).join(' \\u00b7 ');
                if (meta) head.appendChild(el('span', 'rr-meta', meta));
                section.appendChild(head);

                if (s.status && s.status !== 'available') {{
                    section.appendChild(el('p', 'rr-note', CONFIG.text.not_recorded));
                    box.appendChild(section);
                    return;
                }}
                var items = Array.isArray(s.items) ? s.items : [];
                if (!items.length) {{
                    section.appendChild(el('p', 'rr-note', CONFIG.text.no_items));
                    box.appendChild(section);
                    return;
                }}
                var list = el('ol', 'rr-items');
                items.forEach(function(it, rank) {{
                    if (!it || typeof it !== 'object') return;
                    var id = String(it.id === undefined || it.id === null ? '' : it.id);
                    var row = el('li', 'rr-item');
                    row.setAttribute('data-item-id', id);
                    var top = el('div', 'rr-item-head');
                    top.appendChild(el('span', 'rr-rank', rank + 1));
                    top.appendChild(el('code', 'rr-id', id));
                    if (typeof it.score === 'number') top.appendChild(el('span', 'rr-score', it.score.toFixed(3)));
                    var group = el('span', 'rr-grades');
                    group.setAttribute('role', 'group');
                    group.setAttribute('aria-label', fmt(CONFIG.text.group_label, {{id: id}}));
                    CONFIG.grades.forEach(function(name, g) {{
                        var b = el('button', 'rr-grade', name);
                        b.type = 'button';
                        b.setAttribute('data-item-id', id);
                        b.setAttribute('data-grade', g);
                        b.setAttribute('aria-pressed', 'false');
                        if (!has(known, id)) b.disabled = true;
                        b.addEventListener('click', function() {{
                            if (_grades[id] === g) delete _grades[id]; else _grades[id] = g;
                            paint(); save();
                        }});
                        group.appendChild(b);
                    }});
                    top.appendChild(group);
                    row.appendChild(top);

                    var text = it.content === undefined || it.content === null ? '' : String(it.content);
                    if (!text) {{
                        row.appendChild(el('p', 'rr-snippet rr-muted', CONFIG.text.no_text));
                    }} else if (text.length <= 280) {{
                        row.appendChild(el('p', 'rr-snippet', text));
                    }} else {{
                        row.appendChild(el('p', 'rr-snippet', text.slice(0, 280) + '\\u2026'));
                        var more = el('details', 'rr-more');
                        more.appendChild(el('summary', '', CONFIG.text.show_text));
                        more.appendChild(el('div', 'rr-full', text));
                        row.appendChild(more);
                    }}
                    list.appendChild(row);
                }});
                section.appendChild(list);
                box.appendChild(section);
            }});
            paint();
        }}

        function paint() {{
            var f = form();
            if (!f) return;
            f.querySelectorAll('.rr-grade').forEach(function(b) {{
                var id = b.getAttribute('data-item-id');
                var on = _grades[id] === parseInt(b.getAttribute('data-grade'), 10);
                b.setAttribute('aria-pressed', on ? 'true' : 'false');
                b.classList.toggle('selected', on);
            }});
            f.querySelectorAll('.rr-item').forEach(function(row) {{
                row.classList.toggle('rr-judged', has(_grades, row.getAttribute('data-item-id')));
            }});
            var ids = dict();
            f.querySelectorAll('.rr-item').forEach(function(row) {{
                var id = row.getAttribute('data-item-id');
                if (id) ids[id] = true;
            }});
            var total = Object.keys(ids).length;
            var done = Object.keys(ids).filter(function(id) {{ return has(_grades, id); }}).length;
            var p = f.querySelector('.rr-progress');
            p.textContent = total ? fmt(CONFIG.text.progress, {{done: done, total: total}}) : '';
        }}

        function save() {{
            var h = hidden();
            if (!h) return;
            var keys = Object.keys(_grades);
            h.value = keys.length ? JSON.stringify({{v: 1, kind: 'retrieval_relevance', relevance: _grades}}) : '';
            h.setAttribute('data-modified', 'true');
            h.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }}

        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', build);
        else build();
        document.addEventListener('instanceChanged', build);
        {collab_rebuild_js('retrieval_relevance', 'build')}
    }})();
    </script>

    <style>
    .retrieval-relevance-container {{ font-family: inherit; }}
    .rr-title {{ font-weight: 600; font-size: 1em; margin-bottom: 4px; }}
    .rr-progress {{ font-size: 0.8em; color: var(--muted-foreground, light-dark(#71717a, #c0c0c4)); margin-bottom: 6px; }}
    .rr-sets {{ display: flex; flex-direction: column; gap: 12px; }}
    .rr-set-head {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; margin-bottom: 4px; }}
    .rr-set-name {{ font-weight: 600; }}
    .rr-query {{ font-style: italic; overflow-wrap: anywhere; }}
    .rr-meta, .rr-note, .rr-muted {{ font-size: 0.8em; color: var(--muted-foreground, light-dark(#71717a, #c0c0c4)); }}
    .rr-items {{ list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }}
    .rr-item {{ border: 1px solid var(--border, light-dark(#e4e4e7, #4b4b4e)); border-radius: var(--radius, 0.5rem);
                padding: 6px 10px; background: var(--card, light-dark(#fff, #1a1a1a)); }}
    .rr-item.rr-judged {{ border-color: var(--ring, #6e56cf); }}
    .rr-item-head {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    .rr-rank {{ font-variant-numeric: tabular-nums; min-width: 1.5em; color: var(--muted-foreground, light-dark(#71717a, #c0c0c4)); }}
    .rr-id {{ font-family: ui-monospace, monospace; font-size: 0.85em; overflow-wrap: anywhere; }}
    .rr-score {{ font-size: 0.75em; font-variant-numeric: tabular-nums; color: var(--muted-foreground, light-dark(#71717a, #c0c0c4)); }}
    .rr-grades {{ display: inline-flex; flex-wrap: wrap; gap: 4px; margin-left: auto; }}
    .rr-grade {{ padding: 2px 10px; font-size: 0.8em; border: 1px solid var(--border, light-dark(#e4e4e7, #4b4b4e));
                 border-radius: 999px; background: var(--card, light-dark(#fff, #1a1a1a)); color: inherit; cursor: pointer; }}
    .rr-grade:hover {{ background: var(--secondary, light-dark(#f4f4f5, #1f1f21)); }}
    .rr-grade:focus-visible {{ outline: 2px solid var(--ring, #6e56cf); outline-offset: 1px; }}
    .rr-grade.selected {{ background: var(--primary, #6e56cf); color: var(--primary-foreground, #fff);
                          border-color: var(--primary, #6e56cf); font-weight: 600; }}
    .rr-grade:disabled {{ cursor: not-allowed; opacity: 0.5; }}
    .rr-snippet {{ margin: 4px 0 0; font-size: 0.85em; white-space: pre-wrap; overflow-wrap: anywhere; }}
    .rr-more summary {{ font-size: 0.8em; cursor: pointer; color: var(--muted-foreground, light-dark(#71717a, #c0c0c4)); }}
    .rr-full {{ font-size: 0.85em; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; }}
    </style>
    """
    logger.info("Generated retrieval_relevance layout for %s", schema_name)
    return html, []
