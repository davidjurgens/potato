/**
 * Which overlays belong to whom.
 *
 * Four kinds of overlay share the span layer. Only the annotator's stored
 * spans name a span on the server; admin keyword highlights belong to the item;
 * AI suggestions and AI keyword suggestions belong to one AI request.
 *
 * - clearAiSpans() runs on every click outside the text. It took the admin
 *   keyword highlights with it, missed AI keyword suggestions (a different
 *   class), and looked only in #span-overlays, so on a multi-field page it
 *   cleared nothing.
 * - span-selectors.js is what span_link, event annotation and coreference
 *   accept a click on. Each of them used to accept every one of the four.
 */

require('../../potato/static/span-selectors.js');
const { SpanManager } = require('../../potato/static/span-core.js');

function page() {
    document.body.innerHTML = `
        <div id="span-overlays">
          <div class="span-overlay-pure" id="stored-legacy">
            <div class="span-highlight-segment"></div></div>
          <div class="span-overlay-ai keyword-highlight-overlay" id="admin-keyword-legacy">
            <div class="span-highlight-segment"></div></div>
          <div class="span-overlay-ai" id="ai-suggestion-legacy">
            <div class="span-highlight-segment"></div></div>
          <div class="span-overlay ai-keyword-overlay" id="ai-keyword-legacy">
            <div class="span-segment ai-keyword-segment"></div></div>
        </div>
        <div id="span-overlays-source" class="span-overlays-field">
          <div class="span-overlay-pure" id="stored-field"></div>
          <div class="span-overlay-ai keyword-highlight-overlay" id="admin-keyword-field"></div>
          <div class="span-overlay-ai" id="ai-suggestion-field"></div>
          <div class="span-overlay ai-keyword-overlay" id="ai-keyword-field"></div>
        </div>`;
}

const present = () => [...document.querySelectorAll('[id]')]
    .map(e => e.id).filter(id => !id.startsWith('span-overlays')).sort();

describe('clearAiSpans', () => {
    beforeEach(page);

    test('removes AI suggestions of both kinds, in every overlay container', () => {
        new SpanManager().clearAiSpans();
        expect(present()).toEqual([
            'admin-keyword-field', 'admin-keyword-legacy',
            'stored-field', 'stored-legacy',
        ]);
    });

    test('removes the overlays it was told about, wherever they are', () => {
        const m = new SpanManager();
        const moved = document.createElement('div');
        moved.id = 'tracked-elsewhere';
        document.body.appendChild(moved);
        m.aiSpans.set('ann_1', [moved]);
        m.clearAiSpans();
        expect(document.getElementById('tracked-elsewhere')).toBeNull();
        expect(m.aiSpans.size).toBe(0);
    });
});

describe('POTATO_SPAN_SELECTORS', () => {
    beforeEach(page);
    const { linkable, linkableSegment } = window.POTATO_SPAN_SELECTORS;

    test('linkable matches stored spans only', () => {
        const ids = [...document.querySelectorAll(linkable)].map(e => e.id).sort();
        expect(ids).toEqual(['stored-field', 'stored-legacy']);
    });

    test('linkableSegment matches only the segments of stored spans', () => {
        const owners = [...document.querySelectorAll(linkableSegment)]
            .map(s => s.parentElement.id);
        expect(owners).toEqual(['stored-legacy']);
    });

    test('a click on a keyword segment resolves to no linkable overlay', () => {
        const seg = document.querySelector('#admin-keyword-legacy .span-highlight-segment');
        expect(seg.closest(linkable)).toBeNull();
    });
});
