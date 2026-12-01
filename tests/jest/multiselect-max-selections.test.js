/**
 * multiselect `max_selections`: a click past the cap is refused before the
 * box's own onclick runs, the box stays unticked, no `change` fires (so
 * nothing is saved), and the scheme's hint line says why.
 *
 * The markup is the generator's own (rendered with python); the listener and
 * the check are the functions annotation.js ships.
 */

const fs = require('fs');
const path = require('path');
const {execFileSync} = require('child_process');

const REPO = path.join(__dirname, '..', '..');
const SRC = fs.readFileSync(path.join(REPO, 'potato', 'static', 'annotation.js'), 'utf8');

function extractFunction(name) {
    const start = SRC.indexOf(`function ${name}(`);
    if (start === -1) throw new Error(`${name}() not found in annotation.js`);
    const open = SRC.indexOf('{', start);
    let depth = 0;
    for (let j = open; j < SRC.length; j++) {
        if (SRC[j] === '{') depth++;
        else if (SRC[j] === '}' && --depth === 0) return SRC.slice(start, j + 1);
    }
    throw new Error(`unbalanced braces reading ${name}()`);
}

function render(scheme) {
    const code = `
import json, sys
from potato.server_utils.schemas.multiselect import generate_multiselect_layout
html, _ = generate_multiselect_layout(json.loads(sys.argv[1]))
sys.stdout.write(html)
`;
    return execFileSync('python', ['-c', code, JSON.stringify(scheme)],
        {cwd: REPO, encoding: 'utf8', stdio: ['pipe', 'pipe', 'ignore']});
}

const SCHEME = {
    annotation_type: 'multiselect', name: 'topics', description: 'Topics',
    labels: ['sports', 'politics', 'science', 'arts'], max_selections: 2,
};

let listener, onclicks, changes;
const recordChange = (e) => changes.push(e.target.value);
beforeAll(() => {
    listener = new Function(`
        ${extractFunction('selectionCapRefuses')}
        ${extractFunction('refuseClickPastCap')}
        return refuseClickPastCap;`)();
});

beforeEach(() => {
    onclicks = [];
    changes = [];
    // The generator's inline onclick calls these.
    window.whetherNone = (box) => onclicks.push(box.value);
    window.registerAnnotation = () => {};
    document.addEventListener('click', listener, true);
    document.addEventListener('change', recordChange);
});

afterEach(() => {
    document.removeEventListener('click', listener, true);
    document.removeEventListener('change', recordChange);
    document.body.innerHTML = '';
});

const box = (label) => document.querySelector(`input[value="${label}"]`);
const ticked = () => Array.from(document.querySelectorAll('input[type=checkbox]'))
    .filter((b) => b.checked).map((b) => b.value);
const hint = () => document.querySelector('.shadcn-multiselect-cap');

test('the generator puts the cap on the form and says it', () => {
    document.body.innerHTML = render(SCHEME);
    expect(document.querySelector('form').getAttribute('data-max-selections')).toBe('2');
    expect(hint().textContent).toBe('Choose up to 2.');
});

test('a click past the cap leaves the box unticked, fires nothing and says why', () => {
    document.body.innerHTML = render(SCHEME);
    box('sports').click();
    box('politics').click();
    box('science').click();
    expect(ticked()).toEqual(['sports', 'politics']);
    expect(onclicks).toEqual(['sports', 'politics']);   // the third onclick never ran
    expect(changes).toEqual(['sports', 'politics']);    // and no change to save
    expect(hint().textContent).toMatch(/at most 2/);
    expect(hint().classList.contains('is-refused')).toBe(true);
});

test('clicking the label is the same click', () => {
    document.body.innerHTML = render(SCHEME);
    box('sports').click();
    box('politics').click();
    document.querySelector(`label[for="${box('arts').id}"]`).click();
    expect(ticked()).toEqual(['sports', 'politics']);
});

test('unticking makes room and puts the hint back', () => {
    document.body.innerHTML = render(SCHEME);
    box('sports').click();
    box('politics').click();
    box('science').click();
    box('sports').click();
    expect(hint().textContent).toBe('Choose up to 2.');
    box('science').click();
    expect(ticked()).toEqual(['politics', 'science']);
});

test('without max_selections nothing is refused and there is no hint', () => {
    const {max_selections, ...uncapped} = SCHEME;
    document.body.innerHTML = render(uncapped);
    ['sports', 'politics', 'science', 'arts'].forEach((l) => box(l).click());
    expect(ticked()).toEqual(['sports', 'politics', 'science', 'arts']);
    expect(hint()).toBeNull();
});
