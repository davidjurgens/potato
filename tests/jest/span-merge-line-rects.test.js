/**
 * mergeLineRects: one overlay rectangle per line of a span.
 *
 * A range across inline elements (the <mark> audio_dialogue puts on a
 * low-confidence ASR word, a server-rendered span wrapper) returns one client
 * rect per inline box, and the overlay drew each as a separate padded pill.
 */
const { mergeLineRects } = require('../../potato/static/span-core.js');

const r = (left, top, width, height) => ({ left, top, width, height,
    right: left + width, bottom: top + height });

describe('mergeLineRects', () => {
    test('joins touching boxes on one line', () => {
        // "back" (mark) + " to the " (text) + "show" (mark)
        const out = mergeLineRects([r(157, 336, 34, 20), r(191, 336, 48, 20), r(239, 336, 37, 20)]);
        expect(out).toEqual([{ left: 157, top: 336, width: 119, height: 20 }]);
    });

    test('drops the duplicate an element box adds over its own text', () => {
        const out = mergeLineRects([r(157, 335, 34, 22), r(157, 336, 34, 20)]);
        expect(out).toHaveLength(1);
        expect(out[0].width).toBe(34);
    });

    test('keeps separate lines separate', () => {
        const out = mergeLineRects([r(100, 300, 200, 20), r(10, 324, 80, 20)]);
        expect(out).toHaveLength(2);
    });

    test('keeps a horizontal gap on one line', () => {
        // A wrapped span never has a gap mid-line, but two unrelated boxes
        // must not be bridged.
        const out = mergeLineRects([r(10, 300, 20, 20), r(80, 300, 20, 20)]);
        expect(out).toHaveLength(2);
    });

    test('a gap stays a gap when the right-hand box sits a little higher', () => {
        // Sorted by top alone, the box at left 20 came first and the one at
        // left 0 was then joined to it across the 10..20 gap.
        const out = mergeLineRects([r(20, 0, 10, 10), r(0, 0.5, 10, 10)]);
        expect(out).toHaveLength(2);
        expect(out.map(x => x.left)).toEqual([0, 20]);
    });

    test('ignores empty rects', () => {
        expect(mergeLineRects([r(10, 300, 0, 20), r(10, 300, 20, 20)])).toHaveLength(1);
    });
});
