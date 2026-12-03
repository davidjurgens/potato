/**
 * cursor_reveal: text blurred except near the mouse pointer (MoTR).
 *
 * The form comes from server_utils/schemas/cursor_reveal.py with the item's
 * text in data-reveal-text. The text is split on whitespace into word spans.
 * A word is sharp while it lies within `radius` pixels of the pointer
 * horizontally and on the pointer's line. Pointer samples ([t, x, y, word])
 * are kept at most every `sample_ms`, and each word's dwell time adds up the
 * time the pointer sat on it. The answer is saved when the pointer leaves the
 * text and before the page saves.
 *
 * With a finish button (`finish_button` in the scheme) the answer is saved
 * only when the reader presses it, with `finished: true`, and recording stops
 * there. Questions gated by display_logic `not_empty` on this scheme then
 * appear; with `hide_after_finish` the text is hidden as well.
 */
(function () {
    'use strict';

    const MAX_SAMPLES = 50000;
    const state = new Map();

    function settingsOf(form) {
        try { return JSON.parse(form.getAttribute('data-reveal-settings') || '{}'); }
        catch (e) { return {}; }
    }

    function store(form) {
        const s = state.get(form.getAttribute('data-schema-name'));
        if (!s || !s.samples.length) return;
        // With a finish button nothing is an answer until it is pressed.
        if (s.needsFinish && !s.finished) return;
        const input = form.querySelector('.cursor-reveal-input');
        const answer = { words: s.words, samples: s.samples,
                         dwell: s.dwell.map(v => Math.round(v)) };
        if (s.finished) answer.finished = true;
        const value = JSON.stringify(answer);
        if (input.value === value) return;
        input.value = value;
        input.setAttribute('data-modified', 'true');
        input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function setup(form) {
        const schema = form.getAttribute('data-schema-name');
        const settings = settingsOf(form);
        const box = form.querySelector('.cursor-reveal-text');
        const status = form.querySelector('.cursor-reveal-status');
        const input = form.querySelector('.cursor-reveal-input');
        // Written out rather than \s so it matches the server's split
        // (cursor_reveal.WORD_SEPARATORS), which checks the saved words.
        const words = (form.getAttribute('data-reveal-text') || '')
            .split(/[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+/)
            .filter(Boolean);
        box.style.setProperty('--reveal-blur', (Number(settings.blur) || 0) + 'px');
        // When this scheme reads the main text field, the page's own sharp
        // copy of it would let the reader skip the blur.
        if (form.getAttribute('data-reveals-main-text') === 'true') {
            const main = document.getElementById('instance-text');
            if (main) main.style.display = 'none';
            const container = document.querySelector('.instance-text-container');
            if (container) container.style.display = 'none';
            if (typeof hideInstanceTextHeading === 'function') hideInstanceTextHeading();
        }
        box.replaceChildren(...words.flatMap((w, i) => {
            const span = document.createElement('span');
            span.className = 'cursor-reveal-word';
            span.dataset.index = String(i);
            span.textContent = w;
            return i ? [document.createTextNode(' '), span] : [span];
        }));
        const spans = Array.from(box.querySelectorAll('.cursor-reveal-word'));
        const finishBtn = form.querySelector('.cursor-reveal-finish');
        if (finishBtn) {
            // The next item starts with the configured text, not "Finished".
            if (!finishBtn.dataset.label) finishBtn.dataset.label = finishBtn.textContent;
            finishBtn.textContent = finishBtn.dataset.label;
        }
        let s = { words, samples: [], dwell: words.map(() => 0), shownAt: performance.now() };
        const raw = (typeof currentAnnotations !== 'undefined' && currentAnnotations
                     && currentAnnotations[schema]) ? currentAnnotations[schema].reading : null;
        if (raw) {
            try {
                const value = typeof raw === 'string' ? JSON.parse(raw) : raw;
                if (value && Array.isArray(value.samples) && value.words
                        && value.words.length === words.length) {
                    // A return visit adds to the earlier reading, its times
                    // continuing after the last sample stored.
                    const offset = value.samples.length ? value.samples[value.samples.length - 1][0] + 1 : 0;
                    s = { words, samples: value.samples.slice(), dwell: (value.dwell || s.dwell).slice(),
                          shownAt: performance.now() - offset, finished: value.finished === true };
                    input.value = typeof raw === 'string' ? raw : JSON.stringify(raw);
                    input.setAttribute('data-server-set', 'true');
                }
            } catch (e) { /* an unreadable answer starts again */ }
        }
        s.needsFinish = !!(settings.finish && finishBtn);
        state.set(schema, s);
        status.textContent = !words.length ? 'This item has no text.'
            : s.needsFinish ? `Move the mouse pointer along the text to read it, then press "${finishBtn.textContent}".`
            : 'Move the mouse pointer along the text to read it.';

        // Word rects are viewport coordinates, cached between moves. A window
        // resize or scroll clears them, but the text also moves when content
        // above it changes height (an image finishing loading, a display_logic
        // section opening) or when a scrolling panel around it scrolls, and
        // neither fires either event: the pointer was then matched to the
        // wrong word, and that index went into the saved samples and dwell.
        // Measure again whenever the text box itself has moved or resized.
        let rects = null, measuredFor = '';
        const boxKey = () => {
            const b = box.getBoundingClientRect();
            return `${b.left},${b.top},${b.width},${b.height}`;
        };
        const measure = () => {
            rects = spans.map(sp => sp.getBoundingClientRect());
            measuredFor = boxKey();
        };
        let lastSample = -Infinity, lastWord = -1, lastTime = null;
        const radius = Number(settings.radius) || 40;
        const gap = Number(settings.sample_ms) || 20;

        const onMove = (event) => {
            if (!rects || boxKey() !== measuredFor) measure();
            const x = event.clientX, y = event.clientY;
            let under = -1;
            spans.forEach((sp, i) => {
                const r = rects[i];
                const onLine = y >= r.top && y <= r.bottom;
                const near = onLine && x >= r.left - radius && x <= r.right + radius;
                sp.classList.toggle('cursor-reveal-sharp', near);
                if (onLine && x >= r.left && x <= r.right) under = i;
            });
            const now = performance.now();
            if (lastTime !== null && lastWord >= 0) s.dwell[lastWord] += now - lastTime;
            lastTime = now;
            lastWord = under;
            const t = Math.round(now - s.shownAt);
            if (now - lastSample >= gap && s.samples.length < MAX_SAMPLES) {
                const outer = box.getBoundingClientRect();
                const fx = Math.min(1, Math.max(0, (x - outer.left) / Math.max(1, outer.width)));
                const fy = Math.min(1, Math.max(0, (y - outer.top) / Math.max(1, outer.height)));
                const last = s.samples[s.samples.length - 1];
                s.samples.push([Math.max(t, last ? last[0] : 0), Math.round(fx * 10000) / 10000,
                                Math.round(fy * 10000) / 10000, under]);
                lastSample = now;
            }
        };
        const onLeave = () => {
            spans.forEach(sp => sp.classList.remove('cursor-reveal-sharp'));
            if (lastTime !== null && lastWord >= 0) s.dwell[lastWord] += performance.now() - lastTime;
            lastTime = null;
            lastWord = -1;
            store(form);
        };
        // A second setup (the page restores answers after loading) replaces
        // the first one's listeners, which point at the old word spans.
        if (box._revealHandlers) {
            box.removeEventListener('mousemove', box._revealHandlers.move);
            box.removeEventListener('mouseleave', box._revealHandlers.leave);
            window.removeEventListener('resize', box._revealHandlers.reset);
            window.removeEventListener('scroll', box._revealHandlers.reset);
        }
        const reset = () => { rects = null; };
        const detach = () => {
            box.removeEventListener('mousemove', onMove);
            box.removeEventListener('mouseleave', onLeave);
            window.removeEventListener('resize', reset);
            window.removeEventListener('scroll', reset);
        };
        const showFinished = () => {
            spans.forEach(sp => sp.classList.remove('cursor-reveal-sharp'));
            if (finishBtn) {
                finishBtn.disabled = true;
                finishBtn.textContent = 'Finished';
            }
            box.hidden = !!settings.hide_after_finish;
            status.textContent = 'Reading finished.';
        };
        box.hidden = false;
        box._revealHandlers = { move: onMove, leave: onLeave, reset };
        if (finishBtn) {
            finishBtn.disabled = !words.length;
            finishBtn.onclick = () => {
                if (s.finished) return;
                if (!s.samples.length) {
                    status.textContent = 'Move the mouse pointer along the text to read it first.';
                    return;
                }
                if (lastTime !== null && lastWord >= 0) s.dwell[lastWord] += performance.now() - lastTime;
                lastTime = null;
                s.finished = true;
                detach();
                showFinished();
                store(form);
            };
        }
        if (s.finished) {
            // A finished reading is not added to on a return visit.
            showFinished();
            return;
        }
        box.addEventListener('mousemove', onMove);
        box.addEventListener('mouseleave', onLeave);
        window.addEventListener('resize', reset);
        window.addEventListener('scroll', reset, { passive: true });
    }

    function init() {
        document.querySelectorAll('.annotation-form.cursor-reveal').forEach(setup);
    }

    /** Store every reading in progress (annotation.js calls this before a save). */
    function flush() {
        document.querySelectorAll('.annotation-form.cursor-reveal').forEach(store);
    }

    document.addEventListener('DOMContentLoaded', init);
    window.CursorReveal = { restore: init, flush };
})();
