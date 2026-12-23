/**
 * sequence_alignment reads FASTA, Stockholm (interleaved blocks joined) and
 * lists of {name, sequence}, the same way the server's boot check does.
 */

const { parseAlignment } = require('../../potato/static/sequence-alignment.js');

test('FASTA: names are the first word; wrapped lines join', () => {
    expect(parseAlignment('>a desc\nMKT-A\nYI\n>b\nMKTTAYI\n')).toEqual([
        {name: 'a', sequence: 'MKT-AYI'}, {name: 'b', sequence: 'MKTTAYI'}]);
});

test('Stockholm: blocks join per name, markup lines are skipped', () => {
    expect(parseAlignment('# STOCKHOLM 1.0\n#=GF ID x\na MKT\nb MKA\n\na -AY\nb TAY\n//\n')).toEqual([
        {name: 'a', sequence: 'MKT-AY'}, {name: 'b', sequence: 'MKATAY'}]);
});

test('lists, and what is not an alignment', () => {
    expect(parseAlignment([{name: 'x', sequence: 'AC'}, {sequence: 'AG'}])[1].name).toBe('seq2');
    expect(parseAlignment('ACGT')).toBeNull();
    expect(parseAlignment('')).toBeNull();
    expect(parseAlignment([{name: 'x'}])).toBeNull();
    expect(parseAlignment('# STOCKHOLM 1.0\na b c\n//')).toBeNull();
});

test('sequence names that are Object.prototype keys are ordinary names', () => {
    const sto = '# STOCKHOLM 1.0\nconstructor ACD\ntoString AC-\n__proto__ A-D\n//\n';
    expect(parseAlignment(sto).map(s => s.name)).toEqual(['constructor', 'toString', '__proto__']);
});

test('a byte-order mark is ignored, and an alignment needs one non-empty sequence', () => {
    expect(parseAlignment('﻿>a\nMK\n')).toEqual([{name: 'a', sequence: 'MK'}]);
    expect(parseAlignment([{name: 'a', sequence: ''}])).toBeNull();
});
