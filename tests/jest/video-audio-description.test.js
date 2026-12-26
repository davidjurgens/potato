/**
 * Audio description support in video-annotation.js: the speech lane
 * (speech_activity_key) and the description fit check (description_fit).
 *
 * The REAL video-annotation.js runs here, with a Peaks stand-in that keeps
 * what is drawn on the timeline.
 */

let VideoAnnotationManager;

beforeAll(() => {
    jest.isolateModules(() => {
        VideoAnnotationManager = require('../../potato/static/video-annotation.js');
    });
});

function fakePeaks(duration = 20) {
    const segs = new Map();
    const collection = (map) => ({
        add: (x) => { if (map.has(x.id)) throw new Error('duplicate id ' + x.id); map.set(x.id, x); },
        removeById: (id) => { map.delete(id); },
        getSegment: (id) => map.get(id) || null,
    });
    return { segments: collection(segs), points: collection(new Map()), _segments: segs,
             player: { getDuration: () => duration }, destroy() {} };
}

function manager(config = {}, item = {}) {
    document.body.innerHTML = `
        <form class="annotation-form">
          <div class="video-annotation-container">
            <video id="video-ad"></video>
            <span class="speech-lane-status"></span>
            <div id="list-ad"></div>
            <div id="questions-ad"><div class="segment-questions-content"></div></div>
            <input id="input-ad" value="">
          </div>
        </form>
        <template id="segment-questions-template-ad"><div class="segment-question" data-segment-scheme="desc"><textarea class="annotation-input" schema="desc" label_name="text"></textarea></div></template>`;
    window.potatoInstanceFields = () => item;
    require('../../potato/static/segment-questions.js');
    const m = new VideoAnnotationManager({
        container: document.querySelector('.video-annotation-container'),
        videoId: 'video-ad', inputId: 'input-ad', annotationListId: 'list-ad',
        questionsId: 'questions-ad',
        config: Object.assign({ schemaName: 'ad', mode: 'segment', videoFps: 25,
                                labels: [{ name: 'AD', color: '#4ECDC4' }] }, config),
    });
    m.peaks = fakePeaks();
    m._showToast = (msg) => { m.lastToast = msg; };
    return m;
}

describe('speech regions from the item', () => {
    const parse = (raw, d) => VideoAnnotationManager.parseSpeechRegions(raw, d);

    test('pairs and {start, end} objects, sorted, merged and clipped', () => {
        expect(parse([[5, 7], { start: 1, end: 2 }, [6.5, 8], [18, 25]], 20))
            .toEqual([[1, 2], [5, 8], [18, 20]]);
    });

    test('a JSON string is read, junk is dropped', () => {
        expect(parse('[[1, 2]]', 10)).toEqual([[1, 2]]);
        expect(parse([[3, 1], ['a', 2], null, [4], [2, 2]], 10)).toEqual([]);
        expect(parse('not json', 10)).toEqual([]);
        expect(parse(undefined, 10)).toEqual([]);
    });

    test('the gap around a time runs between speech, and to the ends', () => {
        const regions = [[2, 4], [9, 12]];
        const gap = (t) => VideoAnnotationManager.speechGapAt(regions, t, 20);
        expect(gap(6)).toEqual([4, 9]);
        expect(gap(1)).toEqual([0, 2]);
        expect(gap(15)).toEqual([12, 20]);
        expect(gap(3)).toBeNull();                 // inside speech
        expect(VideoAnnotationManager.speechGapAt([], 5, 20)).toEqual([0, 20]);
    });
});

describe('the speech lane on the timeline', () => {
    test('each region is a fixed band that cannot be dragged or selected', () => {
        const m = manager({ speechActivityKey: 'vad' }, { vad: [[2, 4], [9, 12]] });
        m._drawSpeechLane();
        const bands = [...m.peaks._segments.values()];
        expect(bands.map(b => [b.startTime, b.endTime])).toEqual([[2, 4], [9, 12]]);
        expect(bands.every(b => b.editable === false)).toBe(true);
        m._onSegmentClick({ segment: { id: 'speech_0' } });
        expect(m.activeAnnotationId).toBeNull();
        expect(m.segments).toHaveLength(0);
    });

    test('a double-click in a gap makes one segment filling it, and selects it', () => {
        const m = manager({ speechActivityKey: 'vad' }, { vad: [[2, 4], [9, 12]] });
        m._drawSpeechLane();
        const seg = m._onTimelineDblClick(6);
        expect([seg.startTime, seg.endTime]).toEqual([4, 9]);
        expect(m.activeAnnotationId).toBe(seg.id);
        expect(m._onTimelineDblClick(7)).toBeNull();        // already filled
        expect(m.segments).toHaveLength(1);
    });

    test('a double-click on speech makes nothing and says so', () => {
        const m = manager({ speechActivityKey: 'vad' }, { vad: [[2, 4]] });
        m._drawSpeechLane();
        expect(m._onTimelineDblClick(3)).toBeNull();
        expect(m.lastToast).toMatch(/speech/);
    });

    test('an item without the field says so, and draws nothing', () => {
        const m = manager({ speechActivityKey: 'vad' }, {});
        m._drawSpeechLane();
        expect(m.peaks._segments.size).toBe(0);
        expect(document.querySelector('.speech-lane-status').textContent).toMatch(/no speech regions/);
    });

    test('with no speech_activity_key a double-click does nothing', () => {
        const m = manager({}, { vad: [[2, 4]] });
        m._drawSpeechLane();
        expect(m._onTimelineDblClick(6)).toBeNull();
        expect(m.peaks._segments.size).toBe(0);
    });
});

describe('description fit', () => {
    test('speaking time is words over words-per-second', () => {
        const f = VideoAnnotationManager.fitOf('one two three four five', 1.5, 2.5);
        expect(f.words).toBe(5);
        expect(f.speaking).toBeCloseTo(2);
        expect(f.fits).toBe(false);
        expect(f.overflow).toBeCloseTo(0.5);
        expect(VideoAnnotationManager.fitOf('  ', 1, 2.5).words).toBe(0);
        expect(VideoAnnotationManager.fitOf('a b', 1, 2).fits).toBe(true);   // exactly fits
    });

    const FIT = { scheme: 'desc', wordsPerSecond: 2.5, blockOnOverflow: false };
    const typed = (m, text) => {
        const box = document.querySelector('#questions-ad textarea');
        box.value = text;
        box.dispatchEvent(new Event('input', { bubbles: true }));
    };

    test('the header shows the fit as it is typed, and flags overflow', () => {
        const m = manager({ descriptionFit: FIT, segmentSchemes: [{ name: 'desc' }] });
        const seg = m.createSegment(1, 3);
        m._selectAnnotation(seg.id);
        const line = document.querySelector('.segment-fit-line');
        expect(line.textContent).toMatch(/No description/);
        typed(m, 'A man opens the door');
        expect(line.textContent).toMatch(/5 words, about 2.0 s to say in 2.0 s/);
        expect(line.classList.contains('overflow')).toBe(false);
        typed(m, 'A man in a grey coat opens the heavy door slowly');
        expect(line.textContent).toMatch(/too long/);
        expect(line.classList.contains('overflow')).toBe(true);
        expect(document.querySelector('#list-ad .segment-fit.overflow')).not.toBeNull();
        expect(JSON.parse(document.getElementById('input-ad').value).segments[0].annotations.desc)
            .toBe('A man in a grey coat opens the heavy door slowly');
    });

    test('warns by default: nothing blocks the item', () => {
        const m = manager({ descriptionFit: FIT, segmentSchemes: [{ name: 'desc' }] });
        const seg = m.createSegment(1, 2);
        seg.annotations = { desc: 'far too many words for a one second gap here' };
        m._declareCompleteness();
        expect(document.querySelector('form').hasAttribute('data-incomplete-reason')).toBe(false);
    });

    test('block_on_overflow holds the item back until the description fits', () => {
        const m = manager({ descriptionFit: Object.assign({}, FIT, { blockOnOverflow: true }),
                            segmentSchemes: [{ name: 'desc' }] });
        const seg = m.createSegment(1, 2);
        seg.annotations = { desc: 'far too many words for a one second gap here' };
        m._declareCompleteness();
        const form = document.querySelector('form');
        expect(form.getAttribute('data-incomplete-reason')).toMatch(/1 description is too long/);
        seg.annotations = { desc: 'a door' };
        m._declareCompleteness();
        expect(form.hasAttribute('data-incomplete-reason')).toBe(false);
    });
});


describe('spoken word count in every script', () => {
    // Words were whitespace tokens, so a Chinese description was one word
    // and always fit. Same count as schemas/video_annotation.py spoken_words.
    test('a Chinese sentence counts half a word a character', () => {
        const fit = VideoAnnotationManager.fitOf('一个男人走进了房间然后坐下来看书', 2, 2.5);
        expect(fit.words).toBe(8);
        expect(fit.fits).toBe(false);
    });

    test('English and mixed text', () => {
        expect(VideoAnnotationManager.spokenWords('A man walks in — and sits.')).toBe(7);
        expect(VideoAnnotationManager.spokenWords('iPhone手机')).toBe(2);
        expect(VideoAnnotationManager.spokenWords('สวัสดี')).toBeCloseTo(4 / 3);
    });
});
