/**
 * Rotated boxes on video tracks (tracking_options.tools: rotated_bbox).
 *
 * The engine interpolates the angle the short way round; the manager hit
 * tests, resizes and turns a box in its own unturned frame, so the edge
 * opposite a dragged handle stays where it was on screen.
 */

const fs = require('fs');
const path = require('path');

function load(file, name) {
    const source = fs.readFileSync(path.join(__dirname, '../../potato/static', file), 'utf8');
    const module_ = { exports: {} };
    const win = {};
    // eslint-disable-next-line no-new-func
    (new Function('module', 'exports', 'window', source))(module_, module_.exports, win);
    return module_.exports[name] || win[name];
}

const Engine = load('tracking-interpolation.js', 'TrackingInterpolationEngine');
const TrackingUIManager = load('tracking-ui.js', 'TrackingUIManager');

function track(a, b, interpolation) {
    return {
        interpolation: interpolation || 'linear',
        keyframes: {
            0: { frame: 0, type: 'rotated_bbox', bbox: { x: 0, y: 0, width: 40, height: 20, angle: a } },
            10: { frame: 10, type: 'rotated_bbox', bbox: { x: 100, y: 0, width: 40, height: 20, angle: b } },
        },
    };
}

describe('angle interpolation', () => {
    test('turns the short way round through 0', () => {
        const shape = Engine.interpolateShape(track(350, 10), 5);
        expect(shape.type).toBe('rotated_bbox');
        expect(shape.bbox.angle).toBeCloseTo(0, 6);
        expect(shape.bbox.x).toBeCloseTo(50, 6);
    });

    test('a quarter of the way from 10 to 350 is 5', () => {
        expect(Engine.interpolateShape(track(10, 350), 2.5 * 1).bbox.angle).toBeCloseTo(5, 6);
    });

    test('cubic interpolation also unwraps', () => {
        const shape = Engine.interpolateShape(track(350, 10, 'cubic'), 5);
        expect(shape.bbox.angle).toBeCloseTo(0, 6);
    });

    test('a copied keyframe keeps its kind and angle', () => {
        const shape = Engine.interpolateShape(track(30, 30), 10);
        expect(shape.type).toBe('rotated_bbox');
        expect(shape.bbox.angle).toBe(30);
        expect(Engine.getTrackKind(track(0, 0))).toBe('rotated_bbox');
    });

    test('upright boxes are unchanged', () => {
        const t = { keyframes: {
            0: { frame: 0, bbox: { x: 0, y: 0, width: 10, height: 10 } },
            4: { frame: 4, bbox: { x: 8, y: 0, width: 10, height: 10 } } } };
        const shape = Engine.interpolateShape(t, 2);
        expect(shape.type).toBe('bbox');
        expect(shape.bbox.angle).toBeUndefined();
    });
});

function manager(bbox) {
    const m = Object.create(TrackingUIManager.prototype);
    Object.assign(m, {
        tracks: { t: { keyframes: { 0: { frame: 0, type: 'rotated_bbox', bbox: bbox } } } },
        activeTrackId: 't',
        selectedKeyframe: { trackId: 't', frame: 0 },
        renderOverlay: () => {},
        _changed: () => {},
    });
    return m;
}

describe('working in the box frame', () => {
    // A 100 x 20 box centred at (100, 100), turned 90 degrees: on screen it
    // is 20 wide and 100 tall.
    const turned = () => ({ x: 50, y: 90, width: 100, height: 20, angle: 90 });

    test('hit tests follow the turn', () => {
        const m = manager(turned());
        expect(m._hitTestBbox(100, 140, turned())).toBe(true);   // inside, tall way
        expect(m._hitTestBbox(140, 100, turned())).toBe(false);  // outside, wide way
    });

    test('the turn handle sits beyond the turned top edge', () => {
        const m = manager(turned());
        // Top edge's centre turns to (110, 100); 22 px further out is (132, 100).
        expect(m._hitTestHandle(132, 100, turned())).toBe('rotate');
        expect(m._hitTestHandle(110, 100, turned())).toBe('n');
    });

    test('dragging the turn handle sets the angle; shift snaps to 15', () => {
        const m = manager({ x: 50, y: 90, width: 100, height: 20, angle: 0 });
        m.originalBbox = { x: 50, y: 90, width: 100, height: 20, angle: 0 };
        m._handleRotate(150, 100, false);            // pointing right: 90
        expect(m.tracks.t.keyframes[0].bbox.angle).toBeCloseTo(90, 6);
        m._handleRotate(100 + 50, 100 + 40, true);   // ~128.7 snaps to 135
        expect(m.tracks.t.keyframes[0].bbox.angle).toBe(135);
    });

    test('resizing a turned box keeps the opposite edge in place', () => {
        const m = manager(turned());
        m.originalBbox = turned();
        m.resizeHandle = 'e';
        // In the box frame the east edge is at x=150; on screen, turned 90,
        // it is the bottom edge at y=150. Drag it 30 px further out.
        m._handleResize(100, 180);
        const b = m.tracks.t.keyframes[0].bbox;
        expect(b.width).toBeCloseTo(130, 6);
        // The west edge (screen top, y=50) has not moved: the centre is now
        // 65 below it.
        expect(b.y + b.height / 2).toBeCloseTo(115, 6);
        expect(b.x + b.width / 2).toBeCloseTo(100, 6);
    });

    test('the keyboard turns only a rotated box', () => {
        const m = manager({ x: 0, y: 0, width: 10, height: 10, angle: 358 });
        expect(m.rotateSelected(5)).toBe(true);
        expect(m.tracks.t.keyframes[0].bbox.angle).toBe(3);
        const upright = manager({ x: 0, y: 0, width: 10, height: 10 });
        expect(upright.rotateSelected(5)).toBe(false);
    });
});
