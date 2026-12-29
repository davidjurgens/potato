/**
 * "None of these apply" on a multiselect (nothing_option).
 *
 * The box and the labels answer each other: ticking the box clears the ticked
 * labels and the free text, and ticking a label or typing free text unticks
 * the box. On a marking type the box leaves the marks alone.
 *
 * The functions are the real ones, read from annotation.js.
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

let api;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    const body = ['clearMultiselectForNothing', 'untickNothingForAnswer', 'onNothingHereChange']
        .map(n => extractBlock(src, `function ${n}(`)).join('\n');
    api = new Function('validateRequiredFields', 'saveAnnotations', 'handleInputChange', `
        const currentInstance = { id: 'i1' };
        ${body}
        return { clearMultiselectForNothing, untickNothingForAnswer, onNothingHereChange };
    `)(() => true, () => {}, (input) => changed.push([input.id, input.checked, input.value]));
});

// What handleInputChange saw: it drops the label from currentAnnotations,
// re-runs display_logic and records the deselection, as an untick by hand does.
let changed = [];
beforeEach(() => { changed = []; });

function multiselect() {
    document.body.innerHTML = `
        <form class="annotation-form multiselect shadcn-multiselect-container" id="topics">
            <input type="checkbox" class="topics shadcn-multiselect-checkbox annotation-input"
                   id="sport" value="sport">
            <input type="checkbox" class="topics shadcn-multiselect-checkbox annotation-input"
                   id="politics" value="politics">
            <input type="text" class="topics shadcn-multiselect-free-input annotation-input"
                   id="other">
            <div class="nothing-option" data-nothing-schema="topics">
                <input type="checkbox" class="nothing-here-checkbox"
                       id="topics__nothing_here" data-schema="topics"></div>
        </form>`;
}

const $ = id => document.getElementById(id);

test('ticking the box clears the labels and the free text', () => {
    multiselect();
    $('sport').checked = true;
    $('other').value = 'weather';
    $('topics__nothing_here').checked = true;
    api.onNothingHereChange({ target: $('topics__nothing_here') });
    expect($('sport').checked).toBe(false);
    expect($('other').value).toBe('');
    expect($('topics__nothing_here').checked).toBe(true);
});

test('unticking the box leaves the labels alone', () => {
    multiselect();
    $('sport').checked = true;
    api.onNothingHereChange({ target: $('topics__nothing_here') });
    expect($('sport').checked).toBe(true);
});

test('ticking a label unticks the box', () => {
    multiselect();
    $('topics__nothing_here').checked = true;
    $('politics').checked = true;
    api.untickNothingForAnswer($('politics'));
    expect($('topics__nothing_here').checked).toBe(false);
});

test('unticking a label does not untick the box', () => {
    multiselect();
    $('topics__nothing_here').checked = true;
    api.untickNothingForAnswer($('politics'));
    expect($('topics__nothing_here').checked).toBe(true);
});

test('typing free text unticks the box, blank text does not', () => {
    multiselect();
    $('topics__nothing_here').checked = true;
    $('other').value = '   ';
    api.untickNothingForAnswer($('other'));
    expect($('topics__nothing_here').checked).toBe(true);
    $('other').value = 'weather';
    api.untickNothingForAnswer($('other'));
    expect($('topics__nothing_here').checked).toBe(false);
});

test('a marking type keeps its marks when the box is ticked', () => {
    document.body.innerHTML = `
        <form class="annotation-form" data-schema-name="calls">
            <input type="checkbox" class="calls shadcn-multiselect-checkbox" id="mark" checked>
            <input type="checkbox" class="nothing-here-checkbox" id="calls__nothing_here"
                   data-schema="calls" checked>
        </form>`;
    api.onNothingHereChange({ target: $('calls__nothing_here') });
    expect($('mark').checked).toBe(true);
});

test('each cleared input goes through handleInputChange, so display_logic re-runs', () => {
    multiselect();
    $('sport').checked = true;
    $('other').value = 'weather';
    $('topics__nothing_here').checked = true;
    api.onNothingHereChange({ target: $('topics__nothing_here') });
    expect(changed).toEqual([['sport', false, 'sport'], ['other', false, '']]);
});

test('an empty free-text box and unticked labels are not reported', () => {
    multiselect();
    $('topics__nothing_here').checked = true;
    api.onNothingHereChange({ target: $('topics__nothing_here') });
    expect(changed).toEqual([]);
});
