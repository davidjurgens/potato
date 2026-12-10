/**
 * A required multiselect blocks Next while empty, and `has_free_response`
 * text answers a required radio or multiselect.
 *
 * Before, every checkbox of a multiselect went through the per-input test,
 * which passes any non-empty `value`. A checkbox always has one, so an empty
 * required multiselect passed in the browser, the server refused the page
 * with HTTP 400, and the annotator saw only "Navigation failed". And a
 * required radio counted only checked radios, so free text alone blocked
 * Next although the server accepts it.
 *
 * The functions run here are the real ones, read from annotation.js. The
 * forms copy the markup that schemas/radio.py and schemas/multiselect.py
 * render.
 */

const fs = require('fs');
const path = require('path');

const SOURCE = path.join(__dirname, '..', '..', 'potato', 'static', 'annotation.js');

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
    'updateRequiredFieldsError', 'uiText', 'escapeHtml',
];

let api;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    const body = [extractBlock(src, 'const UI_TEXT_FALLBACK = {', ';')]
        .concat(NAMES.map(n => extractBlock(src, `function ${n}(`))).join('\n');
    api = new Function(`
        let hasAttemptedForwardValidation = false;
        ${body}
        return { validateRequiredFields };
    `)();
});

const LABELS = ['news', 'friends', 'work'];

function freeInput(schema, kind) {
    return `
        <input class="${schema} shadcn-${kind}-free-input annotation-input" type="text"
               id="${schema}_free_response" name="${schema}:::free_response"
               schema="${schema}" label_name="free_response">`;
}

function radioForm(schema, { free = false } = {}) {
    return `
        <form id="${schema}" class="annotation-form radio shadcn-radio-container"
              data-annotation-type="radio" data-schema-name="${schema}">
            <fieldset schema="${schema}">
                <legend class="shadcn-radio-title">Where did you hear it?</legend>
                ${LABELS.map(l => `
                <input class="${schema} shadcn-radio-input annotation-input" type="radio"
                       id="${schema}_${l}" name="${schema}" value="${l}"
                       schema="${schema}" label_name="${l}" validation="required">`).join('')}
                ${free ? freeInput(schema, 'radio') : ''}
            </fieldset>
        </form>`;
}

function multiselectForm(schema, { free = false } = {}) {
    return `
        <form id="${schema}" class="annotation-form multiselect"
              data-annotation-type="multiselect" data-schema-name="${schema}">
            <fieldset schema="${schema}">
                <legend>Where did you hear it?</legend>
                ${LABELS.map(l => `
                <div class="shadcn-multiselect-item">
                    <input class="${schema} shadcn-multiselect-checkbox annotation-input"
                           type="checkbox" id="${schema}_${l}" name="${schema}:::${l}"
                           value="${l}" label_name="${l}" schema="${schema}"
                           validation="required">
                </div>`).join('')}
                ${free ? freeInput(schema, 'multiselect') : ''}
            </fieldset>
        </form>`;
}

function page(html) {
    document.body.innerHTML = `<div class="schema-container">${html}</div>
        <div class="potato-nav"></div>`;
}

const check = () => api.validateRequiredFields({ showErrors: true });
const marked = schema =>
    document.getElementById(schema).classList.contains('required-unfilled');

describe('required multiselect', () => {
    test('empty blocks Next and is marked red', () => {
        page(multiselectForm('src'));
        expect(check()).toBe(false);
        expect(marked('src')).toBe(true);
    });

    test('one checked box answers it', () => {
        page(multiselectForm('src'));
        document.getElementById('src_friends').checked = true;
        expect(check()).toBe(true);
        expect(marked('src')).toBe(false);
    });

    test('free text alone answers it', () => {
        page(multiselectForm('src', { free: true }));
        document.getElementById('src_free_response').value = 'a podcast';
        expect(check()).toBe(true);
        expect(marked('src')).toBe(false);
    });

    test('blank free text does not answer it', () => {
        page(multiselectForm('src', { free: true }));
        document.getElementById('src_free_response').value = '   ';
        expect(check()).toBe(false);
    });

    test('an unrequired multiselect does not block Next', () => {
        page(multiselectForm('src').replace(/validation="required"/g, 'validation=""'));
        expect(check()).toBe(true);
    });
});

describe('required radio with has_free_response', () => {
    test('empty blocks Next', () => {
        page(radioForm('src', { free: true }));
        expect(check()).toBe(false);
        expect(marked('src')).toBe(true);
    });

    test('free text alone answers it', () => {
        page(radioForm('src', { free: true }));
        document.getElementById('src_free_response').value = 'a podcast';
        expect(check()).toBe(true);
        expect(marked('src')).toBe(false);
    });

    test('free text in another form does not answer it', () => {
        page(radioForm('src') + multiselectForm('other', { free: true }));
        document.getElementById('other_free_response').value = 'a podcast';
        expect(check()).toBe(false);
        expect(marked('src')).toBe(true);
        expect(marked('other')).toBe(false);
    });
});
