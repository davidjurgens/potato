/**
 * rotated_bbox through the real serializer and restore path, and the plain
 * box's rotation lock.
 *
 * Same harness shape as shape-ids.test.js; the Rect stub implements just
 * the fabric surface these paths read (centre, controls).
 */

const fs = require('fs');
const path = require('path');

function Rect(o) {
    Object.assign(this, { scaleX: 1, scaleY: 1, angle: 0, originX: 'left', originY: 'top' }, o);
    this.controls = {};
}
Rect.prototype.getCenterPoint = function () {
    const w = this.width * this.scaleX;
    const h = this.height * this.scaleY;
    return this.originX === 'center'
        ? { x: this.left, y: this.top }
        : { x: this.left + w / 2, y: this.top + h / 2 };
};
Rect.prototype.setControlsVisibility = function (v) { Object.assign(this.controls, v); };
Rect.prototype.setCoords = function () {};

global.fabric = {
    Point: function (x, y) { this.x = x; this.y = y; },
    Rect,
    util: { transformPoint: (p) => p },
};

require('../../potato/static/mask-buffer.js');
const SRC = path.join(__dirname, '..', '..', 'potato', 'static', 'image-annotation.js');
eval(fs.readFileSync(SRC, 'utf8'));

const IMG_W = 640;
const IMG_H = 480;

function makeManager() {
    const objects = [];
    const m = Object.create(ImageAnnotationManager.prototype);
    m.image = { width: IMG_W, height: IMG_H, scaleX: 1, scaleY: 1, left: 0, top: 0 };
    m.config = { schemaName: 'regions', tools: ['bbox', 'rotated_bbox'] };
    m.canvas = {
        objects,
        getObjects: () => objects,
        add: (o) => objects.push(o),
        remove: (o) => { const i = objects.indexOf(o); if (i >= 0) objects.splice(i, 1); },
        renderAll: () => {}, requestRenderAll: () => {}, on: () => {},
        getActiveObject: () => objects[0],
    };
    m.masks = {};
    m.maskImgWidth = IMG_W;
    m.maskImgHeight = IMG_H;
    m.currentLabel = 'ship';
    m.currentColor = '#0f0';
    m._saveState = () => {};
    m._updateAnnotationData = () => {};
    m._telemetry = () => {};
    m._announce = () => {};
    return m;
}

const stored = (angle = 30) => [{
    id: 'r1', type: 'rotated_bbox', label: 'ship', color: '#0f0',
    coordinates: { cx: 0.5, cy: 0.5, width: 0.25, height: 0.125, angle, aspect: IMG_W / IMG_H },
}];

describe('rotated_bbox', () => {
    test('restores and serializes to the same box', () => {
        const m = makeManager();
        m._deserializeAnnotations(JSON.stringify(stored(30)));
        const [out] = JSON.parse(m._serializeAnnotations());
        expect(out.type).toBe('rotated_bbox');
        for (const [key, value] of Object.entries(stored(30)[0].coordinates)) {
            expect(out.coordinates[key]).toBeCloseTo(value, 6);
        }
    });

    test('the angle is saved in [0, 360)', () => {
        const m = makeManager();
        m._deserializeAnnotations(JSON.stringify(stored(30)));
        m.canvas.objects[0].angle = -45;
        const [out] = JSON.parse(m._serializeAnnotations());
        expect(out.coordinates.angle).toBeCloseTo(315, 6);
    });

    test('rotateSelected turns the selected box and wraps', () => {
        const m = makeManager();
        m._deserializeAnnotations(JSON.stringify(stored(350)));
        m.canvas.objects[0].rotate = function (a) { this.angle = a; };
        expect(m.rotateSelected(15)).toBe(true);
        expect(m.canvas.objects[0].angle).toBeCloseTo(5, 6);
    });

    test('rotateSelected ignores a plain box', () => {
        const m = makeManager();
        m._deserializeAnnotations(JSON.stringify([{
            type: 'bbox', label: 'ship', color: '#0f0',
            coordinates: { x: 0.1, y: 0.1, width: 0.2, height: 0.2 } }]));
        expect(m.rotateSelected(15)).toBe(false);
    });

    test('a restored plain box cannot be rotated', () => {
        const m = makeManager();
        m._deserializeAnnotations(JSON.stringify([{
            type: 'bbox', label: 'ship', color: '#0f0',
            coordinates: { x: 0.1, y: 0.1, width: 0.2, height: 0.2 } }]));
        const box = m.canvas.objects[0];
        expect(box.lockRotation).toBe(true);
        expect(box.controls.mtr).toBe(false);
    });

    test('a restored rotated box keeps its rotation handle', () => {
        const m = makeManager();
        m._deserializeAnnotations(JSON.stringify(stored(30)));
        const box = m.canvas.objects[0];
        expect(box.lockRotation).not.toBe(true);
        expect(box.controls.mtr).not.toBe(false);
    });
});
