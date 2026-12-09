/**
 * The volume viewer's geometry added 2026-12-08: the oblique plane (which
 * must turn a cell into the voxel the server sampled there), drawing masks on
 * it, one-label-per-voxel painting, linked zoom, and the comparison volume's
 * mapping. The oblique table is the one in
 * tests/unit/test_volume_region_tools.py (OBLIQUE_CASES).
 */

global.ImageData = class {
    constructor(w, h) { this.width = w; this.height = h; this.data = new Uint8ClampedArray(w * h * 4); }
};

require('../../potato/static/volume-annotation.js');
const G = window.VolumeAnnotationGeometry;
const { LabelSlices, encode } = window.VolumeAnnotationRLE;
const Manager = window.VolumeAnnotationManager;

/** [shape, spacing, center, tiltI, tiltJ, offset mm, [c, r], voxel]; the
 * oblique geometry is what volumes.oblique_geometry gives for the shape. */
const CASES = [
    [[10, 8, 6], [1, 1, 1], [5, 4, 3], 0, 0, 0, [7, 7], [5, 4, 3], {cells: 15, step: 1}],
    [[10, 8, 6], [1, 1, 1], [5, 4, 3], 0, 0, 2, [8, 6], [4, 5, 5], {cells: 15, step: 1}],
    [[10, 8, 6], [1, 1, 1], [5, 4, 3], 90, 0, 0, [8, 6], [4, 4, 4], {cells: 15, step: 1}],
    [[10, 8, 6], [2, 1, 0.5], [5, 4, 3], 30, 45, 1, [40, 30], [1.2845, -0.1806, 14.301],
     {cells: 44, step: 0.5}],
];

function grid(shape, spacing, geometry) {
    return {nI: shape[0], nJ: shape[1], nK: shape[2], dI: spacing[0], dJ: spacing[1], dK: spacing[2],
            obliqueGeometry: geometry};
}

describe('the oblique plane', () => {
    test.each(CASES)('shape %j: a cell is the voxel the server sampled', (shape, spacing, center,
                                                                         ti, tj, mm, cell, voxel, geo) => {
        const g = grid(shape, spacing, geo);
        const plane = G.obliquePlane(g, center, ti, tj, mm / geo.step);
        const got = plane.voxel(cell[0], cell[1]);
        got.forEach((v, n) => expect(v).toBeCloseTo(voxel[n], 3));
        // And back: projecting the voxel gives the cell, on the plane.
        const [c, r, depth] = plane.project(...got);
        expect(c).toBeCloseTo(cell[0], 6);
        expect(r).toBeCloseTo(cell[1], 6);
        expect(depth).toBeCloseTo(0, 6);
    });

    test('an untilted plane at the cursor is the axial view, column for column', () => {
        const g = grid([10, 8, 6], [1, 1, 1], {cells: 15, step: 1});
        const plane = G.obliquePlane(g, [5, 4, 3], 0, 0, 0);
        // Cell (h + 1, h) is one column right of the centre: i - 1, as in the axial view.
        expect(plane.voxel(8, 7)).toEqual([4, 4, 3]);
        expect(G.toVoxelOf(g, 'axial', 3, 10 - 1 - 4, 8 - 1 - 4)).toEqual([4, 4, 3]);
    });
});

/** A manager on a small grid, no DOM. */
function manager(labels, extra = {}) {
    const m = Object.create(Manager.prototype);
    Object.assign(m, {
        nI: 10, nJ: 8, nK: 6, dI: 1, dJ: 1, dK: 1, obliqueGeometry: {cells: 15, step: 1},
        labels: labels.map(name => ({name, color: '#ff0000'})), masks: {}, shapes: [], nodes: [],
        history: [], hidden: new Set(), label: labels[0], _maskVersion: 0, _lastAxis: {},
        limit: {on: false}, config: {brushSize: 0.5, ...extra}, cursor: {i: 5, j: 4, k: 3},
        oblique: {tiltI: 0, tiltJ: 0, offset: 0}, frames: 1, frame: 0,
    });
    return m;
}

describe('masks on the oblique view', () => {
    test('match a voxel-by-voxel lookup at any tilt', () => {
        const m = manager(['A']);
        const size = m.nI * m.nJ;
        const dense = new Uint8Array(size * m.nK);
        let seed = 7;
        for (let n = 0; n < dense.length; n++) { seed = (seed * 1103515245 + 12345) % 2147483648; dense[n] = seed % 3 === 0 ? 1 : 0; }
        const stored = {};
        for (let k = 0; k < m.nK; k++) stored[k] = encode(dense.subarray(k * size, (k + 1) * size));
        const map = LabelSlices.fromStored(stored, size);
        for (const [ti, tj, offset] of [[0, 0, 0], [30, -20, 1], [90, 45, -2], [-60, 10, 0]]) {
            Object.assign(m.oblique, {tiltI: ti, tiltJ: tj, offset});
            const n = m.obliqueGeometry.cells;
            const got = new Uint8Array(n * n);
            m._obliqueInto(got, map);
            const plane = m._obliquePlane();
            for (let r = 0; r < n; r++) {
                for (let c = 0; c < n; c++) {
                    const [i, j, k] = plane.voxel(c, r).map(Math.round);
                    const inside = i >= 0 && j >= 0 && k >= 0 && i < m.nI && j < m.nJ && k < m.nK;
                    const want = inside ? dense[k * size + j * m.nI + i] : 0;
                    if (got[r * n + c] !== want) throw new Error(`tilt ${ti},${tj} cell ${c},${r}`);
                }
            }
        }
    });

    test('a brush stroke on it sets the voxel it shows', () => {
        const m = manager(['A']);
        Object.assign(m.oblique, {tiltI: 90, tiltJ: 0, offset: 0});   // the coronal plane
        const view = {axis: 'oblique'};
        m._paint(view, 8.5, 6.5, false);                               // cell (8, 6) -> voxel (4, 4, 4)
        expect(Array.from(m.masks.A.get(4)).reduce((a, b) => a + b)).toBe(1);
        expect(m.masks.A.get(4)[4 * m.nI + 4]).toBe(1);
    });
});

describe('one label per voxel', () => {
    test('a stroke takes the voxel from another label; a filled region leaves it', () => {
        const m = manager(['A', 'B'], {exclusive: true});
        m._set('B', 2, 2, 2, 'paint');
        expect(m._set('A', 2, 2, 2, 'fill')).toBe(false);
        expect(m.masks.B.get(2)[2 * m.nI + 2]).toBe(1);
        expect(m._set('A', 2, 2, 2, 'paint')).toBe(true);
        expect(m.masks.B.get(2)[2 * m.nI + 2]).toBe(0);
        expect(m.masks.A.get(2)[2 * m.nI + 2]).toBe(1);
    });

    test('without it labels overlap', () => {
        const m = manager(['A', 'B']);
        m._set('B', 2, 2, 2, 'paint');
        m._set('A', 2, 2, 2, 'fill');
        expect(m.masks.B.get(2)[2 * m.nI + 2]).toBe(1);
        expect(m.masks.A.get(2)[2 * m.nI + 2]).toBe(1);
    });

    test('the brush clears other labels under it', () => {
        const m = manager(['A', 'B'], {exclusive: true});
        m._set('B', 5, 4, 3, 'paint');
        m.label = 'A';
        m._paint({axis: 'axial'}, 4.5, 3.5, false);                    // screen (4, 3) -> voxel (5, 4, 3)
        m._compactMasks();
        expect(m.masks.B.any()).toBe(false);
        expect(m.masks.A.any()).toBe(true);
    });
});

describe('linked zoom', () => {
    function view(axis) {
        return {axis, zoom: 1, panX: 0, panY: 0, overlay: {width: 200, height: 160}};
    }

    test('zooming one view zooms the others about their crosshairs', () => {
        const m = manager(['A']);
        m.linkZoom = true;
        m.views = {axial: view('axial'), coronal: view('coronal')};
        m.compareViews = {};
        m._drawImage = () => {};
        m._drawOverlay = () => {};
        const before = m._crosshairPx(m.views.coronal);
        m._zoomAt(m.views.axial, 2, null);
        expect(m.views.coronal.zoom).toBe(2);
        const after = m._crosshairPx(m.views.coronal);
        // The crosshair stays where it was, unless the pan had to be clamped.
        expect(after[0]).toBeCloseTo(before[0], 6);
        m.linkZoom = false;
        m._zoomAt(m.views.axial, 2, null);
        expect(m.views.axial.zoom).toBe(4);
        expect(m.views.coronal.zoom).toBe(2);
    });
});

describe('the comparison volume', () => {
    test('maps the cursor through scanner space and a transform, and back', () => {
        const primary = [[2, 0, 0, -10], [0, 2, 0, -20], [0, 0, 3, 5], [0, 0, 0, 1]];
        const theirs = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];
        const shift = G.checkMatrix([[1, 0, 0, 4], [0, 1, 0, 0], [0, 0, 1, 0]]);
        const from = G.multiplyAffine(G.invertAffine(theirs), G.multiplyAffine(shift, primary));
        // Voxel (5, 10, 0) is (0, 0, 5) mm; shifted 4 mm right: their voxel (4, 0, 5).
        expect(G.applyAffine(from, [5, 10, 0])).toEqual([4, 0, 5]);
        const back = G.applyAffine(G.invertAffine(from), [4, 0, 5]);
        back.forEach((v, n) => expect(v).toBeCloseTo([5, 10, 0][n], 9));
    });

    test('a transform that is not an affine is refused', () => {
        expect(() => G.checkMatrix([[1, 0], [0, 1]])).toThrow('4 x 4');
        expect(() => G.checkMatrix([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, 1]])).toThrow();
    });
});

describe('overlays', () => {
    test('a tractogram becomes .tck bytes NiiVue can read', () => {
        const lengths = Uint32Array.from([2, 3]);
        const points = Float32Array.from([0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4]);
        const buffer = G.tckBytes(lengths, points);
        const text = new TextDecoder().decode(new Uint8Array(buffer, 0, 120));
        const offset = Number(/file: \. (\d+)/.exec(text)[1]);
        expect(offset % 4).toBe(0);
        expect(text.slice(0, offset)).toContain('END');
        const floats = new Float32Array(buffer, offset);
        expect(Array.from(floats.slice(0, 6))).toEqual([0, 0, 0, 1, 1, 1]);
        expect(Number.isNaN(floats[6])).toBe(true);
        expect(floats[floats.length - 1]).toBe(Infinity);
    });

    test('a surface crossing the axial plane is drawn as a segment', () => {
        const m = manager(['A']);
        // One triangle spanning k = 2..4 crosses the axial slice k = 3.
        const overlay = {kind: 'surface', vertices: Float32Array.from([1, 1, 2, 5, 1, 4, 1, 5, 4]),
                         triangles: Uint32Array.from([0, 1, 2])};
        const marks = m._overlayMarks({axis: 'axial'}, overlay);
        expect(marks.segments.length).toBe(4);
        m.cursor.k = 5;                                                // above it: nothing
        expect(m._overlayMarks({axis: 'axial'}, overlay).segments.length).toBe(0);
    });
});
