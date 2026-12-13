/**
 * Solo dashboard: the "Prompt changes awaiting review" panel.
 *
 * A legacy refinement cycle with auto_apply_suggestions off used to stop in
 * awaiting_approval with its suggestions dropped and nothing on the status
 * page to approve them. The panel lists /solo/api/refinement/pending (both
 * kinds) with Approve and Reject. Suggestion text is model output, so it must
 * land as text.
 */

const fs = require('fs');
const path = require('path');

const STATIC = path.join(__dirname, '../../potato/static');

function loadScript(rel, ...exportNames) {
  const src = fs.readFileSync(path.join(STATIC, rel), 'utf8');
  const exports = exportNames.map((n) => `window.${n} = ${n};`).join('\n');
  // eslint-disable-next-line no-eval
  (0, eval)(src + '\n' + exports);
}

const HOSTILE = '<img src=x onerror="window.__pwned=1">"\'&';

beforeAll(() => loadScript('js/solo-dashboard.js', 'SoloDashboard'));

function renderPanel() {
  document.body.innerHTML = `
    <section id="pending-refinements" hidden>
      <p id="pending-refinements-status"></p>
      <div id="pending-refinements-list"></div>
    </section>`;
  return Object.create(window.SoloDashboard.prototype);
}

const LEGACY = {
  kind: 'legacy_guidelines', cycle_number: 2, strategy: 'focused_edit',
  prompt_version_before: 3, suggestions: [HOSTILE, 'Hedged praise is neutral.'],
};
const VALIDATED = {
  kind: 'validated_candidate', strategy: 'validated_focused_edit',
  val_baseline_accuracy: 0.5, val_candidate_accuracies: { 0: 0.7 }, val_sample_size: 10,
  applied_candidate: { kind: 'prompt_edit', payload: { new_prompt_text: HOSTILE }, rationale: HOSTILE },
};

// tests/jest/setup.js installs a global fetch mock; put it back after each test.
let savedFetch;
beforeEach(() => { savedFetch = global.fetch; });
afterEach(() => { delete window.__pwned; global.fetch = savedFetch; });

test('hidden when nothing is pending', () => {
  const dash = renderPanel();
  dash._renderPendingRefinements({ pending: [] });
  expect(document.getElementById('pending-refinements').hidden).toBe(true);
});

test('lists both kinds, with model text as text', () => {
  const dash = renderPanel();
  dash._renderPendingRefinements({ pending: [LEGACY, VALIDATED] });
  const section = document.getElementById('pending-refinements');
  expect(section.hidden).toBe(false);
  const cards = section.querySelectorAll('.pending-refinement');
  expect(cards.length).toBe(2);
  expect(section.querySelector('img')).toBeNull();
  expect(window.__pwned).toBeUndefined();
  const items = Array.from(cards[0].querySelectorAll('li')).map((li) => li.textContent);
  expect(items).toEqual([HOSTILE, 'Hedged praise is neutral.']);
  expect(cards[0].querySelector('h4').textContent).toContain('cycle 2');
  expect(cards[1].querySelector('pre').textContent).toBe(HOSTILE);
  expect(cards[1].querySelector('.pending-meta').textContent).toContain('50% → 70%');
  // No inline handlers: buttons are wired with listeners.
  section.querySelectorAll('button').forEach((b) => expect(b.getAttribute('onclick')).toBeNull());
});

test('Approve posts the entry index, then reloads the list', async () => {
  const dash = renderPanel();
  dash._loadRefinementStatus = jest.fn();
  dash._loadPendingRefinements = jest.fn();
  dash._renderPendingRefinements({ pending: [LEGACY, VALIDATED] });
  global.fetch = jest.fn().mockResolvedValue({
    ok: true, json: async () => ({ success: true, new_prompt_version: 4 }),
  });
  const approve = document.querySelectorAll('.pending-refinement')[1].querySelector('.btn-approve');
  approve.click();
  await new Promise((r) => setTimeout(r, 0));
  expect(global.fetch).toHaveBeenCalledWith('/solo/api/refinement/approve', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ index: 1 }),
  }));
  expect(document.getElementById('pending-refinements-status').textContent).toBe('Applied as prompt v4.');
  expect(dash._loadPendingRefinements).toHaveBeenCalled();
});

test('a refused review shows the server error', async () => {
  const dash = renderPanel();
  dash._loadRefinementStatus = jest.fn();
  dash._loadPendingRefinements = jest.fn();
  dash._renderPendingRefinements({ pending: [LEGACY] });
  global.fetch = jest.fn().mockResolvedValue({
    ok: false, status: 400, json: async () => ({ success: false, error: 'Invalid index' }),
  });
  document.querySelector('.btn-reject').click();
  await new Promise((r) => setTimeout(r, 0));
  expect(global.fetch.mock.calls[0][0]).toBe('/solo/api/refinement/reject');
  expect(document.getElementById('pending-refinements-status').textContent).toBe('Error: Invalid index');
});

test('sends the entry it showed, so a moved list is refused', async () => {
  const dash = renderPanel();
  dash._loadRefinementStatus = jest.fn();
  dash._loadPendingRefinements = jest.fn();
  dash._renderPendingRefinements({ pending: [Object.assign({ created_at: '2026-12-13T10:00:00' }, LEGACY)] });
  global.fetch = jest.fn().mockResolvedValue({
    ok: false, status: 409,
    json: async () => ({ success: false, conflict: true, error: 'The list of pending changes moved; reload and try again' }),
  });
  document.querySelector('.btn-approve').click();
  await new Promise((r) => setTimeout(r, 0));
  expect(JSON.parse(global.fetch.mock.calls[0][1].body)).toEqual({ index: 0, created_at: '2026-12-13T10:00:00' });
  expect(document.getElementById('pending-refinements-status').textContent)
    .toBe('Error: The list of pending changes moved; reload and try again');
});
