/**
 * Every annotation type, rendered as a required scheme, runs through the real
 * browser required check while blank.
 *
 * A required question is judged in two places: validateRequiredFields() in the
 * browser, and the server when Next is pressed. When they disagreed, the
 * annotator pressed Next, read a toast, and found nothing marked on the page:
 * an empty required multiselect passed in the browser because every checkbox
 * has a `value` (PR 198), and a `required_label` box ("I agree") passed
 * unticked the same way.
 *
 * Each type is in exactly one class below. A type added to the registry fails
 * this test until someone decides which class it belongs to:
 *
 * - BROWSER_CHECKED: renders a `validation` input, and the blank form blocks
 *   Next in the browser.
 * - SERVER_JUDGED: renders no `validation` input, or one that cannot say
 *   whether the question is answered. The server refuses Next and names the
 *   scheme; markServerUnanswered() then marks it. Every type must have a form
 *   that mark can find, which is checked for all of them.
 * - ANSWERLESS: shows something and stores nothing, so it is never required
 *   (annotation_values.ANSWERLESS_TYPES).
 *
 * The HTML comes from the real generators (tests/helpers/
 * render_required_schemes.py), mostly from the schemes in examples/.
 */

const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const ROOT = path.join(__dirname, '..', '..');
const SOURCE = path.join(ROOT, 'potato', 'static', 'annotation.js');

const ANSWERLESS = ['pure_display', 'video'];

// Required, and judged only by the server. The reason says why the browser
// cannot judge it.
const SERVER_JUDGED = {
    // The answer is a blob, a store entry, or a structure with no input.
    cloze: 'blanks are judged together on the server (all_blanks_filled)',
    coreference: 'chains live in the link store',
    episode_annotation: 'a JSON blob',
    gene_model: 'a JSON blob: the model, or "no gene here"',
    math_input: 'a JSON blob: the LaTeX the math field holds',
    graph_annotation: 'a JSON blob of node and edge labels',
    phylo_tree: 'a JSON blob of branch labels and the tagged Newick',
    web_replay: 'a JSON blob of labelled time segments',
    sequence_alignment: 'a JSON blob of labelled alignment regions',
    music_score: 'a JSON blob of labelled note selections',
    event_annotation: 'events live in the event store',
    grounding_eval: 'a JSON blob',
    image_annotation: 'a JSON blob of shapes',
    region_caption: 'a JSON blob',
    rollout_evaluation: 'a JSON blob',
    span_link: 'links live in the link store',
    tiered_annotation: 'a JSON blob of tiers',
    triage: 'a decision set by buttons, with no validation input',
    volume_annotation: 'a JSON blob',
    // A `validation` input exists but does not hold the answer.
    span: 'its checkboxes pick a label; the answer is a span on the text',
    spatial_annotation: 'its hidden input routes attribute checks to the '
        + 'composite check and always holds "ok"; the boxes are a blob',
};

function extractBlock(source, header, suffix = '') {
    const start = source.indexOf(header);
    if (start === -1) throw new Error(`${header} not found in annotation.js`);
    const open = source.indexOf('{', start);
    let depth = 0;
    for (let j = open; j < source.length; j++) {
        if (source[j] === '{') depth++;
        else if (source[j] === '}') {
            depth--;
            if (depth === 0) return source.slice(start, j + 1) + suffix;
        }
    }
    throw new Error(`unbalanced braces reading ${header}`);
}

const NAMES = [
    'textAnswerLength', 'textShortfall', 'isSchemaHiddenByDisplayLogic',
    'budgetShortfall', 'compositeShortfall', 'validateRequiredFields',
    'updateRequiredFieldsError', 'uiText', 'escapeHtml', 'markServerUnanswered',
];

let api;
let rendered;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    const body = [extractBlock(src, 'const UI_TEXT_FALLBACK = {', ';')]
        .concat(NAMES.map(n => extractBlock(src, `function ${n}(`))).join('\n');
    api = new Function(`
        let hasAttemptedForwardValidation = false;
        ${body}
        return { validateRequiredFields, markServerUnanswered };
    `)();
    rendered = JSON.parse(execFileSync(
        'python', [path.join(ROOT, 'tests', 'helpers', 'render_required_schemes.py')],
        { cwd: ROOT, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));
}, 60000);

function load(kind) {
    const { html } = rendered[kind];
    document.body.innerHTML = `<div class="schema-container">${html}</div>
        <div class="potato-nav"></div>`;
}

function formOf(kind) {
    const name = rendered[kind].name;
    return Array.from(document.querySelectorAll('.annotation-form')).find(
        f => (f.getAttribute('data-schema-name') || f.id) === name);
}

const REQUIRED = 'input[validation="required"], input[validation="required_label"], '
    + 'select[validation="required"], textarea[validation="required"]';

function classify(kind) {
    load(kind);
    if (!document.querySelector(REQUIRED)) return 'no-input';
    return api.validateRequiredFields({ showErrors: false }) ? 'passes-blank' : 'blocks';
}

test('every registered type renders', () => {
    const failed = Object.keys(rendered).filter(k => !rendered[k].html);
    expect(failed).toEqual([]);
});

test('each type is in exactly one class', () => {
    const declared = new Set([...ANSWERLESS, ...Object.keys(SERVER_JUDGED)]);
    expect(declared.size).toBe(ANSWERLESS.length + Object.keys(SERVER_JUDGED).length);
    const unknown = [...declared].filter(k => !(k in rendered));
    expect(unknown).toEqual([]);
});

test('a blank required form blocks Next unless the server judges it', () => {
    const wrong = [];
    for (const kind of Object.keys(rendered)) {
        const got = classify(kind);
        if (ANSWERLESS.includes(kind) || kind in SERVER_JUDGED) {
            // Declared as not judged in the browser. If one starts blocking
            // a blank form, move it to BROWSER_CHECKED by deleting its entry.
            if (got === 'blocks') wrong.push(`${kind}: blocks now; remove it from its list`);
        } else if (got !== 'blocks') {
            wrong.push(`${kind}: ${got} (source ${rendered[kind].source})`);
        }
    }
    expect(wrong).toEqual([]);
});

test("every answerable type's form can carry the server's verdict", () => {
    const unmarked = [];
    for (const kind of Object.keys(rendered)) {
        if (ANSWERLESS.includes(kind)) continue;
        load(kind);
        const form = formOf(kind);
        if (!form) {
            unmarked.push(`${kind}: no .annotation-form named ${rendered[kind].name}`);
            continue;
        }
        api.markServerUnanswered([rendered[kind].name]);
        api.validateRequiredFields({ showErrors: true });
        if (!form.classList.contains('required-unfilled')) unmarked.push(`${kind}: not marked`);
    }
    expect(unmarked).toEqual([]);
});
