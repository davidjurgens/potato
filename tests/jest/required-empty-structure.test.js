/**
 * An empty JSON structure in a widget's hidden input does not answer a
 * required question.
 *
 * Widgets that keep their state as JSON write an empty structure once the
 * annotator clears them. The per-input test asked only whether the value was
 * non-empty, so "[]" (a spectrogram with every box deleted) or
 * {"segments": []} answered the question. Mirrors the server's
 * annotation_values.value_has_answer; tests/unit/test_empty_blob_answers.py
 * holds the per-type shapes.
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
];

let validate;
beforeAll(() => {
    const src = fs.readFileSync(SOURCE, 'utf8');
    const body = [extractBlock(src, 'const UI_TEXT_FALLBACK = {', ';')]
        .concat(NAMES.map(n => extractBlock(src, `function ${n}(`))).join('\n');
    validate = new Function(`
        let hasAttemptedForwardValidation = false;
        ${body}
        return validateRequiredFields;
    `)();
});

function hiddenForm(value) {
    document.body.innerHTML = `
        <form class="annotation-form" data-schema-name="calls">
            <fieldset><legend>Mark the calls</legend>
                <input type="hidden" class="annotation-data-input spectrogram-input"
                       name="calls" validation="required" value="">
            </fieldset>
        </form><div class="potato-nav"></div>`;
    document.querySelector('input').value = value;
    return validate({ showErrors: true });
}

function textForm(value) {
    document.body.innerHTML = `
        <form class="annotation-form" data-schema-name="note">
            <fieldset><legend>Note</legend>
                <input type="text" class="annotation-input" name="note:::text_box"
                       validation="required" value="">
            </fieldset>
        </form><div class="potato-nav"></div>`;
    document.querySelector('input').value = value;
    return validate({ showErrors: true });
}

describe('a hidden JSON value', () => {
    test.each([
        ['an empty list', '[]'],
        ['an empty object', '{}'],
        ['an object of empty lists', '{"segments": []}'],
        ['blank strings and nulls', '{"outcome": {"result": "", "cause": ""}, "final": null}'],
    ])('%s does not answer', (_, value) => {
        expect(hiddenForm(value)).toBe(false);
    });

    test.each([
        ['a box', '[{"start_s": 0.1, "end_s": 0.4, "label": "call"}]'],
        ['a zero', '{"score": 0}'],
        ['a false', '[false]'],
        ['text', '{"caption": "a dog"}'],
        ['a plain value', 'yes'],
        ['a value that is not JSON', '[not json'],
    ])('%s answers', (_, value) => {
        expect(hiddenForm(value)).toBe(true);
    });
});

test('typed text is never read as JSON', () => {
    expect(textForm('[]')).toBe(true);
    expect(textForm('{}')).toBe(true);
});

test('an empty list answers a widget that writes it only when the annotator acts', () => {
    // speech_transcript and multi_document_event store "" for no answer.
    for (const kind of ['speech_transcript', 'multi_document_event']) {
        document.body.innerHTML = `
            <form class="annotation-form" data-schema-name="q" data-annotation-type="${kind}">
                <fieldset><legend>Q</legend>
                    <input type="hidden" class="annotation-input" name="q:::q"
                           validation="required" value="">
                </fieldset>
            </form><div class="potato-nav"></div>`;
        const input = document.querySelector('input');
        expect(validate({ showErrors: true })).toBe(false);
        input.value = '[]';
        expect(validate({ showErrors: true })).toBe(true);
    }
});
