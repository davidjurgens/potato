/**
 * hierarchical_multiselect `max_selections` on the page.
 *
 * The page checked the cap before `auto_select_children` ticked a parent's
 * children, so ticking a parent with two children under a cap of 2 stored
 * three labels. The server now refuses that save with a 400, so the page
 * must not send it: the whole tick is undone. The tags above the tree are
 * drawn as text (a label "<b>bold</b>" is that text, not markup).
 *
 * The markup and script are the generator's own, rendered with python.
 */

const path = require('path');
const {execFileSync} = require('child_process');

const REPO = path.join(__dirname, '..', '..');

function render(scheme) {
    const code = `
import json, sys
from potato.server_utils.schemas.hierarchical_multiselect import generate_hierarchical_multiselect_layout
html, _ = generate_hierarchical_multiselect_layout(json.loads(sys.argv[1]))
sys.stdout.write(html)
`;
    return execFileSync('python', ['-c', code, JSON.stringify(scheme)],
        {cwd: REPO, encoding: 'utf8', stdio: ['pipe', 'pipe', 'ignore']});
}

function mount(scheme) {
    const scripts = [];
    document.body.innerHTML = render(scheme).replace(/<script>([\s\S]*?)<\/script>/g, (_m, s) => {
        scripts.push(s);
        return '';
    });
    scripts.forEach((s) => new Function(s)());
}

const box = (v) => Array.from(document.querySelectorAll('.hier-checkbox')).find((b) => b.value === v);
const ticked = () => Array.from(document.querySelectorAll('.hier-checkbox:checked')).map((b) => b.value);
const stored = () => document.querySelector('.hier-selected-input').value;

const SCHEME = {
    annotation_type: 'hierarchical_multiselect', name: 'codes', description: 'Codes',
    taxonomy: {Fruit: ['Apple', 'Pear'], Veg: ['Leek']},
    auto_select_children: true, max_selections: 2,
};

afterEach(() => { document.body.innerHTML = ''; });

test('a parent whose auto-selected children go past the cap is not ticked at all', () => {
    mount(SCHEME);
    box('Leek').click();
    expect(stored()).toBe('Leek');
    box('Fruit').click();                              // would tick Fruit, Apple and Pear
    expect(ticked()).toEqual(['Leek']);
    expect(stored()).toBe('Leek');                     // nothing past the cap was written
});

test('a tick within the cap still selects the children', () => {
    mount({...SCHEME, max_selections: 3});
    box('Fruit').click();
    expect(ticked().sort()).toEqual(['Apple', 'Fruit', 'Pear']);
});

test('the selected tags are text, not markup', () => {
    mount({...SCHEME, taxonomy: {Group: ['<b>bold</b>']}, auto_select_children: false});
    box('<b>bold</b>').click();
    const tag = document.querySelector('.hier-tag');
    expect(tag.textContent).toBe('<b>bold</b>');
    expect(tag.querySelector('b')).toBeNull();
});
