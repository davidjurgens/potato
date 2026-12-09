/**
 * Span boundary snapping (span_snapping): span-snap.js wraps the span
 * manager's save, applies the server's snapped edges, offers Undo, and skips
 * snapping when Alt is held.
 */

global.CSS = global.CSS || {escape: (s) => String(s)};

function setup(snapResult) {
    jest.resetModules();
    document.body.innerHTML = `
        <div id="text-content" data-original-text="Dr. Ada Lovelace wrote notes"></div>
        <form data-schema-name="ents"><fieldset></fieldset></form>`;
    const saved = [];
    const deleted = [];
    window.spanManager = {
        currentSchema: 'ents', currentInstanceId: 'i1',
        saveSpan: jest.fn(async (span) => { saved.push({...span}); }),
        deleteSpan: jest.fn(async (id) => { deleted.push(id); }),
    };
    const posts = [];
    global.fetch = jest.fn((url, opts) => {
        posts.push({url, body: opts && opts.body ? JSON.parse(opts.body) : null});
        return Promise.resolve({ok: true, json: () => Promise.resolve(snapResult)});
    });
    window.POTATO_SPAN_SNAP = {schemes: ['ents']};
    require('../../potato/static/span-snap.js');
    return {saved, deleted, posts};
}

const drawn = () => ({id: 'ents_PER_5_12', schema: 'ents', label: 'PER', start: 5, end: 12, text: 'da Love'});

test('a snapped span is saved with the new edges and id, and Undo restores the drawn one', async () => {
    const {saved, deleted, posts} = setup({start: 4, end: 16, snapped: true});
    await window.spanManager.saveSpan(drawn());
    expect(saved[0]).toMatchObject({id: 'ents_PER_4_16', start: 4, end: 16, text: 'Ada Lovelace'});
    const undo = document.querySelector('.span-snap-note button');
    expect(undo.textContent).toBe('Undo');
    undo.click();
    await new Promise(r => setTimeout(r, 0));
    expect(deleted).toEqual(['ents_PER_4_16']);
    expect(saved[1]).toMatchObject({id: 'ents_PER_5_12', start: 5, end: 12});
    expect(posts.map(p => p.url)).toContain('/api/span_snap/undo');
});

test('holding Alt skips snapping', async () => {
    const {saved, posts} = setup({start: 4, end: 16, snapped: true});
    document.dispatchEvent(new MouseEvent('mouseup', {altKey: true}));
    await window.spanManager.saveSpan(drawn());
    expect(posts).toEqual([]);
    expect(saved[0]).toMatchObject({start: 5, end: 12});
});

test('no note when the server does not snap', async () => {
    const {saved} = setup({start: 5, end: 12, snapped: false});
    await window.spanManager.saveSpan(drawn());
    expect(saved[0]).toMatchObject({start: 5, end: 12});
    expect(document.querySelector('.span-snap-note')).toBeNull();
});
