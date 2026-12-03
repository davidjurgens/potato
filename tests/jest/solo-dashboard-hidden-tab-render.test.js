/**
 * Solo dashboard: a chart whose data arrives while its tab is hidden.
 *
 * The confusion and disagreement charts size themselves from the container's
 * clientWidth. Switch to the Confusion tab, switch away before its fetch
 * resolves, and the heatmap was drawn against the hidden panel's width of 0.
 * The tab was then marked loaded, so returning to it never drew it again: the
 * annotator saw an empty or collapsed chart until the page was reloaded.
 *
 * jsdom has no layout, so clientWidth is stubbed the way a browser reports it:
 * 0 while the panel is display:none, its width once the panel is shown.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '../../potato/static');
const SHOWN_WIDTH = 800;

function loadScript(rel, ...exportNames) {
  const src = fs.readFileSync(path.join(STATIC, rel), 'utf8');
  const exports = exportNames.map((n) => `window.${n} = ${n};`).join('\n');
  // eslint-disable-next-line no-eval
  (0, eval)(src + '\n' + exports);
}

beforeAll(() => {
  loadScript('vendor/d3-7.9.0.min.js');
  window.d3 = global.d3 || window.d3;
  loadScript('js/solo-dashboard.js', 'SoloDashboard');
});

function renderPage() {
  document.body.innerHTML = `
    <button class="solo-tab active" data-tab="overview">Overview</button>
    <button class="solo-tab" data-tab="confusion">Confusion</button>
    <div class="solo-tab-content active" id="tab-overview"></div>
    <div class="solo-tab-content" id="tab-confusion">
      <span id="confusion-total-disagreements"></span>
      <span id="confusion-distinct-patterns"></span>
      <span id="confusion-top-pattern"></span><span id="confusion-top-count"></span>
      <div id="confusion-heatmap"></div>
      <div id="label-accuracy-rows"></div>
      <table><tbody id="confusion-patterns-body"></tbody></table>
    </div>`;
  const heatmap = document.getElementById('confusion-heatmap');
  Object.defineProperty(heatmap, 'clientWidth', {
    configurable: true,
    get: () => (heatmap.closest('.solo-tab-content').classList.contains('active')
      ? SHOWN_WIDTH : 0),
  });
  return heatmap;
}

const CONFUSION = {
  enabled: true,
  total_disagreements: 3,
  patterns: [{predicted_label: 'pos', actual_label: 'neg', count: 3, percent: 100}],
  matrix_data: {
    labels: ['pos', 'neg'],
    cells: [{predicted: 'pos', actual: 'neg', count: 3}],
    max_count: 3,
    label_accuracy: {},
  },
};

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const click = (tab) => document.querySelector(`.solo-tab[data-tab="${tab}"]`).click();

test('a heatmap whose data arrives while its tab is hidden is drawn when the tab is shown', async () => {
  const heatmap = renderPage();
  let resolveFetch;
  global.fetch.mockImplementation(() => new Promise((resolve) => { resolveFetch = resolve; }));
  const dash = new window.SoloDashboard();
  dash._initTabs();

  click('confusion');            // starts the fetch
  click('overview');             // the annotator moves on before it resolves
  resolveFetch({ok: true, json: async () => CONFUSION});
  await flush();
  click('confusion');            // and comes back
  await flush();

  const svg = heatmap.querySelector('svg');
  expect(svg).not.toBeNull();
  expect(Number(svg.getAttribute('width'))).toBe(SHOWN_WIDTH);
});

test('a heatmap whose data arrives while its tab is showing is drawn straight away', async () => {
  const heatmap = renderPage();
  global.fetch.mockResolvedValue({ok: true, json: async () => CONFUSION});
  const dash = new window.SoloDashboard();
  dash._initTabs();

  click('confusion');
  await flush();

  const svg = heatmap.querySelector('svg');
  expect(svg).not.toBeNull();
  expect(Number(svg.getAttribute('width'))).toBe(SHOWN_WIDTH);
});
