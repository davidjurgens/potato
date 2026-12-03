/**
 * Video display: a playable video must not be reported as failed because the
 * failure check ran before the browser started loading it.
 *
 * The resource selection algorithm sets networkState to NETWORK_NO_SOURCE as
 * its first step, before it looks at the <source>. initMediaFailures() read
 * that as "every source failed", fetched the URL (which answered 200) and hid
 * the player behind "The video file was downloaded, but this browser cannot
 * play its format." It happened intermittently, went away on reload, and did
 * not happen with DevTools open, which changes the timing.
 */

const InstanceDisplayManager = require('../../potato/static/instance-display.js');

const NO_SOURCE = HTMLMediaElement.NETWORK_NO_SOURCE;
const LOADING = HTMLMediaElement.NETWORK_LOADING;
const RECHECK = InstanceDisplayManager.MEDIA_FAILURE_RECHECK_MS;

// Render the markup video_display.py produces, with the media state that a
// browser would report at the moment the manager is constructed.
function boot({networkState, error = null}) {
    document.body.innerHTML = `
        <div class="instance-display-container">
          <div class="display-field display-type-video" data-field-key="video" data-field-type="video">
            <div class="video-container" data-field-key="video">
              <video class="display-video" data-source-url="/media/clip.mp4" controls>
                <source src="/media/clip.mp4" type="video/mp4">
              </video>
            </div>
          </div>
        </div>`;
    const video = document.querySelector('video.display-video');
    const state = {networkState, error, readyState: HTMLMediaElement.HAVE_NOTHING};
    for (const key of Object.keys(state)) {
        Object.defineProperty(video, key, {get: () => state[key], configurable: true});
    }
    global.fetch.mockResolvedValue({ok: true, status: 206, body: null});
    new InstanceDisplayManager();
    return {video, state};
}

const flush = () => new Promise((resolve) => jest.requireActual('timers').setImmediate(resolve));
const note = () => document.querySelector('.video-error');

beforeEach(() => {
    jest.useFakeTimers();
    global.fetch.mockReset();
});

afterEach(() => {
    jest.useRealTimers();
});

describe('video load failure check at init', () => {
    test('does not report a video whose load has not started yet', async () => {
        const {video, state} = boot({networkState: NO_SOURCE});
        // The browser picks the <source> and starts loading.
        state.networkState = LOADING;
        video.dispatchEvent(new Event('loadstart'));
        jest.advanceTimersByTime(RECHECK);
        await flush();
        expect(global.fetch).not.toHaveBeenCalled();
        expect(note()).toBeNull();
        expect(video.hidden).toBe(false);
    });

    test('does not report a video that is still in NO_SOURCE before the recheck', async () => {
        const {video} = boot({networkState: NO_SOURCE});
        jest.advanceTimersByTime(RECHECK - 1);
        await flush();
        expect(global.fetch).not.toHaveBeenCalled();
        expect(video.hidden).toBe(false);
    });

    test('still reports a source that failed before the manager ran', async () => {
        const {video} = boot({networkState: NO_SOURCE});
        // Nothing starts: the <source> error fired before the listener existed.
        jest.advanceTimersByTime(RECHECK);
        await flush();
        expect(global.fetch).toHaveBeenCalledWith('/media/clip.mp4', expect.anything());
        expect(note()).not.toBeNull();
        expect(video.hidden).toBe(true);
    });

    test('reports a media error present at init straight away', async () => {
        const {video} = boot({networkState: NO_SOURCE, error: {code: 4}});
        await flush();
        expect(global.fetch).toHaveBeenCalled();
        expect(note().textContent).toMatch(/cannot play its format/);
        expect(video.hidden).toBe(true);
    });

    test('reports a <source> error that fires after init', async () => {
        const {video} = boot({networkState: LOADING});
        video.querySelector('source').dispatchEvent(new Event('error'));
        await flush();
        expect(note()).not.toBeNull();
    });
});
