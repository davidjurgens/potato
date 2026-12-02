/**
 * affect_grid (static/affect-grid.js): the pad maths (pixel <-> value, the
 * circle mask, rounding on the rim, keyboard steps), the trace's sampling
 * and seek handling, and the page widget driven by pointer and key events.
 */

const path = require('path');

const SRC = path.join(__dirname, '../../potato/static/affect-grid.js');
const M = require(SRC);

const SQUARE = { x: { min: -1, max: 1, step: 0.1, label: 'Valence' },
                 y: { min: -1, max: 1, step: 0.1, label: 'Arousal' },
                 shape: 'square', precision: 3 };
const CIRCLE = Object.assign({}, SQUARE, { shape: 'circle' });
const SCALE19 = { x: { min: 1, max: 9, step: 1 }, y: { min: 1, max: 9, step: 1 },
                  shape: 'square', precision: 2 };

describe('pad maths', () => {
    test('pixel to value: corners, centre and y growing upwards', () => {
        expect(M.pixelToValue(0, 0, 200, 200, SQUARE)).toEqual({ x: -1, y: 1 });
        expect(M.pixelToValue(200, 200, 200, 200, SQUARE)).toEqual({ x: 1, y: -1 });
        expect(M.pixelToValue(100, 100, 200, 200, SQUARE)).toEqual({ x: 0, y: 0 });
        expect(M.pixelToValue(150, 50, 200, 200, SQUARE)).toEqual({ x: 0.5, y: 0.5 });
        // Its own range, not -1..1.
        expect(M.pixelToValue(50, 150, 200, 200, SCALE19)).toEqual({ x: 3, y: 3 });
    });

    test('a drag past the edge stays on the pad', () => {
        expect(M.pixelToValue(-40, 260, 200, 200, SQUARE)).toEqual({ x: -1, y: -1 });
    });

    test('circle: a corner click lands on the rim, inside the disc', () => {
        const p = M.pixelToValue(200, 0, 200, 200, CIRCLE);
        expect(p.x).toBeCloseTo(Math.SQRT1_2, 2);
        expect(p.y).toBeCloseTo(Math.SQRT1_2, 2);
        expect(p.x * p.x + p.y * p.y).toBeLessThanOrEqual(1);
        // Inside the disc nothing moves.
        expect(M.pixelToValue(150, 50, 200, 200, CIRCLE)).toEqual({ x: 0.5, y: 0.5 });
    });

    test('rounding never pushes a rim point outside the circle', () => {
        for (let deg = 0; deg < 360; deg += 7) {
            const a = deg * Math.PI / 180;
            const px = 100 + 140 * Math.cos(a), py = 100 - 140 * Math.sin(a);
            const p = M.pixelToValue(px, py, 200, 200, CIRCLE);
            expect(p.x * p.x + p.y * p.y).toBeLessThanOrEqual(1);
        }
    });

    test('value to fraction is the inverse of pixel to value', () => {
        const f = M.valueToFraction({ x: 0.5, y: 0.5 }, SQUARE);
        expect(f).toEqual({ fx: 0.75, fy: 0.25 });
        expect(M.valueToFraction({ x: 7, y: 1 }, SCALE19)).toEqual({ fx: 0.75, fy: 1 });
    });

    test('keyboard steps move in value units and stop at the edge', () => {
        expect(M.stepPoint({ x: 0, y: 0 }, 1, 0, SQUARE)).toEqual({ x: 0.1, y: 0 });
        expect(M.stepPoint({ x: 0, y: 0 }, 0, -5, SQUARE)).toEqual({ x: 0, y: -0.5 });
        expect(M.stepPoint({ x: 0.95, y: 0 }, 1, 0, SQUARE)).toEqual({ x: 1, y: 0 });
        // On the disc, pushing up from the right edge slides along the rim.
        const p = M.stepPoint({ x: 1, y: 0 }, 0, 1, CIRCLE);
        expect(p.y).toBeGreaterThan(0);
        expect(p.x).toBeLessThan(1);
        expect(p.x * p.x + p.y * p.y).toBeLessThanOrEqual(1);
    });

    test('centre is the middle of each range', () => {
        expect(M.centre(SQUARE)).toEqual({ x: 0, y: 0 });
        expect(M.centre(SCALE19)).toEqual({ x: 5, y: 5 });
    });

    test('stored values are parsed strictly', () => {
        expect(M.parsePoint('{"x":0.2,"y":-1}')).toEqual({ x: 0.2, y: -1 });
        expect(M.parsePoint('')).toBeNull();
        expect(M.parsePoint('{"x":null,"y":1}')).toBeNull();
        expect(M.parsePoint('nope')).toBeNull();
        expect(M.parseTrace('{"trace":[[0.2,1,1],[0.1,0,0],["x",0,0]]}')).toEqual([[0.1, 0, 0], [0.2, 1, 1]]);
    });
});

describe('rounding stays on the pad', () => {
    // A circle whose centre is off the precision grid: 1..10 at whole
    // numbers has its centre at 5.5. Rounding the centre plus a truncated
    // offset still carried rim points outside (9.896, 5.296 -> 10, 6), and
    // the server refuses a stored point outside the circle.
    const pad = (lo, hi, precision, shape) => ({
        x: { min: lo[0], max: hi[0], step: 1 }, y: { min: lo[1], max: hi[1], step: 1 },
        shape, precision });
    const onDisc = (p, c) => {
        const n = M.valueToNorm(p, c);
        return p.x >= c.x.min && p.x <= c.x.max && p.y >= c.y.min && p.y <= c.y.max
            && (c.shape !== 'circle' || n.u * n.u + n.v * n.v <= 1);
    };

    test('the reported point on a 1..10 circle at precision 0', () => {
        const c = pad([1, 1], [10, 10], 0, 'circle');
        const p = M.roundPoint({ x: 9.896427716905862, y: 5.296270050197778 }, c);
        expect(onDisc(p, c)).toBe(true);
        expect(p).toEqual({ x: 9, y: 5 });
    });

    test.each([
        [[-1, -1], [1, 1], 3], [[1, 1], [10, 10], 0], [[0, 0], [0.5, 0.5], 1],
        [[-3, 0], [4, 7], 0], [[1, 1], [9, 9], 0], [[1, 1], [10, 10], 1],
        [[0.05, 0], [0.95, 1], 1],
    ])('every click near the rim of %j..%j at precision %i stays on the pad', (lo, hi, prec) => {
        for (const shape of ['circle', 'square']) {
            const c = pad(lo, hi, prec, shape);
            for (let i = 0; i < 400; i += 1) {
                const a = (2 * Math.PI * i) / 400;
                const px = 100 + 100 * Math.cos(a), py = 100 - 100 * Math.sin(a);
                const p = M.pixelToValue(px, py, 200, 200, c);
                expect(onDisc(p, c)).toBe(true);
            }
        }
    });
});

describe('trace sampling', () => {
    function play(trace, times, xy, hz) {
        let run = null;
        times.forEach((t) => { run = M.insertSample(trace, t, xy[0], xy[1], run, hz); });
        return trace;
    }

    test('one pass is recorded in order', () => {
        const trace = play([], [0, 0.1, 0.2, 0.3], [0.5, 0.5], 10);
        expect(trace.map((r) => r[0])).toEqual([0, 0.1, 0.2, 0.3]);
    });

    test('playing a stretch again replaces it instead of interleaving', () => {
        const trace = play([], [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6], [0.1, 0.1], 10);
        // Seek back to 0.15 (not on the old grid) and replay to 0.45 with the
        // marker elsewhere.
        play(trace, [0.15, 0.25, 0.35, 0.45], [-0.9, -0.9], 10);
        const times = trace.map((r) => r[0]);
        expect(times).toEqual([...times].sort((a, b) => a - b));
        expect(trace).toEqual([
            [0, 0.1, 0.1], [0.1, 0.1, 0.1],
            [0.15, -0.9, -0.9], [0.25, -0.9, -0.9], [0.35, -0.9, -0.9], [0.45, -0.9, -0.9],
            [0.5, 0.1, 0.1], [0.6, 0.1, 0.1],
        ]);
    });

    test('a stalled clock replaces the sample instead of repeating it', () => {
        const trace = [];
        let run = M.insertSample(trace, 1.0, 0, 0, null, 10);
        run = M.insertSample(trace, 1.0, 0.3, 0.3, run, 10);
        run = M.insertSample(trace, 1.0, 0.4, 0.4, run, 10);
        expect(trace).toEqual([[1.0, 0.4, 0.4]]);
    });

    test('seeking forward past the trace appends', () => {
        const trace = play([], [0, 0.1], [0, 0], 10);
        play(trace, [5, 5.1], [1, 1], 10);
        expect(trace.map((r) => r[0])).toEqual([0, 0.1, 5, 5.1]);
    });
});

/* -------------------------------------------------------------- widget -- */

function markup({ continuous, stored, storedTrace } = {}) {
    const cfg = { schema: 'affect', shape: 'circle', precision: 3, show_value: true,
                  x: { name: 'valence', label: 'Valence', min: -1, max: 1, step: 0.1 },
                  y: { name: 'arousal', label: 'Arousal', min: -1, max: 1, step: 0.1 } };
    if (continuous) cfg.continuous = { display_field: 'clip', sample_hz: 10 };
    const attr = JSON.stringify(cfg).replace(/"/g, '&quot;');
    const esc = (s) => s.replace(/"/g, '&quot;');
    return `
      <div data-field-key="clip"><audio class="display-audio"></audio></div>
      <form id="affect" class="annotation-form affect-grid" data-annotation-type="affect_grid"
            data-schema-name="affect" data-affect-config="${attr}">
        <fieldset schema="affect">
          <div class="ag-pad ag-shape-circle" tabindex="0" role="slider" aria-valuetext="Not placed">
            <span class="ag-marker" hidden></span>
          </div>
          <span class="ag-readout"></span>
          <button type="button" class="ag-clear" disabled>Clear</button>
          ${continuous ? `<p class="ag-trace-status"></p>
          <input type="hidden" class="annotation-data-input affect-grid-trace" name="affect"
                 schema="affect" label_name="_data" value="${storedTrace ? esc(storedTrace) : ''}"
                 ${storedTrace ? 'data-server-set="true"' : ''}
                 data-arrived-value="${storedTrace ? esc(storedTrace) : ''}">` : ''}
          <input type="hidden" class="annotation-input affect-grid-input" name="affect:::affect"
                 schema="affect" label_name="affect" value="${stored ? esc(stored) : ''}"
                 ${stored ? 'data-server-set="true"' : ''}>
        </fieldset>
      </form>`;
}

function load(opts) {
    document.body.innerHTML = markup(opts);
    delete window.PotatoAffectGrid;
    jest.isolateModules(() => { require(SRC); });
    const form = document.getElementById('affect');
    const pad = form.querySelector('.ag-pad');
    pad.getBoundingClientRect = () => ({ left: 10, top: 20, width: 200, height: 200, right: 210, bottom: 220 });
    const changes = [];
    form.querySelector('.affect-grid-input').addEventListener('change', () => changes.push('point'));
    const data = form.querySelector('.affect-grid-trace');
    if (data) data.addEventListener('change', () => changes.push('trace'));
    return { form, pad, changes, input: form.querySelector('.affect-grid-input'), data,
             marker: form.querySelector('.ag-marker') };
}

function pointer(el, type, x, y) {
    const e = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0 });
    Object.defineProperty(e, 'pointerId', { value: 1 });
    Object.defineProperty(e, 'pointerType', { value: 'mouse' });
    el.dispatchEvent(e);
}

function key(el, k, extra) {
    const e = new KeyboardEvent('keydown', Object.assign({ key: k, bubbles: true, cancelable: true }, extra));
    el.dispatchEvent(e);
    return e;
}

describe('the widget', () => {
    test('untouched, a browser-kept value is not an answer', () => {
        document.body.innerHTML = markup({});
        const input = document.querySelector('.affect-grid-input');
        input.value = '{"x":0.5,"y":0.5}';       // no data-server-set
        delete window.PotatoAffectGrid;
        jest.isolateModules(() => { require(SRC); });
        expect(input.value).toBe('');
        expect(document.querySelector('.ag-marker').hidden).toBe(true);
    });

    test('a click places the marker and saves once, on release', () => {
        const { pad, input, marker, changes } = load({});
        pointer(pad, 'pointerdown', 160, 70);     // 150, 50 on the pad
        expect(changes).toEqual([]);
        pointer(pad, 'pointerup', 160, 70);
        expect(JSON.parse(input.value)).toEqual({ x: 0.5, y: 0.5 });
        expect(input.getAttribute('data-modified')).toBe('true');
        expect(changes).toEqual(['point']);
        expect(marker.hidden).toBe(false);
        expect(marker.style.left).toBe('75%');
        expect(marker.style.top).toBe('25%');
        expect(pad.getAttribute('aria-valuetext')).toBe('Valence 0.500, Arousal 0.500');
    });

    test('dragging follows the pointer', () => {
        const { pad, input } = load({});
        pointer(pad, 'pointerdown', 110, 120);
        pointer(pad, 'pointermove', 60, 170);
        expect(JSON.parse(input.value)).toEqual({ x: -0.5, y: -0.5 });
        pointer(pad, 'pointerup', 60, 170);
        // Not pressed: a move does nothing.
        pointer(pad, 'pointermove', 200, 30);
        expect(JSON.parse(input.value)).toEqual({ x: -0.5, y: -0.5 });
    });

    test('keys: first arrow centres, then steps; Shift is five; Delete clears', () => {
        const { pad, input, changes } = load({});
        const e = key(pad, 'ArrowRight');
        expect(e.defaultPrevented).toBe(true);     // so the item does not change
        expect(JSON.parse(input.value)).toEqual({ x: 0, y: 0 });
        key(pad, 'ArrowRight');
        key(pad, 'ArrowUp', { shiftKey: true });
        expect(JSON.parse(input.value)).toEqual({ x: 0.1, y: 0.5 });
        key(pad, 'Home');
        expect(JSON.parse(input.value)).toEqual({ x: 0, y: 0 });
        key(pad, 'Delete');
        expect(input.value).toBe('');
        expect(document.querySelector('.ag-marker').hidden).toBe(true);
        expect(changes.length).toBe(5);
    });

    test('a stored answer is drawn on load', () => {
        const { marker, pad } = load({ stored: '{"x":-1,"y":0}' });
        expect(marker.hidden).toBe(false);
        expect(marker.style.left).toBe('0%');
        expect(marker.style.top).toBe('50%');
        expect(pad.getAttribute('aria-valuetext')).toMatch(/Valence .1\.000/);
    });

    test('a live teammate answer is drawn without saving (collab apply)', () => {
        const { form, input, marker, changes } = load({});
        input.value = '{"x":1,"y":0}';
        const ok = window.potatoCollabWidgets.affect_grid.apply({ schema: 'affect', form, inputs: [input] });
        expect(ok).toBe(true);
        expect(marker.hidden).toBe(false);
        expect(marker.style.left).toBe('100%');
        expect(changes).toEqual([]);
        input.value = '';
        window.potatoCollabWidgets.affect_grid.apply({ schema: 'affect', form, inputs: [input] });
        expect(marker.hidden).toBe(true);
    });

    test('clear button returns the scheme to unanswered', () => {
        const { form, input } = load({ stored: '{"x":0.2,"y":0.2}' });
        const btn = form.querySelector('.ag-clear');
        expect(btn.disabled).toBe(false);
        btn.click();
        expect(input.value).toBe('');
        expect(btn.disabled).toBe(true);
    });
});

describe('continuous mode', () => {
    beforeEach(() => { jest.useFakeTimers(); });
    afterEach(() => { jest.useRealTimers(); });

    function media() {
        const m = document.querySelector('[data-field-key="clip"] audio');
        let t = 0, paused = true;
        Object.defineProperty(m, 'currentTime', { get: () => t, set: (v) => { t = v; }, configurable: true });
        Object.defineProperty(m, 'paused', { get: () => paused, configurable: true });
        Object.defineProperty(m, 'ended', { get: () => false, configurable: true });
        Object.defineProperty(m, 'seeking', { get: () => false, configurable: true });
        return {
            el: m,
            play() { paused = false; m.dispatchEvent(new Event('play')); },
            pause() { paused = true; m.dispatchEvent(new Event('pause')); },
            seek(v) { t = v; m.dispatchEvent(new Event('seeking')); m.dispatchEvent(new Event('seeked')); },
            advance(ms) { for (let i = 0; i < ms / 100; i++) { t = Math.round((t + 0.1) * 1000) / 1000; jest.advanceTimersByTime(100); } },
        };
    }

    test('samples only while playing and with the marker placed', () => {
        const page = load({ continuous: true });
        const m = media();
        m.play();
        m.advance(300);
        expect(page.data.value).toBe('');          // no marker yet: nothing recorded
        key(page.pad, 'ArrowUp');                  // centre
        m.advance(500);
        const during = JSON.parse(page.data.value);
        expect(during.trace.length).toBe(5);
        expect(during.trace.every((r) => r[1] === 0 && r[2] === 0)).toBe(true);
        m.pause();
        const n = JSON.parse(page.data.value).trace.length;
        jest.advanceTimersByTime(1000);
        expect(JSON.parse(page.data.value).trace.length).toBe(n);
        expect(page.changes).toContain('trace');   // saved on pause
        const stored = JSON.parse(page.data.value);
        expect(stored.final).toEqual({ x: 0, y: 0 });
        expect(stored.display_field).toBe('clip');
        expect(page.form.querySelector('.ag-trace-status').textContent).toMatch(/Recorded 5 samples/);
    });

    test('seeking back and replaying keeps one sorted pass per moment', () => {
        const page = load({ continuous: true, stored: '{"x":0.5,"y":0.5}' });
        const m = media();
        m.play();
        m.advance(1000);                           // 0.1 .. 1.0
        m.seek(0.35);
        key(page.pad, 'ArrowDown', { shiftKey: true });   // y 0.5 -> 0.0
        m.advance(300);                            // 0.45 .. 0.65
        m.pause();
        const trace = JSON.parse(page.data.value).trace;
        const times = trace.map((r) => r[0]);
        expect(times).toEqual([...times].sort((a, b) => a - b));
        expect(new Set(times).size).toBe(times.length);
        // The replayed stretch holds the new position only.
        trace.filter((r) => r[0] > 0.35 && r[0] < 0.66).forEach((r) => expect(r[2]).toBe(0));
        trace.filter((r) => r[0] > 0.7).forEach((r) => expect(r[2]).toBe(0.5));
    });

    test('a stored trace is restored and clear empties it', () => {
        const trace = '{"display_field":"clip","sample_hz":10,"trace":[[0,0.1,0.1]],"final":{"x":0.1,"y":0.1}}';
        const page = load({ continuous: true, stored: '{"x":0.1,"y":0.1}', storedTrace: trace });
        media();
        expect(page.form.querySelector('.ag-trace-status').textContent).toMatch(/Recorded 1 sample,/);
        page.form.querySelector('.ag-clear').click();
        // "{}", not "": an empty blob input is left out of the save, and the
        // stored trace would survive the clear.
        expect(page.data.value).toBe('{}');
        expect(page.changes).toEqual(['point', 'trace']);
    });

    test('no media element: says so and records nothing', () => {
        const page = load({ continuous: true });
        // Remove the audio and re-run setup from scratch.
        document.querySelector('[data-field-key="clip"]').remove();
        delete window.PotatoAffectGrid;
        document.body.innerHTML = document.body.innerHTML;
        jest.isolateModules(() => { require(SRC); });
        const status = document.querySelector('.ag-trace-status').textContent;
        expect(status).toMatch(/No audio or video named "clip"/);
        expect(page).toBeTruthy();
    });
});
