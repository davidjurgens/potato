/**
 * Region label suggestions (region_labels): region-label.js names the shape
 * just drawn by id, asks again after the save when the server says the shape
 * is not saved yet, and offers the server's label with Use/Dismiss. The
 * canvas serializes to the JSON string it saves; the first version took the
 * string's last character for the shape (found in Chrome, 2026-12-09).
 */

global.CSS = global.CSS || {escape: (s) => String(s)};

test('the saved shape is named by id, asked again after a save, and Use relabels it', async () => {
    document.body.innerHTML = '<div class="image-annotation-container" data-schema="objects"></div>';
    const listeners = [];
    const shapes = [{id: 's1', type: 'bbox', label: 'car', coordinates: {x: 0.1, y: 0.1, width: 0.2, height: 0.2}}];
    const manager = {
        getAnnotationCount: () => 0,
        addAnnotationChangeListener: (fn) => listeners.push(fn),
        _serializeAnnotations: () => JSON.stringify(shapes),
        relabelAnnotation: jest.fn(),
    };
    document.querySelector('.image-annotation-container').annotationManager = manager;
    const sent = [];
    // The first answer says the shape is not saved yet; the page asks again
    // after the next save.
    const answers = [{pending: true}, {label: 'person', p: 0.94}];
    global.fetch = jest.fn((url, opts) => {
        sent.push(JSON.parse(opts.body));
        const answer = answers.shift();
        return Promise.resolve({ok: true, json: () => Promise.resolve(answer)});
    });
    window.POTATO_REGION_LABELS = {schemes: ['objects']};
    require('../../potato/static/region-label.js');
    window.potatoRegionLabels.scan();
    listeners[0](1);
    await new Promise(r => setTimeout(r, 0));
    expect(sent[0]).toMatchObject({schema: 'objects', object_id: 's1'});
    expect(document.querySelector('.region-label-chip')).toBeNull();
    document.dispatchEvent(new Event('potato:annotations-saved'));
    await new Promise(r => setTimeout(r, 0));
    expect(sent).toHaveLength(2);
    const use = [...document.querySelectorAll('.region-label-chip button')].find(b => b.textContent.startsWith('Use'));
    use.click();
    expect(manager.relabelAnnotation).toHaveBeenCalledWith(0, 'person');
    expect(document.querySelector('.region-label-chip')).toBeNull();
});
