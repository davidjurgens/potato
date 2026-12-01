/**
 * window.potatoMediaUrl: a bare media name on the page, looked up in the
 * server's `[data-media-hrefs]` map before a widget loads it.
 *
 * Without it `clip.webm` resolved against /annotate and the video player
 * requested /clip.webm.
 */
require('../../potato/static/instance-fields.js');

function page(hrefs) {
    document.body.innerHTML =
        '<div id="instance-json-data" data-instance-json="{}"></div>';
    if (hrefs !== undefined) {
        document.getElementById('instance-json-data')
            .setAttribute('data-media-hrefs', JSON.stringify(hrefs));
    }
}

describe('potatoMediaUrl', () => {
    test('a listed bare name comes back as its /media/ URL', () => {
        page({ 'clip.webm': '/media/clip.webm' });
        expect(window.potatoMediaUrl('clip.webm')).toBe('/media/clip.webm');
        expect(window.potatoMediaUrl(' clip.webm\n')).toBe('/media/clip.webm');
    });

    test('anything not listed is returned unchanged', () => {
        page({ 'clip.webm': '/media/clip.webm' });
        expect(window.potatoMediaUrl('https://x.org/a.webm')).toBe('https://x.org/a.webm');
        expect(window.potatoMediaUrl('/media/other.webm')).toBe('/media/other.webm');
        expect(window.potatoMediaUrl('toString')).toBe('toString');
    });

    test('a page without the map, or with a broken one, changes nothing', () => {
        page();
        expect(window.potatoMediaUrl('clip.webm')).toBe('clip.webm');
        document.getElementById('instance-json-data')
            .setAttribute('data-media-hrefs', '{not json');
        const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
        expect(window.potatoMediaUrl('clip.webm')).toBe('clip.webm');
        warn.mockRestore();
        expect(window.potatoMediaUrl(null)).toBe(null);
    });

    test('the map is read fresh, so the next item gets its own', () => {
        page({ 'a.webm': '/media/a.webm' });
        expect(window.potatoMediaUrl('a.webm')).toBe('/media/a.webm');
        page({ 'b.webm': '/media/b.webm' });
        expect(window.potatoMediaUrl('a.webm')).toBe('a.webm');
        expect(window.potatoMediaUrl('b.webm')).toBe('/media/b.webm');
    });
});
