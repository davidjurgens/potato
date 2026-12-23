/**
 * phylo_tree keys a tip's branch by the tip's name (name#k when the name
 * repeats) and a clade's branch by its tips' keys, sorted, in braces.
 * Internal node names are not keys: they are often support values, which
 * repeat or not by chance. The stored answer refers to branches by these
 * keys, so they must not depend on the order the tree was written in, and
 * the root (no branch) has none.
 */

const { nodeKeys, tipNames, writeNewick, stripComments, rootName } = require('../../potato/static/phylo-tree.js');

/* The part of a phylotree object nodeKeys uses: a pre-order traversal of
   d3-hierarchy-like nodes. */
function tree(spec) {
    function build(s, parent) {
        const n = {data: {name: s.name || ''}, parent: parent || null};
        n.children = (s.children || []).map(c => build(c, n));
        if (!n.children.length) { delete n.children; }
        return n;
    }
    const root = build(spec, null);
    return {
        traverse_and_compute(cb) {
            (function walk(n) { cb(n); (n.children || []).forEach(walk); })(root);
        },
        root,
    };
}

test('tips by name, clades by their tips (never by a node name), no key for the root', () => {
    const t = tree({children: [
        {name: 'HC', children: [{name: 'Human'}, {name: 'Chimp'}]},
        {name: '95', children: [{name: 'Rat'}, {name: 'Mouse'}]},
    ]});
    const keys = [...nodeKeys(t).values()];
    expect(keys).toEqual(['{Chimp,Human}', 'Human', 'Chimp', '{Mouse,Rat}', 'Rat', 'Mouse']);
    expect(nodeKeys(t).has(t.root)).toBe(false);
});

test('a repeated tip name gets #k, in tree order, and clades use those keys', () => {
    const t = tree({children: [
        {children: [{name: 'A'}, {name: 'A'}]},
        {children: [{name: 'B'}, {name: 'C'}]},
    ]});
    expect([...nodeKeys(t).values()]).toEqual(['{A#1,A#2}', 'A#1', 'A#2', '{B,C}', 'B', 'C']);
});

test('tagged Newick: labels after names, lengths as written, root name kept, quoting', () => {
    const t = tree({name: 'root', children: [
        {children: [{name: 'A'}, {name: 'Homo sapiens'}]},
        {name: "O'Brien"},
    ]});
    // Lengths as the parser keeps them: strings, negative ones included.
    t.root.children[0].data.attribute = '0.3';
    t.root.children[0].children[0].data.attribute = '-0.1';
    t.root.children[0].children[1].data.attribute = '1e-5';
    const labels = new Map([[t.root.children[0], 'Foreground'], [t.root.children[0].children[0], 'Background']]);
    const out = writeNewick(t.root, n => labels.get(n) || '', 'root');
    expect(out).toBe("((A{Background}:-0.1,'Homo sapiens':1e-5){Foreground}:0.3,'O''Brien')root;");
    // phylotree calls an unnamed root "root"; the input's (lack of a) name wins.
    expect(writeNewick(t.root, () => '', '')).toBe("((A:-0.1,'Homo sapiens':1e-5):0.3,'O''Brien');");
});

test.each([
    ['((A:1,B:1):1,C:1);', ''],
    ['((A,B),C)root;', 'root'],
    ["((A,B),C)'my root':0.1;", 'my root'],
    ['(A,B)95;', '95'],
    ['((A,B),C)R{Foreground};', 'R'],
    ['(A,B)', ''],
])('root name of %s', (newick, name) => {
    expect(rootName(newick)).toBe(name);
});

test('[...] comments are stripped, quoted brackets are not', () => {
    expect(stripComments("(A[&&NHX:S=x]:1,'B[1]')C;").text).toBe("(A:1,'B[1]')C;");
    expect(stripComments('(A,B);').changed).toBe(false);
});

test('the clade key does not depend on child order', () => {
    const a = tree({children: [{children: [{name: 'B'}, {name: 'A'}]}, {name: 'C'}]});
    const b = tree({children: [{name: 'C'}, {children: [{name: 'A'}, {name: 'B'}]}]});
    expect([...nodeKeys(a).values()]).toContain('{A,B}');
    expect([...nodeKeys(b).values()]).toContain('{A,B}');
    expect(tipNames(a.root)).toEqual(['A', 'B', 'C']);
});

test('tip names that are Object.prototype keys are ordinary names', () => {
    const t = tree({children: [{name: 'constructor'}, {name: 'toString'}, {name: '__proto__'}]});
    expect([...nodeKeys(t).values()]).toEqual(['constructor', 'toString', '__proto__']);
});
