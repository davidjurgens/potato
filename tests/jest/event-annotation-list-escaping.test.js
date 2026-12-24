/**
 * The event list is built from the stored answer, which in a live session is
 * a teammate's. Its colour check allowed `rgba?\([^)]+\)`, which takes a quote
 * (`rgb("><img ...>)`), and the escape helper left quotes alone, so an event
 * id closed its `data-event-id` attribute.
 *
 * The real updateEventList() and escapeHtml(), lifted off the class.
 */

const fs = require('fs');
const path = require('path');

const SOURCE = path.join(__dirname, '..', '..', 'potato', 'static', 'event-annotation.js');

function loadMethods() {
    const src = fs.readFileSync(SOURCE, 'utf8');
    function extract(name) {
        const start = src.indexOf(`\n    ${name}(`);
        if (start === -1) throw new Error(`${name}() not found`);
        const open = src.indexOf('{', start);
        let depth = 0;
        for (let j = open; j < src.length; j++) {
            if (src[j] === '{') depth++;
            else if (src[j] === '}') {
                depth--;
                if (depth === 0) return src.slice(start, j + 1);
            }
        }
        throw new Error(`unbalanced braces in ${name}()`);
    }
    // eslint-disable-next-line no-new-func
    return new Function(`return {${extract('updateEventList')},${extract('escapeHtml')}};`)();
}

function render(events) {
    document.body.innerHTML = '<div id="events"></div>';
    const mgr = Object.assign(loadMethods(), {
        eventList: document.getElementById('events'),
        events,
        eventTypeConfigs: { attack: { color: '#dc2626' } },
        getSpanTextById: () => '',
        deleteEvent: () => {},
    });
    mgr.updateEventList();
    return mgr.eventList;
}

const event = (id, color) => ({ id, event_type: 'attack', properties: { color, trigger_text: 'hit' },
                                 arguments: [] });

test('a colour that closes the attribute is replaced', () => {
    const list = render([event('e1', 'rgb("><img src=x onerror="window.__xss=1">)')]);
    expect(list.querySelector('img')).toBeNull();
    expect(list.querySelector('[onerror]')).toBeNull();
    expect(list.querySelector('.event-item').getAttribute('style')).toBe('--event-color: #dc2626');
});

test('an id with a quote stays inside its attribute', () => {
    const id = '" style="animation:x 1s" onanimationstart="window.__xss=1';
    const list = render([event(id, '#00ff00')]);
    expect(list.querySelector('[onanimationstart]')).toBeNull();
    expect(list.querySelector('.event-item').getAttribute('data-event-id')).toBe(id);
    expect(list.querySelector('.event-delete-btn').getAttribute('data-event-id')).toBe(id);
});

test('plain colours are kept', () => {
    for (const c of ['#00ff00', 'teal', 'rgba(1, 2, 3, 0.5)', 'hsl(120 50% 50%)']) {
        const list = render([event('e1', c)]);
        expect(list.querySelector('.event-item').getAttribute('style')).toBe(`--event-color: ${c}`);
    }
});
