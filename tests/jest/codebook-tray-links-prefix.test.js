/**
 * The codebook tray's page links honour the deployment URL prefix.
 *
 * The tray is built as an HTML string, which the URL-prefix shim does not
 * rewrite (it patches fetch and the links present at load). A bare
 * href="/codebook" therefore 404'd on a server mounted under a prefix.
 */

function buildPage() {
    document.body.innerHTML = `
        <input type="hidden" id="instance_id" value="inst-1">
        <div id="cb-panel"><div id="cb-tree"></div></div>
        <div id="cb-composer" hidden></div>
        <span id="cb-mode-hint"></span>`;
}

async function loadTray() {
    jest.resetModules();
    sessionStorage.clear();
    buildPage();
    const payload = { tree: [], labels: [], revision: 1, content_revision: 1,
                      mode: 'open', schemes: [] };
    global.fetch = jest.fn(() => Promise.resolve({
        ok: true, status: 200, json: () => Promise.resolve(payload),
    }));
    require('../../potato/static/codebook.js');
    window.CodebookPanel.onInstance();
    for (let i = 0; i < 5; i++) await new Promise(r => setTimeout(r, 0));
    return Array.from(document.querySelectorAll('.cb-fullpage-link'))
        .map(a => a.getAttribute('href'));
}

afterEach(() => { delete window.potatoUrl; });

test('links carry the prefix when one is configured', async () => {
    window.potatoUrl = p => '/study' + p;
    expect(await loadTray()).toEqual(['/study/codebook', '/study/codebook/segments', '/study/codebook/words']);
});

test('links are unchanged without a prefix helper', async () => {
    expect(await loadTray()).toEqual(['/codebook', '/codebook/segments', '/codebook/words']);
});
