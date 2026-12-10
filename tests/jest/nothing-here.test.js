/**
 * "Nothing to mark here" in the browser (schemas/nothing_option.py).
 *
 * - A ticked box answers a required marking question, including one whose
 *   widget sets its own minimum-count reason (data-incomplete-reason).
 * - Every save carries the full list of ticked schemes, so unticking clears.
 * - Clearing the inputs on page load keeps the box the server ticked: its
 *   answer is not a label, and nothing rebuilds it afterwards.
 *
 * The functions are the real ones, read from annotation.js.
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
    'updateRequiredFieldsError', 'uiText', 'escapeHtml', 'decorateSavePayload',
    'clearAllFormInputs',
];

let api;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    const body = [extractBlock(src, 'const UI_TEXT_FALLBACK = {', ';')]
        .concat(NAMES.map(n => extractBlock(src, `function ${n}(`))).join('\n');
    api = new Function(`
        let hasAttemptedForwardValidation = false;
        const debugLog = () => {};
        ${body}
        return { validateRequiredFields, decorateSavePayload, clearAllFormInputs };
    `)();
});

// A spectrogram: a required hidden input, and a minimum-count reason that
// its widget sets on the form while it holds fewer boxes.
function page({ ticked = false, attr = false } = {}) {
    document.body.innerHTML = `
        <form class="annotation-form" data-schema-name="calls"
              data-incomplete-reason="0 of 1 boxes">
            <fieldset><legend>Mark the calls</legend>
                <input type="hidden" class="annotation-data-input spectrogram-input"
                       name="calls" validation="required" value="[]">
                <div class="nothing-option" data-nothing-schema="calls">
                    <label class="nothing-option-label">
                        <input type="checkbox" class="nothing-here-checkbox"
                               id="calls__nothing_here" data-schema="calls"
                               ${attr ? 'checked' : ''}>
                        <span>Nothing to mark here</span></label></div>
            </fieldset>
        </form>
        <div class="potato-nav"></div>`;
    document.getElementById('calls__nothing_here').checked = ticked;
}

const marked = () => document.querySelector('[data-schema-name="calls"]')
    .classList.contains('required-unfilled');

describe('the required check', () => {
    test('an empty widget blocks Next', () => {
        page();
        expect(api.validateRequiredFields({ showErrors: true })).toBe(false);
        expect(marked()).toBe(true);
    });

    test('a ticked box answers it, minimum count and all', () => {
        page({ ticked: true });
        expect(api.validateRequiredFields({ showErrors: true })).toBe(true);
        expect(marked()).toBe(false);
    });
});

describe('the save payload', () => {
    test('lists the ticked schemes', () => {
        page({ ticked: true });
        expect(api.decorateSavePayload({ annotations: {} }).nothing_schemas)
            .toEqual(['calls']);
    });

    test('sends an empty list when unticked, so the answer is cleared', () => {
        page({ ticked: false });
        expect(api.decorateSavePayload({ annotations: {} }).nothing_schemas).toEqual([]);
    });

    test('leaves the key out on a page without the option', () => {
        document.body.innerHTML = '<form class="annotation-form"></form>';
        expect('nothing_schemas' in api.decorateSavePayload({ annotations: {} })).toBe(false);
    });
});

describe('clearing the inputs on page load', () => {
    test('keeps the box the server ticked', () => {
        page({ attr: true, ticked: true });
        api.clearAllFormInputs();
        expect(document.getElementById('calls__nothing_here').checked).toBe(true);
    });

    test('drops a ticked state the browser restored on its own', () => {
        // Firefox restores form state across navigation; the server's
        // attribute is the answer.
        page({ attr: false, ticked: true });
        api.clearAllFormInputs();
        expect(document.getElementById('calls__nothing_here').checked).toBe(false);
    });
});
