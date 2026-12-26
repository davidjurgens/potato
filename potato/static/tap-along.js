/**
 * tap_along: taps recorded in time with audio as it plays.
 *
 * The form comes from server_utils/schemas/tap_along.py, which puts the
 * item's audio URL in data-audio-url. While the clip plays, each press of a
 * tap type's key (or a click on its button) stores the audio's currentTime.
 * A tap is taken on keydown, the moment the finger lands; holding a key
 * down does not repeat it.
 */
(function () {
    'use strict';

    const state = new Map();   // schema -> {taps, plays, settings, audio, form}

    function parts(form) {
        return {
            audio: form.querySelector('.tap-along-audio'),
            play: form.querySelector('.tap-along-play'),
            restart: form.querySelector('.tap-along-restart'),
            time: form.querySelector('.tap-along-time'),
            pads: Array.from(form.querySelectorAll('.tap-along-tap')),
            track: form.querySelector('.tap-along-track'),
            status: form.querySelector('.tap-along-status'),
            input: form.querySelector('.tap-along-input'),
        };
    }

    function clock(seconds) {
        const s = Math.max(0, Math.floor(seconds || 0));
        return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
    }

    function playing(form) {
        const audio = parts(form).audio;
        return !!audio && !audio.paused && !audio.ended;
    }

    function drawTrack(form) {
        const s = state.get(form.getAttribute('data-schema-name'));
        const p = parts(form);
        if (!s || !p.track) return;
        const duration = p.audio.duration || s.duration || 0;
        const marks = s.taps.map(tap => {
            const mark = document.createElement('span');
            mark.className = 'tap-along-mark';
            mark.dataset.type = tap.type;
            const index = s.settings.tap_types.findIndex(t => t.name === tap.type);
            mark.style.left = (duration ? Math.min(100, tap.t / duration * 100) : 0) + '%';
            mark.style.setProperty('--tap-row', String(Math.max(0, index)));
            return mark;
        });
        p.track.replaceChildren(...marks);
    }

    function describe(form) {
        const s = state.get(form.getAttribute('data-schema-name'));
        const p = parts(form);
        const counts = s.settings.tap_types.map(t =>
            `${s.taps.filter(x => x.type === t.name).length} ${t.name}`).join(', ');
        if (playing(form)) {
            p.status.textContent = `Tapping: ${counts}`;
        } else if (s.taps.length) {
            const short = (s.settings.min_taps || 0) - s.taps.length;
            p.status.textContent = `Recorded ${counts}.` + (short > 0
                ? ` Tap at least ${short} more; until then the answer saved before stays.` : '');
        } else {
            p.status.textContent = 'Press Play and tap along with the audio.';
        }
    }

    function store(form) {
        const s = state.get(form.getAttribute('data-schema-name'));
        const p = parts(form);
        const min = s.settings.min_taps || 0;
        // Too few taps for min_taps (after Start over, say): leave the stored
        // answer as it is rather than erase it with a short attempt.
        if (min && s.taps.length < min) return;
        const enough = s.taps.length >= Math.max(1, min);
        p.input.value = enough ? JSON.stringify({
            taps: s.taps,
            duration: Number.isFinite(p.audio.duration) ? Math.round(p.audio.duration * 1000) / 1000 : null,
            plays: s.plays,
        }) : '';
        p.input.setAttribute('data-modified', 'true');
        p.input.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function tap(form, type) {
        const s = state.get(form.getAttribute('data-schema-name'));
        if (!s || !playing(form)) return;
        const t = Math.round(parts(form).audio.currentTime * 1000) / 1000;
        // Insert in time order. Play again starts the clip from 0, so a second
        // hearing's taps come earlier than the first's last ones, and the
        // server refuses a save whose taps are out of order.
        let at = s.taps.length;
        while (at > 0 && s.taps[at - 1].t > t) at -= 1;
        s.taps.splice(at, 0, { t, type });
        const pad = parts(form).pads.find(b => b.dataset.type === type);
        if (pad) {
            pad.classList.add('tap-along-hit');
            setTimeout(() => pad.classList.remove('tap-along-hit'), 90);
        }
        drawTrack(form);
        describe(form);
    }

    function setPlaying(form, on) {
        const p = parts(form);
        const s = state.get(form.getAttribute('data-schema-name'));
        p.pads.forEach(b => { b.disabled = !on; });
        p.play.textContent = on ? 'Stop' : (s.taps.length ? 'Play again' : 'Play and tap');
        p.restart.hidden = on || !s.taps.length || s.settings.allow_restart === false;
        form.classList.toggle('tap-along-active', on);
        describe(form);
    }

    function setup(form) {
        const schema = form.getAttribute('data-schema-name');
        const p = parts(form);
        let settings = {};
        try { settings = JSON.parse(form.getAttribute('data-tap-settings') || '{}'); } catch (e) { settings = {}; }
        let saved = { taps: [], plays: 0 };
        const raw = (typeof currentAnnotations !== 'undefined' && currentAnnotations
                     && currentAnnotations[schema]) ? currentAnnotations[schema].taps : null;
        if (raw) {
            try {
                const value = typeof raw === 'string' ? JSON.parse(raw) : raw;
                if (value && Array.isArray(value.taps)) saved = value;
                p.input.value = typeof raw === 'string' ? raw : JSON.stringify(raw);
                p.input.setAttribute('data-server-set', 'true');
            } catch (e) { /* an unreadable answer starts empty */ }
        }
        state.set(schema, { taps: saved.taps.slice(), plays: saved.plays || 0,
                            duration: saved.duration, settings });
        const url = form.getAttribute('data-audio-url');
        if (!url) {
            p.play.disabled = true;
            p.status.textContent = 'This item has no audio to play.';
            return;
        }
        if (p.audio.getAttribute('src') !== url) p.audio.src = url;
        setPlaying(form, false);
        drawTrack(form);
        if (!form.dataset.bound) {
            form.dataset.bound = '1';
            p.play.addEventListener('click', () => {
                if (playing(form)) { p.audio.pause(); return; }
                const s = state.get(schema);
                s.plays += 1;
                p.audio.currentTime = 0;
                p.audio.play().then(() => setPlaying(form, true)).catch(() => {
                    p.status.textContent = 'The audio could not be played.';
                });
            });
            p.restart.addEventListener('click', () => {
                const s = state.get(schema);
                s.taps = [];
                drawTrack(form);
                setPlaying(form, false);
                store(form);
            });
            p.pads.forEach(b => b.addEventListener('pointerdown', e => {
                e.preventDefault();
                tap(form, b.dataset.type);
            }));
            const stop = () => { setPlaying(form, false); store(form); };
            p.audio.addEventListener('pause', stop);
            p.audio.addEventListener('ended', stop);
            p.audio.addEventListener('timeupdate', () => { p.time.textContent = clock(p.audio.currentTime); });
            p.audio.addEventListener('loadedmetadata', () => drawTrack(form));
        }
    }

    // Keys: a tap while some tap_along clip plays. Capture phase, so the
    // page's label shortcuts and the browser's space-to-scroll never see it.
    // keyboard-layout.js gives a non-Latin layout's key its US letter and
    // keeps the layout's own on layoutKey, so a tap key set to "ф" matches
    // either.
    function tapKeyIs(t, event) {
        return [event.key, event.layoutKey].some(k => k && (t.key.length === 1
            ? t.key.toLowerCase() === k.toLowerCase() : t.key === k));
    }
    document.addEventListener('keydown', event => {
        if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) return;
        for (const [schema, s] of state.entries()) {
            const form = document.querySelector(
                `.annotation-form.tap-along[data-schema-name="${CSS.escape(schema)}"]`);
            if (!form || !playing(form)) continue;
            const type = s.settings.tap_types.find(t => tapKeyIs(t, event));
            if (!type) continue;
            event.preventDefault();
            event.stopPropagation();
            tap(form, type.name);
            return;
        }
    }, true);
    document.addEventListener('keyup', event => {
        // The matching keyup must not reach the label shortcuts either.
        for (const [schema, s] of state.entries()) {
            const form = document.querySelector(
                `.annotation-form.tap-along[data-schema-name="${CSS.escape(schema)}"]`);
            if (form && form.classList.contains('tap-along-active')
                    && s.settings.tap_types.some(t => tapKeyIs(t, event))) {
                event.preventDefault();
                event.stopPropagation();
                return;
            }
        }
    }, true);

    function init() {
        document.querySelectorAll('.annotation-form.tap-along').forEach(setup);
    }

    document.addEventListener('DOMContentLoaded', init);
    window.TapAlong = { restore: init };
})();
