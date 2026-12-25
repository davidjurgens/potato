/**
 * Offsets sent to the server are code points, as Python indexes the text.
 *
 * JavaScript strings count UTF-16 units, so an emoji (or a rare CJK
 * character) before a selection made every offset one too large: evidence
 * citations, grounded phrases and AI keyword highlights pointed one
 * character past the text the annotator chose. Lowercasing a copy of the
 * text to search it shifted offsets too, since "İ".toLowerCase() is two
 * units long.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '../../potato/static');
const source = (name) => fs.readFileSync(path.join(STATIC, name), 'utf8');

function select(node, start, end) {
    // setup.js stubs document.createRange and window.getSelection; this
    // uses jsdom's own Range, which has the toString and cloneRange the code
    // under test measures with.
    const range = new Range();
    range.setStart(node, start);
    range.setEnd(node, end);
    window.getSelection = () => ({
        rangeCount: 1, isCollapsed: false, anchorNode: node,
        getRangeAt: () => range, removeAllRanges: () => {},
    });
}

// "🔥 the vaccine works": in Python, text.index("vaccine") == 6.
const TEXT = '\u{1F525} the vaccine works';
const UTF16_START = TEXT.indexOf('vaccine');          // 7

describe('AI keyword offsets', () => {
    const classOnly = source('ai_assistant_manager.js')
        .slice(source('ai_assistant_manager.js').indexOf('class AIAssistantManager'));
    const AIAssistantManager = new Function(
        `${classOnly.split(/\n(?=document\.addEventListener|window\.addEventListener|if \(typeof module)/)[0]};`
        + ' return AIAssistantManager;')();

    test('an emoji before the keyword counts as one character', () => {
        expect(AIAssistantManager.findKeywordMatches(TEXT, 'Vaccine'))
            .toEqual([{start: 6, end: 13, text: 'vaccine'}]);
    });

    test('a letter that lowercases to two units does not shift the match', () => {
        const text = 'İstanbul vaccine';
        expect(AIAssistantManager.findKeywordMatches(text, ' vaccine '))
            .toEqual([{start: 9, end: 16, text: 'vaccine'}]);
    });

    test('regex characters in a keyword are literal', () => {
        expect(AIAssistantManager.findKeywordMatches('a c.t and cat', 'c.t'))
            .toEqual([{start: 2, end: 5, text: 'c.t'}]);
    });
});

describe('grounding_eval phrase offsets', () => {
    beforeAll(() => new Function(source('grounding-eval.js'))());

    test('a phrase after an emoji is stored in code points', () => {
        document.body.innerHTML = `<div id="grounding-caption-g">${TEXT}</div>`;
        const m = Object.create(window.GroundingEvalManager.prototype);
        Object.assign(m, {schemaName: 'g', caption: TEXT, expressions: [], answers: {}});
        m._render = m.selectExpression = m._announce = () => {};
        select(document.getElementById('grounding-caption-g').firstChild,
               UTF16_START, UTF16_START + 'vaccine'.length);
        m.addSelectedSpan();
        expect(m.expressions).toEqual([{id: 'span:6-13', text: 'vaccine', start: 6, end: 13}]);
        expect(m._slice(6, 13)).toBe('vaccine');
        expect(m.captionCoverage().caption_chars).toBe(Array.from(TEXT).length);
    });
});

describe('multi-document event evidence offsets', () => {
    test('a citation after an emoji is posted in code points', async () => {
        const posts = [];
        global.fetch = jest.fn(async (url, opts) => {
            if (opts && opts.method === 'POST') posts.push({url, body: JSON.parse(opts.body)});
            return {ok: true, status: 200, json: async () => ({})};
        });
        document.body.innerHTML = `
          <div id="text-content">${TEXT}</div>
          <div class="mde-container" data-scheme-name="ev" data-slots="[]">
            <input type="hidden" class="mde-data-input" value="[]">
          </div>`;
        new Function(source('multi-document-event.js'))();
        const manager = window.mdeManagers.ev;
        manager.pendingCiteSlot = 'agent';
        manager.activeEventId = 'e1';
        select(document.getElementById('text-content').firstChild,
               UTF16_START, UTF16_START + 'vaccine'.length);
        document.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
        await new Promise((r) => setTimeout(r, 0));
        const cite = posts.find((p) => p.url.endsWith('/evidence'));
        expect(cite.body).toMatchObject({slot: 'agent', start: 6, end: 13, text: 'vaccine'});
    });
});
