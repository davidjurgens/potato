"""
Error Span with Typed Severity Layout

Mark error spans in text, assign each an error type from a configurable taxonomy
and a severity level. Computes an overall quality score. This is the MQM
(Multidimensional Quality Metrics) annotation workflow.

Research: Lommel et al. "Multidimensional Quality Metrics" (themqm.org); WMT 2024 ESA.
"""

import json
import logging

from .identifier_utils import (
    safe_generate_layout,
    generate_element_identifier,
    generate_validation_attribute,
    escape_html_content,
    generate_layout_attributes
)


logger = logging.getLogger(__name__)

DEFAULT_SEVERITIES = [
    {"name": "Minor", "weight": -1},
    {"name": "Major", "weight": -5},
    {"name": "Critical", "weight": -10},
]
DEFAULT_MAX_SCORE = 100


def generate_error_span_layout(annotation_scheme):
    """
    Generate HTML for an Error Span with Typed Severity interface.

    Args:
        annotation_scheme (dict): Configuration including:
            - name: Schema identifier
            - description: Display description
            - error_types: List of {name, subtypes?} dicts. Optional: with
              none, the popup asks for a severity only.
            - severities: List of {name, weight} dicts
            - show_score: Whether to show quality score
            - max_score: Maximum quality score
            - source_field: Item field holding the text to annotate. Defaults
              to the configured text_key.

    Returns:
        tuple: (html_string, key_bindings)
    """
    return safe_generate_layout(annotation_scheme, _generate_error_span_layout_internal)


def _generate_error_span_layout_internal(annotation_scheme):
    schema_name = annotation_scheme['name']
    description = annotation_scheme['description']
    error_types = annotation_scheme.get('error_types', [])
    severities = annotation_scheme.get('severities', DEFAULT_SEVERITIES)
    show_score = annotation_scheme.get('show_score', True)
    max_score = annotation_scheme.get('max_score', DEFAULT_MAX_SCORE)
    # Which item field carries the text to mark errors in. Without it the
    # scheme always renders `text_key`, so an MQM task -- where the source is
    # the text field and the errors are in the translation -- marked up the
    # source. `text_edit` and `extractive_qa` already name their field this
    # way; nothing about `error_types`/`severities`/`show_score` hinted that
    # this one could not.
    source_field = annotation_scheme.get('source_field', '')

    # With no error_types the popup asks for severity alone and each error
    # is stored with an empty type (Contrastive ESA marks spans this way).

    layout_attrs = generate_layout_attributes(annotation_scheme)
    validation = generate_validation_attribute(annotation_scheme)
    identifiers = generate_element_identifier(schema_name, schema_name, "hidden")

    # Serialize config for JS
    config_json = json.dumps({
        'error_types': error_types,
        'severities': severities,
        'max_score': max_score,
        'show_score': show_score,
    })

    # Build error type options HTML for the popup
    type_options = ""
    for et in error_types:
        subtypes = et.get('subtypes', [])
        if subtypes:
            type_options += f'<optgroup label="{escape_html_content(et["name"])}">'
            for st in subtypes:
                type_options += f'<option value="{escape_html_content(et["name"])}::{escape_html_content(st)}">{escape_html_content(st)}</option>'
            type_options += '</optgroup>'
        else:
            type_options += f'<option value="{escape_html_content(et["name"])}">{escape_html_content(et["name"])}</option>'

    # Build severity radio buttons for the popup
    severity_radios = ""
    for sev in severities:
        severity_radios += f"""
            <label class="error-span-severity-option">
                <input type="radio" name="error-span-severity-{schema_name}" value="{escape_html_content(sev['name'])}">
                <span class="error-span-severity-label">{escape_html_content(sev['name'])} ({sev['weight']:+d})</span>
            </label>
        """

    type_field = ""
    if error_types:
        type_field = f"""
                <div class="error-span-popup-field">
                    <label for="{schema_name}-popup-type">Error type:</label>
                    <select id="{schema_name}-popup-type" class="error-span-type-select">
                        {type_options}
                    </select>
                </div>"""

    score_display = ""
    if show_score:
        score_display = f"""
            <div class="error-span-score" id="{schema_name}-score">
                Score: <strong id="{schema_name}-score-value">{max_score}</strong> / {max_score}
            </div>
        """

    html = f"""
    <form id="{escape_html_content(schema_name)}" class="annotation-form shadcn-error-span-container"
          action="javascript:void(0)"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-annotation-type="error_span"
          data-schema-name="{escape_html_content(schema_name)}"
          data-source-field="{escape_html_content(source_field)}"
          {layout_attrs}>
        <fieldset schema_name="{escape_html_content(schema_name)}">
            <legend class="shadcn-error-span-title">{escape_html_content(description)}</legend>

            <div class="error-span-text-container" id="{schema_name}-text"
                 data-schema="{escape_html_content(schema_name)}"
                 onmouseup="errorSpanHandleSelection('{escape_html_content(schema_name)}')">
            </div>
            <div class="error-span-hint">Select text above to mark an error</div>

            {score_display}

            <!-- Error annotation popup (hidden by default) -->
            <div class="error-span-popup" id="{schema_name}-popup" style="display:none;">
                <div class="error-span-popup-header" id="{schema_name}-popup-header">Annotate error</div>
                <div class="error-span-popup-selection" id="{schema_name}-popup-selection"></div>
                <div class="error-span-popup-hint" id="{schema_name}-popup-hint" style="display:none;">
                    Select other text above to change the extent.
                </div>
                {type_field}
                <div class="error-span-popup-field">
                    <label>Severity:</label>
                    <div class="error-span-severity-group">
                        {severity_radios}
                    </div>
                </div>
                <div class="error-span-popup-message" id="{schema_name}-popup-message" role="alert"></div>
                <div class="error-span-popup-actions">
                    <button type="button" class="error-span-popup-save"
                            onclick="errorSpanSaveAnnotation('{escape_html_content(schema_name)}')">Save</button>
                    <button type="button" class="error-span-popup-cancel"
                            onclick="errorSpanCancelPopup('{escape_html_content(schema_name)}')">Cancel</button>
                </div>
            </div>

            <!-- Error list -->
            <div class="error-span-list" id="{schema_name}-error-list">
                <div class="error-span-list-header">Marked Errors:</div>
                <div class="error-span-list-items" id="{schema_name}-error-items"></div>
            </div>

            <input type="hidden"
                   class="annotation-input error-span-data-input"
                   id="{identifiers['id']}"
                   name="{identifiers['name']}"
                   schema="{identifiers['schema']}"
                   label_name="{identifiers['label_name']}"
                   validation="{validation}"
                   value="">
        </fieldset>
    </form>

    <script>
    (function() {{
        var errorSpanState = {{}};

        function getState(schemaName) {{
            if (!errorSpanState[schemaName]) {{
                errorSpanState[schemaName] = {{
                    errors: [],
                    config: {config_json},
                    pendingSelection: null,
                    editingIndex: null
                }};
            }}
            return errorSpanState[schemaName];
        }}

        function typeKey(err) {{
            return err.subtype ? err.type + '::' + err.subtype : (err.type || '');
        }}

        function showPopup(schemaName, editing) {{
            var state = getState(schemaName);
            var popup = document.getElementById(schemaName + '-popup');
            popup.style.display = 'block';
            document.getElementById(schemaName + '-popup-header').textContent =
                editing ? 'Edit error' : 'Annotate error';
            document.getElementById(schemaName + '-popup-hint').style.display = editing ? '' : 'none';
            document.getElementById(schemaName + '-popup-message').textContent = '';
            var selPreview = document.getElementById(schemaName + '-popup-selection');
            if (selPreview) selPreview.textContent = '“' + state.pendingSelection.text + '”';
        }}

        function highlightPending(schemaName) {{
            var state = getState(schemaName);
            var container = document.getElementById(schemaName + '-text');
            var origText = container.dataset.originalText || container.textContent;
            if (!container.dataset.originalText) container.dataset.originalText = origText;
            var p = state.pendingSelection;
            container.innerHTML = escapeHtml(origText.substring(0, p.start)) +
                '<span class="error-span-pending">' + escapeHtml(origText.substring(p.start, p.end)) +
                '</span>' + escapeHtml(origText.substring(p.end));
        }}

        window.errorSpanHandleSelection = function(schemaName) {{
            var container = document.getElementById(schemaName + '-text');
            var selection = window.getSelection();
            if (!selection.rangeCount || selection.isCollapsed) return;

            var range = selection.getRangeAt(0);
            if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) return;

            var raw = selection.toString();
            var text = raw.trim();
            if (!text) return;

            // Offsets of the trimmed selection in the container's text
            var preRange = document.createRange();
            preRange.setStart(container, 0);
            preRange.setEnd(range.startContainer, range.startOffset);
            var start = preRange.toString().length + (raw.length - raw.replace(/^\\s+/, '').length);
            var end = start + text.length;

            var state = getState(schemaName);
            var editing = state.editingIndex !== null && state.editingIndex !== undefined;
            state.pendingSelection = {{ text: text, start: start, end: end }};
            highlightPending(schemaName);
            selection.removeAllRanges();

            if (editing) {{
                // The type and severity already chosen stay; only the extent moves.
                showPopup(schemaName, true);
                return;
            }}
            showPopup(schemaName, false);
            var typeSelect = document.getElementById(schemaName + '-popup-type');
            if (typeSelect) typeSelect.selectedIndex = 0;
            var popup = document.getElementById(schemaName + '-popup');
            popup.querySelectorAll('input[type="radio"]').forEach(function(r) {{ r.checked = false; }});
        }};

        window.errorSpanEditError = function(schemaName, index) {{
            var state = getState(schemaName);
            var err = state.errors[index];
            if (!err) return;
            state.editingIndex = index;
            state.pendingSelection = {{ text: err.text, start: err.start, end: err.end }};
            highlightPending(schemaName);
            showPopup(schemaName, true);
            var typeSelect = document.getElementById(schemaName + '-popup-type');
            if (typeSelect) typeSelect.value = typeKey(err);
            var popup = document.getElementById(schemaName + '-popup');
            popup.querySelectorAll('input[type="radio"]').forEach(function(r) {{
                r.checked = (r.value === err.severity);
            }});
            var first = typeSelect || popup.querySelector('input[type="radio"]:checked') ||
                        popup.querySelector('input[type="radio"]');
            if (first) first.focus();
        }};

        window.errorSpanSaveAnnotation = function(schemaName) {{
            var state = getState(schemaName);
            if (!state.pendingSelection) return;

            var typeSelect = document.getElementById(schemaName + '-popup-type');
            var typeValue = typeSelect ? typeSelect.value : '';
            var severityRadio = document.querySelector('input[name="error-span-severity-' + schemaName + '"]:checked');
            if (!severityRadio) {{
                document.getElementById(schemaName + '-popup-message').textContent = 'Choose a severity.';
                return;
            }}

            var typeParts = typeValue.split('::');
            var error = {{
                start: state.pendingSelection.start,
                end: state.pendingSelection.end,
                text: state.pendingSelection.text,
                type: typeParts[0] || '',
                subtype: typeParts.length > 1 ? typeParts[1] : '',
                severity: severityRadio.value
            }};

            var index = state.editingIndex;
            if (index !== null && index !== undefined && state.errors[index]) {{
                var before = state.errors[index];
                // An error loaded from an earlier annotation keeps that origin,
                // and records that this annotator changed it.
                if (before.prior) {{
                    error.prior = true;
                    var changed = before.start !== error.start || before.end !== error.end ||
                        typeKey(before) !== typeKey(error) || before.severity !== error.severity;
                    if (changed || before.revised) error.revised = true;
                }}
                state.errors[index] = error;
            }} else {{
                state.errors.push(error);
            }}
            state.pendingSelection = null;
            state.editingIndex = null;

            document.getElementById(schemaName + '-popup').style.display = 'none';
            errorSpanUpdateDisplay(schemaName);
            errorSpanSaveData(schemaName);
        }};

        window.errorSpanCancelPopup = function(schemaName) {{
            var state = getState(schemaName);
            state.pendingSelection = null;
            state.editingIndex = null;
            document.getElementById(schemaName + '-popup').style.display = 'none';
            // Remove pending highlight — re-render with current errors
            errorSpanUpdateDisplay(schemaName);
        }};

        window.errorSpanRemoveError = function(schemaName, index) {{
            var state = getState(schemaName);
            state.errors.splice(index, 1);
            state.editingIndex = null;
            state.pendingSelection = null;
            document.getElementById(schemaName + '-popup').style.display = 'none';
            errorSpanUpdateDisplay(schemaName);
            errorSpanSaveData(schemaName);
        }};

        function errorSpanUpdateDisplay(schemaName) {{
            var state = getState(schemaName);
            var container = document.getElementById(schemaName + '-text');
            var originalText = container.dataset.originalText || container.textContent;
            if (!container.dataset.originalText) container.dataset.originalText = originalText;

            // Rebuild text with error highlights. Each mark carries the index of
            // its error in state.errors, so a click opens that error for editing.
            var order = state.errors.map(function(err, idx) {{ return idx; }});
            order.sort(function(a, b) {{ return state.errors[a].start - state.errors[b].start; }});
            var html = '';
            var pos = 0;
            order.forEach(function(idx) {{
                var err = state.errors[idx];
                if (err.start < pos) return;  // overlaps an earlier mark; listed only
                html += escapeHtml(originalText.substring(pos, err.start));
                var label = (err.type ? err.type + (err.subtype ? '/' + err.subtype : '') + ', ' : '') + err.severity;
                html += '<span class="error-span-marked error-span-sev-' + escapeHtml(String(err.severity).toLowerCase()) +
                    (err.prior ? ' error-span-prior' : '') + '" title="' + escapeHtml(label) + '"' +
                    ' role="button" tabindex="0" data-error-index="' + idx + '">' +
                    escapeHtml(originalText.substring(err.start, err.end)) + '</span>';
                pos = err.end;
            }});
            html += escapeHtml(originalText.substring(pos));
            container.innerHTML = html;
            container.querySelectorAll('.error-span-marked').forEach(function(mark) {{
                var open = function(ev) {{
                    ev.stopPropagation();
                    window.errorSpanEditError(schemaName, Number(mark.dataset.errorIndex));
                }};
                mark.addEventListener('click', function(ev) {{
                    var sel = window.getSelection();
                    if (sel && !sel.isCollapsed) return;  // a drag that starts on a mark selects text
                    open(ev);
                }});
                mark.addEventListener('keydown', function(ev) {{
                    if (ev.key === 'Enter' || ev.key === ' ') {{ ev.preventDefault(); open(ev); }}
                }});
            }});

            // Update error list
            var listItems = document.getElementById(schemaName + '-error-items');
            var listHtml = '';
            state.errors.forEach(function(err, idx) {{
                listHtml += '<div class="error-span-list-item' + (err.prior ? ' error-span-prior' : '') + '">' +
                    '<span class="error-span-list-text">"' + escapeHtml(err.text.substring(0, 30)) + (err.text.length > 30 ? '...' : '') + '"</span> ' +
                    (err.type ? '<span class="error-span-list-type">' + escapeHtml(err.type) + (err.subtype ? '/' + escapeHtml(err.subtype) : '') + '</span> ' : '') +
                    '<span class="error-span-list-severity error-span-sev-' + escapeHtml(String(err.severity).toLowerCase()) + '">' + escapeHtml(err.severity) + '</span> ' +
                    (err.prior ? '<span class="error-span-list-origin">' + (err.revised ? 'earlier, changed' : 'earlier') + '</span> ' : '') +
                    '<button type="button" class="error-span-edit-btn" data-error-index="' + idx + '" aria-label="Edit error">Edit</button>' +
                    '<button type="button" class="error-span-remove-btn" data-error-index="' + idx + '" aria-label="Remove error">&times;</button>' +
                    '</div>';
            }});
            listItems.innerHTML = listHtml || '<div class="error-span-list-empty">No errors marked</div>';
            listItems.querySelectorAll('.error-span-edit-btn').forEach(function(btn) {{
                btn.addEventListener('click', function() {{
                    window.errorSpanEditError(schemaName, Number(btn.dataset.errorIndex));
                }});
            }});
            listItems.querySelectorAll('.error-span-remove-btn').forEach(function(btn) {{
                btn.addEventListener('click', function() {{
                    window.errorSpanRemoveError(schemaName, Number(btn.dataset.errorIndex));
                }});
            }});

            // Update score
            if (state.config.show_score) {{
                var totalPenalty = 0;
                state.errors.forEach(function(err) {{
                    var sev = state.config.severities.find(function(s) {{ return s.name === err.severity; }});
                    if (sev) totalPenalty += Math.abs(sev.weight);
                }});
                var score = Math.max(0, state.config.max_score - totalPenalty);
                var scoreEl = document.getElementById(schemaName + '-score-value');
                if (scoreEl) scoreEl.textContent = score;
            }}
        }}

        function errorSpanSaveData(schemaName) {{
            var state = getState(schemaName);
            var totalPenalty = 0;
            state.errors.forEach(function(err) {{
                var sev = state.config.severities.find(function(s) {{ return s.name === err.severity; }});
                if (sev) totalPenalty += Math.abs(sev.weight);
            }});
            var score = Math.max(0, state.config.max_score - totalPenalty);

            var data = JSON.stringify({{
                errors: state.errors,
                score: score
            }});
            var input = document.getElementById(schemaName).querySelector('.error-span-data-input');
            input.value = data;
            input.setAttribute('data-modified', 'true');
            input.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }}

        function escapeHtml(str) {{
            // Quotes too: a stored type and severity go inside title="..." and
            // class="...", and in a live session they are a teammate's.
            return String(str == null ? '' : str).replace(/&/g, '&amp;').replace(/</g, '&lt;')
                .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
        }}

        // Make state accessible for populate/clear
        window._errorSpanState = errorSpanState;
        window._errorSpanGetState = getState;
        window._errorSpanUpdateDisplay = errorSpanUpdateDisplay;
        window._errorSpanSaveData = errorSpanSaveData;
    }})();
    </script>
    """

    logger.info(f"Generated error span layout for {schema_name}")
    return html, []


def _utf16_offset(text, index):
    """The widget measures offsets in UTF-16 code units (JavaScript string
    indices); a model reports code points. They differ past any character
    outside the Basic Multilingual Plane, such as an emoji."""
    return len(text[:index].encode("utf-16-le")) // 2


def prior_errors_value(scheme, payload, item=None, config=None):
    """The hidden-input value that loads earlier errors into the widget, or
    None when nothing in *payload* fits the scheme.

    *payload* is a list of errors, or ``{"errors": [...]}``. Each error has a
    ``severity`` from the scheme, a ``type`` (``"Type"`` or ``"Type::Subtype"``,
    or ``type`` and ``subtype``) from its ``error_types`` when it has any, and
    either ``start``/``end`` code-point offsets into the text the scheme marks
    or the ``text`` of the error, which is found at its first occurrence. An
    error that fits nothing, or overlaps one kept before it, is left out and
    logged. Each kept error is stored with ``prior: true``; the widget adds
    ``revised: true`` when the annotator changes one.
    """
    name = str(scheme.get("name") or "")
    errors_in = payload.get("errors") if isinstance(payload, dict) else payload
    if isinstance(errors_in, str):
        try:
            errors_in = json.loads(errors_in)
        except ValueError:
            errors_in = None
        if isinstance(errors_in, dict):
            errors_in = errors_in.get("errors")
    if not isinstance(errors_in, list):
        return None

    item = item if isinstance(item, dict) else {}
    text = None
    source_field = scheme.get("source_field")
    if source_field and isinstance(item.get(source_field), str):
        text = item[source_field]
    else:
        text_key = ((config or {}).get("item_properties") or {}).get("text_key", "text")
        if isinstance(item.get(text_key), str):
            text = item[text_key]
    if text is None:
        logger.warning("Earlier errors for error_span %r: the item has no text to place them in", name)
        return None

    severities = {s.get("name"): s for s in scheme.get("severities") or DEFAULT_SEVERITIES
                  if isinstance(s, dict)}
    types = {}
    for et in scheme.get("error_types") or []:
        if isinstance(et, dict) and et.get("name"):
            types[str(et["name"])] = {str(st) for st in et.get("subtypes") or []}

    kept, dropped = [], 0
    for err in errors_in:
        if not isinstance(err, dict) or str(err.get("severity")) not in severities:
            dropped += 1
            continue
        etype, subtype = str(err.get("type") or ""), str(err.get("subtype") or "")
        if "::" in etype and not subtype:
            etype, subtype = etype.split("::", 1)
        if types:
            if etype not in types or (subtype and subtype not in types[etype]) \
                    or (types[etype] and not subtype):
                dropped += 1
                continue
        else:
            etype, subtype = "", ""
        start, end = err.get("start"), err.get("end")
        if isinstance(start, int) and isinstance(end, int) and not isinstance(start, bool) \
                and not isinstance(end, bool):
            if not 0 <= start < end <= len(text):
                dropped += 1
                continue
        elif isinstance(err.get("text"), str) and err["text"].strip():
            start = text.find(err["text"].strip())
            if start < 0:
                dropped += 1
                continue
            end = start + len(err["text"].strip())
        else:
            dropped += 1
            continue
        kept.append((start, end, etype, subtype, str(err["severity"])))

    # Overlapping errors cannot both be shown: the more severe one is kept
    # (then the earlier one), and each one left out is named in the log.
    def weight(item):
        return abs(severities[item[4]].get("weight", 0) or 0)
    chosen = []
    for candidate in sorted(kept, key=lambda k: (-weight(k), k[0], k[1])):
        if any(candidate[0] < c[1] and c[0] < candidate[1] for c in chosen):
            logger.warning("Earlier errors for error_span %r: %r (%s) overlaps a more severe "
                           "or earlier error and is left out", name, text[candidate[0]:candidate[1]],
                           candidate[4])
            continue
        chosen.append(candidate)
    errors = [{
        "start": _utf16_offset(text, start), "end": _utf16_offset(text, end),
        "text": text[start:end], "type": etype, "subtype": subtype,
        "severity": severity, "prior": True,
    } for start, end, etype, subtype, severity in sorted(chosen)]
    if dropped:
        logger.warning("Earlier errors for error_span %r: %d left out that do not fit "
                       "the scheme or the text", name, dropped)
    if not errors:
        return None
    max_score = scheme.get("max_score", DEFAULT_MAX_SCORE)
    penalty = sum(abs(severities[e["severity"]].get("weight", 0)) for e in errors)
    return json.dumps({"errors": errors, "score": max(0, max_score - penalty)})

