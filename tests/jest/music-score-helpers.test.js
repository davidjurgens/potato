/**
 * @jest-environment jsdom
 *
 * music_score: the SVG Verovio writes carries text from the score (titles,
 * lyrics), so it passes through cleanSvg before it reaches the page; the
 * recording URL comes from item data; onsets come from Verovio's timemap.
 */

const { cleanSvg, safeAudioUrl, readTimemap } = require('../../potato/static/music-score.js');

const NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"';

test('cleanSvg drops scripts, foreign objects, handlers and outside links', () => {
    const svg = cleanSvg(`<svg ${NS} onload="alert(1)"><defs><path id="g1" d="M0 0"/></defs>
        <script>alert(2)</script>
        <foreignObject><div>x</div></foreignObject>
        <image href="https://evil.example/x.png"/>
        <a href="javascript:alert(3)"><text>Title</text></a>
        <g class="note" id="n1" onclick="alert(4)"><use xlink:href="#g1"/><use href="https://evil.example/s.svg#x"/></g>
    </svg>`);
    const html = svg.outerHTML;
    expect(html).not.toMatch(/script|foreignObject|<image|onload|onclick|javascript:|evil\.example/);
    // The link's text stays; in-document glyph references stay.
    expect(svg.querySelector('text').textContent).toBe('Title');
    expect(svg.querySelector('g.note use').getAttribute('xlink:href')).toBe('#g1');
});

test('cleanSvg drops colours and styles that would fetch a URL', () => {
    // As Verovio writes a score's MEI @color / MusicXML color: verbatim.
    const svg = cleanSvg(`<svg ${NS} xmlns:x="http://www.w3.org/1999/xlink">
        <style>#s rect {stroke: currentColor}</style>
        <style>g { fill: url(https://evil.example/css) }</style>
        <style>@import "https://evil.example/i.css";</style>
        <g class="note" id="n1" color="url(https://evil.example/n#x)" fill="url( 'https://evil.example/d#x')">
          <text><tspan fill="url(/admin/beacon#x)">a</tspan></text>
          <path d="M0 0" style="fill: red; stroke: URL(//evil.example/s)"/>
          <path d="M0 0" mask="url(#m1)" fill="image-set('https://evil.example/is.png' 1x)"/>
          <use x:href="https://evil.example/u.svg#g"/>
          <use x:href="#g1"/>
        </g></svg>`);
    const html = svg.outerHTML;
    expect(html).not.toMatch(/evil\.example|admin\/beacon|@import|image-set/);
    // What Verovio itself writes is kept: its stylesheet and in-document refs.
    expect(svg.querySelectorAll('style')).toHaveLength(1);
    expect(svg.querySelector('style').textContent).toContain('currentColor');
    expect(svg.querySelector('path[mask]').getAttribute('mask')).toBe('url(#m1)');
    expect(svg.querySelectorAll('use')[1].getAttributeNS('http://www.w3.org/1999/xlink', 'href')).toBe('#g1');
    expect(svg.querySelector('path[style]')).toBeNull();
});

test('cleanSvg refuses what is not SVG', () => {
    expect(cleanSvg('<html><body>x</body></html>')).toBeNull();
    expect(cleanSvg('<svg ' + NS + '><g></svg')).toBeNull();
});

test('safeAudioUrl takes http(s) and server paths only', () => {
    expect(safeAudioUrl('https://example.org/a.mp3')).toBe('https://example.org/a.mp3');
    expect(safeAudioUrl(' /media/a.wav ')).toBe('/media/a.wav');
    expect(safeAudioUrl('audio/a.ogg')).toBe('audio/a.ogg');
    for (const bad of ['javascript:alert(1)', 'data:audio/wav;base64,AAAA', '//evil.example/a.mp3', 'file:///etc/passwd', 42, null]) {
        expect(safeAudioUrl(bad)).toBe('');
    }
});

test('readTimemap keeps each note\'s first onset and its offset', () => {
    const t = readTimemap([
        {tstamp: 0, on: ['a', 'b']},
        {tstamp: 500, on: ['c'], off: ['a']},
        {tstamp: 1000, off: ['b', 'c']},
    ]);
    expect(t.onset).toEqual(Object.assign(Object.create(null), {a: 0, b: 0, c: 500}));
    expect(t.offset).toEqual(Object.assign(Object.create(null), {a: 500, b: 1000, c: 1000}));
});
