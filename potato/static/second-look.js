/**
 * Second look on confident disagreement (decision_assist.second_look).
 *
 * Wraps Next. The answer is saved first, then the server checks it against
 * the study's calibrated decision model (potato/ai/second_look.py). When the
 * model confidently disagrees, or on a placebo draw, a note asks the annotator
 * to look again, with "Keep my answer" and "Change". Keep moves on; Change
 * returns them to the item, and the next Next moves on without asking again.
 * Anything going wrong (no model, a slow answer, an error) means no note: the
 * check must never stop the annotator from moving on.
 *
 * The note says nothing about what the model thinks unless the study set
 * `reveal`, and the server sends nothing it does not show.
 */
(function () {
    'use strict';

    const original = window.navigateToNext;
    if (typeof original !== 'function' || window.potatoSecondLook) return;

    let checkedFor = null;      // the item the server has already been asked about

    function currentId() {
        try {
            // `currentInstance` is annotation.js's top-level binding.
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    function post(url, body) {
        return fetch(url, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            credentials: 'same-origin',
            body: JSON.stringify(body),
        });
    }

    function removeNote() {
        const note = document.querySelector('.second-look-note');
        if (note) note.remove();
    }

    function focusScheme(scheme) {
        const box = document.querySelector(`[data-schema-name="${CSS.escape(scheme)}"]`)
            || document.querySelector('.annotation-form');
        const target = box && box.querySelector('input:not([type=hidden]), select, textarea, button');
        if (target) target.focus();
        else if (box) box.scrollIntoView({block: 'center'});
    }

    function showNote(instanceId, result, options) {
        removeNote();
        const note = document.createElement('div');
        note.className = 'second-look-note';
        note.setAttribute('role', 'alertdialog');
        note.setAttribute('aria-labelledby', 'second-look-message');
        note.tabIndex = -1;

        const message = document.createElement('p');
        message.id = 'second-look-message';
        message.className = 'second-look-message';
        message.textContent = result.message;
        note.appendChild(message);

        if (result.model_label) {
            const label = document.createElement('p');
            label.className = 'second-look-detail';
            label.textContent = `The model's answer: ${result.model_label}`;
            note.appendChild(label);
        } else if (result.distribution && Object.keys(result.distribution).length) {
            const list = document.createElement('p');
            list.className = 'second-look-detail';
            const top = Object.entries(result.distribution).sort((a, b) => b[1] - a[1]).slice(0, 3);
            list.textContent = 'The model: ' + top.map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(', ');
            note.appendChild(list);
        }

        const buttons = document.createElement('div');
        buttons.className = 'second-look-buttons';
        const keep = document.createElement('button');
        keep.type = 'button';
        keep.className = 'shadcn-button shadcn-button-primary second-look-keep';
        keep.textContent = 'Keep my answer';
        const change = document.createElement('button');
        change.type = 'button';
        change.className = 'shadcn-button shadcn-button-outline second-look-change';
        change.textContent = 'Change';
        buttons.append(keep, change);
        note.appendChild(buttons);

        const decide = (choice) => post('/api/second_look/decision',
            {instance_id: instanceId, token: result.token, choice}).catch(() => {});
        keep.addEventListener('click', async () => {
            keep.disabled = change.disabled = true;
            await decide('keep');
            removeNote();
            original(options);
        });
        change.addEventListener('click', () => {
            decide('change');
            removeNote();
            focusScheme(result.scheme);
        });
        note.addEventListener('keydown', (event) => {
            // Keys stay inside the note: Enter on a button presses it, and
            // nothing reaches the page's label shortcuts while it is open.
            event.stopPropagation();
            if (event.key === 'Escape') change.click();
        });

        const anchor = document.getElementById('next-btn');
        const host = (anchor && anchor.closest('.potato-nav'))
            || (anchor && anchor.parentElement) || document.querySelector('.annotation-form')
            || document.body;
        host.insertAdjacentElement(host === document.body ? 'afterbegin' : 'beforebegin', note);
        keep.focus();
    }

    async function secondLookNext(options = {}) {
        const instanceId = currentId();
        if ((options && options.bypassRequired) || !instanceId || checkedFor === instanceId) {
            return original(options);
        }
        // eslint-disable-next-line no-undef
        if (typeof isLoading !== 'undefined' && isLoading) return undefined;
        // eslint-disable-next-line no-undef
        if (typeof validateRequiredFields === 'function' && !validateRequiredFields({showErrors: false})) {
            return original(options);           // it shows the errors
        }
        let saved = true;
        try {
            // eslint-disable-next-line no-undef
            saved = await saveAnnotations();
        } catch (err) {
            saved = false;
        }
        if (saved === false) return original(options);
        let result = null;
        try {
            const response = await post('/api/second_look', {instance_id: instanceId});
            if (response.ok) result = await response.json();
        } catch (err) {
            result = null;
        }
        checkedFor = instanceId;
        if (!result || !result.prompt || currentId() !== instanceId) return original(options);
        showNote(instanceId, result, options);
        return undefined;
    }

    window.navigateToNext = secondLookNext;
    window.potatoSecondLook = {wrapped: original, next: secondLookNext, showNote};

    const style = document.createElement('style');
    style.textContent = `
.second-look-note {
  margin: var(--space-md, 1rem) 0;
  padding: var(--space-md, 1rem);
  border: 1px solid var(--border, #d0d4dc);
  border-radius: var(--radius, 8px);
  background: var(--card, #fff);
  color: var(--foreground, #111);
}
.second-look-note:focus { outline: 2px solid var(--ring, #4f46e5); outline-offset: 2px; }
.second-look-message { margin: 0 0 var(--space-sm, .5rem); font-weight: 600; }
.second-look-detail { margin: 0 0 var(--space-sm, .5rem); color: var(--muted-foreground, #555); }
.second-look-buttons { display: flex; flex-wrap: wrap; gap: var(--space-sm, .5rem); }
`;
    document.head.appendChild(style);
})();
