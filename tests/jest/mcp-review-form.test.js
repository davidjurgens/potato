/**
 * The MCP review form (potato/mcp_server/app/review.html), driven in jsdom.
 *
 * Found by potato-skill in the ext-apps basic-host: changing an answer and
 * pressing Confirm, the primary button, stored the original proposal and
 * recorded it as confirmed, while the form still showed the change. Confirm
 * now saves what the form shows and turns off once an answer differs.
 */

const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(
  path.join(__dirname, '../../potato/mcp_server/app/review.html'), 'utf8');

const PROPOSAL = {
  instance_id: 'r09',
  untrusted_item: { text: 'The soup was fine, the service was not.' },
  rationale: 'Mostly positive words.',
  proposal: { sentiment: 'positive' },
  schemes: [{
    name: 'sentiment', question: 'Sentiment?', writable: true,
    answer: { kind: 'one label', labels: ['positive', 'mixed', 'negative'] },
  }],
};

// jsdom has no CSS.escape; the form uses it for scheme names in selectors.
if (typeof global.CSS === 'undefined') {
  global.CSS = { escape: (s) => String(s).replace(/["\\\]]/g, '\\$&') };
}

function load() {
  const sent = [];
  document.documentElement.innerHTML = HTML.replace(/<script>[\s\S]*<\/script>/, '');
  // window.parent is window at the top level, so the form's messages to its
  // host arrive here.
  window.postMessage = (msg) => { sent.push(msg); };
  const script = HTML.match(/<script>([\s\S]*)<\/script>/)[1];
  // eslint-disable-next-line no-new-func
  new Function(script)();
  const fromHost = (data) => window.dispatchEvent(
    new MessageEvent('message', { data, source: window }));
  return { sent, fromHost };
}

async function rendered() {
  const { sent, fromHost } = load();
  fromHost({ jsonrpc: '2.0', id: sent[0].id, result: {} });
  fromHost({ jsonrpc: '2.0', method: 'ui/notifications/tool-result',
             params: { structuredContent: PROPOSAL } });
  await Promise.resolve();
  const buttons = [...document.querySelectorAll('button')];
  return {
    sent, fromHost,
    confirm: buttons.find((b) => b.textContent === 'Confirm'),
    save: buttons.find((b) => b.textContent === 'Save my correction'),
    radio: (label) => document.querySelector(`input[value="${label}"]`),
  };
}

function lastCall(sent) {
  return sent.filter((m) => m.method === 'tools/call').pop();
}

describe('review form', () => {
  test('Confirm on an untouched proposal saves it as confirmed', async () => {
    const f = await rendered();
    expect(f.confirm.disabled).toBe(false);
    f.confirm.click();
    const call = lastCall(f.sent);
    expect(call.params.arguments.answers).toEqual({ sentiment: 'positive' });
    expect(call.params.arguments.review).toEqual({ status: 'confirmed' });
    expect(call.params.arguments.rationale).toBe('Mostly positive words.');
  });

  test('changing an answer turns Confirm off', async () => {
    const f = await rendered();
    f.radio('mixed').click();
    expect(f.confirm.disabled).toBe(true);
    expect(f.save.classList.contains('primary')).toBe(true);
    expect(document.getElementById('changed-note').hidden).toBe(false);
    f.radio('positive').click();
    expect(f.confirm.disabled).toBe(false);
  });

  test('a correction saves what the form shows, with the proposal beside it', async () => {
    const f = await rendered();
    f.radio('mixed').click();
    f.save.click();
    const args = lastCall(f.sent).params.arguments;
    expect(args.answers).toEqual({ sentiment: 'mixed' });
    expect(args.review).toEqual({
      status: 'corrected', proposed: { sentiment: 'positive' },
      proposed_rationale: 'Mostly positive words.' });
    // The machine's reason stays with the machine's answer.
    expect(args.rationale).toBeUndefined();
  });

  test('a message from another frame is ignored', async () => {
    const { sent, fromHost } = load();
    fromHost({ jsonrpc: '2.0', id: sent[0].id, result: {} });
    window.dispatchEvent(new MessageEvent('message', {
      data: { jsonrpc: '2.0', method: 'ui/notifications/tool-result',
              params: { structuredContent: PROPOSAL } },
      source: null }));
    expect(document.querySelector('button')).toBeNull();
  });
});
