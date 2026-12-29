/**
 * clearedMultiselectSchemas and lock_after_answer.
 *
 * A save leaves a locked scheme's keys out, so the scheme has no key in the
 * payload. It must not then be named in cleared_schemas: the server reads
 * that as clearing a locked answer and refuses the whole save (409), which
 * left an annotator who locked a multiselect unable to save or move on.
 *
 * The function is the real one, read from annotation.js.
 */

const fs = require('fs');
const path = require('path');

const SOURCE = path.join(__dirname, '..', '..', 'potato', 'static', 'annotation.js');

function extractBlock(source, header) {
    const start = source.indexOf(header);
    if (start === -1) throw new Error(`${header} not found in annotation.js`);
    const open = source.indexOf('{', start);
    let depth = 0;
    for (let j = open; j < source.length; j++) {
        if (source[j] === '{') depth++;
        else if (source[j] === '}') {
            depth--;
            if (depth === 0) return source.slice(start, j + 1);
        }
    }
    throw new Error(`unbalanced braces reading ${header}`);
}

let cleared;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    cleared = new Function(`${extractBlock(src, 'function clearedMultiselectSchemas(')}
        return clearedMultiselectSchemas;`)();
});

beforeEach(() => {
    document.body.innerHTML = `
        <form data-annotation-type="multiselect" data-schema-name="locky"></form>
        <form data-annotation-type="multiselect" data-schema-name="topics"></form>`;
    delete window.AnswerLock;
});

test('a locked multiselect left out of the save is not named as cleared', () => {
    window.AnswerLock = { isLocked: s => s === 'locky' };
    // What saveAnnotations sends after deleting locky's keys: only the radio.
    expect(cleared({ 'mood:happy': 'happy' })).toEqual(['topics']);
});

test('an unlocked multiselect with no ticked label is still named', () => {
    window.AnswerLock = { isLocked: () => false };
    expect(cleared({ 'mood:happy': 'happy' })).toEqual(['locky', 'topics']);
});

test('without answer locking on the page every empty multiselect is named', () => {
    expect(cleared({ 'topics:sport': 'true' })).toEqual(['locky']);
});
