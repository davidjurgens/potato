/**
 * Points on video frames: point tracks (tracking-ui.js, tracking_options.tools)
 * and frame/keyframe points (video-annotation.js VideoPointMarks, point_marks).
 *
 * The REAL tracking-interpolation.js, tracking-ui.js and video-annotation.js
 * run here. jsdom has no 2D canvas, so getContext returns a recorder, and
 * layout is stubbed: a 400x200 canvas over a video whose picture is
 * `videoWidth x videoHeight`, letterboxed to fit.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '..', '..', 'potato', 'static');

function load(file) {
    // eslint-disable-next-line no-new-func
    new Function(fs.readFileSync(path.join(STATIC, file), 'utf8'))();
}

/** A 2D context that records what was drawn. */
function recorder() {
    const calls = [];
    const ctx = { calls, globalAlpha: 1 };
    ['clearRect', 'save', 'restore', 'beginPath', 'closePath', 'stroke', 'fill', 'moveTo',
     'lineTo', 'strokeRect', 'fillRect', 'fillText', 'setLineDash'].forEach((name) => {
        ctx[name] = (...args) => calls.push({ name, args, alpha: ctx.globalAlpha });
    });
    ctx.arc = (...args) => calls.push({ name: 'arc', args, alpha: ctx.globalAlpha });
    ctx.measureText = () => ({ width: 20 });
    return ctx;
}

let ctx;
beforeAll(() => {
    HTMLCanvasElement.prototype.getContext = function () {
        if (!this._recorder) this._recorder = recorder();
        return this._recorder;
    };
    load('tracking-interpolation.js');
    load('tracking-ui.js');
});

const RECT = { left: 0, top: 0, width: 400, height: 200, right: 400, bottom: 200 };

function stage(videoWidth = 400, videoHeight = 200) {
    document.body.innerHTML = `
        <div class="video-annotation-container">
          <video></video><canvas class="tracking-overlay"></canvas>
          <span class="tracking-propagate-status"></span>
          <div class="tracking-panel"><div class="tracking-track-list"></div></div>
        </div>`;
    const canvas = document.querySelector('canvas');
    canvas.width = 400;
    canvas.height = 200;
    canvas.getBoundingClientRect = () => RECT;
    const video = document.querySelector('video');
    Object.defineProperty(video, 'videoWidth', { value: videoWidth });
    Object.defineProperty(video, 'videoHeight', { value: videoHeight });
    video.getBoundingClientRect = () => RECT;
    ctx = canvas.getContext('2d');
    return { canvas, video };
}

function mouse(canvas, type, x, y) {
    canvas.dispatchEvent(new MouseEvent(type, { clientX: x, clientY: y, bubbles: true }));
}

/** Arcs drawn at radius 6: the point markers, as [x, y, alpha]. */
function pointsDrawn() {
    return ctx.calls.filter(c => c.name === 'arc' && c.args[2] === 6)
        .map(c => [Math.round(c.args[0]), Math.round(c.args[1]), c.alpha]);
}

describe('interpolating a point track', () => {
    const E = () => window.TrackingInterpolationEngine;
    const track = (interpolation) => ({
        interpolation,
        keyframes: {
            0: { frame: 0, type: 'point', xNorm: 0.1, yNorm: 0.2 },
            10: { frame: 10, type: 'point', xNorm: 0.5, yNorm: 0.6 },
        },
    });

    test('moves in a straight line in picture fractions', () => {
        const at = E().interpolateShape(track('linear'), 5);
        expect(at.type).toBe('point');
        expect(at.xNorm).toBeCloseTo(0.3);
        expect(at.yNorm).toBeCloseTo(0.4);
        expect(at.interpolated).toBe(true);
    });

    test('cubic is linear for points; constant holds', () => {
        expect(E().interpolateShape(track('cubic'), 5).xNorm).toBeCloseTo(0.3);
        const held = E().interpolateShape(track('constant'), 9);
        expect([held.xNorm, held.yNorm]).toEqual([0.1, 0.2]);
    });

    test('a keyframe is itself, not interpolated, and outside the span is nothing', () => {
        const kf = E().interpolateShape(track('linear'), 10);
        expect([kf.xNorm, kf.interpolated]).toEqual([0.5, false]);
        expect(E().interpolateShape(track('linear'), 11)).toBeNull();
    });

    test('a point keyframe with no type is still a point, never a box', () => {
        expect(E()._kindOf({ xNorm: 0.2, yNorm: 0.3 })).toBe('point');
        expect(E()._kindOf({ bbox: { x: 0, y: 0, width: 1, height: 1 } })).toBe('bbox');
        expect(E().getTrackKind(track('linear'))).toBe('point');
    });
});

describe('the Point tool on a track', () => {
    function tracker(tools = ['bbox', 'point'], size = [400, 200]) {
        const { canvas, video } = stage(size[0], size[1]);
        const saves = [];
        let frame = 0;
        const m = new window.TrackingUIManager({
            canvas, video,
            annotationManager: { getCurrentFrame: () => frame },
            onChange: (t) => saves.push(JSON.parse(JSON.stringify(t))),
            config: { tools, videoFps: 30 },
        });
        m.saves = saves;
        m.at = (f) => { frame = f; };
        return { m, canvas };
    }

    test('a click places a point keyframe in picture fractions', () => {
        const { m, canvas } = tracker();
        m.createTrack('eye', '#f00');
        expect(m.setTool('point')).toBe(true);
        mouse(canvas, 'mousedown', 100, 50);
        mouse(canvas, 'mouseup', 100, 50);
        const kf = m.tracks[m.activeTrackId].keyframes[0];
        expect(kf.type).toBe('point');
        expect(kf.xNorm).toBeCloseTo(0.25);
        expect(kf.yNorm).toBeCloseTo(0.25);
        expect(kf.bbox).toBeUndefined();
        expect(m.saves.length).toBeGreaterThan(1);
    });

    test('fractions are of the picture, not the letterboxed canvas', () => {
        // A square picture in a 400x200 canvas: bars 100 px wide either side.
        const { m, canvas } = tracker(['point'], [200, 200]);
        m.createTrack('eye', '#f00');
        mouse(canvas, 'mousedown', 150, 100);
        const kf = m.tracks[m.activeTrackId].keyframes[0];
        expect(kf.xNorm).toBeCloseTo(0.25);
        expect(kf.yNorm).toBeCloseTo(0.5);
        // A click on the bar is not on the picture: nothing is added.
        m.at(3);
        mouse(canvas, 'mousedown', 40, 100);
        expect(Object.keys(m.tracks[m.activeTrackId].keyframes)).toEqual(['0']);
        expect(document.querySelector('.tracking-propagate-status').textContent)
            .toMatch(/picture itself/);
    });

    test('the point is drawn where it was placed, filled on its keyframe', () => {
        const { m, canvas } = tracker(['point']);
        m.createTrack('eye', '#f00');
        mouse(canvas, 'mousedown', 100, 50);
        ctx.calls.length = 0;
        m.renderOverlay();
        expect(pointsDrawn()).toEqual([[100, 50, 1]]);
        expect(ctx.calls.some(c => c.name === 'fill')).toBe(true);
    });

    test('a click on a point selects it, a drag moves it, Delete removes it', () => {
        const { m, canvas } = tracker(['point']);
        m.createTrack('eye', '#f00');
        mouse(canvas, 'mousedown', 100, 50);
        mouse(canvas, 'mouseup', 100, 50);
        m.selectedKeyframe = null;
        const id = m.activeTrackId;

        mouse(canvas, 'mousedown', 106, 54);          // within the hit radius
        expect(m.selectedKeyframe).toEqual({ trackId: id, frame: 0 });
        mouse(canvas, 'mousemove', 200, 100);
        mouse(canvas, 'mouseup', 200, 100);
        const kf = m.tracks[id].keyframes[0];
        expect([kf.xNorm, kf.yNorm]).toEqual([0.5, 0.5]);
        expect(Object.keys(m.tracks[id].keyframes)).toEqual(['0']);   // moved, not added
        expect(m.saves[m.saves.length - 1][id].keyframes[0].xNorm).toBe(0.5);

        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete' }));
        expect(m.tracks[id].keyframes[0]).toBeUndefined();
    });

    test('a click well away from the point adds a keyframe instead', () => {
        const { m, canvas } = tracker(['point']);
        m.createTrack('eye', '#f00');
        mouse(canvas, 'mousedown', 100, 50);
        m.at(4);
        mouse(canvas, 'mousedown', 130, 50);   // 30 px away on another frame
        expect(Object.keys(m.tracks[m.activeTrackId].keyframes).sort()).toEqual(['0', '4']);
    });

    test('a box track refuses points and a point track refuses boxes', () => {
        const { m, canvas } = tracker();
        m.createTrack('car', '#0f0');
        m.addKeyframe({ x: 10, y: 10, width: 50, height: 50 });
        m.setTool('point');
        m.at(2);
        mouse(canvas, 'mousedown', 300, 150);
        expect(Object.keys(m.tracks[m.activeTrackId].keyframes)).toEqual(['0']);

        m.createTrack('eye', '#f00');
        mouse(canvas, 'mousedown', 300, 150);
        m.setTool('bbox');
        m.at(5);
        mouse(canvas, 'mousedown', 20, 20);
        mouse(canvas, 'mousemove', 80, 80);
        mouse(canvas, 'mouseup', 80, 80);
        expect(Object.keys(m.tracks[m.activeTrackId].keyframes)).toEqual(['2']);
    });

    test('a tool the scheme did not allow cannot be picked', () => {
        const { m } = tracker(['bbox']);
        expect(m.setTool('point')).toBe(false);
        expect(m.tool).toBe('bbox');
    });

    test('a box hit-test on a frame holding a point does not throw', () => {
        const { m, canvas } = tracker();
        m.createTrack('eye', '#f00');
        m.setTool('point');
        mouse(canvas, 'mousedown', 100, 50);
        m.setTool('bbox');
        expect(() => m._findBboxAtPoint(10, 10)).not.toThrow();
        expect(() => mouse(canvas, 'mousemove', 300, 150)).not.toThrow();
    });
});

describe('frame and keyframe points (point_marks)', () => {
    let VideoAnnotationManager;
    let VideoPointMarks;

    beforeAll(() => {
        jest.isolateModules(() => {
            VideoAnnotationManager = require('../../potato/static/video-annotation.js');
        });
        VideoPointMarks = VideoAnnotationManager.VideoPointMarks;
    });

    function manager(mode = 'frame', extra = {}) {
        const { canvas, video } = stage();
        document.body.insertAdjacentHTML('beforeend',
            '<form class="annotation-form"><input id="input-v" value=""></form>'
            + '<div id="list-v"></div>');
        canvas.id = 'canvas-v';
        video.id = 'video-v';
        let frame = 0;
        const m = new VideoAnnotationManager({
            container: document.querySelector('.video-annotation-container'),
            videoId: 'video-v', inputId: 'input-v', annotationListId: 'list-v',
            trackingCanvasId: 'canvas-v',
            config: Object.assign({ schemaName: 'v', mode, videoFps: 30, pointMarks: true,
                                    pointFadeFrames: 3,
                                    labels: [{ name: 'blur', color: '#123456' }] }, extra),
        });
        m.getCurrentFrame = () => frame;
        m.at = (f) => { frame = f; };
        m.setActiveLabel('blur', '#123456');
        m._showToast = (msg) => { m.lastToast = msg; };
        return { m, canvas };
    }

    const saved = (m) => JSON.parse(document.getElementById('input-v').value);

    test('a click on the picture marks a point on this frame', () => {
        const { m, canvas } = manager('frame');
        m.at(12);
        mouse(canvas, 'mousedown', 100, 50);
        const entries = Object.values(saved(m).frame_annotations);
        expect(entries).toHaveLength(1);
        expect(entries[0]).toMatchObject({ frame: 12, label: 'blur' });
        expect(entries[0].x).toBeCloseTo(0.25);
        expect(entries[0].y).toBeCloseTo(0.25);
    });

    test('several points on one frame are kept, keyed by their own ids', () => {
        const { m, canvas } = manager('frame');
        m.at(12);
        mouse(canvas, 'mousedown', 100, 50);
        mouse(canvas, 'mousedown', 300, 150);
        const stored = saved(m).frame_annotations;
        expect(Object.keys(stored)).toHaveLength(2);
        Object.entries(stored).forEach(([key, entry]) => expect(key).toBe(entry.id));
    });

    test('C with point_marks makes nothing by itself and says to click', () => {
        const { m } = manager('frame');
        m.classifyCurrentFrame('blur', '#123456');
        expect(Object.keys(m.frameAnnotations)).toHaveLength(0);
        expect(m.lastToast).toMatch(/Click the video/);
    });

    test('keyframe mode puts the point on the keyframe', () => {
        const { m, canvas } = manager('keyframe');
        m.at(7);
        mouse(canvas, 'mousedown', 200, 100);
        expect(saved(m).keyframes).toHaveLength(1);
        expect(saved(m).keyframes[0]).toMatchObject({ frame: 7, x: 0.5, y: 0.5, label: 'blur' });
    });

    test('combined mode: a click does nothing until K arms it, then makes one', () => {
        const { m, canvas } = manager('combined');
        const reached = jest.fn();
        canvas.addEventListener('mousedown', reached);   // stands in for the tracker
        mouse(canvas, 'mousedown', 100, 50);
        expect(m.keyframes).toHaveLength(0);
        expect(reached).toHaveBeenCalledTimes(1);

        m.markKeyframe('blur');
        expect(m.pointMarks.armed).toBe('keyframe');
        mouse(canvas, 'mousedown', 100, 50);
        expect(m.keyframes).toHaveLength(1);
        expect(reached).toHaveBeenCalledTimes(1);          // the tracker never saw it
        expect(m.pointMarks.armed).toBe(null);
    });

    test('a click on a point selects it; Delete removes that one only', () => {
        const { m, canvas } = manager('frame');
        m.at(5);
        mouse(canvas, 'mousedown', 100, 50);
        mouse(canvas, 'mousedown', 300, 150);
        const [first, second] = Object.values(m.frameAnnotations)
            .sort((a, b) => a.x - b.x).map(e => e.id);

        mouse(canvas, 'mousedown', 104, 47);
        expect(m.activeAnnotationId).toBe(first);
        expect(Object.keys(m.frameAnnotations)).toHaveLength(2);  // selected, not added
        document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete', bubbles: true }));
        expect(Object.keys(saved(m).frame_annotations)).toEqual([second]);
    });

    test('points fade over the next frames and are gone past point_fade_frames', () => {
        expect(VideoPointMarks.alphaFor(0, 3)).toBe(1);
        expect(VideoPointMarks.alphaFor(1, 3)).toBeGreaterThan(VideoPointMarks.alphaFor(2, 3));
        expect(VideoPointMarks.alphaFor(-3, 3)).toBeGreaterThan(0);
        expect(VideoPointMarks.alphaFor(4, 3)).toBe(0);

        const { m, canvas } = manager('frame');
        m.at(10);
        mouse(canvas, 'mousedown', 100, 50);
        m.at(12);
        ctx.calls.length = 0;
        m.pointMarks.render();
        const [[x, y, alpha]] = pointsDrawn();
        expect([x, y]).toEqual([100, 50]);
        expect(alpha).toBeGreaterThan(0);
        expect(alpha).toBeLessThan(1);
        m.at(14);
        ctx.calls.length = 0;
        m.pointMarks.render();
        expect(pointsDrawn()).toEqual([]);
    });

    test('a faded point from another frame can still be picked', () => {
        const { m, canvas } = manager('frame');
        m.at(10);
        mouse(canvas, 'mousedown', 100, 50);
        m.at(11);
        mouse(canvas, 'mousedown', 102, 52);
        expect(Object.keys(m.frameAnnotations)).toHaveLength(1);
        expect(m.activeAnnotationId).toBe(Object.keys(m.frameAnnotations)[0]);
    });

    test('a stored answer with points comes back, and old frame labels still load', () => {
        const { m } = manager('frame');
        m._restoreFrom({
            frame_annotations: {
                frame_3_ab_1: { id: 'frame_3_ab_1', frame: 3, time: 0.1, label: 'blur',
                                color: '#123456', x: 0.1, y: 0.2 },
                frame_3_ab_2: { id: 'frame_3_ab_2', frame: 3, time: 0.1, label: 'blur',
                                color: '#123456', x: 0.7, y: 0.8 },
                9: { id: 'frame_9', frame: 9, time: 0.3, label: 'blur', color: '#123456' },
            },
            keyframes: [],
        });
        expect(m.pointMarks.marks()).toHaveLength(2);
        m._updateAnnotationList();
        expect(document.querySelectorAll('#list-v .annotation-item')).toHaveLength(3);
        m.activeAnnotationId = 'frame_9';
        m.deleteSelectedAnnotation();
        expect(Object.keys(m.frameAnnotations).sort()).toEqual(['frame_3_ab_1', 'frame_3_ab_2']);
    });

    test('a label from a stored answer is shown as text, not markup', () => {
        // A teammate's answer (live sessions) or a prediction file reaches
        // this list; its labels are data.
        const { m } = manager('keyframe');
        m._restoreFrom({ keyframes: [{ id: 'keyframe_x_1', frame: 1, time: 0, x: 0.5, y: 0.5,
                                       label: '<img src=x onerror="window.__owned=1">' }] });
        m._updateAnnotationList();
        expect(document.querySelector('#list-v img')).toBeNull();
        expect(document.querySelector('#list-v .annotation-label').textContent)
            .toContain('<img');
    });
});
