/**
 * graph_annotation reads an item's graph in node-link form.
 *
 * NetworkX's node_link_data writes `links`, other tools `edges`; ids may be
 * numbers; an edge to a node the graph does not have is dropped rather than
 * drawn to nowhere; an edge without an id is keyed by its place in the list,
 * which is what the stored answer refers to.
 */

const { parseGraph } = require('../../potato/static/graph-annotation.js');

test('nodes and edges, with captions from the label field', () => {
    const g = parseGraph({
        nodes: [{id: 'a', label: 'Alpha'}, {id: 'b'}],
        edges: [{id: 'r1', source: 'a', target: 'b', label: 'knows'}],
    }, 'label');
    expect(g.nodes).toMatchObject([{id: 'a', caption: 'Alpha'}, {id: 'b', caption: 'b'}]);
    expect(g.edges).toMatchObject([{key: 'r1', source: 'a', target: 'b', caption: 'knows'}]);
    expect(g.problems).toEqual({dangling: 0, dupNodes: 0, dupEdgeIds: 0});
});

test('NetworkX links, numeric ids and edges keyed by position', () => {
    const g = parseGraph({nodes: [{id: 1}, {id: 2}, {id: 3}],
                          links: [{source: 1, target: 2}, {source: 2, target: 3}]}, 'label');
    expect(g.nodes.map(n => n.id)).toEqual(['1', '2', '3']);
    expect(g.edges.map(e => e.key)).toEqual(['@0', '@1']);
});

test('dangling edges and duplicate nodes are dropped, and counted', () => {
    const g = parseGraph({nodes: [{id: 'a'}, {id: 'a'}, {id: 1}, {id: '1'}, {id: 'b'}],
                          edges: [{source: 'a', target: 'zzz'}, {source: 'a', target: 'b'}]}, 'label');
    expect(g.nodes.map(n => n.id)).toEqual(['a', '1', 'b']);
    expect(g.edges.map(e => e.key)).toEqual(['@1']);
    expect(g.problems).toEqual({dangling: 1, dupNodes: 2, dupEdgeIds: 0});
});

test('a position key never takes an explicit id, and repeated ids keep every edge', () => {
    // The old e<index> keys let an edge with id "e0" at index 1 knock out the
    // id-less edge at index 0; "@" keys stay clear of ids, and bump if not.
    const g = parseGraph({nodes: [{id: 'v'}, {id: 'w'}],
                          edges: [{source: 'v', target: 'w'}, {id: '@0', source: 'w', target: 'v'},
                                  {id: 'r', source: 'v', target: 'w'}, {id: 'r', source: 'w', target: 'v'}]},
                         'label');
    expect(g.edges.map(e => e.key)).toEqual(["@0'", '@0', 'r', '@3']);
    expect(g.problems.dupEdgeIds).toBe(1);
});

test('object captions fall back to the id', () => {
    const g = parseGraph({nodes: [{id: 'a', label: {x: 1}}]}, 'label');
    expect(g.nodes[0].caption).toBe('a');
});

test('a JSON string is parsed; anything else is not a graph', () => {
    expect(parseGraph('{"nodes": [{"id": "x"}]}', 'label').nodes.length).toBe(1);
    expect(parseGraph('not json', 'label')).toBeNull();
    expect(parseGraph({edges: []}, 'label')).toBeNull();
    expect(parseGraph(null, 'label')).toBeNull();
});

test('positions are kept for the preset layout', () => {
    const g = parseGraph({nodes: [{id: 'a', x: 10, y: 20}, {id: 'b', x: 'left'}]}, 'label');
    expect(g.nodes[0]).toMatchObject({id: 'a', caption: 'a', x: 10, y: 20});
    expect(g.nodes[1].x).toBeUndefined();
});

test('node ids that are Object.prototype keys are ordinary ids', () => {
    const g = parseGraph({nodes: [{id: 'constructor'}, {id: '__proto__'}, {id: 'toString'}],
                          edges: [{source: 'constructor', target: '__proto__'}]}, 'label');
    expect(g.nodes.map(n => n.id)).toEqual(['constructor', '__proto__', 'toString']);
    expect(g.edges.length).toBe(1);
    expect(g.problems).toEqual({dangling: 0, dupNodes: 0, dupEdgeIds: 0});
});

test('the server\'s read error, the input\'s direction, and attributes come through', () => {
    const bad = parseGraph({nodes: [], edges: [], error: 'DOT: a \'{\' is not closed'}, 'label');
    expect(bad.nodes).toEqual([]);
    expect(bad.error).toBe('DOT: a \'{\' is not closed');
    const g = parseGraph({directed: false,
        nodes: [{id: 'a', label: 'Ada', born: 1815, attrs: {born: 1815, kind: 'person'}}],
        edges: []}, 'label');
    expect(g.directed).toBe(false);
    expect(g.nodes[0].attrs).toEqual([['label', 'Ada'], ['born', '1815'], ['kind', 'person']]);
    // Without a server `attrs` object, the node's other scalar fields.
    const plain = parseGraph({nodes: [{id: 'a', label: 'A', x: 1, y: 2, kind: 'k', nested: {z: 1}}]}, 'label');
    expect(plain.nodes[0].attrs).toEqual([['label', 'A'], ['kind', 'k']]);
    expect(plain.directed).toBeNull();
});
