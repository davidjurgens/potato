/**
 * Overlays that stand for a stored span: what a link, an event or a
 * coreference chain may point at.
 *
 * Three other overlays are drawn on the same layer and name no stored span:
 * admin keyword highlights (.span-overlay-ai.keyword-highlight-overlay, ids
 * keyword_<start>_<end>_<time>), AI suggestions (.span-overlay-ai, ai_span_...)
 * and AI keyword suggestions (.span-overlay.ai-keyword-overlay, ai_keyword_...).
 * A manager that accepted one stored an id that points at nothing once the page
 * reloads.
 *
 * One definition for span_link, event annotation and coreference. Each used to
 * keep its own copy, and every copy let the keyword highlights in.
 */
(function () {
    const linkable =
        '.span-overlay-pure, .span-overlay:not(.ai-keyword-overlay), .span-highlight';
    const linkableSegment = linkable.split(', ')
        .map(s => `${s} .span-highlight-segment`).join(', ');
    const selectors = Object.freeze({ linkable, linkableSegment });

    if (typeof window !== 'undefined') window.POTATO_SPAN_SELECTORS = selectors;
    if (typeof module !== 'undefined' && module.exports) module.exports = selectors;
})();
