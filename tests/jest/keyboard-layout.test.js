/**
 * Shortcuts on non-Latin keyboard layouts (keyboard-layout.js).
 *
 * Shortcuts compare event.key with Latin letters and digits. On a Russian
 * layout the key where a US keyboard has "a" reports "ф", on Hebrew "ש", on
 * Arabic "ش", so no label or tool shortcut fired. keyboard-layout.js rewrites
 * the key from event.code before any other listener runs.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '..', '..', 'potato', 'static');
const read = (name) => fs.readFileSync(path.join(STATIC, name), 'utf8');

function extractFunction(source, name) {
    const start = source.indexOf(`function ${name}(`);
    if (start === -1) throw new Error(`${name}() not found`);
    const open = source.indexOf('{', start);
    let depth = 0;
    for (let j = open; j < source.length; j++) {
        if (source[j] === '{') depth++;
        else if (source[j] === '}') {
            depth--;
            if (depth === 0) return source.slice(start, j + 1);
        }
    }
    throw new Error(`unbalanced braces reading ${name}()`);
}

let seen;
const record = (e) => seen.push({ type: e.type, key: e.key, layoutKey: e.layoutKey });

beforeAll(() => {
    // The page loads it first, in <head>; so does this file, before any
    // other listener is added.
    window.eval(read('keyboard-layout.js'));

    const annotation = read('annotation.js');
    new Function(
        'selectPairwiseTile', 'selectPairwiseOption', 'selectBwsTile',
        `${extractFunction(annotation, 'isEditableElement')}
         ${extractFunction(annotation, 'selectionCapRefuses')}
         ${extractFunction(annotation, 'installLabelKeyShortcuts')}
         installLabelKeyShortcuts();`)(() => {}, () => {}, () => {});
    document.addEventListener('keydown', record);
});

beforeEach(() => {
    seen = [];
    document.body.innerHTML = `
        <input type="checkbox" id="cb-a" data-key="a">
        <input type="radio" name="r" id="r-2" data-key="2">
        <textarea id="ta"></textarea>`;
    document.activeElement && document.activeElement.blur && document.activeElement.blur();
});

function press(key, code, opts = {}, target = document.activeElement || document.body) {
    for (const type of ['keydown', 'keyup']) {
        target.dispatchEvent(new KeyboardEvent(type,
            { key, code, bubbles: true, cancelable: true, ...opts }));
    }
}

const checked = (id) => document.getElementById(id).checked;

test.each([
    ['Russian', 'ф'],
    ['Hebrew', 'ש'],
    ['Arabic', 'ش'],
    ['Greek', 'α'],
    ['Korean', 'ㅁ'],
])('the A key on a %s layout ticks the label bound to "a"', (_, key) => {
    press(key, 'KeyA');
    expect(checked('cb-a')).toBe(true);
    expect(seen[0]).toEqual({ type: 'keydown', key: 'a', layoutKey: key });
});

test('the 2 key on a Czech layout ("ě") picks the option bound to "2"', () => {
    press('ě', 'Digit2');
    expect(checked('r-2')).toBe(true);
});

test('Shift keeps the case', () => {
    press('Ф', 'KeyA', { shiftKey: true });
    expect(seen[0].key).toBe('A');
});

test('a key that already types ASCII keeps it (AZERTY "q" on the A key)', () => {
    press('q', 'KeyA');
    expect(seen[0]).toEqual({ type: 'keydown', key: 'q', layoutKey: undefined });
    expect(checked('cb-a')).toBe(false);
});

test('a project that binds the layout\'s own letter keeps it', () => {
    document.getElementById('cb-a').setAttribute('data-key', 'ф');
    press('ф', 'KeyA');
    expect(seen[0].key).toBe('ф');
    expect(checked('cb-a')).toBe(true);
});

test('typing in a text field is not rewritten', () => {
    const ta = document.getElementById('ta');
    ta.focus();
    press('ф', 'KeyA', {}, ta);
    expect(seen[0].key).toBe('ф');
    expect(checked('cb-a')).toBe(false);
});

test('Ctrl, Alt or Meta with the key is not rewritten', () => {
    press('ф', 'KeyA', { ctrlKey: true });
    press('ф', 'KeyA', { altKey: true });
    press('ф', 'KeyA', { metaKey: true });
    expect(seen.map((s) => s.key)).toEqual(['ф', 'ф', 'ф']);
});

test('named keys and punctuation keys are not rewritten', () => {
    press('Enter', 'Enter');
    press('Dead', 'KeyE');
    press('ж', 'Semicolon');
    expect(seen.map((s) => s.key)).toEqual(['Enter', 'Dead', 'ж']);
});

describe('timed trials', () => {
    const src = read('trial-timing.js');
    function normalizer(cfg, pres) {
        return new Function('cfg', 'pres',
            `${extractFunction(src, 'bindsKey')}
             ${extractFunction(src, 'normalizeKey')}
             return normalizeKey;`)(cfg, pres);
    }
    const event = (key, layoutKey) => ({ key, layoutKey, code: 'KeyA' });

    test('a study with Latin keys gets the Latin key', () => {
        const norm = normalizer({ keys: { a: 'yes' } }, null);
        expect(norm(event('a', 'ф'))).toBe('a');
    });

    test('a study that binds the layout\'s own letters gets those', () => {
        const norm = normalizer({ keys: { 'ф': 'yes' } }, null);
        expect(norm(event('a', 'ф'))).toBe('ф');
    });

    test('a reading advance key in the layout\'s own letters is honoured', () => {
        const norm = normalizer({ keys: {} }, { mode: 'self_paced', advance_key: 'ф' });
        expect(norm(event('a', 'ф'))).toBe('ф');
    });
});

describe('widgets that bind keys from their own config', () => {
    // These keys are not on the page as data-key, so keyboard-layout.js
    // rewrites them; the widget reads the layout's own letter from layoutKey.
    test('tap-along: a tap key set to "ф" still matches', () => {
        const tapKeyIs = new Function(
            `${extractFunction(read('tap-along.js'), 'tapKeyIs')} return tapKeyIs;`)();
        expect(tapKeyIs({ key: 'ф' }, { key: 'a', layoutKey: 'ф' })).toBe(true);
        expect(tapKeyIs({ key: 'a' }, { key: 'a', layoutKey: 'ф' })).toBe(true);
        expect(tapKeyIs({ key: ' ' }, { key: 'a', layoutKey: 'ф' })).toBe(false);
    });

    test('interval_label: next/previous and label keys in the layout\'s letters', () => {
        const ownKey = new Function(
            `${extractFunction(read('interval-label.js'), 'ownKey')} return ownKey;`)();
        // On a Russian layout "ф" is the A key and "Ц" (Shift) the W key.
        const cfg = { nextKey: 'ф', previousKey: '[', labels: [{ key: 'ц' }, { key: 'b' }] };
        expect(ownKey({ key: 'a', layoutKey: 'ф' }, cfg)).toBe('ф');
        expect(ownKey({ key: 'W', layoutKey: 'Ц' }, cfg)).toBe('Ц');
        expect(ownKey({ key: 'b', layoutKey: 'и' }, cfg)).toBe('b');
        expect(ownKey({ key: ']' }, cfg)).toBe(']');
    });
});

describe('keys the page lists in window.potatoBoundKeys', () => {
    // Image, audio, video and volume labels take key_value from config and
    // render no data-key; the server lists every configured key instead.
    afterEach(() => { delete window.potatoBoundKeys; });

    test('a listed "ф" keeps its own key', () => {
        window.potatoBoundKeys = ['ф', 'a'];
        press('ф', 'KeyA');
        expect(seen[0]).toEqual({ type: 'keydown', key: 'ф', layoutKey: undefined });
    });

    test('an unlisted key on the same page is still mapped', () => {
        window.potatoBoundKeys = ['ф'];
        press('ы', 'KeyS');
        expect(seen[0].key).toBe('s');
    });
});
