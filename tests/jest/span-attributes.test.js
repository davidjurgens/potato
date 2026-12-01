/**
 * Per-span attributes (span-attributes.js): the chip on each span, the panel
 * it opens, what an edit stores, and the count that keeps Next from moving
 * on while a required value is unset.
 *
 * Runs the real object-attributes.js panel against the markup
 * schemas/object_attributes.panel_html writes inside a span form, with a
 * stand-in span manager whose save is recorded.
 */

const DEFS = [
    { name: 'stance', type: 'select', options: ['for', 'against', 'neutral'],
      labels: ['claim'], required: true },
    { name: 'hedged', type: 'bool', required: false },
];

function setupDom(defs = DEFS) {
    const json = JSON.stringify(defs).replace(/"/g, '&quot;');
    document.body.innerHTML = `
      <div id="span-overlays"></div>
      <form id="evidence" class="annotation-form span" data-annotation-type="span"
            data-schema-name="evidence" data-span-attributes="${json}">
        <fieldset>
          <legend>Claims</legend>
          <section class="object-attribute-panel" id="attributes-evidence">
            <h4 class="attribute-panel-title">Span attributes</h4>
            <p class="attribute-panel-hint">Select a span to set its attributes.</p>
            <div class="attribute-fields"></div>
            <p class="attribute-panel-status" aria-live="polite"></p>
            <input type="hidden" class="attribute-requirement" validation="required" value="ok">
          </section>
        </fieldset>
      </form>`;
}

function loadModules() {
    jest.resetModules();
    delete window.ObjectAttributes;
    delete window.SpanAttributes;
    require('../../potato/static/object-attributes.js');
    return require('../../potato/static/span-attributes.js');
}

function span(id, label, attributes) {
    return { id, schema: 'evidence', label, start: 0, end: 4, text: 'Deprecate it now',
             attributes };
}

/** What SpanManager.createOverlay builds, enough for decorate(). */
function drawOverlay(s) {
    const overlay = document.createElement('div');
    overlay.className = 'span-overlay-pure';
    overlay.dataset.annotationId = s.id;
    const controls = document.createElement('div');
    controls.className = 'span-controls';
    const label = document.createElement('div');
    label.className = 'span-label';
    label.textContent = s.label;
    const del = document.createElement('button');
    del.className = 'span-delete-btn';
    controls.appendChild(label);
    controls.appendChild(del);
    window.SpanAttributes.decorate(overlay, s, controls);
    overlay.appendChild(controls);
    document.getElementById('span-overlays').appendChild(overlay);
    return overlay;
}

function chipOf(id) {
    return document.querySelector(`.span-attr-btn[data-span-id="${id}"]`);
}

let SA;
let saves;

beforeEach(() => {
    setupDom();
    SA = loadModules();
    saves = [];
    window.spanManager = {
        currentSchema: 'evidence',
        annotations: { spans: [] },
        saveSpanAttributes: jest.fn(s => {
            saves.push(JSON.parse(JSON.stringify(s.attributes)));
            return Promise.resolve(true);
        }),
    };
    window.validateRequiredFields = jest.fn();
});

function renderAll(spans) {
    window.spanManager.annotations.spans = spans;
    document.getElementById('span-overlays').innerHTML = '';
    spans.forEach(drawOverlay);
    document.dispatchEvent(new CustomEvent('potato:spansRendered'));
}

describe('the chip on a span', () => {
    test('says which required value is missing, in the warning style', () => {
        renderAll([span('s1', 'claim')]);
        const chip = chipOf('s1');
        expect(chip.textContent).toBe('stance?');
        expect(chip.classList.contains('is-missing')).toBe(true);
        expect(chip.getAttribute('aria-label')).toContain('required and unset: stance');
    });

    test('shows the values set', () => {
        renderAll([span('s1', 'claim', { stance: 'against', hedged: true })]);
        expect(chipOf('s1').textContent).toBe('against · hedged');
        expect(chipOf('s1').classList.contains('is-missing')).toBe(false);
    });

    test('sits between the label and the delete button', () => {
        renderAll([span('s1', 'claim', { stance: 'for' })]);
        const kids = Array.from(document.querySelector('.span-controls').children)
            .map(el => el.className);
        expect(kids).toEqual(['span-label', 'span-attr-btn', 'span-delete-btn']);
    });

    test('a label with only optional attributes offers to set them', () => {
        renderAll([span('e1', 'evidence')]);
        expect(chipOf('e1').textContent).toBe('+ hedged');
        expect(chipOf('e1').classList.contains('is-empty')).toBe(true);
    });

    test('a scheme without attributes gets no chip', () => {
        setupDom([]);
        document.querySelector('form').removeAttribute('data-span-attributes');
        SA = loadModules();
        renderAll([span('s1', 'claim')]);
        expect(chipOf('s1')).toBeNull();
    });

    test('the overlay carries the values for the page-level save', () => {
        const overlay = (renderAll([span('s1', 'claim', { stance: 'for' })]),
                         document.querySelector('.span-overlay-pure'));
        expect(JSON.parse(overlay.dataset.attributes)).toEqual({ stance: 'for' });
    });
});

describe('the panel', () => {
    test('clicking the chip opens the span\'s attributes with focus in them', () => {
        renderAll([span('s1', 'claim', { stance: 'for' })]);
        chipOf('s1').click();
        const select = document.querySelector('#attributes-evidence select');
        expect(select.value).toBe('for');
        expect(document.activeElement).toBe(select);
        expect(chipOf('s1').getAttribute('aria-expanded')).toBe('true');
        expect(document.querySelector('.attribute-panel-hint').textContent)
            .toContain('Deprecate it now');
    });

    test('an edit is stored on the same span and redraws the chip', () => {
        const s1 = span('s1', 'claim', { stance: 'for' });
        renderAll([s1]);
        chipOf('s1').click();
        const select = document.querySelector('#attributes-evidence select');
        select.value = 'against';
        select.dispatchEvent(new Event('change'));
        expect(saves).toEqual([{ stance: 'against' }]);
        expect(window.spanManager.saveSpanAttributes.mock.calls[0][0].id).toBe('s1');
        expect(chipOf('s1').textContent).toBe('against');
        expect(JSON.parse(document.querySelector('.span-overlay-pure').dataset.attributes))
            .toEqual({ stance: 'against' });
    });

    test('an edit reaches the span object the manager holds after a reload', () => {
        renderAll([span('s1', 'claim')]);
        chipOf('s1').click();
        // The manager reloads (another span was made) while the panel is open.
        const reloaded = span('s1', 'claim');
        renderAll([reloaded]);
        const select = document.querySelector('#attributes-evidence select');
        select.value = 'neutral';
        select.dispatchEvent(new Event('change'));
        expect(reloaded.attributes).toEqual({ stance: 'neutral' });
    });

    test('Escape closes it and returns focus to the chip', () => {
        renderAll([span('s1', 'claim', { stance: 'for' })]);
        chipOf('s1').click();
        const select = document.querySelector('#attributes-evidence select');
        select.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        expect(document.querySelector('#attributes-evidence select')).toBeNull();
        expect(document.activeElement).toBe(chipOf('s1'));
        expect(SA.isOpen('evidence', 's1')).toBe(false);
    });

    test('a digit on a panel checkbox is not also a label shortcut', () => {
        renderAll([span('s1', 'claim', { stance: 'for' })]);
        chipOf('s1').click();
        const box = document.querySelector('#attributes-evidence input[type="checkbox"]');
        const digit = new KeyboardEvent('keydown', { key: '1', bubbles: true, cancelable: true });
        box.dispatchEvent(digit);
        expect(digit.defaultPrevented).toBe(true);
        // Space still toggles the box.
        const space = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true });
        box.dispatchEvent(space);
        expect(space.defaultPrevented).toBe(false);
        // A select keeps its own typeahead.
        const select = document.querySelector('#attributes-evidence select');
        const typed = new KeyboardEvent('keydown', { key: 'a', bubbles: true, cancelable: true });
        select.dispatchEvent(typed);
        expect(typed.defaultPrevented).toBe(false);
    });

    test('closes when its span is gone after a redraw', () => {
        renderAll([span('s1', 'claim', { stance: 'for' })]);
        chipOf('s1').click();
        renderAll([]);
        expect(SA.isOpen('evidence', 's1')).toBe(false);
        expect(document.querySelector('#attributes-evidence select')).toBeNull();
    });
});

describe('required attributes and Next', () => {
    const form = () => document.getElementById('evidence');

    test('the form says how many spans still need one', () => {
        renderAll([span('s1', 'claim'), span('s2', 'claim'),
                   span('s3', 'claim', { stance: 'for' }), span('e1', 'evidence')]);
        expect(form().getAttribute('data-incomplete-reason'))
            .toBe('2 spans still need required attributes');
        expect(window.validateRequiredFields).toHaveBeenCalled();
    });

    test('setting the last one clears it', () => {
        renderAll([span('s1', 'claim')]);
        expect(form().hasAttribute('data-incomplete-reason')).toBe(true);
        chipOf('s1').click();
        const select = document.querySelector('#attributes-evidence select');
        select.value = 'neutral';
        select.dispatchEvent(new Event('change'));
        expect(form().hasAttribute('data-incomplete-reason')).toBe(false);
    });

    test('no spans, nothing missing', () => {
        renderAll([]);
        expect(form().hasAttribute('data-incomplete-reason')).toBe(false);
    });
});

describe('a new span', () => {
    test('opens the panel when a required value is unset', () => {
        renderAll([span('s1', 'claim')]);
        expect(SA.afterCreate('s1', 'evidence')).toBe(true);
        expect(SA.isOpen('evidence', 's1')).toBe(true);
    });

    test('does not when nothing required is missing', () => {
        renderAll([span('s1', 'claim', { stance: 'for' }), span('e1', 'evidence')]);
        expect(SA.afterCreate('s1', 'evidence')).toBe(false);
        expect(SA.afterCreate('e1', 'evidence')).toBe(false);
        expect(SA.isOpen('evidence', 's1')).toBe(false);
    });

    test('takes its label\'s defaults', () => {
        setupDom([{ name: 'stance', type: 'select', options: ['for', 'against'],
                    labels: ['claim'], default: 'for' }]);
        SA = loadModules();
        expect(SA.defaultsFor('evidence', 'claim')).toEqual({ stance: 'for' });
        expect(SA.defaultsFor('evidence', 'evidence')).toBeNull();
    });
});
