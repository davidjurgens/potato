"""
Ranking / Drag-and-Drop Layout

Generates a draggable list of items that annotators can reorder.
Uses a hidden input to store the rank order.

Options:

``top_k: N``
    The annotator ranks only their top N. The widget shows two zones, "Your
    top N" (ordered) and "Not ranked" (the rest, in config order). The stored
    value names the ranked labels only (``"C,A,F"``), and the scheme counts as
    unanswered until exactly N are ranked: the form carries
    ``data-incomplete-reason`` meanwhile, which a required scheme reads.
``allow_ties: true``
    Each ranked item after the first has a "tie with the item above" toggle.
    Tied items share a rank and are stored joined by ``=``: ``"B,D=A,C"`` puts
    D and A level in second place. The IAA, training and prelabel readers all
    read that format (``iaa.dispatcher.rank_tiers``).

Without either option the widget behaves as it always has: every label is
ranked, in one list, and the value is the full order.

Keyboard: a focused row moves with Arrow Up and Arrow Down. With ``top_k``,
Enter adds a row to the top N or takes it out, Delete takes it out, Arrow Up
on an unranked row adds it, and Arrow Down on the last ranked row takes it
out. With ``allow_ties``, ``=`` toggles the tie with the row above.

Research basis:
- Kiritchenko & Mohammad (2017) "Best-Worst Scaling More Reliable than Rating
  Scales" ACL
- Thurstone (1927) "A Law of Comparative Judgment"
"""

import json
import logging

from potato.ai.ai_help_wrapper import get_ai_wrapper
from .identifier_utils import (
    safe_generate_layout,
    generate_element_identifier,
    generate_validation_attribute,
    escape_html_content,
    generate_layout_attributes,
    generate_tooltip_html,
)

logger = logging.getLogger(__name__)


def _label_names(labels):
    names = []
    for lbl in labels or []:
        if isinstance(lbl, str):
            names.append(lbl)
        elif isinstance(lbl, dict) and "name" in lbl:
            names.append(str(lbl["name"]))
        else:
            raise ValueError(f"Invalid label format: {lbl}")
    return names


def validate_ranking_scheme(scheme):
    """Raise ValueError for ``top_k`` / ``allow_ties`` settings that cannot work."""
    names = _label_names(scheme.get("labels"))
    allow_ties = scheme.get("allow_ties", False)
    if not isinstance(allow_ties, bool):
        raise ValueError(f"allow_ties must be true or false, not {allow_ties!r}")
    top_k = scheme.get("top_k")
    if top_k is not None:
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise ValueError(f"top_k must be a whole number, not {top_k!r}")
        if not 1 <= top_k <= len(names):
            raise ValueError(
                f"top_k is {top_k}; it must be between 1 and the number of labels "
                f"({len(names)})")
    if allow_ties:
        clashing = [n for n in names if "=" in n]
        if clashing:
            raise ValueError(
                f"label(s) {', '.join(repr(n) for n in clashing)} contain '=', which "
                f"allow_ties uses to store a tie (A=B); rename them or turn allow_ties off")


def generate_ranking_layout(annotation_scheme):
    """
    Generate HTML for a ranking / drag-and-drop annotation interface.

    Args:
        annotation_scheme (dict): Configuration including:
            - name: Schema identifier
            - description: Display description
            - labels: List of items to rank
            - allow_ties: Let the annotator tie an item with the one above
              (default false)
            - top_k: Rank only the top N items (default: rank them all)

    Returns:
        tuple: (html_string, key_bindings)
    """
    return safe_generate_layout(annotation_scheme, _generate_ranking_layout_internal)


def _row_html(lbl, label_data, rank_text, top_k, allow_ties):
    safe_lbl = escape_html_content(lbl)
    tooltip_html = generate_tooltip_html(label_data) if isinstance(label_data, dict) else ""
    tie_button = (
        f'<button type="button" class="ranking-tie" aria-pressed="false" '
        f'title="Tie with the item above" aria-label="Tie {safe_lbl} with the item above">=</button>'
        if allow_ties else "")
    zone_buttons = (
        f'<button type="button" class="ranking-remove" title="Take out of your top {top_k}" '
        f'aria-label="Take {safe_lbl} out of your top {top_k}">&times;</button>'
        f'<button type="button" class="ranking-add" title="Add to your top {top_k}" '
        f'aria-label="Add {safe_lbl} to your top {top_k}">Add</button>'
        if top_k else "")
    return f"""
                <div class="ranking-item" draggable="true" tabindex="0" data-value="{safe_lbl}" {tooltip_html}>
                    <span class="ranking-handle" aria-hidden="true">&#9776;</span>
                    <span class="ranking-rank">{rank_text}</span>
                    <span class="ranking-label">{safe_lbl}</span>
                    {'<span class="ranking-tie-mark" aria-hidden="true">tied</span>' if allow_ties else ''}
                    <div class="ranking-buttons">
                        <button type="button" class="ranking-up" title="Move up" aria-label="Move {safe_lbl} up">&#9650;</button>
                        <button type="button" class="ranking-down" title="Move down" aria-label="Move {safe_lbl} down">&#9660;</button>
                        {tie_button}{zone_buttons}
                    </div>
                </div>
        """


def _generate_ranking_layout_internal(annotation_scheme):
    schema_name = annotation_scheme["name"]
    safe_schema = escape_html_content(schema_name)
    description = annotation_scheme["description"]
    labels = annotation_scheme.get("labels", [])
    layout_attrs = generate_layout_attributes(annotation_scheme)
    validation = generate_validation_attribute(annotation_scheme)

    if not labels:
        raise ValueError(f"ranking schema '{schema_name}' requires 'labels'")
    validate_ranking_scheme(annotation_scheme)
    allow_ties = annotation_scheme.get("allow_ties", False) is True
    top_k = annotation_scheme.get("top_k")

    label_names = _label_names(labels)
    identifiers = generate_element_identifier(schema_name, "rank_order", "hidden")
    initial_order = ",".join(label_names)

    help_bits = []
    if top_k:
        help_bits.append(f"Pick your top {top_k}: drag items into the box, or use Add.")
        help_bits.append("Reorder them with the arrows.")
    else:
        help_bits.append("Drag to reorder, or use the arrow buttons.")
    if allow_ties:
        help_bits.append("Use = to tie an item with the one above it.")
    keys = "Keys on a focused item: Arrow Up and Arrow Down move it"
    if top_k:
        keys += "; Enter adds it or takes it out"
    if allow_ties:
        keys += "; = ties it with the item above"
    help_text = " ".join(help_bits)

    form_attrs = ""
    if top_k:
        form_attrs += f' data-top-k="{int(top_k)}"'
    if allow_ties:
        form_attrs += ' data-allow-ties="true"'

    html = f"""
    <form id="{safe_schema}" class="annotation-form ranking shadcn-ranking-container"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-annotation-type="ranking"
          data-schema-name="{safe_schema}"{form_attrs}
          {layout_attrs}>
        {get_ai_wrapper()}
        <fieldset schema="{safe_schema}">
            <legend class="shadcn-ranking-title">{escape_html_content(description)}</legend>
            <p class="schema-help-text">{escape_html_content(help_text)}</p>
            <p class="ranking-keys">{escape_html_content(keys)}.</p>
            <input type="hidden"
                   class="annotation-input ranking-order-input"
                   id="{identifiers['id']}"
                   name="{identifiers['name']}"
                   schema="{identifiers['schema']}"
                   label_name="{identifiers['label_name']}"
                   validation="{validation}"
                   value=""
                   data-placeholder-order="{escape_html_content(initial_order)}">
    """

    if top_k:
        html += f"""
            <div class="ranking-zone ranking-zone-top">
                <p class="ranking-zone-title" id="ranking-top-title-{safe_schema}">Your top {int(top_k)}
                    <span class="ranking-count">(0 of {int(top_k)} ranked)</span></p>
                <div class="ranking-list" id="ranking-list-{safe_schema}" data-schema="{safe_schema}"
                     data-zone="ranked" aria-labelledby="ranking-top-title-{safe_schema}">
                </div>
                <p class="ranking-empty">Nothing ranked yet. Drag an item here, or press Add on it.</p>
            </div>
            <div class="ranking-zone ranking-zone-pool">
                <p class="ranking-zone-title" id="ranking-pool-title-{safe_schema}">Not ranked</p>
                <div class="ranking-pool" id="ranking-pool-{safe_schema}" data-zone="pool"
                     aria-labelledby="ranking-pool-title-{safe_schema}">
        """
        for i, lbl in enumerate(label_names):
            html += _row_html(lbl, labels[i], "&ndash;", top_k, allow_ties)
        html += """
                </div>
            </div>
        """
    else:
        html += f"""
            <div class="ranking-list" id="ranking-list-{safe_schema}" data-schema="{safe_schema}" data-zone="ranked">
        """
        for i, lbl in enumerate(label_names):
            html += _row_html(lbl, labels[i], str(i + 1), top_k, allow_ties)
        html += """
            </div>
        """

    # The schema name as a JS string, safe inside <script>.
    schema_js = json.dumps(schema_name).replace("<", "\\u003c").replace(">", "\\u003e")
    html += f"""
            <p class="ranking-message" role="status" aria-live="polite"></p>
        </fieldset>
    </form>
    <script>
    {_RANKING_SCRIPT.replace("__SCHEMA__", schema_js)}
    </script>
    """

    key_bindings = []
    logger.info(f"Generated ranking layout for {schema_name} with {len(label_names)} items")
    return html, key_bindings


#: The widget. A plain string (not an f-string), so its braces are its own;
#: ``__SCHEMA__`` is replaced with the schema name as a JS string.
_RANKING_SCRIPT = r"""
    (function() {
        const schema = __SCHEMA__;
        const list = document.getElementById('ranking-list-' + schema);
        if (!list) return;
        const form = list.closest('form');
        const hiddenInput = form.querySelector('.ranking-order-input');
        const pool = form.querySelector('.ranking-pool');
        const message = form.querySelector('.ranking-message');
        const countEl = form.querySelector('.ranking-count');
        const emptyEl = form.querySelector('.ranking-empty');
        const topK = parseInt(form.getAttribute('data-top-k'), 10) || null;
        const allowTies = form.getAttribute('data-allow-ties') === 'true';
        const rows = Array.prototype.slice.call(form.querySelectorAll('.ranking-item'));
        const values = rows.map(function (r) { return r.getAttribute('data-value'); });
        const byValue = {};
        rows.forEach(function (r) { byValue[r.getAttribute('data-value')] = r; });
        list.setAttribute('data-ranking-widget', 'true');
        if (pool) pool.setAttribute('data-ranking-widget', 'true');

        // The ranked part, best first, as tiers: [["A"], ["D", "B"], ["C"]]
        // stores "A,D=B,C". With top_k, a label in no tier is not ranked.
        let tiers = [];
        function initialTiers() {
            return topK ? [] : values.map(function (v) { return [v]; });
        }
        tiers = initialTiers();

        function rankedCount() {
            return tiers.reduce(function (n, t) { return n + t.length; }, 0);
        }
        function locate(value) {
            for (let t = 0; t < tiers.length; t++) {
                const m = tiers[t].indexOf(value);
                if (m >= 0) return {t: t, m: m};
            }
            return null;
        }
        function serialize() {
            return tiers.map(function (t) { return t.join('='); }).join(',');
        }
        function say(text) {
            if (message) message.textContent = text || '';
        }

        /* A stored order back into tiers. Known labels are matched first, so
           a label with a comma in it ("Paris, France") stays whole; "," ends
           a tier and "=" ties. A label no longer in the config is skipped. */
        function parseOrder(stored) {
            const known = values.filter(function (v) { return v; })
                .sort(function (a, b) { return b.length - a.length; });
            const out = [], seen = {};
            let tier = [], pos = 0;
            const n = stored.length;
            while (pos < n) {
                while (stored.charAt(pos) === ' ') pos++;
                if (pos >= n) break;
                let match = null, stop = -1;
                for (let i = 0; i < known.length; i++) {
                    const v = known[i], end = pos + v.length, c = stored.charAt(end);
                    if (stored.substr(pos, v.length) === v && (end === n || c === ',' || c === '=')) {
                        match = v; stop = end; break;
                    }
                }
                if (match === null) {
                    stop = pos;
                    while (stop < n && stored.charAt(stop) !== ',' && stored.charAt(stop) !== '=') stop++;
                    match = stored.slice(pos, stop).trim();
                }
                if (match && byValue[match] && !seen[match]) {
                    seen[match] = true;
                    tier.push(match);
                }
                if (stored.charAt(stop) !== '=') {
                    if (tier.length) out.push(tier);
                    tier = [];
                }
                pos = stop + 1;
            }
            if (tier.length) out.push(tier);
            return out;
        }

        function setShown(el, shown) {
            if (el) el.hidden = !shown;
        }

        /* Draw the tiers: rows in order, shared numbers for a tie, the
           buttons each row can use. Reads the state, writes nothing. */
        function render() {
            const focused = document.activeElement;
            let position = 1;
            tiers.forEach(function (tier, t) {
                tier.forEach(function (value, m) {
                    const row = byValue[value];
                    list.appendChild(row);
                    row.setAttribute('data-zone', 'ranked');
                    row.setAttribute('data-tied', m > 0 ? 'true' : 'false');
                    row.querySelector('.ranking-rank').textContent = String(position);
                    row.setAttribute('aria-label', value + ', rank ' + position +
                        (tier.length > 1 ? ', tied' : ''));
                    const first = t === 0 && m === 0;
                    const up = row.querySelector('.ranking-up');
                    const down = row.querySelector('.ranking-down');
                    setShown(up, true);
                    setShown(down, true);
                    up.disabled = t === 0 && tier.length === 1;
                    down.disabled = !topK && t === tiers.length - 1 && tier.length === 1;
                    const tie = row.querySelector('.ranking-tie');
                    if (tie) {
                        setShown(tie, true);
                        tie.disabled = first;
                        tie.setAttribute('aria-pressed', m > 0 ? 'true' : 'false');
                    }
                    setShown(row.querySelector('.ranking-remove'), true);
                    setShown(row.querySelector('.ranking-add'), false);
                    const mark = row.querySelector('.ranking-tie-mark');
                    if (mark) mark.hidden = tier.length < 2;
                });
                position += tier.length;
            });
            if (pool) {
                values.forEach(function (value) {
                    if (locate(value)) return;
                    const row = byValue[value];
                    pool.appendChild(row);
                    row.setAttribute('data-zone', 'pool');
                    row.setAttribute('data-tied', 'false');
                    row.querySelector('.ranking-rank').textContent = '–';
                    row.setAttribute('aria-label', value + ', not ranked');
                    ['.ranking-up', '.ranking-down', '.ranking-tie', '.ranking-remove', '.ranking-tie-mark']
                        .forEach(function (sel) { setShown(row.querySelector(sel), false); });
                    setShown(row.querySelector('.ranking-add'), true);
                });
            }
            const ranked = rankedCount();
            if (countEl) countEl.textContent = '(' + ranked + ' of ' + topK + ' ranked)';
            if (emptyEl) emptyEl.hidden = ranked > 0;
            if (focused && form.contains(focused) && document.activeElement !== focused) {
                const row = focused.closest('.ranking-item');
                if (focused.hidden || focused.disabled) {
                    if (row) row.focus();
                } else {
                    focused.focus();
                }
            }
        }

        /* top_k: the scheme is not complete until exactly top_k are ranked.
           annotation.js reads this when the scheme is required. */
        function declare() {
            if (!topK) return;
            const n = rankedCount();
            if (n === topK) {
                form.removeAttribute('data-incomplete-reason');
            } else if (n < topK) {
                form.setAttribute('data-incomplete-reason',
                    'rank ' + (topK - n) + ' more (your top ' + topK + ')');
            } else {
                form.setAttribute('data-incomplete-reason',
                    'take ' + (n - topK) + ' out (your top ' + topK + ')');
            }
        }

        // The annotator's own change: write the order and mark it theirs.
        function updateOrder() {
            hiddenInput.value = serialize();
            hiddenInput.setAttribute('data-modified', 'true');
            hiddenInput.dispatchEvent(new Event('change', { bubbles: true }));
            declare();
        }

        function commit(changed) {
            if (!changed) return;
            render();
            updateOrder();
        }

        function take(value) {
            const at = locate(value);
            if (!at) return null;
            tiers[at.t].splice(at.m, 1);
            if (!tiers[at.t].length) tiers.splice(at.t, 1);
            return at;
        }

        function addToRanked(value) {
            if (locate(value)) return false;
            if (topK && rankedCount() >= topK) {
                say('Your top ' + topK + ' is full. Take one out first.');
                return false;
            }
            tiers.push([value]);
            say('');
            return true;
        }

        function unrank(value) {
            if (!topK || !take(value)) return false;
            say('');
            return true;
        }

        function moveUp(value) {
            const at = locate(value);
            if (!at) return addToRanked(value);
            const tier = tiers[at.t];
            if (tier.length > 1) {
                tier.splice(at.m, 1);
                tiers.splice(at.t, 0, [value]);
            } else if (at.t > 0) {
                tiers.splice(at.t - 1, 2, tiers[at.t], tiers[at.t - 1]);
            } else {
                return false;
            }
            return true;
        }

        function moveDown(value) {
            const at = locate(value);
            if (!at) return false;
            const tier = tiers[at.t];
            if (tier.length > 1) {
                tier.splice(at.m, 1);
                tiers.splice(at.t + 1, 0, [value]);
            } else if (at.t < tiers.length - 1) {
                tiers.splice(at.t, 2, tiers[at.t + 1], tiers[at.t]);
            } else {
                return unrank(value);
            }
            return true;
        }

        /* Tie with the row above, or untie: the row and every row tied
           below it start a new tier. */
        function toggleTie(value) {
            if (!allowTies) return false;
            const at = locate(value);
            if (!at) return false;
            if (at.m > 0) {
                tiers.splice(at.t + 1, 0, tiers[at.t].splice(at.m));
            } else if (at.t > 0) {
                tiers[at.t - 1] = tiers[at.t - 1].concat(tiers[at.t]);
                tiers.splice(at.t, 1);
            } else {
                return false;
            }
            return true;
        }

        // Buttons
        form.addEventListener('click', function (e) {
            const btn = e.target.closest('.ranking-up, .ranking-down, .ranking-tie, .ranking-remove, .ranking-add');
            if (!btn || !form.contains(btn)) return;
            e.preventDefault();
            const row = btn.closest('.ranking-item');
            if (!row) return;
            const value = row.getAttribute('data-value');
            let changed = false;
            if (btn.classList.contains('ranking-up')) changed = moveUp(value);
            else if (btn.classList.contains('ranking-down')) changed = moveDown(value);
            else if (btn.classList.contains('ranking-tie')) changed = toggleTie(value);
            else if (btn.classList.contains('ranking-remove')) changed = unrank(value);
            else if (btn.classList.contains('ranking-add')) changed = addToRanked(value);
            commit(changed);
        });

        // Keyboard, on a focused row or one of its buttons
        form.addEventListener('keydown', function (e) {
            if (e.ctrlKey || e.metaKey || e.altKey) return;
            const row = e.target.closest && e.target.closest('.ranking-item');
            if (!row || !form.contains(row)) return;
            const value = row.getAttribute('data-value');
            const onRow = e.target === row;
            let changed = false, handled = true;
            if (e.key === 'ArrowUp') changed = moveUp(value);
            else if (e.key === 'ArrowDown') changed = moveDown(value);
            else if (e.key === '=' && allowTies) changed = toggleTie(value);
            else if ((e.key === 'Delete' || e.key === 'Backspace') && topK && onRow) changed = unrank(value);
            else if ((e.key === 'Enter' || e.key === ' ') && topK && onRow) {
                changed = locate(value) ? unrank(value) : addToRanked(value);
            } else handled = false;
            if (!handled) return;
            e.preventDefault();
            commit(changed);
            if (onRow) row.focus();
        });

        // Drag and drop: rows move between and within the zones.
        let dragged = null;
        function clearMarks() {
            form.querySelectorAll('.drag-over, .drag-over-after').forEach(function (el) {
                el.classList.remove('drag-over', 'drag-over-after');
            });
        }
        form.addEventListener('dragstart', function (e) {
            const row = e.target.closest && e.target.closest('.ranking-item');
            if (!row || !form.contains(row)) return;
            dragged = row;
            row.classList.add('dragging');
            e.dataTransfer.effectAllowed = 'move';
            try { e.dataTransfer.setData('text/plain', row.getAttribute('data-value')); } catch (err) { /* old browsers */ }
        });
        form.addEventListener('dragend', function () {
            if (dragged) dragged.classList.remove('dragging');
            dragged = null;
            clearMarks();
        });
        function dropZone(e) {
            return e.target.closest && (e.target.closest('.ranking-zone-pool') ? pool
                : (e.target.closest('.ranking-zone-top') || e.target.closest('.ranking-list')) ? list : null);
        }
        form.addEventListener('dragover', function (e) {
            if (!dragged) return;
            const zone = dropZone(e);
            if (!zone) return;
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
            clearMarks();
            const target = e.target.closest('.ranking-item');
            if (zone === list && target && target !== dragged) {
                const rect = target.getBoundingClientRect();
                target.classList.add(e.clientY < rect.top + rect.height / 2 ? 'drag-over' : 'drag-over-after');
            }
        });
        form.addEventListener('drop', function (e) {
            if (!dragged) return;
            const zone = dropZone(e);
            if (!zone) return;
            e.preventDefault();
            const value = dragged.getAttribute('data-value');
            const target = e.target.closest('.ranking-item');
            clearMarks();
            if (zone === pool) {
                commit(unrank(value));
                return;
            }
            if (topK && !locate(value) && rankedCount() >= topK) {
                say('Your top ' + topK + ' is full. Take one out first.');
                return;
            }
            if (target === dragged) return;
            take(value);
            const at = target ? locate(target.getAttribute('data-value')) : null;
            if (!at) {
                tiers.push([value]);
            } else {
                const rect = target.getBoundingClientRect();
                const before = e.clientY < rect.top + rect.height / 2;
                const tier = tiers[at.t];
                if (before) {
                    if (at.m === 0) tiers.splice(at.t, 0, [value]);
                    else tier.splice(at.m, 0, value);      // inside a tie: joins it
                } else if (at.m === tier.length - 1) {
                    tiers.splice(at.t + 1, 0, [value]);
                } else {
                    tier.splice(at.m + 1, 0, value);
                }
            }
            say('');
            commit(true);
        });

        /**
         * Put the rows in the order the server restored, if it restored one.
         *
         * Read-only on purpose: it redraws the rows, and does not write the
         * hidden input, stamp it as the annotator's or announce a change.
         * That is the whole difference from updateOrder().
         *
         * The widget does this itself so it holds on every render path. The
         * annotation page also runs restoreRankingAnnotations(), which calls
         * back in here; phase pages (consent, instructions, surveys) run no
         * such pass, so a ranking answered on a survey page was rendered
         * back in the config order while the input held the real answer.
         * With top_k a partial order goes in the top zone and the rest in
         * the pool; without it, a label the order does not name goes last.
         */
        function applyStoredOrder(stored) {
            tiers = parseOrder(String(stored || ''));
            if (!topK) {
                values.forEach(function (v) { if (!locate(v)) tiers.push([v]); });
            }
            say('');
            render();
            declare();
        }

        function resetOrder() {
            tiers = initialTiers();
            say('');
            form.removeAttribute('data-incomplete-reason');
            render();
        }

        if (hiddenInput.value) {
            applyStoredOrder(hiddenInput.value);
        } else {
            render();
        }

        // Deliberately NOT calling updateOrder() on load. It writes the current
        // order into the hidden input, stamps data-modified='true' and
        // dispatches `change`, so the config default arrived already flagged as
        // the annotator's own answer. Two consequences: an untouched ranking was
        // stored for every item merely scrolled past, and on a return visit this
        // ran after the server had injected the saved order, overwrote it with the
        // config order, and the resulting `change` replaced currentAnnotations
        // before restoreRankingAnnotations() could read it -- so a ranking the
        // annotator had given was destroyed on screen and then on disk. The rows
        // are numbered server-side, so nothing needs to run before the first edit.

        // annotation.js restores and resets through these.
        hiddenInput._potatoRanking = {
            apply: applyStoredOrder,
            reset: resetOrder,
            order: serialize,
        };
    })();
"""
