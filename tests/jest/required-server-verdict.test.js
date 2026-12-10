/**
 * Required questions the browser check could not judge.
 *
 * 1. `label_requirement.required_label` checkboxes ("I agree") passed
 *    unticked: each one has a non-empty `value`, and the per-input test
 *    passes any value.
 * 2. Free text answers "answer this question", not "pick this label", so it
 *    must not satisfy a required_label radio.
 * 3. When the server refuses Next it names the unanswered schemes. Schemes
 *    with no `validation` input (image, tiers, links, events, spans) were
 *    never marked, so the annotator read a toast and found nothing marked.
 *    The verdict is now kept on the form as `data-server-unanswered`.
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
    'updateRequiredFieldsError', 'uiText', 'escapeHtml',
    'markServerUnanswered', 'clearServerUnansweredOnInteraction',
];

let api;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    const body = [extractBlock(src, 'const UI_TEXT_FALLBACK = {', ';')]
        .concat(NAMES.map(n => extractBlock(src, `function ${n}(`))).join('\n');
    api = new Function(`
        let hasAttemptedForwardValidation = false;
        ${body}
        return { validateRequiredFields, markServerUnanswered,
                 clearServerUnansweredOnInteraction,
                 setAttempted: v => { hasAttemptedForwardValidation = v; } };
    `)();
});

beforeEach(() => api.setAttempted(false));

function page(html) {
    document.body.innerHTML = `<div class="schema-container">${html}</div>
        <div class="potato-nav"></div>`;
}

const check = () => api.validateRequiredFields({ showErrors: true });
const marked = schema =>
    document.querySelector(`[data-schema-name="${schema}"]`).classList.contains('required-unfilled');
const banner = () => (document.getElementById('required-fields-error') || {}).textContent || '';

// The markup multiselect.py renders for label_requirement: {required_label: agree}.
function consentForm() {
    return `
        <form id="consent" class="annotation-form multiselect" data-schema-name="consent">
            <fieldset><legend>Consent</legend>
                <input class="consent shadcn-multiselect-checkbox annotation-input" type="checkbox"
                       id="consent_agree" name="consent:::agree" value="agree" validation="required_label">
                <input class="consent shadcn-multiselect-checkbox annotation-input" type="checkbox"
                       id="consent_later" name="consent:::later" value="later" validation="">
            </fieldset>
        </form>`;
}

// radio.py with both `required: true` and `required_label: yes`, plus free text.
function mixedRadioForm() {
    return `
        <form id="q" class="annotation-form radio" data-schema-name="q">
            <fieldset><legend>Q</legend>
                <input type="radio" id="q_yes" name="q" value="yes" validation="required_label">
                <input type="radio" id="q_no" name="q" value="no" validation="required">
                <input class="q shadcn-radio-free-input annotation-input" type="text"
                       id="q_free_response" name="q:::free_response">
            </fieldset>
        </form>`;
}

// A widget with no `validation` input, as image_annotation renders.
function imageForm() {
    return `
        <div class="image-annotation-container annotation-form" data-schema-name="boxes">
            <fieldset><legend>Draw boxes</legend>
                <canvas id="boxes_canvas"></canvas>
                <input type="hidden" class="annotation-data-input" name="boxes" value="">
            </fieldset>
        </div>`;
}

// span.py: the checkboxes pick a label; they are not the answer.
function spanForm() {
    return `
        <form id="ents" class="annotation-form span" data-schema-name="ents">
            <fieldset><legend>Entities</legend>
                <input type="checkbox" id="ents_PER" name="span_label:::ents:::PER"
                       value="1" validation="required">
            </fieldset>
        </form>`;
}

describe('required_label checkbox', () => {
    test('unticked blocks Next and is marked', () => {
        page(consentForm());
        expect(check()).toBe(false);
        expect(marked('consent')).toBe(true);
    });

    test('ticking a different box does not answer it', () => {
        page(consentForm());
        document.getElementById('consent_later').checked = true;
        expect(check()).toBe(false);
    });

    test('ticking the required label answers it', () => {
        page(consentForm());
        document.getElementById('consent_agree').checked = true;
        expect(check()).toBe(true);
        expect(marked('consent')).toBe(false);
    });
});

describe('required and required_label on one radio', () => {
    test('the other option does not answer the required label', () => {
        page(mixedRadioForm());
        document.getElementById('q_no').checked = true;
        expect(check()).toBe(false);
    });

    test('free text does not answer the required label', () => {
        page(mixedRadioForm());
        document.getElementById('q_free_response').value = 'maybe';
        expect(check()).toBe(false);
    });

    test('the required label answers it', () => {
        page(mixedRadioForm());
        document.getElementById('q_yes').checked = true;
        expect(check()).toBe(true);
    });
});

describe('required_label on a select', () => {
    // The markup schemas/select.py renders for required_label: ["yes", 3].
    function selectForm() {
        return `
            <form id="pick" class="annotation-form select" data-schema-name="pick">
                <fieldset><legend>Pick</legend>
                    <select id="pick_sel" name="pick:::select-one" validation="required_label"
                            data-required-labels='["3", "yes"]'>
                        <option value="" selected disabled>Choose</option>
                        <option value="yes">yes</option><option value="no">no</option>
                        <option value="3">3</option>
                    </select>
                </fieldset>
            </form>`;
    }

    test('nothing chosen blocks Next', () => {
        page(selectForm());
        expect(check()).toBe(false);
        expect(marked('pick')).toBe(true);
    });

    test('another option does not answer it', () => {
        page(selectForm());
        document.getElementById('pick_sel').value = 'no';
        expect(check()).toBe(false);
    });

    test('a required label answers it, written as a number too', () => {
        page(selectForm());
        document.getElementById('pick_sel').value = '3';
        expect(check()).toBe(true);
        document.getElementById('pick_sel').value = 'yes';
        expect(check()).toBe(true);
    });
});

describe("the server's verdict after a refused Next", () => {
    test('a widget the browser cannot judge is marked and named', () => {
        page(imageForm());
        expect(check()).toBe(true);
        expect(marked('boxes')).toBe(false);

        api.markServerUnanswered(['boxes']);
        // Display only: the server judges again on the next Next.
        expect(check()).toBe(true);
        expect(marked('boxes')).toBe(true);
        expect(banner()).toContain('Draw boxes');
    });

    test('a span scheme the browser passed is marked too', () => {
        page(spanForm());
        expect(check()).toBe(true);
        api.markServerUnanswered(['ents']);
        check();
        expect(marked('ents')).toBe(true);
        expect(banner()).toContain('Entities');
    });

    test('working in the question clears the mark and the banner entry', () => {
        page(imageForm() + spanForm());
        api.setAttempted(true);
        api.markServerUnanswered(['boxes', 'ents']);
        check();
        expect(marked('boxes')).toBe(true);

        api.clearServerUnansweredOnInteraction(
            { target: document.getElementById('boxes_canvas') });
        expect(marked('boxes')).toBe(false);
        expect(marked('ents')).toBe(true);
        expect(banner()).not.toContain('Draw boxes');
        expect(banner()).toContain('Entities');
    });

    test('work in the text clears a span question, not an image one', () => {
        // A span is drawn on the text, outside its question's form.
        page(`<div class="instance-area"><div id="instance-text">Alice met Bob</div></div>`
            + imageForm()
            + spanForm().replace('class="annotation-form span"',
                'class="annotation-form span" data-annotation-type="span"'));
        api.setAttempted(true);
        api.markServerUnanswered(['boxes', 'ents']);
        check();
        api.clearServerUnansweredOnInteraction(
            { target: document.getElementById('instance-text') });
        expect(marked('ents')).toBe(false);
        expect(marked('boxes')).toBe(true);
    });

    test('a click outside any flagged question clears nothing', () => {
        page(imageForm());
        api.markServerUnanswered(['boxes']);
        check();
        api.clearServerUnansweredOnInteraction({ target: document.body });
        expect(marked('boxes')).toBe(true);
    });

    test('a name with no form on the page is ignored', () => {
        page(imageForm());
        expect(() => api.markServerUnanswered(['nope', 'a"b'])).not.toThrow();
        expect(check()).toBe(true);
        expect(banner()).toBe('');
    });
});
