/**
 * tiered_annotation music tiers: the chord/key check the page runs as a value
 * is typed, tap keys, and shifting a point tier.
 *
 * The symbol lists are shared with tests/unit/test_music_annotation.py, so the
 * page and the server (potato/music/harte.py) accept exactly the same chords
 * and keys: a chord the page let through and the server refused would be
 * lost on save.
 */

const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
    path.join(__dirname, '..', '..', 'potato', 'static', 'tiered-annotation.js'), 'utf8');
const SYMBOLS = JSON.parse(fs.readFileSync(
    path.join(__dirname, '..', 'data', 'music', 'symbols.json'), 'utf8'));

beforeAll(() => {
    // The file declares globals; run it as a script, as the page does.
    new Function(`${SRC}\nglobalThis.musicSymbolProblem = musicSymbolProblem;\n` +
                 'globalThis.TieredAnnotationManager = TieredAnnotationManager;')();
});

describe('musicSymbolProblem matches the server', () => {
    test.each(SYMBOLS.chord_valid)('chord %s is accepted', (s) => {
        expect(musicSymbolProblem('chord', s)).toBeNull();
    });
    test.each(SYMBOLS.chord_invalid.filter(s => s))('chord %s is refused', (s) => {
        expect(musicSymbolProblem('chord', s)).toEqual(expect.any(String));
    });
    test.each(SYMBOLS.key_valid)('key %s is accepted', (s) => {
        expect(musicSymbolProblem('key', s)).toBeNull();
    });
    test.each(SYMBOLS.key_invalid)('key %s is refused', (s) => {
        expect(musicSymbolProblem('key', s)).toEqual(expect.any(String));
    });
    test('other tiers are not checked', () => {
        expect(musicSymbolProblem(undefined, 'anything')).toBeNull();
    });
});

function fakeManager() {
    const proto = TieredAnnotationManager.prototype;
    const m = Object.create(proto);
    m.config = { tiers: [
        { name: 'beats', point: true, click: true, labels: [
            { name: 'downbeat', key: 'd', accent: true }, { name: 'beat', key: 'b' }] },
        { name: 'chords', point: false, labels: [{ name: 'chords' }] },
    ] };
    m.annotations = {
        beats: [{ id: 'a', tier: 'beats', start_time: 5, end_time: 5, label: 'beat' },
                { id: 'b', tier: 'beats', start_time: 500, end_time: 500, label: 'beat' }],
        chords: [{ id: 'c', tier: 'chords', start_time: 0, end_time: 2000, label: 'chords' }],
    };
    m.tierViews = {};
    m.mediaMetadata = { duration: 16 };
    m.saved = 0;
    m._saveData = () => { m.saved += 1; };
    m._renderAnnotationList = () => {};
    m._syncAnnotationTimeToPeaks = () => {};
    return m;
}

describe('tap keys', () => {
    test('a label key names its tier and label, either case', () => {
        const m = fakeManager();
        expect(m._tapTarget('d')).toEqual({ tier: 'beats', label: 'downbeat' });
        expect(m._tapTarget('B')).toEqual({ tier: 'beats', label: 'beat' });
        expect(m._tapTarget('x')).toBeNull();
        expect(m._tapTarget('Shift')).toBeNull();
    });
});

describe('shiftPointTier', () => {
    test('moves the tier as a block, stopping the earliest point at 0', () => {
        const m = fakeManager();
        // The first point is at 5 ms, so -10 moves the tier by -5 only.
        expect(m.shiftPointTier('beats', -10)).toBe(2);
        expect(m.annotations.beats.map(a => [a.start_time, a.end_time])).toEqual([[0, 0], [495, 495]]);
        expect(m.saved).toBe(1);
        // At 0 already: nothing moves, and the spacing is kept.
        expect(m.shiftPointTier('beats', -10)).toBe(0);
        expect(m.annotations.beats.map(a => a.start_time)).toEqual([0, 495]);
        // Moving back restores the spacing exactly.
        m.shiftPointTier('beats', 10);
        expect(m.annotations.beats.map(a => a.start_time)).toEqual([10, 505]);
    });
    test('stops the latest point at the end of the audio', () => {
        const m = fakeManager();
        m.annotations.beats[1].start_time = m.annotations.beats[1].end_time = 15995;
        m.shiftPointTier('beats', 10);
        expect(m.annotations.beats.map(a => a.start_time)).toEqual([10, 16000]);
    });
    test('a point already past the end does not make the tier jump', () => {
        const m = fakeManager();
        m.annotations.beats[1].start_time = m.annotations.beats[1].end_time = 17000;  // 16 s file
        expect(m.shiftPointTier('beats', 10)).toBe(0);
        expect(m.annotations.beats.map(a => a.start_time)).toEqual([5, 17000]);
        m.shiftPointTier('beats', -10);   // the first point is at 5: moves by -5
        expect(m.annotations.beats.map(a => a.start_time)).toEqual([0, 16995]);
    });
    test('a point already before 0 does not make the tier jump', () => {
        const m = fakeManager();
        m.annotations.beats[0].start_time = m.annotations.beats[0].end_time = -200;
        expect(m.shiftPointTier('beats', -10)).toBe(0);
        m.shiftPointTier('beats', 10);
        expect(m.annotations.beats.map(a => a.start_time)).toEqual([-190, 510]);
    });
    test('stays on the microsecond grid', () => {
        const m = fakeManager();
        m.annotations.beats[1].start_time = 500.123;
        for (let i = 0; i < 7; i++) m.shiftPointTier('beats', 10);
        expect(m.annotations.beats[1].start_time).toBe(570.123);
    });
    test('an interval tier is not shifted', () => {
        const m = fakeManager();
        expect(m.shiftPointTier('chords', 10)).toBe(0);
        expect(m.annotations.chords[0].start_time).toBe(0);
        expect(m.saved).toBe(0);
    });
});

describe('placePointAtPlayhead', () => {
    test('a second press at the same paused position selects the point', () => {
        const m = fakeManager();
        m.mediaElement = { currentTime: 0.5 };
        let selected = null;
        m.selectAnnotation = (id) => { selected = id; };
        m.createAnnotation = () => { throw new Error('a duplicate point was created'); };
        expect(m.placePointAtPlayhead('beats', 'beat')).toBeNull();
        expect(selected).toBe('b');
    });
});

describe('_formatTime', () => {
    test('rounds to the millisecond', () => {
        const m = fakeManager();
        expect(m._formatTime(2.03)).toBe('00:02.030');
        expect(m._formatTime(59.9996)).toBe('01:00.000');
        expect(m._formatTime(0)).toBe('00:00.000');
    });
});
