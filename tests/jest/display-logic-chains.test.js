/**
 * A question gated on a hidden question hides too, however long the chain.
 *
 * evaluateAll judged every rule once against all current answers, and a
 * change re-evaluated only the changed question's direct dependents. So in a
 * chain a -> b -> c, changing a hid b but left c visible (and required), on
 * the strength of b's now-hidden answer. The ACS module's labour questions
 * are such a chain.
 */

const { DisplayLogicManager } = require('../../potato/static/display-logic.js');

function gate(on, value) {
    return { show_when: [{ schema: on, operator: 'equals', value: value }] };
}

function manager(answers) {
    const m = new DisplayLogicManager();
    m.displayLogicRules = new Map([
        ['b', gate('a', 'yes')],
        ['c', gate('b', 'yes')],
        ['d', gate('c', 'yes')],
    ]);
    m.dependencies = new Map();
    m.buildDependencyGraph();
    m.visible = {};
    m.getCurrentAnnotations = () => Object.assign({}, answers);
    m.updateVisibility = (name, shown) => { m.visible[name] = shown; };
    return m;
}

test('hiding a question hides what depends on it', () => {
    const m = manager({ a: 'no', b: 'yes', c: 'yes', d: 'yes' });
    m.evaluateAll();
    expect(m.visible).toEqual({ b: false, c: false, d: false });
});

test('a change re-evaluates the whole chain, not only direct dependents', () => {
    const answers = { a: 'yes', b: 'yes', c: 'yes', d: 'yes' };
    const m = manager(answers);
    m.evaluateAll();
    expect(m.visible).toEqual({ b: true, c: true, d: true });
    answers.a = 'no';
    m.evaluateForSchema('a');
    expect(m.visible).toEqual({ b: false, c: false, d: false });
});

test('a break in the middle hides only what is below it', () => {
    const m = manager({ a: 'yes', b: 'no', c: 'yes', d: 'yes' });
    m.evaluateAll();
    expect(m.visible).toEqual({ b: true, c: false, d: false });
});
