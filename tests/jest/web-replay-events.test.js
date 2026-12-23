/**
 * web_replay reads an item's rrweb recording as a list of events, a JSON
 * string of one, or {events: [...]}, and shows times as m:ss.s.
 */

const { readEvents, clock } = require('../../potato/static/web-replay.js');

test('a recording without a full snapshot (type 2) is no recording', () => {
    expect(readEvents([{type: 4, timestamp: 1}, {type: 3, timestamp: 2}])).toBeNull();
});

test('the forms a recording can take', () => {
    const ev = [{type: 4, timestamp: 1}, {type: 2, timestamp: 2}];
    expect(readEvents(ev)).toEqual(ev);
    expect(readEvents(JSON.stringify(ev))).toEqual(ev);
    expect(readEvents({events: ev})).toEqual(ev);
});

test('what is not a recording', () => {
    expect(readEvents(null)).toBeNull();
    expect(readEvents('not json')).toBeNull();
    expect(readEvents([{type: 4, timestamp: 1}])).toBeNull();
    expect(readEvents([{type: 4}, {type: 2}])).toBeNull();
});

test('clock', () => {
    expect(clock(0)).toBe('0:00.0');
    expect(clock(7336)).toBe('0:07.3');
    expect(clock(61500)).toBe('1:01.5');
    expect(clock(-5)).toBe('0:00.0');
});
