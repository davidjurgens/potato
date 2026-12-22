/**
 * @jest-environment jsdom
 *
 * The "Check tracks" panel: findings rendered from the page's strings, each
 * one going to its frame, and a second click while a check runs not adding a
 * second copy of the list.
 */

require('../../potato/static/pointcloud/pc-wire.js');
const Manager = require('../../potato/static/pointcloud/pc-viewer.js');

function setup() {
    document.body.innerHTML = `
        <input id="instance_id" value="drive-1">
        <div class="pointcloud-annotation-container">
          <div class="pc-frames">
            <button data-frame-action="check-tracks">Check tracks</button>
          </div>
          <div class="pc-checks" hidden>
            <p class="pc-checks-status"></p><ul class="pc-checks-list"></ul>
          </div>
        </div>`;
    const m = Object.create(Manager.prototype);
    m.container = document.querySelector('.pointcloud-annotation-container');
    m.frames = ['a.bin', 'b.bin'];
    m.config = {
        schema: 'objs',
        checkTexts: {
            running: 'Checking…', none: 'No problems found.', failed: 'Failed: {error}',
            item: 'Track {track}, frame {frame}', dim_length: 'Länge',
            size_drift: '{dimension} varies {lo}-{hi} m ({pct}%)',
        },
    };
    m._serializeAnnotations = () => '[]';
    m.goToFrame = jest.fn();
    return m;
}

const FINDING = { check: 'size_drift', track_id: 'car-1', frame: 4,
                  params: { dimension: 'length', lo: '4.00', hi: '5.00', pct: '25' } };

function deferred() {
    let resolve;
    const promise = new Promise((r) => { resolve = r; });
    return { promise, resolve };
}

function reply(findings) {
    return { ok: true, status: 200, json: () => Promise.resolve({ findings }) };
}

test('findings use the page strings and go to their frame', async () => {
    const m = setup();
    global.fetch = jest.fn(() => Promise.resolve(reply([FINDING])));
    await m.checkTracks();
    const items = document.querySelectorAll('.pc-check');
    expect(items).toHaveLength(1);
    expect(items[0].textContent).toBe('Track car-1, frame 5Länge varies 4.00-5.00 m (25%)');
    const body = JSON.parse(global.fetch.mock.calls[0][1].body);
    expect(body).toEqual({ instance_id: 'drive-1', schema: 'objs', objects: [] });
    items[0].click();
    expect(m.goToFrame).toHaveBeenCalledWith(4, 'car-1');
});

test('a second click while a check runs leaves one list', async () => {
    const m = setup();
    const first = deferred();
    const second = deferred();
    global.fetch = jest.fn()
        .mockImplementationOnce(() => first.promise)
        .mockImplementationOnce(() => second.promise);
    const button = document.querySelector('[data-frame-action="check-tracks"]');
    const a = m.checkTracks();
    expect(button.disabled).toBe(true);
    const b = m.checkTracks();
    second.resolve(reply([FINDING]));
    first.resolve(reply([FINDING]));
    await Promise.all([a, b]);
    expect(document.querySelectorAll('.pc-check')).toHaveLength(1);
    expect(button.disabled).toBe(false);
});

test('a failure says why, and nothing found says so', async () => {
    const m = setup();
    global.fetch = jest.fn(() => Promise.resolve(
        { ok: false, status: 429, json: () => Promise.resolve({ error: 'busy' }) }));
    await m.checkTracks();
    expect(document.querySelector('.pc-checks-status').textContent).toBe('Failed: busy');
    global.fetch = jest.fn(() => Promise.resolve(reply([])));
    await m.checkTracks();
    expect(document.querySelector('.pc-checks-status').textContent).toBe('No problems found.');
});
