/**
 * Point-cloud sequences: the store of keyframes, the per-frame view the
 * viewer edits, and the merge between them (pc-sequence.js), plus the
 * viewer's frame navigation, copy-forward and delete-track.
 */

window.ObjectAttributes = require('../../potato/static/object-attributes.js');
require('../../potato/static/pointcloud/pc-wire.js');
const seq = require('../../potato/static/pointcloud/pc-sequence.js');
window.PointCloudSequence = seq;
const Manager = require('../../potato/static/pointcloud/pc-viewer.js');

function box(frame, track, x, extra) {
    return Object.assign({
        type: 'cuboid_3d', label: 'car', color: '#f00', frame, track_id: track,
        attributes: {},
        coordinates: { center: [x, 0, 0], size: [4, 2, 1.5], rotation: [0, 0, 0, 1] },
    }, extra || {});
}

describe('pc-sequence', () => {
    test('a list or a {frames} object is a sequence; a path is not', () => {
        expect(seq.framesOf(['a.bin', 'b.bin'])).toEqual(['a.bin', 'b.bin']);
        expect(seq.framesOf({ frames: ['a.bin'], fps: 10 })).toEqual(['a.bin']);
        expect(seq.framesOf('a.bin')).toBeNull();
    });

    test('between keyframes the box is interpolated; outside them it is absent', () => {
        const store = [box(0, 't1', 0), box(4, 't1', 8)];
        const [mid] = seq.viewAt(store, 1);
        expect(mid.interpolated).toBe(true);
        expect(mid.coordinates.center[0]).toBeCloseTo(2);
        expect(seq.viewAt(store, 4)[0].interpolated).toBeUndefined();
        expect(seq.viewAt(store, 5)).toEqual([]);
    });

    test('an untouched interpolation is not stored; an edited one becomes a keyframe', () => {
        const store = [box(0, 't1', 0), box(4, 't1', 8)];
        const view = seq.viewAt(store, 2);
        expect(seq.mergeView(store, 2, view)).toHaveLength(2);
        view[0].coordinates.center = [5, 0, 0];
        const merged = seq.mergeView(store, 2, view);
        expect(merged.map((k) => k.frame).sort()).toEqual([0, 2, 4]);
        expect(merged.find((k) => k.frame === 2)).not.toHaveProperty('_from');
        expect(view[0].interpolated).toBeUndefined();
    });

    test('rounding from the origin shift is not an edit', () => {
        const store = [box(0, 't1', 0), box(4, 't1', 8)];
        const view = seq.viewAt(store, 1);
        view[0].coordinates.center = view[0].coordinates.center.map((v) => v + 4e-7);
        expect(seq.mergeView(store, 1, view)).toHaveLength(2);
    });

    test('a new object gets the frame and a fresh track id', () => {
        const store = [box(0, 't1', 0), box(0, 't7', 3)];
        const fresh = box(undefined, undefined, 9);
        delete fresh.track_id;
        const merged = seq.mergeView(store, 0, seq.viewAt(store, 0).concat([fresh]));
        expect(merged.find((k) => k.coordinates.center[0] === 9))
            // Numbered past the highest, with this page's nonce so another
            // page's eighth track is a different one.
            .toMatchObject({ frame: 0, track_id: expect.stringMatching(/^t8_[a-z0-9]+$/) });
    });

    test('label and attributes set on one frame apply to the whole track', () => {
        const store = [box(0, 't1', 0), box(4, 't1', 8)];
        const view = seq.viewAt(store, 2);       // interpolated, geometry untouched
        view[0].attributes = { occluded: 'partial' };
        view[0].label = 'truck';
        const merged = seq.mergeView(store, 2, view);
        expect(merged).toHaveLength(2);
        merged.forEach((k) => expect(k).toMatchObject({ label: 'truck',
                                                        attributes: { occluded: 'partial' } }));
    });

    test('a keyframe missing from the view was deleted', () => {
        const store = [box(0, 't1', 0), box(2, 't1', 2), box(4, 't1', 4)];
        expect(seq.mergeView(store, 2, []).map((k) => k.frame)).toEqual([0, 4]);
    });

    test('rotation interpolates the short way round', () => {
        const yaw = (deg) => [0, 0, Math.sin(deg * Math.PI / 360), Math.cos(deg * Math.PI / 360)];
        const store = [box(0, 't1', 0, { coordinates: { center: [0, 0, 0], size: [1, 1, 1], rotation: yaw(170) } }),
                       box(2, 't1', 0, { coordinates: { center: [0, 0, 0], size: [1, 1, 1], rotation: yaw(-170) } })];
        const [x, y, z, w] = seq.viewAt(store, 1)[0].coordinates.rotation;
        expect(Math.abs(Math.abs(2 * Math.atan2(z, w) * 180 / Math.PI) - 180)).toBeLessThan(1e-6);
    });
});

describe('viewer on a sequence', () => {
    function makeManager(stored) {
        document.body.innerHTML = `
          <div class="pointcloud-annotation-container annotation-form">
            <div data-instance-json='${JSON.stringify({ id: 's1', point_cloud: ['f0.bin', 'f1.bin', 'f2.bin', 'f3.bin'] })}'></div>
            <input type="hidden" id="input-objects" value='${JSON.stringify(stored || [])}'>
            <div class="pc-frames" hidden>
              <button data-frame-step="-1"></button><input type="range" class="pc-frame-slider">
              <button data-frame-step="1"></button><span class="pc-frame-label"></span>
              <button data-frame-action="copy-forward"></button>
              <button data-frame-action="delete-track"></button>
            </div>
            <p class="pc-status"></p><p class="pc-announce" aria-live="polite"></p>
          </div>`;
        const m = new Manager('pc-canvas-objects', 'input-objects',
                              { schema: 'objects', labels: [{ name: 'car', color: '#f00' }] });
        const container = document.querySelector('.pointcloud-annotation-container');
        Object.assign(m, {
            container,
            scene: { add() {}, remove() {} }, _render: () => {}, _drawOverlays: () => {},
            _buildMesh(obj) { this.meshes.push({ obj, material: {} }); },
            _loadCloud: jest.fn(),
            currentLabel: 'car', currentColor: '#f00',
        });
        m.frames = seq.framesOf(['f0.bin', 'f1.bin', 'f2.bin', 'f3.bin']);
        m._bindFrames();
        m._restoreFromInput();
        return m;
    }
    const stored = () => JSON.parse(document.getElementById('input-objects').value);

    test('the frame bar shows, and the cloud path follows the frame', () => {
        const m = makeManager();
        expect(document.querySelector('.pc-frames').hidden).toBe(false);
        expect(m._cloudPath()).toBe('f0.bin');
        m.goToFrame(2);
        expect(m._cloudPath()).toBe('f2.bin');
        expect(m._loadCloud).toHaveBeenCalled();
        expect(document.querySelector('.pc-frame-label').textContent).toBe('Frame 3 of 4');
    });

    test('copy forward, move, and the frame between is interpolated, not stored', () => {
        const m = makeManager();
        m._addLocal(box(undefined, undefined, 0));
        m.selectedIndex = 0;
        m.copyForward();                         // keyframe at 1, now on frame 1
        m.copyForward();                         // keyframe at 2, now on frame 2
        expect(m.frameIndex).toBe(2);
        m.annotations[m.selectedIndex].coordinates.center = [6, 0, 0];
        m._updateAnnotationData();
        m._mergeFrame();
        // Drop the middle keyframe: frame 1 is then interpolated between 0 and 2.
        m.goToFrame(1);
        m.selectedIndex = 0;
        m.deleteAnnotation(0);
        const track = stored()[0].track_id;
        m.goToFrame(1, track);
        expect(m.annotations[0].interpolated).toBe(true);
        expect(m.annotations[0].coordinates.center[0]).toBeCloseTo(3);
        expect(stored().map((k) => [k.frame, k.track_id])).toEqual([[0, track], [2, track]]);
        expect(stored()[0]).not.toHaveProperty('interpolated');
    });

    test('deleting a middle keyframe leaves the interpolation in its place', () => {
        const m = makeManager([box(0, 't1', 0), box(1, 't1', 5), box(2, 't1', 2)]);
        m.goToFrame(1);
        expect(m.deleteAnnotation(0)).toBe(true);
        expect(m.annotations).toHaveLength(1);
        expect(m.annotations[0].interpolated).toBe(true);
        expect(m.annotations[0].coordinates.center[0]).toBeCloseTo(1);
        expect(stored().map((k) => k.frame)).toEqual([0, 2]);
    });

    test('an interpolated object cannot be deleted on its own; delete track removes it', () => {
        const m = makeManager([box(0, 't1', 0), box(2, 't1', 2)]);
        m.goToFrame(1);
        expect(m.deleteAnnotation(0)).toBe(false);
        expect(document.querySelector('.pc-status').textContent).toMatch(/interpolated/);
        m.selectedIndex = 0;
        m.deleteSelectedTrack();
        expect(stored()).toEqual([]);
    });

    test('restored keyframes come back on their frames', () => {
        const m = makeManager([box(0, 't1', 0), box(3, 't1', 3)]);
        expect(m.annotations).toHaveLength(1);
        m.goToFrame(3);
        expect(m.annotations[0].interpolated).toBeUndefined();
        expect(m.annotations[0].coordinates.center[0]).toBe(3);
    });
});

describe('per_keyframe attributes on a sequence', () => {
    const cube = (frame, x, attributes) => ({
        type: 'cuboid_3d', label: 'car', track_id: 't1', frame, attributes,
        coordinates: { center: [x, 0, 0], size: [1, 1, 1], rotation: [0, 0, 0, 1] },
    });

    test('an in-between frame takes the earlier keyframe value', () => {
        const store = [cube(0, 0, { occ: 'none' }), cube(10, 10, { occ: 'heavy' })];
        expect(seq.objectAt(seq.tracksOf(store).t1, 5).attributes.occ).toBe('none');
    });

    test('changing one on an interpolated frame makes a keyframe and leaves the others', () => {
        const store = [cube(0, 0, { occ: 'none', moving: false }), cube(10, 10, { occ: 'none', moving: false })];
        const view = seq.viewAt(store, 4);
        view[0].attributes.occ = 'partial';
        const merged = seq.mergeView(store, 4, view, ['occ']);
        expect(merged.map((k) => [k.frame, k.attributes.occ])).toEqual(
            [[0, 'none'], [4, 'partial'], [10, 'none']]);
    });

    test('a per-track attribute is copied to every keyframe, a per_keyframe one is not', () => {
        const store = [cube(0, 0, { occ: 'none', moving: false }), cube(10, 10, { occ: 'heavy', moving: false })];
        const view = seq.viewAt(store, 0);
        view[0].attributes.moving = true;
        const merged = seq.mergeView(store, 0, view, ['occ']);
        expect(merged.map((k) => [k.frame, k.attributes.occ, k.attributes.moving])).toEqual(
            [[0, 'none', true], [10, 'heavy', true]]);
    });

    test('an untouched interpolation is still not stored', () => {
        const store = [cube(0, 0, { occ: 'none' }), cube(10, 10, { occ: 'none' })];
        expect(seq.mergeView(store, 4, seq.viewAt(store, 4), ['occ'])).toHaveLength(2);
    });
});

describe('ego poses', () => {
    const seqMod = require('../../potato/static/pointcloud/pc-sequence.js');
    const yaw = (th, tx = 0, ty = 0, tz = 0) => [
        [Math.cos(th), -Math.sin(th), 0, tx], [Math.sin(th), Math.cos(th), 0, ty],
        [0, 0, 1, tz], [0, 0, 0, 1]];
    const close = (a, b) => a.every((v, i) => Math.abs(v - b[i]) < 1e-6);

    test('every accepted form reads as the same matrix', () => {
        const m = yaw(0.3, 5, -2, 1);
        const half = 0.15;
        const forms = [m, [].concat(...m), [].concat(...m).slice(0, 12),
            { translation: [5, -2, 1], rotation: [Math.cos(half), 0, 0, Math.sin(half)] },
            { translation: [5, -2, 1], quaternion: [0, 0, Math.sin(half), Math.cos(half)] }];
        forms.forEach((f) => {
            const got = seqMod.parsePose(f);
            expect(close([].concat(...got), [].concat(...m))).toBe(true);
        });
        expect(seqMod.parsePose([1, 2, 3])).toBeNull();
        expect(seqMod.parsePose({ translation: [0, 0, 0] })).toBeNull();
    });

    test('poses must match the frames one to one', () => {
        const id = yaw(0);
        expect(seqMod.posesOf({ frames: ['a', 'b'], poses: [id, id] }, ['a', 'b']).poses)
            .toHaveLength(2);
        expect(seqMod.posesOf({ frames: ['a', 'b'], poses: [id] }, ['a', 'b']).problem)
            .toMatch('1 poses for 2 frames');
        expect(seqMod.posesOf(['a', 'b'], ['a', 'b'], [id, 'x']).problem).toMatch('frame 2');
        expect(seqMod.posesOf(['a'], ['a'], null).poses).toBeNull();
    });

    test('a point seen from two poses lands in the same world place', () => {
        // A post at world (20, 3, 0). Frame 0 at the origin; frame 1 driven
        // 10 m forward and turned 90 degrees left.
        const poses = [yaw(0), yaw(Math.PI / 2, 10, 0)];
        const world = [20, 3, 0];
        const origin = seqMod.worldOrigin(poses[0], [0, 0, 0]);
        poses.forEach((pose) => {
            const sensor = seqMod.applyPose(seqMod.invertPose(pose), world);
            const moved = seqMod.positionsInWorld(new Float32Array(sensor), 1, pose,
                                                  [0, 0, 0], origin);
            expect(close(Array.from(moved), world.map((v, i) => v - origin[i]))).toBe(true);
        });
    });

    test('a frame origin offset is carried through the pose', () => {
        // The server sends points relative to the frame's own origin.
        const pose = yaw(0.5, 100, 200, 0);
        const frameOrigin = [500000, 4000000, 10];
        const sensorPoint = [500003, 4000001, 11];
        const local = sensorPoint.map((v, i) => v - frameOrigin[i]);
        const origin = seqMod.worldOrigin(pose, frameOrigin);
        const moved = seqMod.positionsInWorld(new Float32Array(local), 1, pose,
                                              frameOrigin, origin);
        const expected = seqMod.applyPose(pose, sensorPoint).map((v, i) => v - origin[i]);
        expect(close(Array.from(moved), expected)).toBe(true);
        // Near zero, so float32 keeps millimetres.
        expect(Math.max(...Array.from(moved).map(Math.abs))).toBeLessThan(10);
    });
});

describe('camera pictures in a sequence', () => {
    test('each frame shows its own picture, and a missing one says so', () => {
        document.body.innerHTML = `
          <div class="pointcloud-annotation-container annotation-form">
            <div data-instance-json='${JSON.stringify({ id: 's1', point_cloud: ['f0.bin', 'f1.bin', 'f2.bin'] })}'></div>
            <input type="hidden" id="input-objects" value='[]'>
            <div class="pc-cameras"></div>
            <p class="pc-status"></p><p class="pc-announce" aria-live="polite"></p>
          </div>`;
        const m = new Manager('pc-canvas-objects', 'input-objects',
                              { schema: 'objects', labels: [{ name: 'car', color: '#f00' }] });
        Object.assign(m, {
            container: document.querySelector('.pointcloud-annotation-container'),
            scene: { add() {}, remove() {} }, _render: () => {}, _drawOverlays: () => {},
            _drawOverlay: () => {}, _loadCloud: jest.fn(),
        });
        m.frames = seq.framesOf(['f0.bin', 'f1.bin', 'f2.bin']);
        m.cameras = [{ name: 'front', image_url: '/media/proxy/c/0.jpg',
                       image_urls: ['/media/proxy/c/0.jpg', '/media/proxy/c/1.jpg', null] },
                     { name: 'side', image_url: '/media/proxy/side.jpg' }];
        m._buildCameraPanels(document.querySelector('.pc-cameras'));
        const imgs = () => [...document.querySelectorAll('.pc-camera-image')];
        expect(imgs().map((i) => i.getAttribute('src')))
            .toEqual(['/media/proxy/c/0.jpg', '/media/proxy/side.jpg']);
        expect(document.querySelector('.pc-camera figcaption').textContent).toBe('front, frame 1');

        m.goToFrame(1);
        expect(imgs().map((i) => i.getAttribute('src')))
            .toEqual(['/media/proxy/c/1.jpg', '/media/proxy/side.jpg']);

        m.goToFrame(2);
        const front = document.querySelector('.pc-camera[data-camera="0"]');
        expect(front.classList.contains('pc-camera-broken')).toBe(true);
        expect(front.querySelector('figcaption').textContent).toBe('front — no image for frame 3');
        // The fixed camera keeps its picture.
        expect(imgs()[1].getAttribute('src')).toBe('/media/proxy/side.jpg');
    });
});

describe('pose rules match the server', () => {
    const seqMod = require('../../potato/static/pointcloud/pc-sequence.js');
    test.each([
        ['a reflection', [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]],
        ['a scaled matrix', [[5, 0, 0, 0], [0, 5, 0, 0], [0, 0, 5, 0], [0, 0, 0, 1]]],
        ['a last row that is not 0 0 0 1', [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 2]]],
        ['a column-major list', [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1]],
        ['rotation and quaternion both', { translation: [0, 0, 0], rotation: [1, 0, 0, 0],
                                           quaternion: [0, 0, 0, 1] }],
        ['numbers as text', [['1', 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]],
    ])('%s is not a pose', (_name, value) => {
        expect(seqMod.parsePose(value)).toBeNull();
    });
});

describe('a camera that moved between frames', () => {
    test('the overlay uses this frame\'s transform', () => {
        document.body.innerHTML = `
          <div class="pointcloud-annotation-container annotation-form">
            <div data-instance-json='${JSON.stringify({ id: 's1', point_cloud: ['f0.bin', 'f1.bin'] })}'></div>
            <input type="hidden" id="input-objects" value='[]'>
            <div class="pc-cameras"></div>
            <p class="pc-status"></p><p class="pc-announce" aria-live="polite"></p>
          </div>`;
        const m = new Manager('pc-canvas-objects', 'input-objects',
                              { schema: 'objects', labels: [{ name: 'car', color: '#f00' }] });
        Object.assign(m, {
            container: document.querySelector('.pointcloud-annotation-container'),
            scene: { add() {}, remove() {} }, _render: () => {}, _loadCloud: jest.fn(),
        });
        m.frames = seq.framesOf(['f0.bin', 'f1.bin']);
        const rt0 = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0];
        const rt1 = [1, 0, 0, 0.3, 0, 1, 0, 0, 0, 0, 1, 0];
        m.cameras = [{ name: 'front', rt: rt0, frame_rts: [rt0, rt1], k: [1, 0, 0, 0, 1, 0, 0, 0, 1] }];
        const seen = [];
        window.PointCloudCalibration = window.PointCloudCalibration || {};
        const calibMod = require('../../potato/static/pointcloud/pc-calibration.js');
        const real = calibMod.projectCuboid;
        calibMod.projectCuboid = (cam, corners) => { seen.push(cam.rt[3]); return { visible: false }; };
        try {
            m.annotations = [{ type: 'cuboid_3d', label: 'car',
                               coordinates: { center: [5, 0, 0], size: [1, 1, 1], rotation: [0, 0, 0, 1] } }];
            m._buildCameraPanels(document.querySelector('.pc-cameras'));
            const img = document.querySelector('.pc-camera-image');
            Object.defineProperty(img, 'clientWidth', { value: 100 });
            Object.defineProperty(img, 'clientHeight', { value: 100 });
            const canvas = document.querySelector('.pc-camera-overlay');
            canvas.getContext = () => ({ clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {} });
            m._drawOverlay(0);
            m.frameIndex = 1;
            m._drawOverlay(0);
        } finally {
            calibMod.projectCuboid = real;
        }
        expect(seen).toEqual([0, 0.3]);

        // A list that does not match the frames is not used.
        seen.length = 0;
        m.cameras[0].frame_rts = [rt0, rt1, rt1];
        calibMod.projectCuboid = (cam) => { seen.push(cam.rt[3]); return { visible: false }; };
        try {
            m._drawOverlay(0);
        } finally {
            calibMod.projectCuboid = real;
        }
        expect(seen).toEqual([0]);
    });
});
