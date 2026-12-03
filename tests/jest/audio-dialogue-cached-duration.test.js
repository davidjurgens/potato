/**
 * audio_dialogue display: the total duration of a clip whose metadata loaded
 * before the script bound its listeners.
 *
 * The <audio preload="metadata"> is server-rendered, and audio-dialogue.js
 * binds at DOMContentLoaded. A cached file (a reload, or Previous) can fire
 * `loadedmetadata` before that, and the event does not fire again, so the
 * clock read "0:00 / 0:00" for the whole item.
 */

const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
  path.join(__dirname, '../../potato/static/audio-dialogue.js'), 'utf8');

// jsdom has no CSS.escape; the script uses it to look up speaker inputs.
if (typeof global.CSS === 'undefined' || !global.CSS.escape) {
  global.CSS = {escape: (s) => String(s).replace(/[^\w-]/g, (c) => '\\' + c)};
}

function renderPage({readyState, duration}) {
  document.body.innerHTML = `
    <div class="audio-dialogue" data-field-key="call">
      <audio id="ad-audio-call" class="ad-audio" preload="metadata" src="/media/call.wav"></audio>
      <span class="ad-clock" data-field-key="call"><span class="ad-cur">0:00</span> / <span class="ad-dur">0:00</span></span>
    </div>`;
  const audio = document.getElementById('ad-audio-call');
  Object.defineProperty(audio, 'readyState', {configurable: true, get: () => readyState});
  Object.defineProperty(audio, 'duration', {configurable: true, get: () => duration});
  return audio;
}

function boot() {
  // document.readyState is 'complete' under jest, so the script inits at once.
  // eslint-disable-next-line no-eval
  (0, eval)(SRC);
}

const dur = () => document.querySelector('.ad-dur').textContent;

test('a clip whose metadata loaded before the script ran shows its duration', () => {
  renderPage({readyState: 1, duration: 95});
  boot();
  expect(dur()).toBe('1:35');
});

test('a clip whose metadata arrives later shows its duration when it does', () => {
  const audio = renderPage({readyState: 0, duration: NaN});
  boot();
  expect(dur()).toBe('0:00');
  Object.defineProperty(audio, 'duration', {configurable: true, get: () => 95});
  audio.dispatchEvent(new Event('loadedmetadata'));
  expect(dur()).toBe('1:35');
});
