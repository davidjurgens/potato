/**
 * Text cut to a length is cut in code points, never inside a character.
 *
 * slice()/substring() count UTF-16 units, so an emoji or a rare CJK
 * character at the cut was split in half. A stored half character (a lone
 * surrogate) cannot be written as UTF-8 by the server; a displayed one draws
 * as a replacement box. Initials and avatar letters take a whole letter, so
 * a Hindi consonant keeps its vowel sign.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '../../potato/static');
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

const fn = (file, name, prelude = '') =>
    new Function(`${prelude}${extractFunction(read(file), name)} return ${name};`)();

const hasLoneSurrogate = (s) => /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(s);

test('span link texts stored with a link keep whole characters', async () => {
    require('../../potato/static/span-selectors.js');
    const SpanLinkManager = new Function(`${read('span-link-manager.js')}; return SpanLinkManager;`)();
    const saved = [];
    const m = Object.create(SpanLinkManager.prototype);
    Object.assign(m, {
        currentLinkType: 'rel', linkTypeConfig: { rel: {} }, schemaName: 's', links: [],
        selectedSpans: [
            { id: 'a', label: 'x', text: 'x'.repeat(29) + '\u{1F600}tail' },   // emoji at 29-30
            { id: 'b', label: 'y', text: 'short' },
        ],
        commitPrelabels: async () => {}, saveLink: async (l) => { saved.push(l); },
        updateLinkList() {}, renderArcs() {}, exitLinkMode() {}, clearSelection() {},
    });
    await m.createLink().catch(() => {});
    const texts = saved[0].properties.span_texts;
    expect(texts[0]).toBe('x'.repeat(29) + '\u{1F600}');
    expect(hasLoneSurrogate(texts[0])).toBe(false);
});

test('an in-vivo code name is cut as the server cuts it', () => {
    // codebook/similar.py derive_code_name counts code points.
    const deriveName = fn('codebook.js', 'deriveName', 'var INVIVO_CAP = 60;');
    const text = '\u{20BB7}'.repeat(70);          // a CJK character outside the BMP
    const name = deriveName(text);
    expect(Array.from(name).length).toBe(60);
    expect(hasLoneSurrogate(name)).toBe(false);
    expect(deriveName('short selection')).toBe('short selection');
});

test('an ego-network node label is shortened in whole characters', () => {
    const shortName = fn('ego-network.js', 'shortName');
    const label = shortName('\u{1F468}'.repeat(12));
    expect(hasLoneSurrogate(label)).toBe(false);
    expect(Array.from(label).length).toBe(11);   // ten characters and the ellipsis
});

test('initials and avatar letters are whole letters', () => {
    const letters = fn('collab.js', 'letters');
    const initials = new Function(
        `${extractFunction(read('collab.js'), 'letters')}
         ${extractFunction(read('collab.js'), 'initials')} return initials;`)();
    expect(letters('किला')[0]).toBe('कि');
    expect(initials('\u{1F600} smile')).toBe('\u{1F600}S');
    const firstLetter = fn('audio-dialogue.js', 'firstLetter');
    expect(firstLetter('किला')).toBe('कि');
    expect(firstLetter('\u{1F600}x')).toBe('\u{1F600}');
});
