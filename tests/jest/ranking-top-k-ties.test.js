/**
 * ranking `top_k` and `allow_ties`.
 *
 * top_k: two zones, "Your top N" and "Not ranked". The stored value names the
 * ranked labels only, and the form declares itself incomplete until exactly
 * N are ranked. allow_ties: a row can be tied with the one above, stored as
 * "A=B" -- the format the IAA, training and prelabel readers already parse.
 *
 * The scheme's script is generated inline by Python, so these render it with
 * python and drive it with real clicks and key presses, then run
 * annotation.js's restore and clear passes against it.
 */

const fs = require('fs');
const path = require('path');
const {execFileSync} = require('child_process');

const REPO = path.join(__dirname, '..', '..');
const SRC = fs.readFileSync(path.join(REPO, 'potato', 'static', 'annotation.js'), 'utf8');

function render(scheme) {
    const code = `
import json, sys
from potato.server_utils.schemas.ranking import generate_ranking_layout
html, _ = generate_ranking_layout(json.loads(sys.argv[1]))
sys.stdout.write(html)
`;
    return execFileSync('python', ['-c', code, JSON.stringify(scheme)],
        {cwd: REPO, encoding: 'utf8', stdio: ['pipe', 'pipe', 'ignore']});
}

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

/** Put the scheme in the page, optionally with a server-restored value, and run its script. */
function mount(scheme, stored) {
    let html = render(scheme);
    if (stored !== undefined) {
        html = html.replace(/(class="annotation-input ranking-order-input"[\s\S]*?)value=""/,
            `$1value="${stored}" data-server-set="true"`);
    }
    const scripts = [];
    document.body.innerHTML = html.replace(/<script>([\s\S]*?)<\/script>/g, (_m, s) => {
        scripts.push(s);
        return '';
    });
    scripts.forEach((s) => new Function(s)());
}

const LABELS = ['A', 'B', 'C', 'D', 'E'];
const TOP3 = {annotation_type: 'ranking', name: 'pick', description: 'Pick', labels: LABELS, top_k: 3};
const TIES = {annotation_type: 'ranking', name: 'tie', description: 'Tie', labels: ['A', 'B', 'C', 'D'],
              allow_ties: true};

const input = () => document.querySelector('.ranking-order-input');
const form = () => document.querySelector('form');
const row = (v) => document.querySelector(`.ranking-item[data-value="${v}"]`);
const ranked = () => Array.from(document.querySelectorAll('.ranking-list .ranking-item'))
    .map((r) => r.getAttribute('data-value'));
const unranked = () => Array.from(document.querySelectorAll('.ranking-pool .ranking-item'))
    .map((r) => r.getAttribute('data-value'));
const ranks = () => Array.from(document.querySelectorAll('.ranking-list .ranking-rank'))
    .map((r) => r.textContent);
const button = (v, cls) => row(v).querySelector('.' + cls);
const key = (el, k) => el.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true, cancelable: true}));

let changes;
const record = (e) => changes.push(e.target);
beforeEach(() => {
    changes = [];
    document.addEventListener('change', record, true);
});
afterEach(() => {
    document.removeEventListener('change', record, true);
    document.body.innerHTML = '';
});

describe('top_k', () => {
    test('everything starts unranked, and nothing is written', () => {
        mount(TOP3);
        expect(ranked()).toEqual([]);
        expect(unranked()).toEqual(LABELS);
        expect(input().value).toBe('');
        expect(input().hasAttribute('data-modified')).toBe(false);
        expect(changes).toHaveLength(0);
    });

    test('Add ranks an item; the value names only the ranked labels', () => {
        mount(TOP3);
        button('C', 'ranking-add').click();
        button('A', 'ranking-add').click();
        expect(ranked()).toEqual(['C', 'A']);
        expect(unranked()).toEqual(['B', 'D', 'E']);
        expect(input().value).toBe('C,A');
        expect(input().getAttribute('data-modified')).toBe('true');
        expect(changes.length).toBe(2);
    });

    test('the scheme is incomplete until exactly top_k are ranked', () => {
        mount(TOP3);
        button('C', 'ranking-add').click();
        expect(form().getAttribute('data-incomplete-reason')).toMatch(/rank 2 more/);
        button('A', 'ranking-add').click();
        button('E', 'ranking-add').click();
        expect(form().hasAttribute('data-incomplete-reason')).toBe(false);
        expect(input().value).toBe('C,A,E');
    });

    test('a full top N refuses another, and says so', () => {
        mount(TOP3);
        ['A', 'B', 'C'].forEach((v) => button(v, 'ranking-add').click());
        button('D', 'ranking-add').click();
        expect(ranked()).toEqual(['A', 'B', 'C']);
        expect(document.querySelector('.ranking-message').textContent).toMatch(/full/);
        expect(input().value).toBe('A,B,C');
    });

    test('keyboard: Arrow Up adds, Arrow Down on the last ranked takes it out, Enter toggles', () => {
        mount(TOP3);
        key(row('D'), 'ArrowUp');
        key(row('B'), 'Enter');
        expect(ranked()).toEqual(['D', 'B']);
        key(row('D'), 'ArrowDown');                    // within the zone
        expect(ranked()).toEqual(['B', 'D']);
        key(row('D'), 'ArrowDown');                    // last ranked: out
        expect(ranked()).toEqual(['B']);
        expect(unranked()).toEqual(['A', 'C', 'D', 'E']);   // the pool keeps config order
        key(row('B'), 'Delete');
        expect(ranked()).toEqual([]);
        expect(input().value).toBe('');
    });

    test('a restored partial order goes in the top zone and the rest in the pool', () => {
        mount(TOP3, 'E,B');
        expect(ranked()).toEqual(['E', 'B']);
        expect(unranked()).toEqual(['A', 'C', 'D']);
        expect(ranks()).toEqual(['1', '2']);
        expect(changes).toHaveLength(0);
        expect(form().getAttribute('data-incomplete-reason')).toMatch(/rank 1 more/);
    });

    test("annotation.js's restore pass draws a partial order the same way", () => {
        mount(TOP3);
        const restore = new Function('answers', `
            const currentAnnotations = answers; function debugLog() {}
            ${extractFunction('splitKnownValues')}
            ${extractFunction('restoreRankingAnnotations')}
            return restoreRankingAnnotations;`)({pick: {rank_order: 'D,A,C'}});
        restore();
        expect(ranked()).toEqual(['D', 'A', 'C']);
        expect(unranked()).toEqual(['B', 'E']);
        expect(form().hasAttribute('data-incomplete-reason')).toBe(false);
    });

    test("annotation.js's clear pass empties the top zone between items", () => {
        mount(TOP3);
        ['A', 'B'].forEach((v) => button(v, 'ranking-add').click());
        const whole = extractFunction('clearAllFormInputs');
        const block = whole.slice(whole.indexOf('    // Clear ranking visual state'),
                                  whole.indexOf('    // Clear hierarchical multiselect checkboxes'));
        new Function(extractFunction('splitKnownValues') + '\n' + block)();
        expect(ranked()).toEqual([]);
        expect(unranked()).toEqual(LABELS);
        expect(form().hasAttribute('data-incomplete-reason')).toBe(false);
    });
});

describe('allow_ties', () => {
    test('a tie is stored with "=" and the tied rows share a rank', () => {
        mount(TIES);
        button('C', 'ranking-tie').click();            // C ties with B
        expect(input().value).toBe('A,B=C,D');
        expect(ranks()).toEqual(['1', '2', '2', '4']);
        expect(button('C', 'ranking-tie').getAttribute('aria-pressed')).toBe('true');
        expect(row('C').getAttribute('data-tied')).toBe('true');
    });

    test('the first row cannot tie; untying splits the tier there', () => {
        mount(TIES);
        expect(button('A', 'ranking-tie').disabled).toBe(true);
        button('B', 'ranking-tie').click();
        button('C', 'ranking-tie').click();
        button('D', 'ranking-tie').click();
        expect(input().value).toBe('A=B=C=D');
        button('C', 'ranking-tie').click();            // untie C: C and D start a new tier
        expect(input().value).toBe('A=B,C=D');
    });

    test('"=" on a focused row toggles its tie', () => {
        mount(TIES);
        key(row('D'), '=');
        expect(input().value).toBe('A,B,C=D');
        key(row('D'), '=');
        expect(input().value).toBe('A,B,C,D');
    });

    test('moving a tied row out goes past its tie, not into the next one', () => {
        mount(TIES);
        button('C', 'ranking-tie').click();            // A,B=C,D
        key(row('C'), 'ArrowUp');                      // C leaves the tie, above it
        expect(input().value).toBe('A,C,B,D');
        button('B', 'ranking-tie').click();            // A,C=B,D
        key(row('D'), 'ArrowUp');                      // D swaps with the whole tier
        expect(input().value).toBe('A,D,C=B');
    });

    test('a stored tie is restored as a tie', () => {
        mount(TIES, 'B,D=A,C');
        expect(ranked()).toEqual(['B', 'D', 'A', 'C']);
        expect(ranks()).toEqual(['1', '2', '2', '4']);
        expect(button('A', 'ranking-tie').getAttribute('aria-pressed')).toBe('true');
        expect(changes).toHaveLength(0);
    });

    test('ties and top_k together', () => {
        mount({...TOP3, allow_ties: true});
        ['B', 'D', 'A'].forEach((v) => button(v, 'ranking-add').click());
        button('A', 'ranking-tie').click();
        expect(input().value).toBe('B,D=A');
        expect(form().hasAttribute('data-incomplete-reason')).toBe(false);
    });
});

describe('without top_k or ties, as before', () => {
    const PLAIN = {annotation_type: 'ranking', name: 'plain', description: 'P', labels: ['x', 'y', 'z']};

    test('the arrows reorder and write the whole order', () => {
        mount(PLAIN);
        expect(ranks()).toEqual(['1', '2', '3']);
        button('z', 'ranking-up').click();
        expect(input().value).toBe('x,z,y');
        expect(document.querySelector('.ranking-pool')).toBeNull();
        expect(document.querySelector('.ranking-tie')).toBeNull();
    });

    test('a label the stored order does not name goes last, not first', () => {
        mount(PLAIN, 'z,x');
        expect(ranked()).toEqual(['z', 'x', 'y']);
    });
});
