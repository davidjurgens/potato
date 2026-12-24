/**
 * Values from a stored answer stay data on the page.
 *
 * In a live session every member's page draws the team's answer, so an id or
 * colour one member stores is rendered on the others' pages. These lists put
 * such values into innerHTML: link and span ids (inside quoted attributes and,
 * before the fix, inside inline onclick="...('id')" handlers), coreference
 * chain ids and colours, and object-track ids, colours and interpolation names.
 * The escape helpers they used left quotes alone.
 */

const fs = require('fs');
const path = require('path');

require('../../potato/static/span-selectors.js');
require('../../potato/static/coreference-manager.js');

const HOSTILE = `x'" onmouseover="window.__xss=1" data-x='`;
const TAG = '"><img src=x onerror="window.__xss=1"><i title="';

function extract(file, names) {
    const src = fs.readFileSync(path.join(__dirname, '..', '..', 'potato', 'static', file), 'utf8');
    const bodies = names.map((name) => {
        const m = new RegExp(`\\n    (async )?${name}\\(`).exec(src);
        if (!m) throw new Error(`${name}() not found in ${file}`);
        const start = m.index + 1;
        const open = src.indexOf('{', start);
        let depth = 0;
        for (let j = open; j < src.length; j++) {
            if (src[j] === '{') depth++;
            else if (src[j] === '}' && --depth === 0) return src.slice(start, j + 1);
        }
        throw new Error(`unbalanced ${name}()`);
    });
    // eslint-disable-next-line no-new-func
    return new Function(`return {${bodies.join(',')}};`)();
}

/** Nothing on the page carries an event-handler attribute or an injected image. */
function injected(root) {
    const bad = [];
    root.querySelectorAll('*').forEach((el) => {
        for (const attr of el.attributes) {
            if (/^on/i.test(attr.name)) bad.push(`${el.tagName}[${attr.name}]`);
        }
        if (el.tagName === 'IMG') bad.push('IMG');
    });
    return bad;
}

describe('span links', () => {
    function manager(links) {
        document.body.innerHTML = '<div id="list"></div><div id="slots"></div>';
        return Object.assign(extract('span-link-manager.js',
            ['updateLinkList', 'updateUI', 'renderSlotsOrGuidance', 'escapeHtml', 'truncateText']), {
            schemaName: 'links', links, linkTypeConfig: { causes: { color: '#dc2626', directed: true } },
            linkList: document.getElementById('list'),
            selectedSpansDisplay: document.getElementById('slots'),
            isLinkMode: true, currentLinkType: 'causes',
            spanOverlayCount: () => 1, spanLabelById: () => 'span', canCreateLink: () => false,
            flashLink: jest.fn(), deleteLink: jest.fn(), deselectSpan: jest.fn(),
        });
    }

    test("a link's id and type stay inside their attributes, and its buttons still work", () => {
        const m = manager([{ id: HOSTILE, link_type: HOSTILE, span_ids: ['a', 'b'], properties: {} }]);
        m.updateLinkList();
        expect(injected(document.body)).toEqual([]);
        const row = document.querySelector('.link-item');
        expect(row.dataset.linkId).toBe(HOSTILE);
        row.click();
        expect(m.flashLink).toHaveBeenCalledWith(HOSTILE);
        row.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        expect(m.flashLink).toHaveBeenCalledTimes(2);
        document.querySelector('.delete-link-btn').click();
        expect(m.deleteLink).toHaveBeenCalledWith(HOSTILE);
        expect(m.flashLink).toHaveBeenCalledTimes(2);      // the delete click does not also locate
    });

    test("a selected span's id stays data, and Remove still removes it", () => {
        const m = manager([]);
        m.linkSlots = () => [{ head: 'From', role: 'source', labels: [],
                               filled: { id: TAG, label: 'PER', text: 'Ana' } }];
        m.updateUI();
        expect(injected(document.body)).toEqual([]);
        document.querySelector('.remove-span-btn').click();
        expect(m.deselectSpan).toHaveBeenCalledWith(TAG);
    });
});

describe('coreference chains', () => {
    const settle = () => new Promise((r) => setTimeout(r, 0));
    let m;
    afterEach(() => m && m.destroy());

    test("a teammate's chain id, colour and span list render as data", async () => {
        document.body.innerHTML = `
            <input type="hidden" id="instance_id" value="doc_1">
            <div class="coref-container" data-coref-config='${JSON.stringify(
                { schemaName: 'chains', spanSchema: 'mentions', entityTypes: [], allowSingletons: true })}'>
              <div id="chains_chain_list"></div><span id="chains_chain_count"></span>
              <input type="hidden" id="chains_chain_data" name="span_link:::chains" value="[]">
              <button id="chains_new_chain"></button><button id="chains_add_to_chain"></button>
              <button id="chains_merge_chains"></button><button id="chains_remove_mention"></button>
            </div>`;
        global.fetch = jest.fn(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({
            links: [
                { id: TAG, schema: 'chains', span_ids: { length: TAG }, properties: { color: TAG } },
                { id: 'c2', schema: 'chains', span_ids: ['a'], properties: { color: 'rgb("><img src=x onerror=alert`1`>)' } },
                { id: 'c3', schema: 'chains', span_ids: ['a', 'b'], properties: { color: '#123456' } },
            ] }) }));
        m = new window.CoreferenceManager(document.querySelector('.coref-container'));
        await settle();
        const list = document.getElementById('chains_chain_list');
        expect(list.querySelectorAll('.coref-chain-item')).toHaveLength(3);
        expect(injected(list)).toEqual([]);
        const items = list.querySelectorAll('.coref-chain-item');
        expect(items[0].dataset.chainId).toBe(TAG);
        expect(items[2].getAttribute('style')).toBe('--chain-color: #123456');
    });
});

test('a link with a non-string span text or non-array span ids still lists', () => {
    document.body.innerHTML = '<div id="list"></div>';
    const m = Object.assign(extract('span-link-manager.js', ['updateLinkList', 'escapeHtml', 'truncateText']), {
        schemaName: 'links', linkTypeConfig: {}, linkList: document.getElementById('list'),
        spanLabelById: () => 'span', flashLink: jest.fn(), deleteLink: jest.fn(),
        links: [{ id: 'l1', link_type: 'x', span_ids: ['a', 'b'], properties: { span_texts: [5, 'two'] } },
                { id: 'l2', link_type: 'y', span_ids: { length: 2 }, properties: {} }],
    });
    m.updateLinkList();
    expect(document.querySelectorAll('.link-item')).toHaveLength(2);
    expect(document.querySelector('.link-chip-text').textContent).toContain('5');
});
