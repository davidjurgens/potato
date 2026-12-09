/**
 * QDA code-definition check (decision_assist.code_fit_check).
 *
 * When the coder adds a coded span, asks the server whether the excerpt fits
 * the code's current definition (potato/ai/code_fit.py). Usually the answer
 * is no note. When there is one, it offers Keep, Recode (back to the code
 * list; nothing is removed) and Revise the definition (opens the code's
 * definition editor in the codebook tray). "Not this session" turns the notes
 * off until the tab closes. Spans already on the page when an item opens are
 * not checked.
 */
(function () {
    'use strict';

    if (window.potatoCodeFit) return;
    const OFF_KEY = 'potato-code-fit-off';

    let known = null;          // span keys present on this item
    let instanceAtBaseline = null;

    function currentId() {
        try {
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    function spans() {
        const sm = window.spanManager;
        return sm && typeof sm.getSpans === 'function' ? sm.getSpans() : [];
    }

    function key(span) {
        return `${span.schema || ''}|${span.label}|${span.start}|${span.end}`;
    }

    function off() {
        try { return sessionStorage.getItem(OFF_KEY) === '1'; } catch (err) { return false; }
    }

    function post(url, body) {
        return fetch(url, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            credentials: 'same-origin', body: JSON.stringify(body),
        });
    }

    function removeNote() {
        document.querySelectorAll('.code-fit-note').forEach(n => n.remove());
    }

    function decide(instanceId, token, choice) {
        post('/api/code_fit_check/decision', {instance_id: instanceId, token, choice}).catch(() => {});
    }

    function showNote(instanceId, span, data) {
        removeNote();
        const note = document.createElement('div');
        note.className = 'code-fit-note';
        note.setAttribute('role', 'status');

        const message = document.createElement('p');
        message.className = 'code-fit-message';
        message.textContent = data.message;
        note.appendChild(message);

        const actions = document.createElement('div');
        actions.className = 'code-fit-actions';
        const button = (label, choice, then) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'btn btn-sm btn-outline-secondary';
            b.textContent = label;
            b.addEventListener('click', () => {
                decide(instanceId, data.token, choice);
                removeNote();
                if (then) then();
            });
            actions.appendChild(b);
            return b;
        };
        const keep = button('Keep', 'keep');
        button('Recode', 'recode', () => {
            const form = document.querySelector(`form[data-schema-name="${CSS.escape(span.schema || '')}"]`);
            const target = form && form.querySelector('input, button');
            if (target) target.focus();
        });
        button('Revise the definition', 'revise', () => {
            // The code's editor is in the codebook drawer: open it first.
            const panel = document.getElementById('cb-panel');
            const toggle = document.getElementById('cb-panel-toggle');
            if (panel && panel.hidden && toggle) toggle.click();
            const edit = document.querySelector(`.cb-node-edit[data-code-name="${CSS.escape(data.code)}"]`);
            if (edit && !(edit.closest('.cb-node-row') || edit).parentNode.querySelector('.cb-inline-edit')) {
                edit.click();
            }
            const editor = document.querySelector('.cb-inline-edit textarea, .cb-inline-edit input');
            if (editor) editor.focus();
            else if (edit) edit.scrollIntoView({block: 'center'});
        });
        const quiet = document.createElement('button');
        quiet.type = 'button';
        quiet.className = 'btn btn-link btn-sm code-fit-off';
        quiet.textContent = 'Not this session';
        quiet.addEventListener('click', () => {
            try { sessionStorage.setItem(OFF_KEY, '1'); } catch (err) { /* private mode */ }
            removeNote();
        });
        actions.appendChild(quiet);
        note.appendChild(actions);

        const form = document.querySelector(`form[data-schema-name="${CSS.escape(span.schema || '')}"]`);
        const host = (form && (form.querySelector('fieldset') || form)) || document.querySelector('.annotation-form');
        if (!host) return;
        host.appendChild(note);
        keep.focus({preventScroll: true});
    }

    async function check(instanceId, span) {
        try {
            const response = await post('/api/code_fit_check', {
                instance_id: instanceId, code: span.label, start: span.start, end: span.end,
            });
            if (!response.ok) return;
            const data = await response.json();
            if (data.note && data.message && currentId() === instanceId && !off()) {
                showNote(instanceId, span, data);
            }
        } catch (err) {
            /* no note */
        }
    }

    function onRendered() {
        const id = currentId();
        const now = spans();
        if (known === null || instanceAtBaseline !== id) {
            known = new Set(now.map(key));
            instanceAtBaseline = id;
            return;
        }
        const added = now.filter(s => !known.has(key(s)));
        now.forEach(s => known.add(key(s)));
        if (off() || !id) return;
        added.forEach(span => check(id, span));
    }

    document.addEventListener('potato:spansRendered', onRendered);
    // A new item is noticed by its id on the next render, which takes the
    // restored spans as the baseline whichever event comes first.
    document.addEventListener('potato:instance-ready', removeNote);

    window.potatoCodeFit = {onRendered, check};

    const style = document.createElement('style');
    style.textContent = `
.code-fit-note { margin: var(--space-sm, .5rem) 0 0; padding: var(--space-sm, .5rem);
  border: 1px solid var(--border, #ddd); border-radius: var(--radius, 6px);
  background: var(--muted, #f4f4f5); }
.code-fit-message { margin: 0 0 var(--space-xs, .25rem); font-size: var(--text-dense, .875rem); }
.code-fit-actions { display: flex; flex-wrap: wrap; gap: var(--space-xs, .25rem); align-items: center; }
`;
    document.head.appendChild(style);
})();
