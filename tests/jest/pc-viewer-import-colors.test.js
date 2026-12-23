/**
 * Imported boxes take their label's colour.
 *
 * Every dataset importer (nuScenes, Argoverse 2, Waymo) writes `color: ''`,
 * and the viewer drew a box with no colour in the fallback red, so a teal
 * "vehicle" track showed red beside a red "pedestrian" one.
 */

require('../../potato/static/pointcloud/pc-wire.js');
const Manager = require('../../potato/static/pointcloud/pc-viewer.js');

function makeManager(stored) {
    const m = Object.create(Manager.prototype);
    m.config = { schema: 'objects',
                 labels: [{ name: 'pedestrian', color: '#FF6B6B' },
                          { name: 'vehicle', color: '#4ECDC4' }] };
    m.inputId = 'input-objects';
    m.annotations = [];
    m.meshes = [];
    m.origin = null;
    m._rebuildMeshes = jest.fn();
    m._buildFrameView = jest.fn();
    document.body.innerHTML = `<input id="input-objects">`;
    document.getElementById('input-objects').value = JSON.stringify(stored);
    return m;
}

function box(label, color, frame) {
    return { type: 'cuboid_3d', label, color, track_id: label, frame,
             coordinates: { center: [0, 0, 0], size: [4, 2, 1.5], rotation: [0, 0, 0, 1] } };
}

test('a sequence restored from imported boxes colours them by label', () => {
    const m = makeManager([box('vehicle', '', 0), box('pedestrian', '', 0)]);
    m.frames = [{}];
    m._restoreFromInput();
    expect(m.sequenceStore.map((o) => o.color)).toEqual(['#4ECDC4', '#FF6B6B']);
});

test('a single cloud restored the same way', () => {
    const m = makeManager([box('vehicle', '', undefined)]);
    m._restoreFromInput();
    expect(m.annotations[0].color).toBe('#4ECDC4');
});

test('a colour the object already has is kept', () => {
    const m = makeManager([box('vehicle', '#123456', 0)]);
    m.frames = [{}];
    m._restoreFromInput();
    expect(m.sequenceStore[0].color).toBe('#123456');
});

test('a label the scheme does not list keeps no colour', () => {
    const m = makeManager([box('tram', '', 0)]);
    m.frames = [{}];
    m._restoreFromInput();
    expect(m.sequenceStore[0].color).toBe('');
});
