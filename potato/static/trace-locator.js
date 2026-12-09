/**
 * First-error locator for agent traces (decision_assist.trace_locator).
 *
 * Once the annotator's verdict says the run failed (saved), asks the server
 * where the first error probably is (potato/ai/trace_locator.py) and outlines
 * that run of steps. A small panel names the range and offers bisection:
 * "Is step 14 already wrong?" Each Yes or No narrows the range; the server
 * picks the next step to ask about. The annotator marks the first error in
 * the process_reward scheme as usual: nothing here marks a step.
 *
 * window.POTATO_TRACE_LOCATOR = {schemes: [...], verdict: "outcome"}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_TRACE_LOCATOR;
    if (!cfg || !Array.isArray(cfg.schemes) || !cfg.schemes.length || window.potatoTraceLocator) return;

    const answers = {};      // scheme -> [{step, wrong}]
    let forInstance = null;

    function currentId() {
        try {
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    function stepEls() {
        const scope = document.querySelector('.cot-trace-display')
            || document.querySelector('.coding-trace-display')
            || document.querySelector('.live-coding-agent-viewer')
            || document;
        return Array.from(scope.querySelectorAll('[data-turn-index]')).sort((a, b) =>
            parseInt(a.getAttribute('data-turn-index'), 10) - parseInt(b.getAttribute('data-turn-index'), 10));
    }

    function panelFor(scheme) {
        const form = document.querySelector(`form[data-schema-name="${CSS.escape(scheme)}"]`)
            || document.getElementById(scheme);
        if (!form) return null;
        let panel = form.querySelector('.trace-locator-panel');
        if (!panel) {
            panel = document.createElement('div');
            panel.className = 'trace-locator-panel';
            panel.setAttribute('role', 'region');
            panel.setAttribute('aria-label', 'Where the first error probably is');
            (form.querySelector('fieldset') || form).prepend(panel);
        }
        return panel;
    }

    function clear() {
        document.querySelectorAll('.trace-locator-region').forEach(el => el.classList.remove('trace-locator-region'));
        document.querySelectorAll('.trace-locator-panel').forEach(el => el.remove());
    }

    function tint(range) {
        document.querySelectorAll('.trace-locator-region').forEach(el => el.classList.remove('trace-locator-region'));
        stepEls().forEach((el, i) => {
            if (i >= range[0] && i <= range[1]) el.classList.add('trace-locator-region');
        });
    }

    function render(scheme, data) {
        const panel = panelFor(scheme);
        if (!panel) return;
        const bisect = data.bisect || {};
        const range = bisect.range || data.region;
        tint(range);
        panel.replaceChildren();
        const text = document.createElement('p');
        text.className = 'trace-locator-text';
        text.textContent = range[0] === range[1]
            ? `From your answers, the first error is step ${range[0] + 1}. Check it before marking it.`
            : `The first error is probably in steps ${range[0] + 1}–${range[1] + 1} (outlined). `
              + 'Steps outside the outline can still be wrong.';
        panel.appendChild(text);
        if (!bisect.done && Number.isInteger(bisect.ask)) {
            const ask = document.createElement('div');
            ask.className = 'trace-locator-ask';
            const q = document.createElement('span');
            q.textContent = `Is step ${bisect.ask + 1} already wrong?`;
            ask.appendChild(q);
            for (const [label, wrong] of [['Yes', true], ['No', false]]) {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'btn btn-sm btn-outline-secondary';
                button.textContent = label;
                button.addEventListener('click', () => {
                    (answers[scheme] = answers[scheme] || []).push({step: bisect.ask, wrong});
                    load(scheme, true);
                });
                ask.appendChild(button);
            }
            const show = document.createElement('button');
            show.type = 'button';
            show.className = 'btn btn-link btn-sm';
            show.textContent = `Show step ${bisect.ask + 1}`;
            show.addEventListener('click', () => {
                const el = stepEls()[bisect.ask];
                if (el) el.scrollIntoView({block: 'center', behavior: 'smooth'});
            });
            ask.appendChild(show);
            panel.appendChild(ask);
        }
    }

    async function load(scheme, focusPanel) {
        const id = currentId();
        if (!id) return;
        try {
            const response = await fetch('/api/trace_locator', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                credentials: 'same-origin',
                body: JSON.stringify({instance_id: id, schema: scheme, answers: answers[scheme] || []}),
            });
            if (!response.ok || currentId() !== id) return;
            const data = await response.json();
            if (!data.region) return;
            render(scheme, data);
            if (focusPanel) {
                const first = document.querySelector('.trace-locator-ask button');
                if (first) first.focus();
            }
        } catch (err) {
            /* no region */
        }
    }

    function loadAll() {
        const id = currentId();
        if (id !== forInstance) {
            forInstance = id;
            clear();
            cfg.schemes.forEach(s => { answers[s] = []; });
        }
        cfg.schemes.forEach(s => load(s, false));
    }

    document.addEventListener('potato:instance-ready', loadAll);
    document.addEventListener('potato:annotations-saved', loadAll);
    window.potatoTraceLocator = {load, loadAll};

    const style = document.createElement('style');
    style.textContent = `
/* Step cards already carry a background and a left border: outline instead. */
.trace-locator-region { outline: 2px dashed var(--primary, #4f46e5); outline-offset: 3px; }
.trace-locator-panel { margin: 0 0 var(--space-sm, .5rem); padding: var(--space-sm, .5rem);
  border: 1px solid var(--border, #ddd); border-radius: var(--radius, 6px); background: var(--muted, #f4f4f5); }
.trace-locator-text { margin: 0 0 var(--space-xs, .25rem); font-size: var(--text-dense, .875rem); }
.trace-locator-ask { display: flex; flex-wrap: wrap; gap: var(--space-xs, .25rem); align-items: center;
  font-size: var(--text-dense, .875rem); }
`;
    document.head.appendChild(style);
})();
