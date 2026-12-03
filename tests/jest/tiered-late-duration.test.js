/**
 * tiered_annotation: media whose duration arrives after the 30 s wait.
 *
 * initialize() waits up to 30 s for the media's metadata and then carries on
 * with duration 0, drawing every tier and the zoomed view against it. A slow
 * file, or a tab in the background (Chrome defers media loads there), can load
 * after that, and nothing redrew: restored annotations sat far from their
 * times until playback started. The REAL initialize() runs here, with fake
 * timers; only the instance-data wait and Peaks are stubbed.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '..', '..', 'potato', 'static');

// Generator output (schemas/tiered_annotation.py), as in tiered-collab.test.js.
const MARKUP = `
<form id="tiers" class="annotation-form tiered-annotation-container" data-annotation-type="tiered_annotation" data-schema-name="tiers" data-grid-columns="1"
      action="javascript:void(0)"
      data-annotation-type="tiered_annotation"
      data-schema-name="tiers">
    <fieldset schema="tiers">
        <legend>Tiers</legend>
        <div class="tiered-media-panel" id="media-panel-tiers">
        <audio id="media-tiers" class="tiered-media-player tiered-audio-player" controls preload="metadata"></audio>
        </div>
        <div class="tier-toolbar" id="tier-toolbar-tiers">
            <div class="tier-toolbar-left">
                <select class="tier-select" id="tier-select-tiers">
                    <option value="words">words</option>
                    <option value="notes">notes</option>
                </select>
            </div>
            <div class="tier-toolbar-center">
                <div class="label-buttons-container" id="labels-tiers"></div>
            </div>
            <div class="time-display" id="time-display-tiers">
                <span class="current-time">00:00.000</span>
                <span class="total-time">00:00.000</span>
            </div>
        </div>
        <div class="tiered-timeline-container" id="timeline-container-tiers">
            <div class="waveform-overview-container">
                <div class="waveform-overview" id="overview-tiers"></div>
            </div>
            <div class="zoomed-timeline-container" id="zoomed-container-tiers">
                <span class="zoomed-timeline-range" id="zoomed-range-tiers">0:00 - 0:10</span>
                <div class="zoomed-waveform" id="zoomview-tiers"></div>
                <div class="zoomed-timeline-scroll" id="zoomed-scroll-tiers">
                    <canvas class="zoomed-timeline-canvas" id="zoomed-canvas-tiers"></canvas>
                </div>
                <div class="zoomed-timeline-controls">
                    <button type="button" id="zoomed-left-tiers" title="Scroll left"></button>
                    <input type="range" class="zoomed-timeline-slider" id="zoomed-slider-tiers" min="0" max="100" value="0">
                    <button type="button" id="zoomed-right-tiers" title="Scroll right"></button>
                </div>
            </div>
            <div class="tier-rows-container" id="tier-rows-tiers">
                <div class="tier-row" data-tier="words" data-tier-type="independent" style="height: 50px;">
                    <div class="tier-canvas-container"><canvas class="tier-canvas" id="tier-canvas-tiers-words"></canvas></div>
                </div>
                <div class="tier-row" data-tier="notes" data-tier-type="independent" style="height: 50px;">
                    <div class="tier-canvas-container"><canvas class="tier-canvas" id="tier-canvas-tiers-notes"></canvas></div>
                </div>
            </div>
            <div class="time-axis" id="time-axis-tiers"></div>
        </div>
        <div class="tiered-annotation-list-panel">
            <div class="annotation-list" id="annotation-list-tiers"></div>
        </div>
        <input type="hidden" name="tiers"
               id="input-tiers"
               class="annotation-data-input" value="">
    </fieldset>
</form>`;

const TIERS = [
    { name: 'words', tier_type: 'independent', parent_tier: null, constraint_type: 'none', point: false,
      labels: [{ name: 'W', color: '#4ECDC4' }] },
    { name: 'notes', tier_type: 'independent', parent_tier: null, constraint_type: 'none', point: false,
      labels: [{ name: 'N', color: '#FF6B6B' }] },
];


// jsdom has no canvas.
HTMLCanvasElement.prototype.getContext = function () {
    return new Proxy({}, {
        get(target, key) {
            if (key in target) return target[key];
            if (key === 'measureText') return () => ({ width: 0 });
            return () => {};
        },
        set(target, key, value) { target[key] = value; return true; },
    });
};

// eslint-disable-next-line no-new-func
new Function(fs.readFileSync(path.join(STATIC, 'tiered-annotation.js'), 'utf8'))();

let duration;
async function boot() {
    document.body.innerHTML = MARKUP;
    const form = document.getElementById('tiers');
    const media = document.getElementById('media-tiers');
    duration = NaN;
    Object.defineProperty(media, 'duration', { configurable: true, get: () => duration });
    Object.defineProperty(media, 'readyState', { configurable: true, get: () => (isNaN(duration) ? 0 : 1) });
    media.load = () => {};
    const m = new window.TieredAnnotationManager(form, {
        schemaName: 'tiers', mediaType: 'audio', sourceField: 'audio_url',
        tiers: [{ name: 'words', tier_type: 'independent', parent_tier: null,
                  constraint_type: 'none', point: false, labels: [{ name: 'W', color: '#4ECDC4' }] }],
    });
    m._waitForInstanceData = () => Promise.resolve();
    m._getMediaUrl = () => '/media/long-recording.wav';
    m._initializePeaks = () => Promise.resolve();
    const done = m.initialize();
    await Promise.resolve();
    jest.advanceTimersByTime(30000);   // the metadata wait gives up
    await done;
    return { m, media };
}

beforeEach(() => { jest.useFakeTimers(); });
afterEach(() => { jest.useRealTimers(); });

test('a duration that arrives after the wait gave up redraws the tiers and the zoomed view', async () => {
    const { m, media } = await boot();
    expect(m.mediaMetadata.duration).toBe(0);
    const tiers = jest.spyOn(m, '_renderAllTiers');
    const zoomed = jest.spyOn(m, '_updateZoomedView');

    duration = 600;
    media.dispatchEvent(new Event('loadedmetadata'));

    expect(m.mediaMetadata.duration).toBe(600);
    expect(tiers).toHaveBeenCalled();
    expect(zoomed).toHaveBeenCalled();
});

test('a load that succeeded is not reported as timed out 30 s later', async () => {
    document.body.innerHTML = MARKUP;
    const media = document.getElementById('media-tiers');
    Object.defineProperty(media, 'duration', { configurable: true, get: () => 600 });
    Object.defineProperty(media, 'readyState', { configurable: true, get: () => 1 });
    const m = new window.TieredAnnotationManager(document.getElementById('tiers'), {
        schemaName: 'tiers', mediaType: 'audio', sourceField: 'audio_url', tiers: [] });
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    Object.defineProperty(media, 'readyState', { configurable: true, get: () => 0 });
    const waiting = m._waitForMediaMetadata();
    Object.defineProperty(media, 'readyState', { configurable: true, get: () => 1 });
    media.dispatchEvent(new Event('loadedmetadata'));
    await waiting;
    jest.advanceTimersByTime(30000);
    expect(warn.mock.calls.filter((c) => String(c[0]).includes('timeout'))).toEqual([]);
    warn.mockRestore();
});
