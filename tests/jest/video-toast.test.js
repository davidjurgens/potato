/**
 * A new video toast replaces the one on screen.
 *
 * Arming a point and placing it shows two toasts within a second. Both were
 * appended at the same fixed position, so the second drew over the first and
 * neither could be read.
 */
const VideoAnnotationManager = require('../../potato/static/video-annotation.js');

describe('VideoAnnotationManager._showToast', () => {
    beforeEach(() => { jest.useFakeTimers(); document.body.innerHTML = '<div id="c"></div>'; });
    afterEach(() => jest.useRealTimers());

    test('a second message replaces the first', () => {
        const self = { container: document.getElementById('c') };
        VideoAnnotationManager.prototype._showToast.call(self, 'Click the video');
        VideoAnnotationManager.prototype._showToast.call(self, 'Point marked');
        const toasts = self.container.querySelectorAll('.video-annotation-toast');
        expect(toasts).toHaveLength(1);
        expect(toasts[0].textContent).toBe('Point marked');
        expect(toasts[0].getAttribute('role')).toBe('status');
    });
});
