/**
 * Admin dashboard: loadScript() settles when the script has loaded, not when
 * its <script> tag exists.
 *
 * The Embedding tab loads Plotly (~3 MB) on first visit. loadScript() resolved
 * at once for any src already in the DOM, so re-entering the tab while that
 * download was running went straight on to draw the chart and failed with
 * "Plotly is not defined". The function is taken from the template itself.
 */

const fs = require('fs');
const path = require('path');

const ADMIN = fs.readFileSync(
  path.join(__dirname, '../../potato/templates/admin.html'), 'utf8');

function extractFunction(source, name) {
  const start = source.indexOf(`function ${name}(`);
  if (start === -1) throw new Error(`${name}() not found in admin.html`);
  const open = source.indexOf('{', start);
  let depth = 0;
  for (let j = open; j < source.length; j++) {
    if (source[j] === '{') depth++;
    else if (source[j] === '}' && --depth === 0) return source.slice(start, j + 1);
  }
  throw new Error(`${name}() is not closed`);
}

let loadScript;
beforeEach(() => {
  document.head.innerHTML = '';
  // eslint-disable-next-line no-new-func
  loadScript = new Function(`${extractFunction(ADMIN, 'loadScript')}; return loadScript;`)();
});

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const tags = (src) => document.head.querySelectorAll(`script[src="${src}"]`);

function track(promise) {
  const state = {settled: null};
  promise.then(() => { state.settled = 'resolved'; }, () => { state.settled = 'rejected'; });
  return state;
}

test('a second call while the script is still downloading waits for it', async () => {
  const first = track(loadScript('/static/vendor/plotly.js'));
  const second = track(loadScript('/static/vendor/plotly.js'));
  await flush();
  expect(tags('/static/vendor/plotly.js')).toHaveLength(1);
  expect(second.settled).toBeNull();

  tags('/static/vendor/plotly.js')[0].dispatchEvent(new Event('load'));
  await flush();
  expect(first.settled).toBe('resolved');
  expect(second.settled).toBe('resolved');
});

test('a failed load rejects every waiter and is retried by the next call', async () => {
  const first = track(loadScript('/static/vendor/plotly.js'));
  const second = track(loadScript('/static/vendor/plotly.js'));
  tags('/static/vendor/plotly.js')[0].dispatchEvent(new Event('error'));
  await flush();
  expect(first.settled).toBe('rejected');
  expect(second.settled).toBe('rejected');
  expect(tags('/static/vendor/plotly.js')).toHaveLength(0);

  const retry = track(loadScript('/static/vendor/plotly.js'));
  expect(tags('/static/vendor/plotly.js')).toHaveLength(1);
  tags('/static/vendor/plotly.js')[0].dispatchEvent(new Event('load'));
  await flush();
  expect(retry.settled).toBe('resolved');
});
