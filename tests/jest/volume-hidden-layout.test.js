/**
 * volume_annotation: views built while the task area is still hidden.
 *
 * #main-content is display:none until the page's first fetches finish, and
 * the volume viewer can build its views before that. The stage reads 0 wide,
 * _layout() falls back to 300 px and fixes the canvas heights from it, and
 * only a window resize laid it out again, so the slices stayed stretched
 * across the real width until the annotator resized the window.
 *
 * jsdom has no layout: the stage's clientWidth is stubbed, and ResizeObserver
 * is a stub the test fires, as a browser does when the area is shown.
 * Markup and canvas mocks are the ones volume-collab.test.js uses.
 */

const SCHEMA = 'organs';
const N = 4;   // a 4 x 4 x 4 volume; the cursor starts on axial slice 2

/** The generator's markup (volume_annotation.py), axial view only. */
function markup(stored, record) {
    return `
      <div data-instance-json='${JSON.stringify(record || { id: 'v1', volume: 'ct/case1.nii.gz' })}'></div>
      <div class="volume-annotation-container annotation-form" data-schema="${SCHEMA}"
           data-annotation-type="volume_annotation" data-schema-name="${SCHEMA}" data-grid-columns="1">
        <fieldset>
          <legend>Segment</legend>
          <div class="vol-toolbar" role="toolbar" aria-label="Volume tools">
            <button type="button" class="tool-btn" data-tool="navigate" aria-pressed="false">Navigate</button><button type="button" class="tool-btn" data-tool="brush" aria-pressed="false">Brush</button><button type="button" class="tool-btn" data-tool="box" aria-pressed="false">Box</button>
            <label class="vol-brush">Brush
              <input type="range" class="vol-brush-size" min="1" max="15" step="0.5" value="2.0"></label>
            <label class="vol-window">Window <select class="vol-window-select"></select></label>
            <button type="button" class="tool-btn" data-action="interpolate">Interpolate</button>
            <button type="button" class="tool-btn" data-action="undo">Undo</button>
          </div>
          <div class="vol-labels" role="group" aria-label="Labels"><button type="button" class="vol-label-btn" data-label="liver" aria-pressed="false"><span class="vol-label-dot" aria-hidden="true"></span>liver</button><button type="button" class="vol-label-btn" data-label="kidney" aria-pressed="false"><span class="vol-label-dot" aria-hidden="true"></span>kidney</button></div>
          <div class="vol-views"><div class="vol-view" data-axis="axial"><div class="vol-view-head"><span class="vol-view-name">Axial</span><span class="vol-slice-label" data-slice-label="axial"></span></div><div class="vol-stage" tabindex="0" role="application"><canvas class="vol-image"></canvas><canvas class="vol-overlay"></canvas></div><input type="range" class="vol-slider" data-axis="axial" min="0" max="0" value="0"></div></div>
          <dl class="vol-tags" hidden></dl>
          <ul class="vol-shapes" aria-label="Boxes and polygons"></ul>
          <p class="vol-status" role="status" aria-live="polite"></p>
          <input type="hidden" name="${SCHEMA}" id="input-${SCHEMA}"
                 class="annotation-data-input" value='${stored ? JSON.stringify(stored) : ''}'>
        </fieldset>
      </div>`;
}

// Canvas and ImageData, which jsdom lacks.
global.ImageData = class {
    constructor(w, h) { this.width = w; this.height = h; this.data = new Uint8ClampedArray(w * h * 4); }
};
HTMLCanvasElement.prototype.getContext = function () {
    if (this._ctx) return this._ctx;
    const canvas = this;
    const ops = [];
    this._ops = ops;
    this._ctx = {
        clearRect() { ops.length = 0; },
        // The viewer draws through one zoom/pan transform (identity here).
        setTransform() {},
        fillText() {},
        putImageData(image) { canvas._image = image; },
        drawImage(src) {
            const colours = {};
            const d = (src._image || { data: [] }).data;
            for (let p = 0; p < d.length; p += 4) {
                if (d[p + 3]) { const k = `${d[p]},${d[p + 1]},${d[p + 2]}`; colours[k] = (colours[k] || 0) + 1; }
            }
            ops.push({ op: 'mask', colours });
        },
        rect() { ops.push({ op: 'rect' }); },
        strokeRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, closePath() {}, stroke() {},
        setLineDash() {},
    };
    return this._ctx;
};

// What the stage reports: 0 while the task area is hidden.
let stageWidth = 0;
Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get() { return this.classList && this.classList.contains('vol-stage') ? stageWidth : 0; },
});

const observers = [];
global.ResizeObserver = class {
    constructor(cb) { this.cb = cb; this.targets = []; observers.push(this); }
    observe(el) { this.targets.push(el); }
    disconnect() { this.targets = []; }
};
const fireResize = () => observers.forEach((o) => {
    if (o.targets.length) o.cb(o.targets.map((target) => ({target})));
});

require('../../potato/static/volume-annotation.js');
const RLE = window.VolumeAnnotationRLE;

/** One axial slice with `cells` (flat i + j * N) set. */
function slice(cells) {
    const plane = new Uint8Array(N * N);
    cells.forEach((c) => { plane[c] = 1; });
    return RLE.encode(plane);
}

function answer(masks, shapes) {
    return { volume: 'ct/case1.nii.gz', shape: [N, N, N], labels: ['liver', 'kidney'],
             masks: masks || {}, shapes: shapes || [] };
}

function box(label, id) {
    return { id, label, axis: 'axial', index: 2, type: 'box', points: [[0, 0, 2], [2, 2, 2]] };
}

/** `prefill`: what /media/volume-tools/prefill returns for the item's RTSTRUCT. */
async function makePage(stored, { prefill } = {}) {
    const record = prefill ? { id: 'v1', volume: 'ct/case1.nii.gz', rtstruct: 'ct/case1.rtstruct.dcm' } : null;
    document.body.innerHTML = markup(stored, record);
    global.fetch = jest.fn((url) => Promise.resolve({
        ok: true,
        json: () => Promise.resolve(String(url).includes('/media/volume-tools/prefill') ? prefill
            : { shape: [N, N, N], spacing: [1, 1, 1], windows: [], tags: {} }),
    }));
    const container = document.querySelector('.volume-annotation-container');
    const m = new window.VolumeAnnotationManager(container, `input-${SCHEMA}`, {
        schema: SCHEMA, sourceField: 'volume', tools: ['navigate', 'brush', 'box'],
        toolKeys: {}, labels: [{ name: 'liver', color: '#ff0000' }, { name: 'kidney', color: '#00ff00' }],
        brushSize: 2, prefillField: prefill ? 'rtstruct' : undefined,
    });
    container.annotationManager = m;
    await m.init();
    global.fetch.mockClear();
    return { m, input: document.getElementById(`input-${SCHEMA}`) };
}

const overlay = () => document.querySelector('.vol-view[data-axis="axial"] .vol-overlay');

test('views built while hidden are laid out again when the area is shown', async () => {
    stageWidth = 0;
    await makePage(null);
    expect(overlay().width).toBe(300);          // the fallback, from a hidden stage

    stageWidth = 640;                           // #main-content is shown
    fireResize();
    expect(overlay().width).toBe(640);
    expect(overlay().style.height).toBe('640px');  // a cube with 1 mm spacing
});

test('a resize that leaves the width unchanged does not lay out again', async () => {
    stageWidth = 640;
    const { m } = await makePage(null);
    const layout = jest.spyOn(m, '_layout');
    fireResize();
    expect(layout).not.toHaveBeenCalled();
});

// With classic scrollbars, laying out can add a page scrollbar that narrows
// every stage, whose layout removes it again: measured at ~180 layouts a
// second in Chromium. A width that goes straight back is that flip.
test('a scrollbar flipping on and off does not lay out over and over', async () => {
    stageWidth = 640;
    const { m } = await makePage(null);
    const layout = jest.spyOn(m, '_layout');
    for (let i = 0; i < 10; i++) {
        stageWidth = i % 2 ? 640 : 625;     // the scrollbar appears, disappears, ...
        fireResize();
    }
    expect(layout).toHaveBeenCalledTimes(1);   // the first narrowing only
});

test('a width that comes back later, not in a flip, is laid out again', async () => {
    let clock = 0;
    const now = jest.spyOn(performance, 'now').mockImplementation(() => clock);
    stageWidth = 640;
    const { m } = await makePage(null);
    const layout = jest.spyOn(m, '_layout');
    stageWidth = 400; fireResize();          // a side panel opens
    clock += 5000;
    stageWidth = 640; fireResize();          // and closes again later
    expect(layout).toHaveBeenCalledTimes(2);
    expect(overlay().width).toBe(640);
    now.mockRestore();
});
