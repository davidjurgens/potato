/**
 * A blob schema's answer is sent once, from its hidden input.
 *
 * saveAnnotations() and flushPendingSave() first copy currentAnnotations as
 * "schema:label" keys, which for a blob schema includes "schema:_data": the
 * value the page arrived with. collectAnnotationDataInputs() then adds the
 * live "schema:::_data". The server reads both as the same label and keeps
 * the last, and an empty live input added nothing, so the stale copy was
 * saved (seen as web_replay's old "unreadable" marker coming back).
 */

const fs = require('fs');
const path = require('path');

const SOURCE = path.join(__dirname, '..', '..', 'potato', 'static', 'annotation.js');

function extract(source, name) {
    const start = source.indexOf(`function ${name}(`);
    const open = source.indexOf('{', start);
    let depth = 0;
    for (let j = open; j < source.length; j++) {
        if (source[j] === '{') depth++;
        else if (source[j] === '}' && --depth === 0) return source.slice(start, j + 1);
    }
    throw new Error(`could not read ${name}()`);
}

const collect = new Function(`${extract(fs.readFileSync(SOURCE, 'utf8'), 'collectAnnotationDataInputs')}
    return collectAnnotationDataInputs;`)();

function hidden(name, value) {
    const el = document.createElement('input');
    el.type = 'hidden';
    el.className = 'annotation-data-input';
    el.name = name;
    el.value = value;
    document.body.appendChild(el);
}

afterEach(() => { document.body.innerHTML = ''; });

test('the live value replaces the stale echo', () => {
    hidden('moments', '{"segments":[1]}');
    const sent = collect({'moments:_data': '{"unreadable":"no_recording"}', 'other:label': 'x'});
    expect(sent).toEqual({'moments:::_data': '{"segments":[1]}', 'other:label': 'x'});
});

test('an empty live input sends nothing for the schema, not the stale copy', () => {
    hidden('moments', '');
    const sent = collect({'moments:_data': '{"unreadable":"no_recording"}'});
    expect(sent).toEqual({});
});

test('schemas without a hidden input keep their keys', () => {
    const sent = collect({'q1:_data': 'kept', 'q2:a': '1'});
    expect(sent).toEqual({'q1:_data': 'kept', 'q2:a': '1'});
});
