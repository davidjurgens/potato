/**
 * The volume viewer keeps each label's slices run-length encoded
 * (LabelSlices) and expands a slice only while it is painted. Decided
 * 2026-12-08 (storage option B): a 110-label parcellation on 256^3 held
 * ~0.35 GB of planes in the tab, and every undo step copied all of them.
 *
 * Checked here against the dense reference the viewer used before:
 * - every view (axial, coronal, sagittal) shows the same voxels;
 * - the stored answer is unchanged;
 * - undo shares counts instead of copying planes, and painting after a
 *   snapshot does not change the snapshot;
 * - no plane stays expanded once a stroke is saved.
 */

global.ImageData = class {
    constructor(w, h) { this.width = w; this.height = h; this.data = new Uint8ClampedArray(w * h * 4); }
};

require('../../potato/static/volume-annotation.js');
const { encode, decode, LabelSlices } = window.VolumeAnnotationRLE;
const Manager = window.VolumeAnnotationManager;

// Not a cube, so a swapped axis cannot pass.
const nI = 7, nJ = 5, nK = 4;
const PLANE = nI * nJ;

/** A seeded generator, so a failure reproduces. */
function rng(seed) {
    let s = seed;
    return () => { s = (s * 1103515245 + 12345) % 2147483648; return s / 2147483648; };
}

function randomDense(seed, fill = 0.3) {
    const r = rng(seed);
    const planes = new Map();
    for (let k = 0; k < nK; k++) {
        if (r() < 0.25) continue;                      // some slices empty
        const plane = new Uint8Array(PLANE);
        for (let n = 0; n < PLANE; n++) plane[n] = r() < fill ? 1 : 0;
        if (plane.some(v => v)) planes.set(k, plane);
    }
    return planes;
}

function storedOf(dense) {
    const out = {};
    for (const [k, plane] of dense) out[String(k)] = encode(plane);
    return out;
}

/** The viewer's _sliceInto before 2026-12-08, on dense planes. */
function referenceSliceInto(cell, map, axis, index, cols, rows) {
    let found = false;
    if (axis === 'axial') {
        const plane = map.get(index);
        if (!plane) return false;
        for (let r = 0; r < rows; r++) {
            const base = (nJ - 1 - r) * nI;
            for (let c = 0; c < cols; c++) {
                if (plane[base + nI - 1 - c]) { cell[r * cols + c] = 1; found = true; }
            }
        }
        return found;
    }
    for (let r = 0; r < rows; r++) {
        const plane = map.get(nK - 1 - r);
        if (!plane) continue;
        for (let c = 0; c < cols; c++) {
            const at = axis === 'coronal' ? index * nI + (nI - 1 - c) : (nJ - 1 - c) * nI + index;
            if (plane[at]) { cell[r * cols + c] = 1; found = true; }
        }
    }
    return found;
}

const DIMS = { axial: [nI, nJ, nK], coronal: [nI, nK, nJ], sagittal: [nJ, nK, nI] };

describe('LabelSlices', () => {
    test('stored counts round-trip, and empty slices are dropped', () => {
        const dense = randomDense(1);
        const stored = storedOf(dense);
        stored['9'] = [PLANE];                         // all zero: not a slice
        const slices = LabelSlices.fromStored(stored, PLANE);
        delete stored['9'];
        expect(slices.toStored()).toEqual(stored);
        expect(slices.size).toBe(dense.size);
        for (const [k, plane] of dense) expect(Array.from(slices.get(k))).toEqual(Array.from(plane));
    });

    test('every view shows the voxels the dense planes did', () => {
        for (const seed of [2, 3, 4, 5]) {
            const dense = randomDense(seed);
            const slices = LabelSlices.fromStored(storedOf(dense), PLANE);
            // One slice being painted, so both kinds of slice are read.
            const hot = [...dense.keys()][0];
            if (hot !== undefined) slices.plane(hot, false);
            const self = { nI, nJ, nK };
            for (const [axis, [cols, rows, count]] of Object.entries(DIMS)) {
                for (let index = 0; index < count; index++) {
                    const want = new Uint8Array(cols * rows);
                    const got = new Uint8Array(cols * rows);
                    const foundWant = referenceSliceInto(want, dense, axis, index, cols, rows);
                    const foundGot = Manager.prototype._sliceInto.call(self, got, slices, axis, index,
                                                                       cols, rows);
                    expect({ axis, index, cells: Array.from(got) })
                        .toEqual({ axis, index, cells: Array.from(want) });
                    expect(foundGot).toBe(foundWant);
                }
            }
        }
    });

    test('a clone shares counts, and painting after it leaves the clone alone', () => {
        const dense = randomDense(6, 0.5);
        const slices = LabelSlices.fromStored(storedOf(dense), PLANE);
        const k = [...dense.keys()][0];
        const before = slices.toStored();
        const snapshot = slices.clone();
        expect(snapshot.counts.get(k)).toBe(slices.counts.get(k));   // shared, not copied

        const plane = slices.plane(k, false);
        plane.fill(0);
        plane[3] = 1;
        slices.compact();
        expect(snapshot.toStored()).toEqual(before);
        expect(slices.toStored()[String(k)]).toEqual(encode(Uint8Array.from(plane)));
    });

    test('erasing an empty slice creates nothing; erasing a slice empty drops it', () => {
        const slices = new LabelSlices(PLANE);
        expect(slices.plane(2, false)).toBeNull();
        expect(slices.size).toBe(0);
        slices.plane(2, true)[5] = 1;
        slices.compact();
        expect(Object.keys(slices.toStored())).toEqual(['2']);
        slices.plane(2, false)[5] = 0;
        slices.compact();
        expect(slices.size).toBe(0);
        expect(slices.any()).toBe(false);
    });

    test('counts that run past the slice are clipped', () => {
        const slices = LabelSlices.fromStored({ 0: [PLANE - 2, 10] }, PLANE);
        const runs = [];
        slices.runs(0, (a, b) => runs.push([a, b]));
        expect(runs).toEqual([[PLANE - 2, PLANE]]);
        expect(Array.from(decode([PLANE - 2, 10], PLANE)).filter(v => v).length).toBe(2);
    });
});

describe('the viewer with many labels', () => {
    /** A manager on a nI x nJ x nK grid with ``n`` labels, no DOM. */
    function manager(nLabels) {
        const m = Object.create(Manager.prototype);
        Object.assign(m, {
            nI, nJ, nK, labels: [], masks: {}, shapes: [], nodes: [], history: [],
            _maskVersion: 0, _lastAxis: {}, hidden: new Set(), label: 'L0',
        });
        for (let n = 0; n < nLabels; n++) m.labels.push({ name: `L${n}`, color: '#ff0000' });
        return m;
    }

    test('undo steps share the unchanged slices, and undo restores the last stroke', () => {
        const m = manager(20);
        const stored = {};
        m.labels.forEach((l, n) => { stored[l.name] = storedOf(randomDense(100 + n)); });
        m._loadMasks(stored);
        const original = JSON.stringify(m.labels.map(l => m.masks[l.name].toStored()));

        for (let stroke = 0; stroke < 5; stroke++) {
            m._snapshot();
            m._slice('L0', stroke % nK, true)[stroke] = 1;
            m._compactMasks();
        }
        expect(m.history.length).toBe(5);
        // Label L7 was never painted: every step holds the same counts arrays.
        for (const step of m.history) {
            for (const [k, counts] of m.masks.L7.counts) expect(step.masks.L7.counts.get(k)).toBe(counts);
        }
        // Nothing stays expanded after a stroke.
        expect(Object.values(m.masks).every(s => s.planes.size === 0)).toBe(true);

        m._refreshOverlays = () => {};
        m._renderShapeList = () => {};
        m._save = () => {};
        for (let n = 0; n < 5; n++) m.undo();
        expect(JSON.stringify(m.labels.map(l => m.masks[l.name].toStored()))).toBe(original);
    });

    test('serialize gives the stored answer back and expands nothing', () => {
        const m = manager(3);
        m.path = 'v.nii.gz';
        m.dI = m.dJ = m.dK = 1;
        const stored = { L0: storedOf(randomDense(7)), L2: storedOf(randomDense(8)) };
        m._loadMasks(stored);
        expect(m.serialize().masks).toEqual(stored);
        expect(Object.values(m.masks).every(s => s.planes.size === 0)).toBe(true);

        // A stroke, then a save: the painted slice is folded back.
        m._slice('L1', 2, true)[4] = 1;
        expect(m.masks.L1.planes.size).toBe(1);
        const saved = m.serialize().masks;
        expect(saved.L1).toEqual({ 2: encode(Uint8Array.from({ length: PLANE }, (_, n) => (n === 4 ? 1 : 0))) });
        expect(Object.values(m.masks).every(s => s.planes.size === 0)).toBe(true);
    });
});

describe('a brush stroke', () => {
    test('fills between pointer events that arrive far apart', () => {
        // Found 2026-12-08 in Chrome: a fast drag left a row of dots.
        const m = Object.create(Manager.prototype);
        Object.assign(m, {
            nI, nJ, nK, dI: 1, dJ: 1, dK: 1, labels: [{ name: 'L0', color: '#ff0000' }], masks: {},
            hidden: new Set(), label: 'L0', _maskVersion: 0, _lastAxis: {}, limit: { on: false },
            config: { brushSize: 0.5 }, cursor: { i: 0, j: 0, k: 1 },
        });
        const view = { axis: 'axial' };
        m._paint(view, 0.5, 2.5, false);
        m._lastPaint = [0.5, 2.5];
        m._paintTo(view, 6.5, 2.5, false);               // one move event across the row
        const cell = new Uint8Array(nI * nJ);
        m._sliceInto(cell, m.masks.L0, 'axial', 1, nI, nJ);
        expect(Array.from(cell.slice(2 * nI, 3 * nI))).toEqual([1, 1, 1, 1, 1, 1, 1]);
    });
});
