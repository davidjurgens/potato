/**
 * Per-span attributes: typed values an annotator sets on each span, such as
 * the stance of a claim.
 *
 * The definitions are the scheme's `attributes:` block, the same one image
 * shapes, video tracks and point-cloud objects use, normalized on the server
 * (schemas/object_attributes.py) and written on the span form as
 * `data-span-attributes`. The panel and its rules (label scoping, show_if,
 * defaults, required) come from object-attributes.js; this file connects them
 * to the span manager:
 *
 *   - each span of such a scheme gets a chip in its `.span-controls` that
 *     shows the values set and opens the panel for that span;
 *   - a new span takes its label's defaults, and opens the panel when a
 *     required attribute is still unset;
 *   - an edit is stored on the same span (SpanManager.saveSpanAttributes);
 *   - the span form's `data-incomplete-reason` counts spans still missing a
 *     required value, which keeps Next from moving on.
 */
(function () {
    'use strict';

    const FORM_SELECTOR = 'form.annotation-form.span[data-span-attributes]';
    const parsed = new Map();          // raw JSON -> definitions
    let openState = null;              // {schema, spanId}

    function attributesApi() {
        return (typeof window !== 'undefined' && window.ObjectAttributes) || null;
    }

    function manager() {
        return (typeof window !== 'undefined' && window.spanManager) || null;
    }

    function formFor(schema) {
        const forms = document.querySelectorAll(FORM_SELECTOR);
        for (const form of forms) {
            if (form.getAttribute('data-schema-name') === schema) return form;
        }
        return null;
    }

    function panelFor(schema) {
        const form = formFor(schema);
        return form ? form.querySelector('.object-attribute-panel') : null;
    }

    /** Every attribute the scheme declares, or [] for a scheme without any. */
    function schemeDefs(schema) {
        const form = formFor(schema);
        const raw = form ? form.getAttribute('data-span-attributes') : null;
        if (!raw) return [];
        if (!parsed.has(raw)) {
            let defs = [];
            try {
                defs = JSON.parse(raw);
            } catch (e) {
                console.warn('[SpanAttributes] Unreadable attribute definitions on', schema, e);
            }
            parsed.set(raw, Array.isArray(defs) ? defs : []);
        }
        return parsed.get(raw);
    }

    /** The attributes that apply to spans with this label. */
    function defsFor(schema, label) {
        const api = attributesApi();
        if (!api || !schema) return [];
        return api.defsFor(schemeDefs(schema), label);
    }

    /** The declared defaults for a new span, or null when there are none. */
    function defaultsFor(schema, label) {
        const api = attributesApi();
        if (!api || !defsFor(schema, label).length) return null;
        const values = api.defaults(schemeDefs(schema), label);
        return Object.keys(values).length ? values : null;
    }

    function spansOf(schema) {
        const sm = manager();
        const spans = (sm && sm.annotations && sm.annotations.spans) || [];
        return spans.filter(s => !schema || (s.schema || (sm && sm.currentSchema)) === schema);
    }

    function findSpan(spanId, schema) {
        return spansOf(schema).find(s => s.id === spanId) || null;
    }

    function formatValue(def, value) {
        if (Array.isArray(value)) return value.join(', ');
        if (def.type === 'bool') return value ? 'yes' : 'no';
        return String(value);
    }

    /**
     * What the chip says. `text` is the compact form drawn on the span (the
     * values, with each unset required attribute as "name?"); `full` names
     * every attribute with its value, for the tooltip and accessible name.
     */
    function summarize(defs, values) {
        const api = attributesApi();
        values = values || {};
        const shown = [];
        const full = [];
        const missing = [];
        defs.forEach(def => {
            if (!api.visible(def, values)) return;
            if (api.missing(def, values)) {
                if (def.required) missing.push(def.name);
                return;
            }
            const value = values[def.name];
            full.push(`${def.name}: ${formatValue(def, value)}`);
            if (def.type === 'bool') {
                if (value === true) shown.push(def.name);
            } else if (def.type === 'number') {
                shown.push(`${def.name} ${value}`);
            } else {
                shown.push(formatValue(def, value));
            }
        });
        const parts = shown.concat(missing.map(name => `${name}?`));
        return { text: parts.join(' · '), full: full.join('; '), missing: missing };
    }

    function chipLabel(defs) {
        // Nothing set and nothing required: name what can be set.
        const first = defs[0] ? defs[0].name : 'attributes';
        return defs.length > 1 ? `+ ${first}…` : `+ ${first}`;
    }

    /** Draw the chip's text, state and accessible name from the values. */
    function paintChip(chip, defs, values, label) {
        const summary = summarize(defs, values);
        chip.textContent = summary.text || chipLabel(defs);
        chip.classList.toggle('is-missing', summary.missing.length > 0);
        chip.classList.toggle('is-empty', !summary.text);
        let description = summary.full || 'none set';
        if (summary.missing.length) {
            description += `; required and unset: ${summary.missing.join(', ')}`;
        }
        chip.setAttribute('aria-label', `Attributes of this ${label} span: ${description}. Edit`);
        chip.title = `Attributes: ${description}`;
    }

    /**
     * Add the chip to a span's controls. Called by SpanManager while it
     * builds the overlay, so the chip is measured with the label when
     * crowded chips are collapsed.
     */
    function decorate(overlay, span, controls) {
        if (!overlay || !span || !controls || !attributesApi()) return;
        const defs = defsFor(span.schema, span.label);
        if (!defs.length) return;
        const values = span.attributes || {};
        overlay.dataset.attributes = JSON.stringify(values);

        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'span-attr-btn';
        chip.dataset.spanId = span.id;
        chip.dataset.schema = span.schema;
        chip.setAttribute('aria-haspopup', 'true');
        chip.setAttribute('aria-expanded', String(isOpen(span.schema, span.id)));
        const panel = panelFor(span.schema);
        if (panel && panel.id) chip.setAttribute('aria-controls', panel.id);
        paintChip(chip, defs, values, span.label);
        // The span layer selects text on mousedown; a press on the chip is
        // not the start of a selection.
        chip.addEventListener('mousedown', e => e.stopPropagation());
        chip.addEventListener('click', e => {
            e.stopPropagation();
            e.preventDefault();
            open(span.id, span.schema);
        });
        const deleteBtn = controls.querySelector('.span-delete-btn');
        if (deleteBtn) controls.insertBefore(chip, deleteBtn);
        else controls.appendChild(chip);
        if (isOpen(span.schema, span.id)) overlay.classList.add('attributes-open');
    }

    function isOpen(schema, spanId) {
        return !!openState && openState.schema === schema && openState.spanId === spanId;
    }

    function overlaysOf(spanId) {
        return Array.from(document.querySelectorAll('.span-overlay-pure'))
            .filter(o => o.dataset.annotationId === spanId);
    }

    function chipsOf(spanId) {
        return Array.from(document.querySelectorAll('.span-attr-btn'))
            .filter(c => c.dataset.spanId === spanId);
    }

    function markOpen() {
        document.querySelectorAll('.span-overlay-pure.attributes-open')
            .forEach(o => o.classList.remove('attributes-open'));
        document.querySelectorAll('.span-attr-btn[aria-expanded="true"]')
            .forEach(c => c.setAttribute('aria-expanded', 'false'));
        if (!openState) return;
        overlaysOf(openState.spanId).forEach(o => o.classList.add('attributes-open'));
        chipsOf(openState.spanId).forEach(c => c.setAttribute('aria-expanded', 'true'));
    }

    function firstControl(panel) {
        return panel.querySelector(
            '.attribute-field:not([hidden]) select, ' +
            '.attribute-field:not([hidden]) input');
    }

    /** Open the panel on one span: its label's attributes, its values. */
    function open(spanId, schema, options) {
        const api = attributesApi();
        const span = findSpan(spanId, schema);
        const panel = panelFor(schema);
        if (!api || !span || !panel) return false;
        installPanelKeys(panel);
        openState = { schema: schema, spanId: spanId };
        const values = Object.assign({}, span.attributes || {});
        api.render({
            panel: panel,
            defs: schemeDefs(schema),
            label: span.label,
            values: values,
            idPrefix: `span-attr-${schema}`,
            noun: 'span',
            onChange: edited => commit(span, edited),
        });
        const hint = panel.querySelector('.attribute-panel-hint');
        if (hint) {
            const text = (span.text || '').trim();
            const quote = Array.from(text).length > 60 ? `${Array.from(text).slice(0, 57).join('')}…` : text;
            hint.textContent = quote
                ? `Attributes of the "${span.label}" span “${quote}”. Esc closes.`
                : `Attributes of the selected "${span.label}" span. Esc closes.`;
        }
        panel.dataset.spanId = spanId;
        markOpen();
        if (!options || options.focus !== false) {
            if (typeof panel.scrollIntoView === 'function') {
                panel.scrollIntoView({ block: 'nearest' });
            }
            const control = firstControl(panel);
            if (control) control.focus();
        }
        return true;
    }

    /** Close the panel; with `returnFocus`, back to the span's chip. */
    function close(returnFocus) {
        if (!openState) return;
        const { schema, spanId } = openState;
        openState = null;
        const panel = panelFor(schema);
        const api = attributesApi();
        if (panel && api) {
            api.render({ panel: panel, defs: schemeDefs(schema), label: null, noun: 'span' });
            delete panel.dataset.spanId;
        }
        markOpen();
        if (returnFocus) {
            const chip = chipsOf(spanId)[0];
            if (chip) chip.focus();
        }
    }

    /** An edit in the panel: redraw the chip, store it, recount. */
    function commit(span, values) {
        const clean = {};
        Object.keys(values || {}).forEach(name => {
            const v = values[name];
            if (v === undefined || v === null || v === '') return;
            if (Array.isArray(v) && v.length === 0) return;
            clean[name] = Array.isArray(v) ? v.slice() : v;
        });
        span.attributes = clean;
        // The span manager replaces its span objects when it reloads (after
        // another span is made, say); the panel may still hold the old one.
        const current = findSpan(span.id, span.schema);
        if (current && current !== span) current.attributes = Object.assign({}, clean);
        const defs = defsFor(span.schema, span.label);
        overlaysOf(span.id).forEach(o => { o.dataset.attributes = JSON.stringify(clean); });
        chipsOf(span.id).forEach(chip => paintChip(chip, defs, clean, span.label));
        refreshRequirement(span.schema);
        const sm = manager();
        if (sm && typeof sm.saveSpanAttributes === 'function') {
            sm.saveSpanAttributes(span).catch(err => {
                console.error('[SpanAttributes] Could not store the attributes of', span.id, err);
            });
        }
    }

    /** Spans of this scheme still missing a required, visible value. */
    function incompleteCount(schema) {
        const api = attributesApi();
        if (!api) return 0;
        const defs = schemeDefs(schema);
        return spansOf(schema).filter(s => api.incomplete(defs, s.label, s.attributes || {})).length;
    }

    function refreshRequirement(schema) {
        const api = attributesApi();
        const form = formFor(schema);
        if (!api || !form) return;
        if (!schemeDefs(schema).some(d => d.required)) return;
        api.updateRequirement(panelFor(schema), form, incompleteCount(schema), 'span');
    }

    /** After a span the annotator made is stored and redrawn. */
    function afterCreate(spanId, schema) {
        const api = attributesApi();
        const span = findSpan(spanId, schema);
        if (!api || !span) return false;
        if (!api.incomplete(schemeDefs(schema), span.label, span.attributes || {})) return false;
        return open(spanId, schema);
    }

    /**
     * Keys typed in the panel belong to it. Label shortcuts fire on keyup and
     * skip a key whose keydown was handled, and they already skip text boxes
     * and selects; a checkbox is neither, so a digit pressed on one would
     * also toggle the label bound to it. The arrows would change the item.
     * Esc closes the panel and returns to the span's chip.
     */
    function installPanelKeys(panel) {
        if (panel.dataset.spanKeysInstalled) return;
        panel.dataset.spanKeysInstalled = 'true';
        panel.addEventListener('keydown', e => {
            if (e.key === 'Escape') {
                if (!openState) return;
                e.preventDefault();
                e.stopPropagation();
                close(true);
                return;
            }
            const target = e.target;
            if (!target || target.type !== 'checkbox') return;
            if (e.ctrlKey || e.metaKey || e.altKey) return;
            if ((e.key && e.key.length === 1 && e.key !== ' ')
                    || e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
                e.preventDefault();
            }
        }, true);
    }

    function onSpansRendered() {
        document.querySelectorAll(FORM_SELECTOR).forEach(form => {
            refreshRequirement(form.getAttribute('data-schema-name'));
        });
        if (openState && !findSpan(openState.spanId, openState.schema)) {
            // Deleted, or the item changed under it.
            close(false);
        } else {
            markOpen();
        }
    }

    if (typeof document !== 'undefined') {
        document.addEventListener('potato:spansRendered', onSpansRendered);
    }

    const api = {
        decorate, defaultsFor, defsFor, afterCreate, open, close, summarize,
        incompleteCount, refreshRequirement,
        isOpen: (schema, spanId) => isOpen(schema, spanId),
        _reset: () => { openState = null; parsed.clear(); },
    };
    if (typeof window !== 'undefined') window.SpanAttributes = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
