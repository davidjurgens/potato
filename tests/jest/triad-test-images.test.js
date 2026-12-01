/**
 * triad_test image items. An item may carry a picture; its name stays the
 * identity (the design, the stored answer), and is the picture's alt text.
 * `show_names: false` hides the caption but keeps the alt. A picture whose
 * URL is not http(s), data:image/ or a path on this server is not loaded.
 *
 * The markup is the generator's own (rendered with python); the script is
 * the triad-test.js that ships.
 */

const path = require('path');
const {execFileSync} = require('child_process');
const {loadStatic, flush} = require('./misc-collab-harness');

const REPO = path.join(__dirname, '..', '..');

function render(scheme) {
    const code = `
import json, sys
from potato.server_utils.schemas.triad_test import generate_triad_test_layout
html, _ = generate_triad_test_layout(json.loads(sys.argv[1]))
sys.stdout.write(html)
`;
    return execFileSync('python', ['-c', code, JSON.stringify(scheme)],
        {cwd: REPO, encoding: 'utf8', stdio: ['pipe', 'pipe', 'ignore']});
}

function boot(scheme, {stored, item} = {}) {
    document.body.innerHTML = '<input type="hidden" id="instance_id" value="item-1">' + render(scheme);
    if (stored) {
        const h = document.querySelector('.triad-test-input');
        h.value = stored;
        h.setAttribute('data-server-set', 'true');
    }
    window.config = {username: 'ana'};
    window.fetch = jest.fn(() => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve(item || {})}));
    delete window.PotatoTriadDesign;
    delete window.PotatoTriadTest;
    loadStatic('triad-design.js');
    loadStatic('triad-test.js');
}

const shown = () => Array.from(document.querySelectorAll('.tt-option')).map((b) => {
    const img = b.querySelector('.tt-image');
    const caption = b.querySelector('.tt-item');
    return {name: caption.textContent, src: img.hidden ? null : img.getAttribute('src'),
            alt: img.getAttribute('alt'), caption: !caption.hidden};
});

const DOGS = [
    {name: 'beagle', image: 'https://example.org/beagle.jpg'},
    {name: 'collie', image: '/media/collie.png'},
    {name: 'pug', image: 'data:image/png;base64,iVBORw0KGgo='},
    {name: 'husky', image: 'javascript:alert(1)'},
];
const SCHEME = {annotation_type: 'triad_test', name: 'dogs', description: 'Dogs', labels: DOGS};

afterEach(() => { delete window.config; });

test('config labels show their pictures, with the name as alt text and caption', async () => {
    boot(SCHEME);
    await flush();
    const options = shown();
    expect(options).toHaveLength(3);
    options.forEach((o) => {
        if (o.name === 'husky') {
            // Refused by the generator: the name is shown, no picture is loaded.
            expect(o.src).toBeNull();
        } else {
            expect(o.src).toBe(DOGS.find((d) => d.name === o.name).image);
            expect(o.alt).toBe(o.name);
        }
        expect(o.caption).toBe(true);
    });
});

test('show_names: false hides the caption under a picture, keeps the alt text', async () => {
    boot({...SCHEME, show_names: false});
    await flush();
    shown().forEach((o) => {
        if (o.src) {
            expect(o.caption).toBe(false);
            expect(o.alt).toBe(o.name);
        } else {
            expect(o.caption).toBe(true);       // no picture: the name is all there is
        }
    });
});

test('the stored answer holds names, never URLs', async () => {
    boot(SCHEME);
    await flush();
    document.querySelector('.tt-option').click();
    const answer = JSON.parse(document.querySelector('.triad-test-input').value);
    const names = new Set(DOGS.map((d) => d.name));
    answer.triads.forEach((t) => t.filter((x) => x !== null).forEach((x) => expect(names.has(x)).toBe(true)));
});

test('items_field entries carry pictures too, also on a restored answer', async () => {
    const item = {items: [{name: 'oak', image: '/media/oak.jpg'}, {name: 'elm', image: 'file:///etc/passwd'},
                          'ash']};
    const scheme = {annotation_type: 'triad_test', name: 'trees', description: 'Trees', items_field: 'items'};
    boot(scheme, {item});
    await flush();
    await flush();
    const fresh = shown();
    expect(fresh.find((o) => o.name === 'oak').src).toBe('/media/oak.jpg');
    expect(fresh.find((o) => o.name === 'elm').src).toBeNull();
    expect(fresh.find((o) => o.name === 'ash').src).toBeNull();

    boot(scheme, {item, stored: JSON.stringify({design: 'complete', triads: [['ash', 'oak', 'elm', null]]})});
    expect(shown().find((o) => o.name === 'oak').src).toBeNull();     // before the item arrives
    await flush();
    await flush();
    expect(shown().find((o) => o.name === 'oak').src).toBe('/media/oak.jpg');
});
