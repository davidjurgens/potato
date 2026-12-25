/**
 * Span boundary snapping (span_snapping; potato/ai/span_snap.py).
 *
 * When a drag over text becomes a span, the server is asked whether its edges
 * sit within a token or two of a likely boundary; if so the span is saved with
 * the snapped edges and a note says so, with Undo. Holding Alt while dragging
 * skips snapping. Only the edges move; the label is never changed.
 *
 * window.POTATO_SPAN_SNAP = {schemes: [...]}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_SPAN_SNAP;
    const manager = window.spanManager;
    if (!cfg || !Array.isArray(cfg.schemes) || !manager || manager.__snapWrapped) return;

    let altHeld = false;
    // Captured before span-core's own mouseup handler reads the selection.
    document.addEventListener('mouseup', (e) => { altHeld = !!e.altKey; }, true);
    document.addEventListener('keyup', (e) => { altHeld = !!e.altKey; }, true);

    function itemText() {
        const el = document.getElementById('text-content');
        return el ? (el.getAttribute('data-original-text') || el.textContent || '') : '';
    }

    function post(url, body) {
        return fetch(url, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            credentials: 'same-origin', body: JSON.stringify(body),
        });
    }

    function removeNote() {
        document.querySelectorAll('.span-snap-note').forEach(n => n.remove());
    }

    function showNote(schema, onUndo) {
        removeNote();
        const note = document.createElement('div');
        note.className = 'span-snap-note';
        note.setAttribute('role', 'status');
        const text = document.createElement('span');
        text.textContent = 'Snapped to the nearest word boundaries.';
        const undo = document.createElement('button');
        undo.type = 'button';
        undo.className = 'btn btn-link btn-sm';
        undo.textContent = 'Undo';
        undo.addEventListener('click', () => { removeNote(); onUndo(); });
        const hint = document.createElement('span');
        hint.className = 'span-snap-hint';
        hint.textContent = '(hold Alt while selecting to skip)';
        note.append(text, ' ', undo, ' ', hint);
        const form = document.querySelector(`form[data-schema-name="${CSS.escape(schema)}"]`)
            || document.querySelector('.annotation-form');
        if (form) (form.querySelector('fieldset') || form).appendChild(note);
        setTimeout(() => { if (note.isConnected) note.remove(); }, 8000);
    }

    const original = manager.saveSpan.bind(manager);
    manager.saveSpan = async function (span) {
        const schema = span && (span.schema || manager.currentSchema);
        const eligible = span && !span.prelabel && !span.__noSnap && !altHeld
            && cfg.schemes.includes(schema)
            && !(span.additional_parts && span.additional_parts.length)
            && Number.isInteger(span.start) && Number.isInteger(span.end);
        let before = null;
        if (eligible) {
            try {
                const response = await post('/api/span_snap', {
                    instance_id: manager.currentInstanceId, schema, start: span.start, end: span.end,
                });
                const result = response.ok ? await response.json() : null;
                if (result && result.snapped) {
                    before = {start: span.start, end: span.end, id: span.id, text: span.text};
                    span.id = span.id.replace(new RegExp(`_${span.start}_${span.end}$`),
                                              `_${result.start}_${result.end}`);
                    span.start = result.start;
                    span.end = result.end;
                    // The server's offsets are code points; substring counts UTF-16 units.
                    span.text = Array.from(itemText()).slice(result.start, result.end).join('')
                                || span.text;
                }
            } catch (err) {
                /* the span as drawn */
            }
        }
        const out = await original(span);
        if (before) {
            const snappedId = span.id;
            showNote(schema, async () => {
                await manager.deleteSpan(snappedId);
                const restored = {...span, start: before.start, end: before.end, id: before.id,
                                  text: before.text, __noSnap: true};
                await original(restored);
                post('/api/span_snap/undo', {instance_id: manager.currentInstanceId, schema})
                    .catch(() => {});
            });
        }
        return out;
    };
    manager.__snapWrapped = true;
    document.addEventListener('potato:instance-ready', removeNote);

    const style = document.createElement('style');
    style.textContent = `
.span-snap-note { margin: var(--space-sm, .5rem) 0 0; font-size: var(--text-dense, .875rem);
  color: var(--foreground, #222); }
.span-snap-hint { color: var(--muted-foreground, #555); }
`;
    document.head.appendChild(style);
})();
