/**
 * click_reveal: a blurred image; each click shows a sharp circle around it.
 *
 * The form comes from server_utils/schemas/click_reveal.py, which puts the
 * item's image URL in data-image-url. The blurred layer is the <img> with a
 * CSS blur; the canvas above it draws the sharp image clipped to the circles
 * clicked so far. Clicks are stored as fractions of the image with the time
 * since the image was shown, and cannot be taken back: a place once seen
 * clearly stays seen.
 */
(function () {
    'use strict';

    const state = new Map();   // schema -> {image, clicks, shownAt, settings}

    function parts(form) {
        return {
            stage: form.querySelector('.click-reveal-stage'),
            blurred: form.querySelector('.click-reveal-blurred'),
            canvas: form.querySelector('.click-reveal-canvas'),
            status: form.querySelector('.click-reveal-status'),
            input: form.querySelector('.click-reveal-input'),
        };
    }

    function settingsOf(form) {
        try { return JSON.parse(form.getAttribute('data-reveal-settings') || '{}'); }
        catch (e) { return {}; }
    }

    function draw(form) {
        const schema = form.getAttribute('data-schema-name');
        const s = state.get(schema);
        const p = parts(form);
        if (!s || !s.image || !s.image.naturalWidth) return;
        const rect = p.blurred.getBoundingClientRect();
        const ratio = window.devicePixelRatio || 1;
        p.canvas.width = Math.round(rect.width * ratio);
        p.canvas.height = Math.round(rect.height * ratio);
        p.canvas.style.width = rect.width + 'px';
        p.canvas.style.height = rect.height + 'px';
        const ctx = p.canvas.getContext('2d');
        ctx.clearRect(0, 0, p.canvas.width, p.canvas.height);
        if (!s.clicks.length) return;
        const r = (Number(s.settings.radius) || 0.05) * p.canvas.width;
        ctx.save();
        ctx.beginPath();
        s.clicks.forEach(c => {
            ctx.moveTo(c.x * p.canvas.width + r, c.y * p.canvas.height);
            ctx.arc(c.x * p.canvas.width, c.y * p.canvas.height, r, 0, Math.PI * 2);
        });
        ctx.clip();
        ctx.drawImage(s.image, 0, 0, p.canvas.width, p.canvas.height);
        ctx.restore();
    }

    function describe(form) {
        const s = state.get(form.getAttribute('data-schema-name'));
        const p = parts(form);
        const max = Number(s.settings.max_clicks) || 10;
        const left = max - s.clicks.length;
        p.status.textContent = left > 0
            ? `${s.clicks.length} of ${max} clicks used. Click a place to see it clearly.`
            : `All ${max} clicks used.`;
        p.stage.classList.toggle('click-reveal-done', left <= 0);
    }

    function store(form) {
        const s = state.get(form.getAttribute('data-schema-name'));
        const p = parts(form);
        const min = Number(s.settings.min_clicks) || 0;
        // Below min_clicks the item is not answered yet.
        p.input.value = s.clicks.length && s.clicks.length >= min ? JSON.stringify({
            clicks: s.clicks, width: s.image.naturalWidth, height: s.image.naturalHeight,
        }) : '';
        p.input.setAttribute('data-modified', 'true');
        p.input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function setup(form) {
        const schema = form.getAttribute('data-schema-name');
        const p = parts(form);
        const url = form.getAttribute('data-image-url');
        const settings = settingsOf(form);
        p.blurred.style.filter = `blur(${Number(settings.blur) || 0}px)`;
        if (!url) {
            p.status.textContent = 'This item has no image to show.';
            return;
        }
        let saved = [];
        const raw = (typeof currentAnnotations !== 'undefined' && currentAnnotations
                     && currentAnnotations[schema]) ? currentAnnotations[schema].clicks : null;
        if (raw) {
            try {
                const value = typeof raw === 'string' ? JSON.parse(raw) : raw;
                saved = Array.isArray(value.clicks) ? value.clicks : [];
                p.input.value = typeof raw === 'string' ? raw : JSON.stringify(raw);
                p.input.setAttribute('data-server-set', 'true');
            } catch (e) { saved = []; }
        }
        const image = new Image();
        const s = { image, clicks: saved, shownAt: null, settings };
        state.set(schema, s);
        image.addEventListener('load', () => {
            s.shownAt = performance.now();
            draw(form);
            describe(form);
        });
        p.blurred.src = url;
        image.src = url;
        describe(form);
    }

    function click(form, event) {
        const s = state.get(form.getAttribute('data-schema-name'));
        if (!s || !s.image.naturalWidth) return;
        const max = Number(s.settings.max_clicks) || 10;
        if (s.clicks.length >= max) return;
        const rect = parts(form).blurred.getBoundingClientRect();
        const x = (event.clientX - rect.left) / rect.width;
        const y = (event.clientY - rect.top) / rect.height;
        if (x < 0 || x > 1 || y < 0 || y > 1) return;
        s.clicks.push({
            x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000,
            t: Math.round(performance.now() - (s.shownAt || performance.now())),
        });
        draw(form);
        describe(form);
        store(form);
    }

    function init() {
        document.querySelectorAll('.annotation-form.click-reveal').forEach(form => {
            setup(form);
            const stage = parts(form).stage;
            if (!stage.dataset.bound) {
                stage.dataset.bound = '1';
                stage.addEventListener('click', event => click(form, event));
            }
        });
    }

    window.addEventListener('resize', () => {
        document.querySelectorAll('.annotation-form.click-reveal').forEach(draw);
    });
    document.addEventListener('DOMContentLoaded', init);
    window.ClickReveal = { restore: init };
})();
