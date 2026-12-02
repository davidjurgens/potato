/**
 * lock_after_answer: an answer the annotator locks in becomes read-only.
 *
 * A scheme with `lock_after_answer: true` is wrapped in
 * `.answer-lock-container[data-lock-schema]` with a "Lock in answer" button
 * (server_utils/schemas/registry.py). The button is enabled once the scheme
 * has an answer. Pressing it saves the page, then asks the server to lock the
 * scheme on this item (POST /api/answer_locks). A locked scheme is made inert,
 * left out of every later save (annotation.js), and refused by the server if
 * a save tries to change it. Questions whose display_logic reads a locking
 * scheme stay hidden until it is locked (display-logic.js).
 */
(function () {
    'use strict';

    let lockedHere = new Set();
    let lockedFor = null;

    function containers() {
        return Array.from(document.querySelectorAll('.answer-lock-container[data-lock-schema]'));
    }

    function currentId() {
        if (typeof currentInstance !== 'undefined' && currentInstance && currentInstance.id) {
            return String(currentInstance.id);
        }
        const el = document.getElementById('instance_id');
        return el && el.value ? String(el.value) : null;
    }

    function hasAnswer(container, schema) {
        if (typeof currentAnnotations !== 'undefined' && currentAnnotations &&
                currentAnnotations[schema]) {
            const values = Object.values(currentAnnotations[schema]);
            if (values.some(v => v !== '' && v !== null && v !== undefined && v !== false)) {
                return true;
            }
        }
        // Inputs the page has not synced yet.
        return Array.from(container.querySelectorAll('.annotation-input')).some(input => {
            if (input.type === 'radio' || input.type === 'checkbox') return input.checked;
            if (input.type === 'range') return input.getAttribute('data-touched') === 'true';
            return (input.value || '').trim() !== '';
        });
    }

    function render() {
        containers().forEach(container => {
            const schema = container.dataset.lockSchema;
            const button = container.querySelector('.answer-lock-btn');
            const status = container.querySelector('.answer-lock-status');
            const locked = lockedHere.has(schema);
            container.classList.toggle('answer-locked', locked);
            const form = container.querySelector('form');
            if (form) {
                if (locked) {
                    form.setAttribute('inert', '');
                    form.querySelectorAll('input, select, textarea, button').forEach(el => {
                        if (!el.disabled) {
                            el.disabled = true;
                            el.setAttribute('data-lock-disabled', 'true');
                        }
                    });
                } else {
                    form.removeAttribute('inert');
                    form.querySelectorAll('[data-lock-disabled]').forEach(el => {
                        el.disabled = false;
                        el.removeAttribute('data-lock-disabled');
                    });
                }
            }
            if (button) {
                button.hidden = locked;
                button.disabled = locked || !hasAnswer(container, schema);
            }
            if (status) {
                status.textContent = locked
                    ? 'Answer locked in.'
                    : 'Your answer cannot be changed after you lock it in.';
            }
        });
    }

    function reevaluate(schema) {
        const manager = (typeof displayLogicManager !== 'undefined') ? displayLogicManager : null;
        if (manager && typeof manager.evaluateForSchema === 'function') {
            manager.evaluateForSchema(schema);
        }
    }

    async function refresh(instanceId) {
        instanceId = instanceId || currentId();
        if (!containers().length || !instanceId) return;
        if (lockedFor !== instanceId) {
            lockedHere = new Set();
            lockedFor = instanceId;
        }
        render();
        try {
            const response = await fetch('/api/answer_locks?instance_id=' + encodeURIComponent(instanceId),
                                         { credentials: 'same-origin' });
            if (!response.ok) return;
            const body = await response.json();
            if (lockedFor !== instanceId) return;  // moved on meanwhile
            lockedHere = new Set(body.locked || []);
        } catch (err) {
            console.error('[AnswerLock] could not read locks', err);
            return;
        }
        render();
        containers().forEach(c => reevaluate(c.dataset.lockSchema));
    }

    async function lock(container) {
        const schema = container.dataset.lockSchema;
        const button = container.querySelector('.answer-lock-btn');
        const status = container.querySelector('.answer-lock-status');
        const instanceId = currentId();
        if (!instanceId) return;
        button.disabled = true;
        try {
            if (typeof saveAnnotations === 'function') {
                await saveAnnotations({ background: true });
            }
            const response = await fetch('/api/answer_locks', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ instance_id: instanceId, schema: schema }),
            });
            const body = await response.json().catch(() => ({}));
            if (!response.ok) {
                if (status) status.textContent = body.error || 'The answer could not be locked.';
                button.disabled = false;
                return;
            }
            lockedHere = new Set(body.locked || []);
            lockedFor = instanceId;
        } catch (err) {
            console.error('[AnswerLock] could not lock', err);
            if (status) status.textContent = 'The answer could not be locked.';
            button.disabled = false;
            return;
        }
        render();
        reevaluate(schema);
    }

    function isLocked(schema) {
        return lockedHere.has(schema) && lockedFor === currentId();
    }

    /** Schemes that lock and are not locked yet: display logic treats them as unanswered. */
    function pendingSchemes() {
        return containers().map(c => c.dataset.lockSchema).filter(s => !isLocked(s));
    }

    document.addEventListener('click', event => {
        const button = event.target.closest && event.target.closest('.answer-lock-btn');
        if (!button) return;
        const container = button.closest('.answer-lock-container');
        if (container) lock(container);
    });
    ['change', 'input'].forEach(type => document.addEventListener(type, event => {
        if (event.target.closest && event.target.closest('.answer-lock-container')) render();
    }));
    document.addEventListener('DOMContentLoaded', () => refresh());

    window.AnswerLock = { refresh, isLocked, pendingSchemes, render };
})();
