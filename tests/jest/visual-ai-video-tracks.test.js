/**
 * The video AI buttons Classify and Track do something, and suggested tracks
 * become real tracks only when accepted.
 *
 * `_setupEventListeners` had no case for `frame_classification` or
 * `tracking_suggestion`, so both buttons (rendered by
 * `_generate_video_ai_toolbar` in potato/server_utils/schemas/video_annotation.py)
 * sent nothing. And nothing rendered a `tracks` answer: a tracking suggestion
 * that did arrive was dropped.
 *
 * The tracker here is the real TrackingUIManager (tracking-ui.js), so an
 * accepted track is checked in the shape it saves.
 */

const fs = require('fs');
const path = require('path');

function load(file, win) {
    const source = fs.readFileSync(
        path.join(__dirname, '..', '..', 'potato', 'static', file), 'utf8');
    const module_ = { exports: {} };
    (new Function('module', 'exports', 'window', source))(module_, module_.exports, win || window);
    return module_.exports;
}

const VisualAIAssistantManager = load('visual_ai_assistant.js');
const trackingWin = {};
const TrackingUIManager = load('tracking-ui.js', trackingWin).TrackingUIManager
    || trackingWin.TrackingUIManager;

const MARKUP = `
<div class="video-annotation-container">
    <div class="video-annotation-toolbar"></div>
    <div class="ai-toolbar">
        <div class="ai-toolbar-group">
            <span class="ai-toolbar-label">AI Assist:</span>
            <button type="button" class="ai-btn" data-action="frame_classification">Classify</button>
            <button type="button" class="ai-btn" data-action="tracking_suggestion">Track</button>
        </div>
        <div class="ai-suggestion-controls" style="display: none;">
            <span class="suggestion-count">0 suggestions</span>
            <button type="button" class="ai-btn ai-btn-accept" data-action="accept-all">Accept All</button>
            <button type="button" class="ai-btn ai-btn-clear" data-action="clear">Clear</button>
        </div>
        <div class="ai-loading-indicator" style="display: none;"></div>
    </div>
    <div class="ai-tooltip-container" style="display: none;"></div>
</div>`;

/** A 2D context that records every call; enough for the tracker to draw. */
function recordingContext() {
    const calls = [];
    const ctx = new Proxy({}, {
        get(target, prop) {
            if (prop in target) return target[prop];
            if (prop === 'calls') return calls;
            if (prop === 'measureText') return () => ({ width: 10 });
            return (...args) => { calls.push([prop, args]); };
        },
        set(target, prop, value) { target[prop] = value; return true; },
    });
    return ctx;
}

/** The real tracker on an 800x400 canvas that the 400x200 picture fills. */
function makeTracker(saves) {
    const video = {
        currentTime: 0, videoWidth: 400, videoHeight: 200,
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 400 }),
    };
    const tracker = new TrackingUIManager({
        canvas: null,
        video,
        onChange: (tracks) => saves.push(JSON.parse(JSON.stringify(tracks))),
        config: { videoFps: 10, schemaName: 'clip' },
    });
    tracker.canvas = {
        width: 800, height: 400, style: {}, dataset: {},
        classList: { add() {}, remove() {} },
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 400 }),
    };
    tracker.ctx = recordingContext();
    return tracker;
}

function respondWith(body) {
    fetch.mockImplementation(() => Promise.resolve({
        ok: true, json: () => Promise.resolve(body),
    }));
}

const settle = () => new Promise(resolve => setTimeout(resolve, 0));
const click = (action) => document.querySelector(`.ai-btn[data-action="${action}"]`).click();

const TRACKS = {
    model: 'vision-model',
    tracks: [
        { track_id: 1, label: 'car', positions: [
            { frame_index: 0, time: 0, bbox: { x: 0.1, y: 0.2, width: 0.25, height: 0.25 }, confidence: 0.9 },
            { frame_index: 2, time: 2, bbox: { x: 0.5, y: 0.2, width: 0.25, height: 0.25 }, confidence: 0.8 },
            // No time: the server could not place it.
            { frame_index: 9, bbox: { x: 0.5, y: 0.5, width: 0.1, height: 0.1 }, confidence: 0.5 },
        ] },
        { track_id: 2, label: 'dog', positions: [
            { frame_index: 1, time: 1, bbox: { x: 0, y: 0, width: 0.1, height: 0.1 }, confidence: 0.6 },
        ] },
    ],
};

let saves;
let tracker;
let assistant;
let tooltip;

beforeEach(() => {
    document.head.innerHTML = '';
    document.body.innerHTML = MARKUP;
    fetch.mockReset();
    saves = [];
    tracker = makeTracker(saves);
    assistant = new VisualAIAssistantManager({
        annotationType: 'video_annotation',
        annotationId: 0,
        annotationManager: {
            container: document.querySelector('.video-annotation-container'),
            trackingManager: tracker,
            config: { schemaName: 'clip', labels: [{ name: 'car', color: '#112233' }] },
        },
    });
    tooltip = document.querySelector('.ai-tooltip-container');
});

test('the Classify button asks for frame_classification and shows the label', async () => {
    respondWith({ suggested_label: 'car', confidence: 0.75, reasoning: 'Wheels.' });
    click('frame_classification');
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain('aiAssistant=frame_classification');
    expect(tooltip.style.display).toBe('block');
    expect(tooltip.textContent).toContain('car');
    expect(tooltip.textContent).toContain('75%');
});

test('the Track button asks for tracking_suggestion', async () => {
    respondWith({ tracks: [] });
    click('tracking_suggestion');
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain('aiAssistant=tracking_suggestion');
});

test('suggested tracks are listed for review and not added yet', async () => {
    respondWith(TRACKS);
    click('tracking_suggestion');
    await settle();
    expect(Object.keys(tracker.tracks)).toHaveLength(0);
    const rows = tooltip.querySelectorAll('.track-suggestion');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain('car');
    expect(rows[0].textContent).toContain('2 keyframes');
    expect(document.querySelector('.suggestion-count').textContent).toBe('2 suggestions');
    expect(saves).toHaveLength(0);
});

test('accepting a track adds it to the tracker in the saved shape', async () => {
    respondWith(TRACKS);
    click('tracking_suggestion');
    await settle();
    tooltip.querySelector('[data-decision="accept"]').click();

    const tracks = Object.values(tracker.tracks);
    expect(tracks).toHaveLength(1);
    const track = tracks[0];
    expect(track.label).toBe('car');
    expect(track.color).toBe('#112233');
    // Times 0 s and 2 s at the tracker's 10 fps.
    expect(Object.keys(track.keyframes).map(Number).sort((a, b) => a - b)).toEqual([0, 20]);
    const kf = track.keyframes[20];
    expect(kf.bboxNorm).toEqual({ x: 0.5, y: 0.2, width: 0.25, height: 0.25 });
    expect(kf.source).toBe('ai');
    expect(kf.ai_model).toBe('vision-model');
    expect(kf.confidence).toBe(0.8);
    expect(track.startFrame).toBe(0);
    expect(track.endFrame).toBe(20);
    // The tracker placed it in its canvas pixels when it drew.
    expect(kf.bbox).toEqual({ x: 400, y: 80, width: 200, height: 100 });
    // And it was saved.
    const saved = saves[saves.length - 1];
    expect(Object.values(saved)[0].keyframes[20].bboxNorm.x).toBeCloseTo(0.5);
    // One left to decide.
    expect(tooltip.querySelectorAll('.track-suggestion')).toHaveLength(1);
    expect(assistant.suggestions).toHaveLength(1);
});

test('rejecting a track adds nothing', async () => {
    respondWith(TRACKS);
    click('tracking_suggestion');
    await settle();
    // The list redraws after each decision, so find the button each time.
    tooltip.querySelector('[data-decision="reject"]').click();
    tooltip.querySelector('[data-decision="reject"]').click();
    expect(Object.keys(tracker.tracks)).toHaveLength(0);
    expect(assistant.suggestions).toHaveLength(0);
    expect(tooltip.style.display).toBe('none');
});

test('Accept All adds every suggested track', async () => {
    respondWith(TRACKS);
    click('tracking_suggestion');
    await settle();
    click('accept-all');
    expect(Object.values(tracker.tracks).map(t => t.label).sort()).toEqual(['car', 'dog']);
});

test('an empty answer says so', async () => {
    respondWith({ tracks: [] });
    click('tracking_suggestion');
    await settle();
    expect(tooltip.style.display).toBe('block');
    expect(tooltip.textContent).toContain('No object tracks were suggested');
});

test('pending tracks are drawn dashed on the video near their times', async () => {
    respondWith(TRACKS);
    click('tracking_suggestion');
    await settle();
    tracker.video.currentTime = 2.2;
    tracker.ctx.calls.length = 0;
    tracker.renderOverlay();
    const rects = tracker.ctx.calls.filter(c => c[0] === 'strokeRect').map(c => c[1]);
    // car at 2 s; dog's only position (1 s) is more than 0.5 s away.
    expect(rects).toEqual([[400, 80, 200, 100]]);
    expect(tracker.ctx.calls.some(c => c[0] === 'setLineDash' && c[1][0].length)).toBe(true);
});

test('without a tracker the Accept button is disabled', async () => {
    assistant.annotationManager.trackingManager = null;
    respondWith(TRACKS);
    click('tracking_suggestion');
    await settle();
    expect(tooltip.querySelector('[data-decision="accept"]').disabled).toBe(true);
});

test('trackPositionAt picks the nearest position within half the gap', () => {
    const at = VisualAIAssistantManager.trackPositionAt;
    const positions = [{ time: 0 }, { time: 1 }, { time: 5 }];
    expect(at(positions, 0.4).time).toBe(0);
    expect(at(positions, 0.6).time).toBe(1);
    expect(at(positions, 3)).toBeNull();
    expect(at([], 1)).toBeNull();
});
