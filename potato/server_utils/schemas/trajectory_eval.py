"""
Trajectory Evaluation Layout

Per-step error marking for agent traces. For each step the annotator marks:
correctness (correct / incorrect / partially_correct), error type from a
configurable taxonomy, severity, and a free-text rationale.

Research: TRAIL (Trace Reasoning and Agentic Issue Localization),
          AgentRewardBench, Anthropic "Demystifying Evals for AI Agents".
"""

import json
import logging
from typing import Dict, Any, Tuple, List

from .identifier_utils import (
    safe_generate_layout,
    generate_element_identifier,
    generate_validation_attribute,
    escape_html_content,
    generate_layout_attributes,
)

logger = logging.getLogger(__name__)

DEFAULT_CORRECTNESS = ["correct", "incorrect", "partially_correct"]
DEFAULT_SEVERITIES = [
    {"name": "minor", "weight": -1},
    {"name": "major", "weight": -5},
    {"name": "critical", "weight": -10},
]

#: ``step_notes`` values. ``errors``: the only free text is the rationale in
#: the error panel, which opens on a step marked wrong and is cleared when the
#: step is marked correct. ``always``: every step also gets a note box outside
#: that panel, stored as the step's ``note`` and kept whatever the step's
#: correctness becomes.
STEP_NOTES_MODES = ("errors", "always")


def step_notes_mode(annotation_scheme: Dict[str, Any]) -> str:
    """The scheme's ``step_notes`` value, or ValueError naming the choices."""
    mode = annotation_scheme.get("step_notes", "errors")
    if mode is None:
        return "errors"
    if not isinstance(mode, str) or mode not in STEP_NOTES_MODES:
        raise ValueError(
            f"trajectory_eval step_notes must be one of "
            f"{', '.join(STEP_NOTES_MODES)}, not {mode!r}")
    return mode


def _normalize_error_types(error_types: Any) -> List[Dict[str, Any]]:
    """Coerce ``error_types`` into a list of ``{"name", "subtypes"}`` dicts.

    Tolerates the natural shorthand of a plain list of strings
    (``error_types: [foo, bar]``) and dicts that use ``label`` instead of
    ``name``, so a reasonable config can't blow up the layout generator with an
    opaque ``'str' object has no attribute 'get'``.
    """
    normalized: List[Dict[str, Any]] = []
    if not isinstance(error_types, (list, tuple)):
        return normalized
    for et in error_types:
        if isinstance(et, str):
            normalized.append({"name": et, "subtypes": []})
        elif isinstance(et, dict):
            name = et.get("name", et.get("label", ""))
            if not name:
                continue
            subtypes = et.get("subtypes", []) or []
            if not isinstance(subtypes, (list, tuple)):
                subtypes = [subtypes]
            normalized.append({"name": str(name), "subtypes": [str(s) for s in subtypes]})
        # silently skip anything else (None, ints, …) rather than crash
    return normalized


def generate_trajectory_eval_layout(
    annotation_scheme: Dict[str, Any],
) -> Tuple[str, List[Tuple[str, str]]]:
    """Generate HTML for a trajectory evaluation interface.

    Args:
        annotation_scheme: Configuration dict.  Required keys: ``name``,
            ``description``.  Optional: ``steps_key``, ``step_text_key``,
            ``correctness_options``, ``error_types``, ``severities``,
            ``show_score``.

    Returns:
        ``(html, keybindings)`` tuple.
    """
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _generate_internal(
    annotation_scheme: Dict[str, Any],
) -> Tuple[str, List[Tuple[str, str]]]:
    schema_name = annotation_scheme["name"]
    description = annotation_scheme["description"]

    steps_key = annotation_scheme.get("steps_key", "steps")
    step_text_key = annotation_scheme.get("step_text_key", "action")
    correctness_options = annotation_scheme.get("correctness_options", DEFAULT_CORRECTNESS)
    error_types = _normalize_error_types(annotation_scheme.get("error_types", []))
    severities = annotation_scheme.get("severities", DEFAULT_SEVERITIES)
    show_score = annotation_scheme.get("show_score", True)
    max_score = annotation_scheme.get("max_score", 100)
    step_notes = step_notes_mode(annotation_scheme)

    layout_attrs = generate_layout_attributes(annotation_scheme)
    validation = generate_validation_attribute(annotation_scheme)
    identifiers = generate_element_identifier(schema_name, schema_name, "hidden")

    # Serialize config for JS IIFE
    config_json = json.dumps({
        "steps_key": steps_key,
        "step_text_key": step_text_key,
        "correctness_options": correctness_options,
        "error_types": error_types,
        "severities": severities,
        "show_score": show_score,
        "max_score": max_score,
        "step_notes": step_notes,
    })

    # Build error type <option> elements
    type_options_html = '<option value="">-- select error type --</option>'
    for et in error_types:
        subtypes = et.get("subtypes", [])
        if subtypes:
            type_options_html += f'<optgroup label="{escape_html_content(et["name"])}">'
            for st in subtypes:
                val = f'{escape_html_content(et["name"])}::{escape_html_content(st)}'
                type_options_html += f'<option value="{val}">{escape_html_content(st)}</option>'
            type_options_html += "</optgroup>"
        else:
            type_options_html += (
                f'<option value="{escape_html_content(et["name"])}">'
                f'{escape_html_content(et["name"])}</option>'
            )

    # Build severity radio buttons
    severity_radios_html = ""
    for sev in severities:
        severity_radios_html += f"""
            <label class="traj-severity-option">
                <input type="radio" class="traj-severity-radio"
                       name="traj-severity-STEPIDX-{escape_html_content(schema_name)}"
                       value="{escape_html_content(sev['name'])}">
                <span>{escape_html_content(sev['name'])} ({sev['weight']:+d})</span>
            </label>"""

    # Build correctness buttons
    correctness_btns = ""
    for opt in correctness_options:
        label = opt.replace("_", " ").title()
        css_cls = f"traj-correctness-{opt}"
        correctness_btns += (
            f'<button type="button" class="traj-correctness-btn {css_cls}" '
            f'data-value="{escape_html_content(opt)}">'
            f'{escape_html_content(label)}</button> '
        )

    score_html = ""
    if show_score:
        score_html = f"""
            <div class="traj-score" id="{escape_html_content(schema_name)}-score">
                Score: <strong id="{escape_html_content(schema_name)}-score-value">{max_score}</strong> / {max_score}<span
                    class="traj-score-note" id="{escape_html_content(schema_name)}-score-note"
                    role="status" aria-live="polite"></span>
            </div>"""

    esc_schema = escape_html_content(schema_name)

    # The per-step note box (step_notes: always). It sits outside the error
    # panel, so it shows on every step and survives the step being re-marked.
    note_field_html = ""
    if step_notes == "always":
        note_field_html = (
            '<div class="traj-field traj-note-field">'
            f'<label for="{esc_schema}-note-STEPIDX">Note:</label>'
            f'<textarea class="traj-note" id="{esc_schema}-note-STEPIDX" '
            'data-step="STEPIDX" rows="2" '
            'placeholder="Anything to note about this step (optional)"></textarea>'
            '</div>'
        )

    html = f"""
    <form id="{esc_schema}" class="annotation-form trajectory-eval-container"
          action="javascript:void(0)"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-annotation-type="trajectory_eval"
          data-schema-name="{esc_schema}"
          data-steps-key="{escape_html_content(steps_key)}"
          data-step-text-key="{escape_html_content(step_text_key)}"
          {layout_attrs}>
        <fieldset schema="{esc_schema}">
            <legend class="traj-eval-title">{escape_html_content(description)}</legend>

            {score_html}

            <!-- Step cards rendered by JS from instance data -->
            <div class="traj-steps-container" id="{esc_schema}-steps"></div>

            <input type="hidden"
                   class="annotation-input trajectory-eval-data-input"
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
        var _trajState = {{}};
        var SCHEMA = '{esc_schema}';
        var CONFIG = {config_json};
        var TYPE_OPTIONS_HTML = {json.dumps(type_options_html)};
        var SEVERITY_RADIOS_TEMPLATE = {json.dumps(severity_radios_html)};
        var CORRECTNESS_BTNS_TEMPLATE = {json.dumps(correctness_btns)};
        var NOTE_FIELD_TEMPLATE = {json.dumps(note_field_html)};

        function getState() {{
            if (!_trajState[SCHEMA]) {{
                _trajState[SCHEMA] = {{ steps: [] }};
            }}
            return _trajState[SCHEMA];
        }}

        /* ---- build step cards from instance data ---- */
        function buildStepCards() {{
            var container = document.getElementById(SCHEMA + '-steps');
            if (!container) return;

            // Read steps from the instance data embedded in the page
            var steps = [];
            try {{
                var instanceDataEl = document.querySelector('[data-instance-json]');
                if (instanceDataEl) {{
                    var instanceData = JSON.parse(instanceDataEl.getAttribute('data-instance-json'));
                    steps = instanceData[CONFIG.steps_key] || [];
                }}
            }} catch(e) {{}}

            // Fallback: try reading from the displayed text content
            if (!steps.length) {{
                var textEl = document.getElementById('text-content') || document.getElementById('instance-text');
                if (textEl) {{
                    try {{
                        var parsed = JSON.parse(textEl.textContent || textEl.innerText);
                        if (parsed && parsed[CONFIG.steps_key]) {{
                            steps = parsed[CONFIG.steps_key];
                        }}
                    }} catch(e2) {{}}
                }}
            }}

            if (!steps.length) {{
                // Show waiting state instead of error — steps may arrive
                // dynamically via live agent SSE events
                container.innerHTML = '<div class="traj-no-steps traj-waiting-steps">' +
                    'Waiting for agent steps\u2026 ' +
                    '<span style="font-size:0.85em;color:#999;">(steps will appear here as the agent runs)</span></div>';
                return;
            }}

            var state = getState();
            if (!state.steps.length) {{
                steps.forEach(function(_, i) {{
                    state.steps.push({{ step_index: i, correctness: null }});
                }});
            }}

            container.innerHTML = '';
            steps.forEach(function(step, idx) {{
                /* _appendStepCard attaches this card's handlers itself; a
                   sweep over the container afterwards bound every one of them
                   a second time. */
                _appendStepCard(container, step, idx);
            }});
        }}

        /* ---- render a single step card ---- */
        function _buildStepCardHtml(step, idx) {{
            var stepText = typeof step === 'string'
                ? step
                : (step[CONFIG.step_text_key] || step.text || step.content
                   || step.reasoning || step.thought || step.action_type
                   || JSON.stringify(step));
            // Include the thought if available (VLM chain-of-thought)
            var thoughtHtml = '';
            if (step.thought) {{
                thoughtHtml = '<div class="traj-step-thought">' +
                    '<span class="traj-thought-label">Thought:</span> ' +
                    escapeHtml(step.thought) + '</div>';
            }}
            var corBtns = CORRECTNESS_BTNS_TEMPLATE.replace(/STEPIDX/g, idx);
            var sevRadios = SEVERITY_RADIOS_TEMPLATE.replace(/STEPIDX/g, idx);
            var noteField = NOTE_FIELD_TEMPLATE.replace(/STEPIDX/g, idx);

            return '<div class="traj-step-card" data-step-index="' + idx + '">' +
                '<div class="traj-step-header">' +
                    '<span class="traj-step-number">Step ' + (idx + 1) + '</span>' +
                    '<span class="traj-step-status" id="' + SCHEMA + '-status-' + idx + '"></span>' +
                '</div>' +
                '<div class="traj-step-text">' + escapeHtml(stepText) + '</div>' +
                thoughtHtml +
                '<div class="traj-correctness-row">' + corBtns + '</div>' +
                noteField +
                '<div class="traj-error-details" id="' + SCHEMA + '-error-' + idx + '" style="display:none;">' +
                    '<div class="traj-field"><label>Error Type:</label>' +
                        '<select class="traj-error-type" data-step="' + idx + '">' + TYPE_OPTIONS_HTML + '</select>' +
                    '</div>' +
                    '<div class="traj-field"><label>Severity:</label>' +
                        '<div class="traj-severity-group">' + sevRadios + '</div>' +
                    '</div>' +
                    '<div class="traj-field"><label>Rationale:</label>' +
                        '<textarea class="traj-rationale" data-step="' + idx + '" rows="2" placeholder="Explain the error..."></textarea>' +
                    '</div>' +
                '</div>' +
            '</div>';
        }}

        function _appendStepCard(container, step, idx) {{
            var div = document.createElement('div');
            div.innerHTML = _buildStepCardHtml(step, idx);
            var card = div.firstElementChild;
            container.appendChild(card);
            _attachSingleCardHandlers(card, idx);
        }}

        /* ---- add a step dynamically (called by live agent SSE) ---- */
        function addStep(stepData) {{
            var container = document.getElementById(SCHEMA + '-steps');
            if (!container) return;

            // Clear the "waiting" message if present
            var waiting = container.querySelector('.traj-waiting-steps');
            if (waiting) waiting.remove();

            var state = getState();
            var idx = state.steps.length;
            state.steps.push({{ step_index: idx, correctness: null }});

            _appendStepCard(container, stepData, idx);
            saveState();
        }}

        /* ---- event handlers ---- */
        function _attachSingleCardHandlers(card, idx) {{
            /* Bind once per card. The correctness handler is a TOGGLE: it
               clears the value when clicked on the value already stored. So a
               card whose handlers were bound twice ran set-then-clear on a
               single click and recorded nothing at all — the button never even
               kept its `selected` class. That is what a second bind did here
               for real, so the guard stays even though the duplicate call it
               was covering has been removed. */
            if (card.dataset.trajHandlersBound === 'true') return;
            card.dataset.trajHandlersBound = 'true';

            card.querySelectorAll('.traj-correctness-btn').forEach(function(btn) {{
                btn.addEventListener('click', function() {{
                    var value = btn.getAttribute('data-value');
                    var state = getState();
                    if (state.steps[idx] && state.steps[idx].correctness === value) {{
                        /* Un-judging a step drops its error fields but not
                           its note: the note is about the step, not about
                           the verdict. */
                        var keptNote = state.steps[idx].note;
                        state.steps[idx] = {{ step_index: idx, correctness: null }};
                        if (keptNote) state.steps[idx].note = keptNote;
                    }} else {{
                        if (!state.steps[idx]) state.steps[idx] = {{ step_index: idx }};
                        state.steps[idx].correctness = value;
                    }}
                    card.querySelectorAll('.traj-correctness-btn').forEach(function(b) {{
                        b.classList.remove('selected');
                    }});
                    if (state.steps[idx].correctness === value) {{
                        btn.classList.add('selected');
                    }}
                    var errorDiv = document.getElementById(SCHEMA + '-error-' + idx);
                    var hideErrors = (value === 'correct' || !state.steps[idx].correctness);
                    if (errorDiv) {{
                        errorDiv.style.display = hideErrors ? 'none' : 'block';
                    }}
                    /* A step the annotator has just called correct must not
                       keep the severity they picked while it was wrong: the
                       panel holding that radio is hidden, so nothing on screen
                       says the deduction is still there, and the score came
                       back 95/100 for a trajectory with no errors in it. */
                    if (hideErrors) clearErrorFields(card, idx);
                    updateStepStatus(idx);
                    updateScore();
                    saveState();
                }});
            }});

            card.querySelectorAll('.traj-error-type').forEach(function(sel) {{
                sel.addEventListener('change', function() {{
                    var state = getState();
                    if (!state.steps[idx]) return;
                    var parts = sel.value.split('::');
                    state.steps[idx].error_type = parts[0] || '';
                    state.steps[idx].error_subtype = parts[1] || '';
                    saveState();
                }});
            }});

            card.querySelectorAll('.traj-severity-group input[type="radio"]').forEach(function(radio) {{
                radio.addEventListener('change', function() {{
                    var state = getState();
                    if (!state.steps[idx]) return;
                    state.steps[idx].severity = radio.value;
                    updateScore();
                    saveState();
                }});
            }});

            card.querySelectorAll('.traj-rationale').forEach(function(ta) {{
                ta.addEventListener('input', function() {{
                    var state = getState();
                    if (!state.steps[idx]) return;
                    state.steps[idx].rationale = ta.value;
                    saveState();
                }});
            }});

            card.querySelectorAll('.traj-note').forEach(function(ta) {{
                ta.addEventListener('input', function() {{
                    /* A note can come before any verdict, so the step's entry
                       may not exist yet. */
                    var state = ensureSteps();
                    if (!state.steps[idx]) state.steps[idx] = {{ step_index: idx, correctness: null }};
                    if (ta.value) state.steps[idx].note = ta.value;
                    else delete state.steps[idx].note;
                    saveState();
                }});
            }});
        }}

        /* Wipe the error taxonomy for a step that is no longer an error, in
           the state AND on screen, so a later re-mark starts clean. */
        function clearErrorFields(card, idx) {{
            var state = getState();
            var s = state.steps[idx];
            if (s) {{
                delete s.severity;
                delete s.error_type;
                delete s.error_subtype;
                delete s.rationale;
            }}
            if (!card) return;
            card.querySelectorAll('.traj-severity-group input[type="radio"]')
                .forEach(function(r) {{ r.checked = false; }});
            card.querySelectorAll('.traj-error-type')
                .forEach(function(sel) {{ sel.value = ''; }});
            card.querySelectorAll('.traj-rationale')
                .forEach(function(ta) {{ ta.value = ''; }});
        }}

        /* What is still missing, in the annotator's terms.
           `required` on this scheme was satisfied by the first button clicked,
           because the per-input test sees one hidden input holding JSON and
           asks only whether it is non-empty. Worse, the score is computed from
           severities alone: five steps marked `incorrect` with no severity
           chosen published "100 / 100" and stored score: 100. */
        function declareCompleteness() {{
            var form = document.getElementById(SCHEMA);
            if (!form) return;
            var state = ensureSteps();
            var total = state.steps.length;
            if (!total) {{ form.removeAttribute('data-incomplete-reason'); return; }}
            var judged = 0, needSeverity = [];
            state.steps.forEach(function(s, i) {{
                if (!s || !s.correctness) return;
                judged++;
                if (s.correctness !== 'correct' && !s.severity) {{
                    needSeverity.push(i + 1);
                }}
            }});
            var bits = [];
            if (judged < total) bits.push(judged + ' of ' + total + ' steps judged');
            if (needSeverity.length) {{
                /* No parentheses: the validator wraps the whole reason in its
                   own, and a nested pair reads as a typo on screen. */
                bits.push('no severity chosen on step ' + needSeverity.join(', '));
            }}
            if (bits.length) form.setAttribute('data-incomplete-reason', bits.join('; '));
            else form.removeAttribute('data-incomplete-reason');
            return bits.length > 0;
        }}

        /* One entry per rendered card, in order.

           The cards are the truth about how many steps this instance has;
           `state.steps` is not. `clearAllFormInputs` resets _trajState to
           {{steps: []}} on every instance change without re-running
           buildStepCards, so after the reset the array is empty and grows only
           where the annotator happens to click -- which made "4 of 4 judged"
           read as "1 of 1" after one click, and left JSON holes (serialized as
           nulls) when the first click landed on step 3. */
        function ensureSteps() {{
            var state = getState();
            var container = document.getElementById(SCHEMA + '-steps');
            var cards = container
                ? container.querySelectorAll('.traj-step-card').length : 0;
            for (var i = 0; i < cards; i++) {{
                if (!state.steps[i]) state.steps[i] = {{ step_index: i, correctness: null }};
            }}
            return state;
        }}

        /* The deduction for one step. A severity only counts against a step
           the annotator actually called wrong. */
        function stepPenalty(s) {{
            if (!s || !s.severity || s.correctness === 'correct') return 0;
            var sev = CONFIG.severities.find(function(sv) {{ return sv.name === s.severity; }});
            return sev ? Math.abs(sev.weight) : 0;
        }}

        function updateStepStatus(idx) {{
            var statusEl = document.getElementById(SCHEMA + '-status-' + idx);
            if (!statusEl) return;
            var state = getState();
            var s = state.steps[idx];
            if (!s || !s.correctness) {{
                statusEl.textContent = '';
                statusEl.className = 'traj-step-status';
            }} else {{
                statusEl.textContent = s.correctness.replace('_', ' ');
                statusEl.className = 'traj-step-status traj-status-' + s.correctness;
            }}
        }}

        function updateScore() {{
            if (!CONFIG.show_score) return;
            var scoreEl = document.getElementById(SCHEMA + '-score-value');
            if (!scoreEl) return;
            var state = ensureSteps();
            var penalty = 0, unscored = 0;
            state.steps.forEach(function(s) {{
                penalty += stepPenalty(s);
                if (s && s.correctness && s.correctness !== 'correct' && !s.severity) unscored++;
            }});
            /* Say the number is provisional rather than publishing it as a
               verdict: a step marked wrong with no severity yet deducts
               nothing, and "100 / 100" over five wrong steps is the worst
               thing this widget could print. */
            scoreEl.textContent = Math.max(0, CONFIG.max_score - penalty);
            var noteEl = document.getElementById(SCHEMA + '-score-note');
            if (noteEl) {{
                noteEl.textContent = unscored
                    ? ' — not final: ' + unscored + ' step'
                      + (unscored === 1 ? '' : 's') + ' marked wrong with no severity yet'
                    : '';
            }}
        }}

        /* ---- persistence ---- */
        function saveState() {{
            var state = ensureSteps();
            var score = CONFIG.max_score;
            state.steps.forEach(function(s) {{ score -= stepPenalty(s); }});
            score = Math.max(0, score);

            var incomplete = declareCompleteness();
            /* `score` is exported and read as a number. Publishing one while
               steps are unjudged or a wrong step has no severity would export
               a figure the annotator never agreed to, so it is withheld and
               `score_complete` says why. */
            var data = JSON.stringify({{
                steps: state.steps,
                score: incomplete ? null : score,
                score_complete: !incomplete
            }});
            var input = document.getElementById(SCHEMA).querySelector('.trajectory-eval-data-input');
            if (input) {{
                input.value = data;
                input.setAttribute('data-modified', 'true');
                input.dispatchEvent(new Event('change', {{ bubbles: true }}));
            }}
        }}

        function restoreFromHiddenInput() {{
            var input = document.getElementById(SCHEMA).querySelector('.trajectory-eval-data-input');
            if (!input) return false;
            var val = input.getAttribute('value') || input.value;
            if (!val) return false;
            try {{
                var data = JSON.parse(val);
                if (data && data.steps && data.steps.length) {{
                    var state = getState();
                    state.steps = data.steps;
                    return true;
                }}
            }} catch(e) {{}}
            return false;
        }}

        function restoreVisualState() {{
            var state = getState();
            var container = document.getElementById(SCHEMA + '-steps');
            if (!container) return;

            state.steps.forEach(function(s, idx) {{
                var card = container.querySelector('[data-step-index="' + idx + '"]');
                if (!card) return;

                // Restore correctness button
                if (s.correctness) {{
                    card.querySelectorAll('.traj-correctness-btn').forEach(function(btn) {{
                        if (btn.getAttribute('data-value') === s.correctness) {{
                            btn.classList.add('selected');
                        }}
                    }});
                    // Show error details if not correct
                    var errorDiv = document.getElementById(SCHEMA + '-error-' + idx);
                    if (errorDiv && s.correctness !== 'correct') {{
                        errorDiv.style.display = 'block';
                    }}
                }}

                // Restore error type
                if (s.error_type) {{
                    var typeVal = s.error_subtype ? s.error_type + '::' + s.error_subtype : s.error_type;
                    var sel = card.querySelector('.traj-error-type');
                    if (sel) sel.value = typeVal;
                }}

                // Restore severity
                if (s.severity) {{
                    var radio = card.querySelector('input[type="radio"][value="' + s.severity + '"]');
                    if (radio) radio.checked = true;
                }}

                // Restore rationale
                if (s.rationale) {{
                    var ta = card.querySelector('.traj-rationale');
                    if (ta) ta.value = s.rationale;
                }}

                // Restore the step note (step_notes: always)
                if (s.note) {{
                    var noteTa = card.querySelector('.traj-note');
                    if (noteTa) noteTa.value = s.note;
                }}

                updateStepStatus(idx);
            }});

            updateScore();
        }}

        function escapeHtml(str) {{
            // Quotes too, so the result is safe inside attribute values.
            return String(str == null ? '' : str).replace(/&/g, '&amp;').replace(/</g, '&lt;')
                .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
        }}

        /* ---- initialization ---- */
        // CRITICAL: Check hidden input for server-restored value BEFORE
        // building default state (prevents IIFE overwrite bug).
        var hadServerData = restoreFromHiddenInput();

        // Build step cards — uses a MutationObserver to wait for instance data
        // to appear if it hasn't yet (async loading).
        function tryBuildCards() {{
            buildStepCards();
            if (hadServerData) {{
                restoreVisualState();
            }}
            /* Declare the shortfall on arrival, not only on the first click:
               a restored trajectory with an unjudged step has to gate Next
               the moment the page settles. */
            declareCompleteness();
            updateScore();
        }}

        if (document.readyState === 'complete') {{
            tryBuildCards();
        }} else {{
            document.addEventListener('DOMContentLoaded', tryBuildCards);
        }}

        // Expose for annotation.js restore pipeline
        window._trajState = _trajState;
        window._trajGetState = getState;
        window._trajBuildStepCards = buildStepCards;
        window._trajRestoreVisualState = restoreVisualState;
        window._trajSaveState = saveState;
        window._trajAddStep = addStep;

        // Listen for live agent step events so trajectory cards appear
        // as the agent runs (dispatched by live-agent-viewer.js SSE handler)
        document.addEventListener('live-agent-step', function(e) {{
            if (e.detail) addStep(e.detail);
        }});
    }})();
    </script>
    """

    logger.info(f"Generated trajectory eval layout for {schema_name}")
    return html, []
