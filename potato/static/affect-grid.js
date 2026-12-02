/*
 * Affect grid (annotation_type: affect_grid).
 *
 * A two-dimensional pad: click, drag or touch to place the marker, or use the
 * arrow keys (the first arrow press puts it at the centre; Shift moves five
 * steps; Home recentres; Delete or Backspace clears). The answer is the
 * scheme's hidden input, as JSON {"x": .., "y": ..}, empty until placed.
 *
 * With `continuous`, the marker position is sampled while the named audio or
 * video element plays, into the scheme's `_data` input:
 *   {"display_field": K, "sample_hz": 10, "trace": [[t, x, y], ...],
 *    "final": {"x": .., "y": ..}}
 * Sampling stops while the media is paused, seeking or stalled. Rows stay
 * sorted by media time; playing a stretch again replaces what was recorded
 * for that stretch before (see insertSample).
 */
(function () {
    'use strict';

    /* ------------------------------------------------------------ maths -- */

    function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

    function roundTo(v, places) {
        var f = Math.pow(10, places);
        var r = Math.round(v * f) / f;
        return r === 0 ? 0 : r;     // no -0 in the stored JSON
    }

    /* Normalized coordinates: u and v in [-1, 1], v growing upwards. */
    function clampNorm(u, v, shape) {
        u = clamp(u, -1, 1);
        v = clamp(v, -1, 1);
        if (shape === 'circle') {
            var r = Math.sqrt(u * u + v * v);
            if (r > 1) { u /= r; v /= r; }
        }
        return {u: u, v: v};
    }

    function valueToNorm(point, cfg) {
        return {
            u: 2 * (point.x - cfg.x.min) / (cfg.x.max - cfg.x.min) - 1,
            v: 2 * (point.y - cfg.y.min) / (cfg.y.max - cfg.y.min) - 1
        };
    }

    function normToValue(n, cfg) {
        return {
            x: cfg.x.min + (n.u + 1) / 2 * (cfg.x.max - cfg.x.min),
            y: cfg.y.min + (n.v + 1) / 2 * (cfg.y.max - cfg.y.min)
        };
    }

    function centre(cfg) {
        return roundPoint(normToValue({u: 0, v: 0}, cfg), cfg);
    }

    /* Whether a value point lies on the pad (inside the disc for a circle). */
    function onPad(point, cfg) {
        if (point.x < cfg.x.min || point.x > cfg.x.max ||
            point.y < cfg.y.min || point.y > cfg.y.max) { return false; }
        if (cfg.shape !== 'circle') { return true; }
        var n = valueToNorm(point, cfg);
        return n.u * n.u + n.v * n.v <= 1;
    }

    /* The grid points either side of v at this precision. */
    function gridAround(v, places) {
        var f = Math.pow(10, places);
        return [roundTo(Math.floor(v * f) / f, places), roundTo(Math.ceil(v * f) / f, places)];
    }

    /* Of the four grid points around `point`, the nearest that is on the pad
       (nearest in pad fractions), or null. */
    function nearestOnPad(point, places, cfg) {
        var sx = (cfg.x.max - cfg.x.min) || 1, sy = (cfg.y.max - cfg.y.min) || 1;
        var best = null, bestD = Infinity;
        gridAround(point.x, places).forEach(function (x) {
            gridAround(point.y, places).forEach(function (y) {
                var c = {x: x, y: y};
                if (!onPad(c, cfg)) { return; }
                var d = Math.pow((x - point.x) / sx, 2) + Math.pow((y - point.y) / sy, 2);
                if (d < bestD) { best = c; bestD = d; }
            });
        });
        return best;
    }

    /* Rounded to the scheme's precision without leaving the pad. Plain
       rounding can carry a point near a circle's rim, or near an axis end
       that is off the grid, just outside, and the server refuses that save;
       the nearest grid point on the pad is used instead, and failing that
       the grid point nearest the centre. The server's
       affect_grid.round_on_pad does the same for MCP answers. */
    function roundPoint(point, cfg) {
        var p = cfg.precision == null ? 3 : cfg.precision;
        var out = {x: roundTo(point.x, p), y: roundTo(point.y, p)};
        if (onPad(out, cfg)) { return out; }
        return nearestOnPad(point, p, cfg) ||
            nearestOnPad(normToValue({u: 0, v: 0}, cfg), p, cfg) || out;
    }

    /* A position on the pad (pixels from its top-left corner) as a value. */
    function pixelToValue(px, py, width, height, cfg) {
        var n = clampNorm(2 * px / width - 1, 1 - 2 * py / height, cfg.shape);
        return roundPoint(normToValue(n, cfg), cfg);
    }

    /* Where a value sits on the pad, as fractions of its width and height
       from the top-left corner (for CSS left/top percentages). */
    function valueToFraction(point, cfg) {
        var raw = valueToNorm(point, cfg);
        var n = clampNorm(raw.u, raw.v, cfg.shape);
        return {fx: (n.u + 1) / 2, fy: (1 - n.v) / 2};
    }

    /* The marker moved by (dx, dy) keyboard steps, kept on the pad. */
    function stepPoint(point, dx, dy, cfg) {
        var moved = {x: point.x + dx * cfg.x.step, y: point.y + dy * cfg.y.step};
        var n = valueToNorm(moved, cfg);
        return roundPoint(normToValue(clampNorm(n.u, n.v, cfg.shape), cfg), cfg);
    }

    /* Is a stored value one this pad could have produced? */
    function parsePoint(raw) {
        if (!raw) { return null; }
        var v;
        try { v = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch (e) { return null; }
        if (!v || typeof v !== 'object') { return null; }
        var x = Number(v.x), y = Number(v.y);
        if (v.x === null || v.y === null || !isFinite(x) || !isFinite(y)) { return null; }
        return {x: x, y: y};
    }

    function parseTrace(raw) {
        if (!raw) { return []; }
        var v;
        try { v = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch (e) { return []; }
        if (!v || !Array.isArray(v.trace)) { return []; }
        var rows = v.trace.filter(function (r) {
            return Array.isArray(r) && r.length >= 3 && r.slice(0, 3).every(function (n) {
                return typeof n === 'number' && isFinite(n);
            });
        }).map(function (r) { return [r[0], r[1], r[2]]; });
        rows.sort(function (a, b) { return a[0] - b[0]; });
        return rows;
    }

    /*
     * Add the sample [t, x, y] to a trace sorted by t, and return the new
     * "last sample of this run" time.
     *
     * Within one stretch of playback (a run), every older sample between the
     * run's previous sample and t is dropped: that stretch has just been
     * played again, so what the annotator did this time replaces what they
     * did last time. At the start of a run (after a seek, or the first
     * sample), only samples within half a sampling period of t go. The trace
     * therefore stays sorted with one pass's samples per moment, however
     * often the annotator seeks back.
     */
    function insertSample(trace, t, x, y, runLast, hz) {
        // Just under half a period, so a sample exactly half a period away
        // is kept whatever the floating-point rounding of t +/- half.
        var half = 0.5 / (hz || 10) - 1e-6;
        var newRun = runLast == null || t <= runLast;
        var lo = newRun ? t - half : runLast, hi = t + half;
        for (var i = trace.length - 1; i >= 0; i--) {
            var ti = trace[i][0];
            if (ti > lo && ti < hi) { trace.splice(i, 1); }
        }
        var at = 0;
        while (at < trace.length && trace[at][0] < t) { at++; }
        trace.splice(at, 0, [t, x, y]);
        return t;
    }

    var math = {
        clampNorm: clampNorm, valueToNorm: valueToNorm, normToValue: normToValue,
        pixelToValue: pixelToValue, valueToFraction: valueToFraction, stepPoint: stepPoint,
        roundPoint: roundPoint, centre: centre, parsePoint: parsePoint, parseTrace: parseTrace,
        insertSample: insertSample
    };
    if (typeof module === 'object' && module.exports) { module.exports = math; }
    if (typeof window === 'undefined' || window.PotatoAffectGrid) { return; }

    /* ------------------------------------------------------------- page -- */

    var STATES = new WeakMap();
    var FLUSH_MS = 2000;
    var KEY_STEPS = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1]};

    function cssEscape(s) {
        return (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/["\\]/g, '\\$&');
    }

    function fmt(v, cfg) {
        return Number(v).toFixed(cfg.precision == null ? 3 : cfg.precision).replace('-', '\u2212');
    }

    function describe(state) {
        var cfg = state.cfg, p = state.point;
        if (!p) { return 'Not placed'; }
        return cfg.x.label + ' ' + fmt(p.x, cfg) + ', ' + cfg.y.label + ' ' + fmt(p.y, cfg);
    }

    function trusted(input) {
        return input && (input.getAttribute('data-server-set') === 'true' ||
                         input.getAttribute('data-modified') === 'true');
    }

    function readInputs(state, trustAll) {
        var input = state.input;
        if (trustAll || trusted(input)) {
            state.point = parsePoint(input.value);
        } else {
            // A value the browser kept from an earlier page is not an answer.
            input.value = '';
            state.point = null;
        }
        if (state.dataInput) {
            if (trustAll || trusted(state.dataInput)) {
                state.trace = parseTrace(state.dataInput.value);
            } else {
                state.dataInput.value = state.dataInput.getAttribute('data-arrived-value') || '';
                state.trace = parseTrace(state.dataInput.value);
            }
        }
        state.runLast = null;
    }

    function setup(form) {
        if (STATES.get(form)) { return STATES.get(form); }
        var cfg;
        try { cfg = JSON.parse(form.getAttribute('data-affect-config') || '{}'); } catch (e) { return null; }
        var state = {
            form: form, cfg: cfg,
            pad: form.querySelector('.ag-pad'),
            marker: form.querySelector('.ag-marker'),
            input: form.querySelector('input.affect-grid-input'),
            dataInput: form.querySelector('input.affect-grid-trace'),
            readout: form.querySelector('.ag-readout'),
            clearBtn: form.querySelector('.ag-clear'),
            status: form.querySelector('.ag-trace-status'),
            point: null, trace: [], runLast: null, dragging: null,
            media: null, mediaHandlers: null, timer: null, lastFlush: 0
        };
        if (!state.pad || !state.input) { return null; }
        STATES.set(form, state);
        readInputs(state, false);
        wire(state);
        render(state);
        if (cfg.continuous) { attachMedia(state); }
        return state;
    }

    function render(state) {
        var p = state.point;
        if (p) {
            var f = valueToFraction(p, state.cfg);
            state.marker.hidden = false;
            state.marker.style.left = (f.fx * 100) + '%';
            state.marker.style.top = (f.fy * 100) + '%';
        } else {
            state.marker.hidden = true;
        }
        state.form.classList.toggle('ag-answered', !!p);
        state.pad.setAttribute('aria-valuetext', describe(state));
        if (state.readout) {
            state.readout.textContent = p ? describe(state)
                : 'Not placed yet: click the grid or press an arrow key.';
        }
        if (state.clearBtn) { state.clearBtn.disabled = !p; }
        renderStatus(state);
    }

    function clockText(t) {
        var m = Math.floor(t / 60), s = t - 60 * m;
        return m + ':' + (s < 10 ? '0' : '') + s.toFixed(1);
    }

    function renderStatus(state) {
        if (!state.status || !state.cfg.continuous) { return; }
        var field = state.cfg.continuous.display_field;
        var text;
        if (!state.media) {
            text = 'No audio or video named "' + field + '" on this page, so no trace is recorded.';
        } else if (!state.trace.length) {
            text = state.point ? 'Play the ' + field + ' and keep the marker on how it feels; ' +
                'the position is recorded as it plays.'
                : 'Place the marker, then play the ' + field + '; the position is recorded as it plays.';
        } else {
            var n = state.trace.length;
            text = (playing(state) ? 'Recording: ' : 'Recorded ') + n + ' sample' + (n === 1 ? '' : 's') +
                ', ' + clockText(state.trace[0][0]) + '\u2013' + clockText(state.trace[n - 1][0]) + '.';
        }
        if (state.status.textContent !== text) { state.status.textContent = text; }
    }

    function writePoint(state, commit) {
        var input = state.input;
        input.value = state.point ? JSON.stringify({x: state.point.x, y: state.point.y}) : '';
        input.setAttribute('data-modified', 'true');
        if (commit) { input.dispatchEvent(new Event('change', {bubbles: true})); }
        if (state.dataInput) { writeTrace(state, commit); }
    }

    function writeTrace(state, dispatch) {
        var d = state.dataInput;
        if (!d) { return; }
        var before = d.value;
        if (!state.point && !state.trace.length) {
            // Cleared. "{}" rather than "" so the save carries the clearing:
            // an empty blob input is left out of the save altogether.
            d.value = before ? '{}' : '';
        } else {
            d.value = JSON.stringify({
                display_field: state.cfg.continuous.display_field,
                sample_hz: state.cfg.continuous.sample_hz,
                trace: state.trace,
                final: state.point ? {x: state.point.x, y: state.point.y} : null
            });
        }
        d.setAttribute('data-modified', 'true');
        if (dispatch && d.value !== before) {
            d.dispatchEvent(new Event('change', {bubbles: true}));
            state.lastFlush = Date.now();
        }
    }

    function setPoint(state, point, commit) {
        var same = state.point && point && state.point.x === point.x && state.point.y === point.y;
        state.point = point;
        render(state);
        if (!same || commit) { writePoint(state, commit); }
    }

    function clearPoint(state) {
        state.point = null;
        state.trace = [];
        state.runLast = null;
        render(state);
        writePoint(state, true);
    }

    function placeFromEvent(state, e, commit) {
        var r = state.pad.getBoundingClientRect();
        if (!r.width || !r.height) { return; }
        setPoint(state, pixelToValue(e.clientX - r.left, e.clientY - r.top, r.width, r.height, state.cfg),
                 commit);
    }

    function wire(state) {
        var pad = state.pad;
        pad.addEventListener('pointerdown', function (e) {
            if (e.pointerType === 'mouse' && e.button !== 0) { return; }
            e.preventDefault();
            try { pad.focus({preventScroll: true}); } catch (err) { pad.focus(); }
            if (pad.setPointerCapture) {
                try { pad.setPointerCapture(e.pointerId); } catch (err) { /* synthetic event */ }
            }
            state.dragging = e.pointerId;
            pad.classList.add('ag-dragging');
            placeFromEvent(state, e, false);
        });
        pad.addEventListener('pointermove', function (e) {
            if (state.dragging !== e.pointerId) { return; }
            placeFromEvent(state, e, false);
        });
        function end(e, cancelled) {
            if (state.dragging !== e.pointerId) { return; }
            state.dragging = null;
            pad.classList.remove('ag-dragging');
            if (!cancelled) { placeFromEvent(state, e, true); }
            else if (state.point) { writePoint(state, true); }
        }
        pad.addEventListener('pointerup', function (e) { end(e, false); });
        pad.addEventListener('pointercancel', function (e) { end(e, true); });

        pad.addEventListener('keydown', function (e) {
            if (e.ctrlKey || e.metaKey || e.altKey) { return; }
            var steps = KEY_STEPS[e.key];
            if (steps) {
                e.preventDefault();
                e.stopPropagation();
                if (!state.point) {
                    setPoint(state, centre(state.cfg), true);
                } else {
                    var k = e.shiftKey ? 5 : 1;
                    setPoint(state, stepPoint(state.point, steps[0] * k, steps[1] * k, state.cfg), true);
                }
            } else if (e.key === 'Home') {
                e.preventDefault();
                e.stopPropagation();
                setPoint(state, centre(state.cfg), true);
            } else if (e.key === 'Delete' || e.key === 'Backspace') {
                e.preventDefault();
                e.stopPropagation();
                if (state.point) { clearPoint(state); }
            }
        });
        if (state.clearBtn) {
            state.clearBtn.addEventListener('click', function () {
                clearPoint(state);
                pad.focus();
            });
        }
    }

    // Potato's label shortcuts fire on keyup; on the pad these keys are ours.
    var OWN_KEYS = /^(Arrow(Left|Right|Up|Down)|Home|Delete|Backspace)$/;
    document.addEventListener('keyup', function (e) {
        var t = e.target;
        if (t && t.classList && t.classList.contains('ag-pad') && OWN_KEYS.test(e.key)) {
            e.stopPropagation();
        }
    }, true);

    /* ------------------------------------------------- continuous mode -- */

    function playing(state) {
        var m = state.media;
        return !!(m && !m.paused && !m.ended);
    }

    function findMedia(field) {
        var k = cssEscape(field);
        return document.querySelector('[data-field-key="' + k + '"] audio, [data-field-key="' + k + '"] video');
    }

    function attachMedia(state) {
        var media = findMedia(state.cfg.continuous.display_field);
        if (media === state.media) { renderStatus(state); return; }
        detachMedia(state);
        state.media = media;
        if (media) {
            var h = {
                play: function () { start(state); },
                pause: function () { stop(state, true); },
                ended: function () { stop(state, true); },
                seeking: function () { state.runLast = null; flush(state); },
                // Playback resumes from here: the stretch from the seek target
                // to the first new sample counts as played again too.
                seeked: function () {
                    var t = Math.round(Number(media.currentTime) * 1000) / 1000;
                    state.runLast = isFinite(t) ? t - 1e-6 : null;
                }
            };
            h.playing = h.play;
            state.mediaHandlers = h;
            Object.keys(h).forEach(function (ev) { media.addEventListener(ev, h[ev]); });
            if (!media.paused && !media.ended) { start(state); }
        }
        renderStatus(state);
    }

    function detachMedia(state) {
        if (state.media && state.mediaHandlers) {
            var h = state.mediaHandlers, m = state.media;
            Object.keys(h).forEach(function (ev) { m.removeEventListener(ev, h[ev]); });
        }
        stop(state, false);
        state.media = null;
        state.mediaHandlers = null;
    }

    function start(state) {
        if (state.timer) { return; }
        var hz = Number(state.cfg.continuous.sample_hz) || 10;
        state.timer = setInterval(function () { tick(state); }, 1000 / hz);
        renderStatus(state);
    }

    function stop(state, save) {
        if (state.timer) { clearInterval(state.timer); state.timer = null; }
        if (save) { flush(state); }
        renderStatus(state);
    }

    function flush(state) {
        if (state.dataInput && (state.trace.length || state.point)) { writeTrace(state, true); }
    }

    /* One sample: only while the media is actually moving and the marker is
       on the pad. A stalled element is not paused but its clock stands
       still; insertSample then replaces the sample at that time rather than
       adding another. */
    function tick(state) {
        var m = state.media;
        if (!m || m.paused || m.ended || m.seeking || !state.point) { renderStatus(state); return; }
        var t = Math.round(Number(m.currentTime) * 1000) / 1000;
        if (!isFinite(t)) { return; }
        state.runLast = insertSample(state.trace, t, state.point.x, state.point.y, state.runLast,
                                     Number(state.cfg.continuous.sample_hz) || 10);
        writeTrace(state, false);
        if (Date.now() - state.lastFlush >= FLUSH_MS) { writeTrace(state, true); }
        renderStatus(state);
    }

    /* ------------------------------------------------------------ hooks -- */

    function init() {
        document.querySelectorAll('form.affect-grid').forEach(function (form) {
            var state = STATES.get(form);
            if (!state) { setup(form); return; }
            // annotation.js may have cleared a browser-kept value since setup;
            // an answer given on this page stays as it is.
            if (state.input.getAttribute('data-modified') !== 'true') {
                readInputs(state, false);
                render(state);
            }
            if (state.cfg.continuous) { attachMedia(state); }
        });
    }

    /* Live collaborative sessions: the teammate's answer is already in the
       hidden inputs; draw it. Nothing is written back. */
    function applyLive(ctx) {
        var form = ctx && ctx.form;
        var state = form && (STATES.get(form) || setup(form));
        if (!state) { return false; }
        readInputs(state, true);
        render(state);
        return true;
    }

    if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', init); }
    else { init(); }
    document.addEventListener('instanceChanged', init);
    document.addEventListener('potato:instance-ready', init);

    window.potatoCollabWidgets = window.potatoCollabWidgets || {};
    window.potatoCollabWidgets.affect_grid = {apply: applyLive};

    window.PotatoAffectGrid = {
        init: init,
        math: math,
        _state: function (form) { return STATES.get(form); },
        _tick: tick
    };
})();
