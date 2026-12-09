/**
 * Rationale and misclick check (decision_assist.rationale_check).
 *
 * Reads the "why?" box of each configured pair as the annotator types, and,
 * about 600 ms after they stop, when they change the label, and once the
 * label is saved, asks the server whether the explanation contradicts the
 * saved label
 * (potato/ai/rationale_check.py). A note appears under the box only when it
 * does; otherwise nothing is shown. The server answers nothing about labels
 * when there is no contradiction.
 *
 * window.POTATO_RATIONALE_CHECK = {pairs: [{text, label}], min_chars}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_RATIONALE_CHECK;
    if (!cfg || !Array.isArray(cfg.pairs) || !cfg.pairs.length || window.potatoRationaleCheck) return;

    const DEBOUNCE_MS = 600;
    const timers = {};
    const asked = {};      // pair text scheme -> last "label|text" sent

    function form(scheme) {
        return document.querySelector(`form[data-schema-name="${CSS.escape(scheme)}"]`);
    }

    function currentId() {
        try {
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    function textOf(pair) {
        const box = form(pair.text);
        const input = box && box.querySelector('textarea, input[type="text"]');
        return input ? input.value : '';
    }

    function labelOf(pair) {
        const box = form(pair.label);
        if (!box) return '';
        const select = box.querySelector('select');
        if (select) return select.value || '';
        const checked = box.querySelector('input[type="radio"]:checked');
        return checked ? (checked.getAttribute('label_name') || checked.value || '') : '';
    }

    function clearNote(pair) {
        const box = form(pair.text);
        const note = box && box.querySelector('.rationale-check-note');
        if (note) note.remove();
    }

    function showNote(pair, message) {
        const box = form(pair.text);
        if (!box) return;
        let note = box.querySelector('.rationale-check-note');
        if (!note) {
            note = document.createElement('p');
            note.className = 'rationale-check-note';
            // Polite: it must not interrupt typing.
            note.setAttribute('role', 'status');
            note.setAttribute('aria-live', 'polite');
            (box.querySelector('fieldset') || box).appendChild(note);
        }
        note.textContent = message;
    }

    async function check(pair) {
        const id = currentId();
        const text = textOf(pair).trim();
        const label = labelOf(pair);
        if (!id || !label || text.length < (cfg.min_chars || 1)) {
            clearNote(pair);
            return;
        }
        const key = `${id}|${label}|${text}`;
        if (asked[pair.text] === key) return;
        asked[pair.text] = key;
        try {
            const response = await fetch('/api/rationale_check', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                credentials: 'same-origin',
                body: JSON.stringify({instance_id: id, text_scheme: pair.text, label, rationale: text}),
            });
            if (!response.ok) { clearNote(pair); return; }
            const data = await response.json();
            // A later keystroke may have sent a newer request: keep the newest.
            if (asked[pair.text] !== key) return;
            if (data.note && data.message) showNote(pair, data.message);
            else clearNote(pair);
        } catch (err) {
            clearNote(pair);
        }
    }

    function schedule(pair) {
        clearTimeout(timers[pair.text]);
        timers[pair.text] = setTimeout(() => check(pair), DEBOUNCE_MS);
    }

    document.addEventListener('input', (event) => {
        for (const pair of cfg.pairs) {
            const box = form(pair.text);
            if (box && box.contains(event.target)) schedule(pair);
        }
    });
    document.addEventListener('change', (event) => {
        for (const pair of cfg.pairs) {
            const box = form(pair.label);
            if (box && box.contains(event.target)) schedule(pair);
        }
    });
    // The server checks only against the saved answer, and a label change is
    // saved about a second later: ask again once it is.
    document.addEventListener('potato:annotations-saved', () => {
        cfg.pairs.forEach(pair => { delete asked[pair.text]; schedule(pair); });
    });
    document.addEventListener('potato:instance-ready', () => {
        cfg.pairs.forEach(pair => { clearNote(pair); delete asked[pair.text]; });
    });

    window.potatoRationaleCheck = {check, labelOf, textOf};

    const style = document.createElement('style');
    style.textContent = `
.rationale-check-note { margin: var(--space-sm, .5rem) 0 0; font-size: var(--text-dense, .875rem);
  color: var(--foreground, #222); padding: var(--space-xs, .25rem) var(--space-sm, .5rem);
  background: var(--muted, #f4f4f5); border-radius: var(--radius, 6px); }
`;
    document.head.appendChild(style);
})();
