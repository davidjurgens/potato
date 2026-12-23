/**
 * Display Logic Manager
 *
 * Handles conditional schema visibility based on user responses.
 * Evaluates display_logic rules and shows/hides annotation schemas accordingly.
 *
 * Usage:
 *   // Initialize on page load
 *   const displayLogicManager = new DisplayLogicManager();
 *   displayLogicManager.initialize();
 *
 *   // Call after any annotation change
 *   displayLogicManager.evaluateAll();
 */

/**
 * A number the way display_logic.py reads one: "3abc", "" and booleans are
 * not numbers (parseFloat would read "3abc" as 3).
 */
function dlStrictNumber(value) {
    if (value === null || value === undefined || typeof value === 'boolean' ||
            Array.isArray(value)) { return NaN; }
    if (typeof value === 'number') { return value; }
    const text = String(value).trim();
    return text === '' ? NaN : Number(text);
}

/** Characters in a text answer; items in a list answer (as in Python). */
function dlAnswerLength(value) {
    if (value === null || value === undefined) { return 0; }
    if (Array.isArray(value)) { return value.length; }
    return String(value).length;
}

class DisplayLogicManager {
    constructor() {
        // Map of schema name -> display logic configuration
        this.displayLogicRules = new Map();

        // Map of schema name -> container element
        this.schemaContainers = new Map();

        // Map of watched schema -> list of dependent schemas
        this.dependencies = new Map();

        // Current visibility state for each schema with display_logic
        this.visibilityState = new Map();

        // Animation duration in ms
        this.animationDuration = 300;

        // Debug mode
        this.debug = false;
    }

    /**
     * Initialize the display logic manager.
     * Scans the DOM for display_logic configurations and sets up the initial state.
     */
    initialize() {
        this.scanForDisplayLogic();
        this.buildDependencyGraph();

        if (this.debug) {
            console.log('[DisplayLogic] Initialized with', this.displayLogicRules.size, 'rules');
            console.log('[DisplayLogic] Dependencies:', Object.fromEntries(this.dependencies));
        }

        // Evaluate all rules on initial load
        // Use setTimeout to ensure DOM is ready and initial annotations are loaded
        setTimeout(() => this.evaluateAll(), 100);
    }

    /**
     * Scan the DOM for elements with data-display-logic attributes.
     */
    scanForDisplayLogic() {
        const containers = document.querySelectorAll('[data-display-logic-target="true"]');

        containers.forEach(container => {
            const schemaName = container.getAttribute('data-schema-name');
            const displayLogicStr = container.getAttribute('data-display-logic');

            if (!schemaName || !displayLogicStr) {
                console.warn('[DisplayLogic] Container missing schema-name or display-logic:', container);
                return;
            }

            try {
                const displayLogic = JSON.parse(displayLogicStr);
                this.displayLogicRules.set(schemaName, displayLogic);
                this.schemaContainers.set(schemaName, container);
                this.visibilityState.set(schemaName, false); // Start hidden

                if (this.debug) {
                    console.log('[DisplayLogic] Found rule for schema:', schemaName, displayLogic);
                }
            } catch (e) {
                console.error('[DisplayLogic] Failed to parse display logic for', schemaName, ':', e);
            }
        });
    }

    /**
     * Build the dependency graph (which schemas depend on which others).
     */
    buildDependencyGraph() {
        this.displayLogicRules.forEach((rule, schemaName) => {
            const conditions = this.leafConditions(rule.show_when);

            conditions.forEach(condition => {
                const watchedSchema = condition.schema;

                if (!this.dependencies.has(watchedSchema)) {
                    this.dependencies.set(watchedSchema, new Set());
                }
                this.dependencies.get(watchedSchema).add(schemaName);
            });
        });
    }

    /**
     * Evaluate all display logic rules.
     * Called on page load and after annotation changes.
     */
    evaluateAll() {
        const base = this.getCurrentAnnotations();

        if (this.debug) {
            console.log('[DisplayLogic] Evaluating all rules with annotations:', base);
        }

        // A hidden question counts as unanswered, however long the chain, so
        // a question shown when it is answered hides with it (one shown when
        // it is empty can appear). Repeat until nothing changes; circular
        // rules are refused at startup, so this settles.
        let hidden = new Set();
        for (let pass = 0; pass <= this.displayLogicRules.size; pass++) {
            const annotations = Object.assign({}, base);
            hidden.forEach(name => { delete annotations[name]; });
            const next = new Set();
            this.displayLogicRules.forEach((rule, schemaName) => {
                if (!this.evaluateRule(rule, annotations)) next.add(schemaName);
            });
            const settled = next.size === hidden.size && [...next].every(n => hidden.has(n));
            hidden = next;
            if (settled) break;
        }
        this.displayLogicRules.forEach((rule, schemaName) => {
            this.updateVisibility(schemaName, !hidden.has(schemaName));
        });
    }

    /**
     * Evaluate rules only for schemas that depend on the changed schema.
     * More efficient than evaluateAll() for targeted updates.
     *
     * @param {string} changedSchema - The schema that changed
     */
    evaluateForSchema(changedSchema) {
        const dependents = this.dependencies.get(changedSchema);

        if (!dependents || dependents.size === 0) {
            return;
        }

        if (this.debug) {
            console.log('[DisplayLogic] Evaluating dependents of', changedSchema, ':', [...dependents]);
        }

        // Hiding a dependent can hide its own dependents, so the whole page is
        // re-evaluated; see evaluateAll.
        this.evaluateAll();
    }

    /**
     * Get current annotations from the global state.
     * @returns {Object} Current annotations keyed by schema name
     */
    getCurrentAnnotations() {
        // Cross-page conditions: answers from earlier SurveyFlow phases are
        // injected by the server as window.priorPhaseAnswersRaw in the SAME
        // nested {schema: {label: value}} shape as currentAnnotations. They form
        // the base layer; answers on the CURRENT page override them.
        let result = {};
        // The participant's between-subjects condition is the lowest layer,
        // addressed as condition.<factor> (server: phase_flow.CONDITION_PREFIX).
        if (typeof window !== 'undefined' && window.potatoConditions) {
            for (const [factor, level] of Object.entries(window.potatoConditions)) {
                result['condition.' + factor] = level;
            }
        }
        if (typeof window !== 'undefined' && window.priorPhaseAnswersRaw) {
            Object.assign(result, this.transformRawAnnotations(window.priorPhaseAnswersRaw));
        }

        // Current-page answers (set by annotation.js)
        if (typeof currentAnnotations !== 'undefined' && currentAnnotations) {
            Object.assign(result, this.transformRawAnnotations(currentAnnotations));
        } else {
            // Fallback: scan DOM for current-page values, still layered over prior answers
            Object.assign(result, this.getAnnotationsFromDOM());
        }
        // A lock_after_answer scheme counts as unanswered until it is locked
        // in, so what depends on it appears only once the answer is final.
        if (typeof window !== 'undefined' && window.AnswerLock) {
            window.AnswerLock.pendingSchemes().forEach(schema => { delete result[schema]; });
        }
        return result;
    }

    /**
     * Transform a raw annotations object from the {schema: {label: value}} shape
     * used by currentAnnotations into the flat {schema: comparableValue} shape
     * that condition evaluation expects (radio/select/text -> scalar,
     * multiselect -> array of selected labels).
     *
     * @param {Object} raw - Annotations keyed by schema then label
     * @returns {Object} Flattened annotations keyed by schema
     */
    transformRawAnnotations(raw, typeHints) {
        const result = {};
        if (!raw || typeof raw !== 'object') {
            return result;
        }
        const hints = typeHints || this.getSchemaTypeHints();

        for (const [schema, labels] of Object.entries(raw)) {
            if (labels && typeof labels === 'object') {
                const value = DisplayLogicManager.collapseEntries(
                    Object.entries(labels), hints[schema]);
                if (value !== null && value !== undefined) {
                    result[schema] = value;
                }
            } else if (labels !== null && labels !== undefined) {
                result[schema] = labels;
            }
        }

        return result;
    }

    /**
     * Collapse one schema's [label, value] entries to a comparable value.
     *
     * Mirrors potato/server_utils/answer_collapse.py — see that module for why each
     * rule exists. Kept in lockstep by tests/jest/display-logic-collapse.test.js,
     * which drives both sides from tests/data/answer_collapse_cases.json.
     *
     * @param {Array} entries - [[labelName, value], ...]
     * @param {string} [annotationType] - Enables the type-aware branches
     * @returns {*} The comparable value, or null when there is nothing to compare
     */
    static collapseEntries(entries, annotationType) {
        // Rule 2: dedupe by label, last write wins.
        const byLabel = new Map();
        for (const [label, value] of entries || []) {
            byLabel.set(label || '', value);
        }

        // Rule 1: free_response is a companion answer, not a competing option.
        const main = [], exempt = [];
        byLabel.forEach((value, label) => {
            (DisplayLogicManager.EXEMPT_LABELS.has(label) ? exempt : main).push([label, value]);
        });

        if (main.length === 0) {
            for (const [, value] of exempt) {
                if (value !== null && value !== '' && value !== false) return value;
            }
            return null;
        }

        // A slider or number stores the answer itself: 1 is the number 1, not
        // "the label was ticked".
        const scalarType = DisplayLogicManager.SCALAR_TYPES.has(annotationType);
        const selected = scalarType ? [] : main
            .filter(([label, value]) => DisplayLogicManager.isSelected(label, value))
            .map(([label]) => label);

        if (annotationType === 'multiselect') {
            // Presence means checked: unchecked boxes are deleted from state, not
            // stored false. One selection stays scalar so `equals` keeps working.
            // An entry stored as false is still an unchecked box.
            const names = selected.length ? selected
                : main.filter(([, v]) => !DisplayLogicManager.isUnchecked(v)).map(([label]) => label);
            if (!names.length) return null;
            return names.length === 1 ? names[0] : names;
        }

        // Rule 4: the label NAME is the canonical value for a selection.
        if (selected.length === 1) return selected[0];
        if (selected.length > 1) return selected;

        const scalars = main
            .map(([, value]) => value)
            .filter(v => (typeof v === 'string' || typeof v === 'number')
                         && typeof v !== 'boolean' && v !== '');
        if (!scalars.length) return null;
        // Post-#167 a single-select schema cannot hold several values; the browser
        // has no behavioural trail, so last-in-order is the best it can do here.
        return scalars[scalars.length - 1];
    }

    /** A stored value that explicitly says "not selected". */
    static isUnchecked(value) {
        if (value === null || value === undefined || value === false || value === 0) return true;
        return typeof value === 'string'
            && ['false', '0', 'off', 'no', ''].includes(value.trim().toLowerCase());
    }

    /** Rule 3: True/1/"true", or a value echoing its own label name. */
    static isSelected(label, value) {
        if (value === true) return true;
        if (typeof value === 'boolean') return false;
        if (value === 1) return true;
        if (typeof value === 'string') {
            if (value.toLowerCase() === 'true') return true;
            if (label && value === label) return true;
        }
        return false;
    }

    /**
     * {schema: annotation_type} for every schema the page knows about.
     *
     * Read from the DOM — every generator stamps data-schema-name and
     * data-annotation-type on the schema <form> — layered over
     * window.priorPhaseAnswerTypes for schemas answered on an earlier phase page.
     */
    getSchemaTypeHints() {
        const hints = {};
        if (typeof window !== 'undefined' && window.priorPhaseAnswerTypes) {
            Object.assign(hints, window.priorPhaseAnswerTypes);
        }
        if (typeof document !== 'undefined') {
            document.querySelectorAll('[data-schema-name][data-annotation-type]')
                .forEach(el => {
                    hints[el.getAttribute('data-schema-name')] =
                        el.getAttribute('data-annotation-type');
                });
        }
        return hints;
    }

    /**
     * Fallback method to get annotations directly from DOM elements.
     * @returns {Object} Annotations keyed by schema name
     */
    getAnnotationsFromDOM() {
        // Build the same nested {schema: {label: value}} shape currentAnnotations uses,
        // then run it through the one collapse. This used to be a third, subtly
        // different implementation: it keyed radios on `input.value` rather than the
        // label name, which is identical for radio/multiselect (value === label) but
        // NOT for likert, whose value diverges from its label under key_value or
        // sequential_key_binding. Reading label_name here makes divergence impossible
        // by construction.
        const raw = {};
        const record = (input, value) => {
            const schema = input.getAttribute('schema');
            const label = input.getAttribute('label_name');
            if (!schema) return;
            if (!raw[schema]) raw[schema] = {};
            raw[schema][label || ''] = value;
        };

        document.querySelectorAll('input[type="radio"]:checked').forEach(input => {
            record(input, input.getAttribute('label_name') || input.value);
        });
        document.querySelectorAll('input[type="checkbox"]:checked').forEach(input => {
            record(input, input.getAttribute('label_name') || input.value);
        });
        document.querySelectorAll(
            'textarea.annotation-input, input[type="text"].annotation-input'
        ).forEach(input => record(input, input.value));
        document.querySelectorAll(
            'input[type="range"].annotation-input, input[type="number"].annotation-input'
        ).forEach(input => record(input, parseFloat(input.value)));
        document.querySelectorAll('select.annotation-input').forEach(select => {
            if (select.value) record(select, select.value);
        });
        // Hidden inputs are the answer for every tile-based widget -- pairwise,
        // bws, ranking, triage, and the rest of the `data-schema=` family. Without
        // them a display_logic gate naming one of those schemas sees no answer at
        // all on any page that reaches this fallback (phase pages, where
        // annotation.js's currentAnnotations does not exist).
        //
        // Same data-modified/data-server-set guard syncAnnotationsFromDOM uses:
        // browsers restore hidden input .value across a reload, which would
        // otherwise leak the previous instance's answer into the gate.
        document.querySelectorAll('input[type="hidden"].annotation-input').forEach(input => {
            const touched = input.hasAttribute('data-modified')
                || input.hasAttribute('data-server-set');
            if (input.value && touched) record(input, input.value);
        });

        return this.transformRawAnnotations(raw);
    }

    /**
     * Evaluate a display logic rule.
     *
     * @param {Object} rule - The display_logic rule configuration
     * @param {Object} annotations - Current annotations
     * @returns {boolean} Whether the schema should be visible
     */
    evaluateRule(rule, annotations) {
        const conditions = rule.show_when || [];
        const logic = rule.logic || 'all';

        if (conditions.length === 0) {
            return true; // No conditions = always visible
        }
        return this.evaluateItems(logic, conditions, annotations);
    }

    /**
     * `all` / `any` / `not` groups, mirroring display_logic.group_key on the
     * server: an item without `schema` whose only key is one of those three.
     */
    groupKey(item) {
        if (!item || typeof item !== 'object' || 'schema' in item) return null;
        const keys = Object.keys(item);
        if (keys.length !== 1) return null;
        return ['all', 'any', 'not'].includes(keys[0]) ? keys[0] : null;
    }

    groupItems(item) {
        const key = this.groupKey(item);
        const inner = item[key];
        if (key === 'not' && inner && !Array.isArray(inner)) return [inner];
        return Array.isArray(inner) ? inner : [];
    }

    leafConditions(items) {
        const out = [];
        (items || []).forEach(item => {
            if (this.groupKey(item)) {
                out.push(...this.leafConditions(this.groupItems(item)));
            } else if (item && typeof item === 'object') {
                out.push(item);
            }
        });
        return out;
    }

    evaluateItems(logic, items, annotations) {
        const results = items.map(item => {
            const key = this.groupKey(item);
            if (key === 'not') {
                return !this.evaluateItems('all', this.groupItems(item), annotations);
            }
            if (key) {
                return this.evaluateItems(key, this.groupItems(item), annotations);
            }
            return this.evaluateCondition(item, annotations);
        });
        return logic === 'any' ? results.some(r => r) : results.every(r => r);
    }

    /**
     * Evaluate a single condition.
     *
     * @param {Object} condition - The condition configuration
     * @param {Object} annotations - Current annotations
     * @returns {boolean} Whether the condition is satisfied
     */
    evaluateCondition(condition, annotations) {
        const { schema, operator, value, case_sensitive = false } = condition;
        const actualValue = annotations[schema];

        if (this.debug) {
            console.log('[DisplayLogic] Evaluating:', schema, operator, value, '| actual:', actualValue);
        }

        // Handle empty/not_empty first
        if (operator === 'empty') {
            return this.isEmpty(actualValue);
        }
        if (operator === 'not_empty') {
            return !this.isEmpty(actualValue);
        }

        // Equality operators
        if (operator === 'equals') {
            return this.checkEquals(actualValue, value, case_sensitive);
        }
        if (operator === 'not_equals') {
            return !this.checkEquals(actualValue, value, case_sensitive);
        }

        // Contains operators
        if (operator === 'contains') {
            return this.checkContains(actualValue, value, case_sensitive);
        }
        if (operator === 'not_contains') {
            return !this.checkContains(actualValue, value, case_sensitive);
        }

        // Regex matching
        if (operator === 'matches') {
            return this.checkMatches(actualValue, value, case_sensitive);
        }

        // Numeric comparisons
        if (['gt', 'gte', 'lt', 'lte'].includes(operator)) {
            return this.checkNumeric(operator, actualValue, value);
        }

        // Range operators
        if (operator === 'in_range') {
            return this.checkRange(actualValue, value);
        }
        if (operator === 'not_in_range') {
            return !this.checkRange(actualValue, value);
        }

        // Length operators
        if (['length_gt', 'length_lt'].includes(operator)) {
            return this.checkLength(operator, actualValue, value);
        }
        if (operator === 'length_in_range') {
            return this.checkLengthRange(actualValue, value);
        }

        // Number of options selected
        if (['count_gt', 'count_lt', 'count_equals'].includes(operator)) {
            let n = 0;
            if (!this.isEmpty(actualValue)) {
                n = Array.isArray(actualValue) ? actualValue.length
                    : (typeof actualValue === 'object' ? Object.keys(actualValue).length : 1);
            }
            const want = parseInt(value, 10);
            if (Number.isNaN(want)) return false;
            if (operator === 'count_gt') return n > want;
            if (operator === 'count_lt') return n < want;
            return n === want;
        }

        console.warn('[DisplayLogic] Unknown operator:', operator);
        return false;
    }

    /**
     * Check if a value is empty.
     */
    isEmpty(value) {
        if (value === null || value === undefined) {
            return true;
        }
        if (typeof value === 'string') {
            return value.trim().length === 0;
        }
        if (Array.isArray(value)) {
            return value.length === 0;
        }
        return false;
    }

    /**
     * Check equality (handles single value or list of values).
     */
    checkEquals(actual, expected, caseSensitive) {
        if (Array.isArray(expected)) {
            // Check if actual matches ANY of the expected values
            return expected.some(exp => this.valuesEqual(actual, exp, caseSensitive));
        }
        return this.valuesEqual(actual, expected, caseSensitive);
    }

    /**
     * Compare two values for equality.
     */
    valuesEqual(actual, expected, caseSensitive) {
        if (actual === null || actual === undefined) {
            return expected === null || expected === undefined;
        }
        // A multiselect's list is not equal to one option (String(["a"]) is
        // "a"); `contains` tests membership. Mirrors display_logic.py.
        if (Array.isArray(actual)) {
            return false;
        }

        // A number in the YAML (`value: 3`) against a form value, which is a
        // string ("3"): compare as numbers. Mirrors display_logic.py.
        if (typeof expected === 'number' && typeof actual !== 'boolean') {
            const actualNum = Number(actual);
            return String(actual).trim() !== '' && !isNaN(actualNum) && actualNum === expected;
        }

        // String comparison with case sensitivity
        if (typeof expected === 'string') {
            const actualStr = String(actual);
            if (!caseSensitive) {
                return actualStr.toLowerCase() === expected.toLowerCase();
            }
            return actualStr === expected;
        }

        return actual === expected;
    }

    /**
     * Check if actual contains expected value(s).
     */
    checkContains(actual, expected, caseSensitive) {
        if (Array.isArray(expected)) {
            // Check if actual contains ANY of the expected values
            return expected.some(exp => this.valueContains(actual, exp, caseSensitive));
        }
        return this.valueContains(actual, expected, caseSensitive);
    }

    /**
     * Check if actual contains a single expected value.
     */
    valueContains(actual, expected, caseSensitive) {
        // If actual is a list (multiselect), check membership
        if (Array.isArray(actual)) {
            return actual.some(item => this.valuesEqual(item, expected, caseSensitive));
        }

        // If actual is a string, check substring
        if (typeof actual === 'string') {
            const expectedStr = String(expected);
            if (!caseSensitive) {
                return actual.toLowerCase().includes(expectedStr.toLowerCase());
            }
            return actual.includes(expectedStr);
        }

        // Fallback to equality
        return this.valuesEqual(actual, expected, caseSensitive);
    }

    /**
     * Check regex match.
     */
    checkMatches(actual, pattern, caseSensitive) {
        if (actual === null || actual === undefined) {
            return false;
        }

        try {
            const flags = caseSensitive ? '' : 'i';
            const regex = new RegExp(pattern, flags);
            return regex.test(String(actual));
        } catch (e) {
            console.warn('[DisplayLogic] Invalid regex pattern:', pattern, e);
            return false;
        }
    }

    /**
     * Check numeric comparison.
     */
    checkNumeric(operator, actual, expected) {
        const actualNum = dlStrictNumber(actual);
        const expectedNum = dlStrictNumber(expected);

        if (isNaN(actualNum) || isNaN(expectedNum)) {
            return false;
        }

        switch (operator) {
            case 'gt': return actualNum > expectedNum;
            case 'gte': return actualNum >= expectedNum;
            case 'lt': return actualNum < expectedNum;
            case 'lte': return actualNum <= expectedNum;
            default: return false;
        }
    }

    /**
     * Check if value is in range (inclusive).
     */
    checkRange(actual, range) {
        if (!Array.isArray(range) || range.length !== 2) {
            return false;
        }

        const actualNum = dlStrictNumber(actual);
        const minVal = dlStrictNumber(range[0]);
        const maxVal = dlStrictNumber(range[1]);

        if (isNaN(actualNum) || isNaN(minVal) || isNaN(maxVal)) {
            return false;
        }

        return actualNum >= minVal && actualNum <= maxVal;
    }

    /**
     * Check text length comparison.
     */
    checkLength(operator, actual, expected) {
        const length = dlAnswerLength(actual);
        const expectedLen = parseInt(expected);

        if (isNaN(expectedLen)) {
            return false;
        }

        if (operator === 'length_gt') {
            return length > expectedLen;
        }
        if (operator === 'length_lt') {
            return length < expectedLen;
        }

        return false;
    }

    /**
     * Check if text length is in range.
     */
    checkLengthRange(actual, range) {
        if (!Array.isArray(range) || range.length !== 2) {
            return false;
        }

        const length = dlAnswerLength(actual);
        const minLen = parseInt(range[0]);
        const maxLen = parseInt(range[1]);

        if (isNaN(minLen) || isNaN(maxLen)) {
            return false;
        }

        return length >= minLen && length <= maxLen;
    }

    /**
     * Update the visibility of a schema container.
     *
     * @param {string} schemaName - The schema to update
     * @param {boolean} shouldBeVisible - Whether it should be visible
     */
    updateVisibility(schemaName, shouldBeVisible) {
        const container = this.schemaContainers.get(schemaName);
        if (!container) {
            return;
        }

        const wasVisible = this.visibilityState.get(schemaName);

        if (shouldBeVisible === wasVisible) {
            return; // No change needed
        }

        this.visibilityState.set(schemaName, shouldBeVisible);

        if (this.debug) {
            console.log('[DisplayLogic] Visibility change:', schemaName, wasVisible, '->', shouldBeVisible);
        }

        // Track display logic change in behavioral tracker
        const reason = this.getVisibilityReason(schemaName, shouldBeVisible);
        if (window.interactionTracker) {
            window.interactionTracker.trackDisplayLogicChange(schemaName, shouldBeVisible, reason);

            // If hiding a schema that has a value, track it as stale
            if (!shouldBeVisible && wasVisible) {
                const schemaValue = this.getSchemaValue(schemaName);
                if (schemaValue !== null && schemaValue !== undefined) {
                    window.interactionTracker.trackStaleAnnotation(schemaName, schemaValue, reason);
                }
            }
        }

        if (shouldBeVisible) {
            this.showContainer(container);
        } else {
            this.hideContainer(container);
        }
    }

    /**
     * Get the current value of a schema from annotations.
     * @param {string} schemaName - The schema to get value for
     * @returns {*} The schema value or null
     */
    getSchemaValue(schemaName) {
        const annotations = this.getCurrentAnnotations();
        return annotations[schemaName] || null;
    }

    /**
     * Get the reason for a visibility state.
     * @param {string} schemaName - The schema
     * @param {boolean} visible - The visibility state
     * @returns {string} Human-readable reason
     */
    getVisibilityReason(schemaName, visible) {
        if (visible) {
            return 'Conditions met';
        }

        const rule = this.displayLogicRules.get(schemaName);
        if (!rule) {
            return 'No rule defined';
        }

        const annotations = this.getCurrentAnnotations();
        const conditions = this.leafConditions(rule.show_when);
        const reasons = conditions.map(cond => {
            const actual = annotations[cond.schema];
            return `${cond.schema} ${cond.operator} ${JSON.stringify(cond.value)} (actual: ${JSON.stringify(actual)})`;
        });

        return `Conditions not met (${rule.logic || 'all'}): ${reasons.join(', ')}`;
    }

    /**
     * Show a container with animation.
     */
    showContainer(container) {
        container.classList.remove('display-logic-hidden');
        container.classList.add('display-logic-visible');

        // Trigger reflow for animation
        container.offsetHeight;

        // Optional: scroll into view if newly visible
        if (this.shouldScrollIntoView(container)) {
            setTimeout(() => {
                container.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            }, this.animationDuration);
        }
    }

    /**
     * Hide a container with animation.
     */
    hideContainer(container) {
        container.classList.remove('display-logic-visible');
        container.classList.add('display-logic-hidden');
    }

    /**
     * Check if we should scroll the container into view.
     * Only scroll if it's mostly off-screen.
     */
    shouldScrollIntoView(container) {
        const rect = container.getBoundingClientRect();
        const viewHeight = window.innerHeight || document.documentElement.clientHeight;

        // Check if the container is mostly visible
        const visibleHeight = Math.min(rect.bottom, viewHeight) - Math.max(rect.top, 0);
        const containerHeight = rect.height;

        // Scroll if less than 50% is visible
        return visibleHeight < containerHeight * 0.5;
    }

    /**
     * Check if a schema is currently visible according to display logic.
     *
     * @param {string} schemaName - The schema to check
     * @returns {boolean} True if visible (or if no display logic)
     */
    isSchemaVisible(schemaName) {
        // If no display_logic rule, it's always visible
        if (!this.displayLogicRules.has(schemaName)) {
            return true;
        }
        return this.visibilityState.get(schemaName) || false;
    }

    /**
     * Get the visibility state for all schemas.
     * Used for saving with annotations.
     *
     * @returns {Object} Map of schema name -> {visible: boolean, reason?: string}
     */
    getVisibilityState() {
        const state = {};

        this.displayLogicRules.forEach((rule, schemaName) => {
            const visible = this.visibilityState.get(schemaName) || false;
            state[schemaName] = { visible };

            if (!visible) {
                // Build reason string
                const conditions = this.leafConditions(rule.show_when);
                const annotations = this.getCurrentAnnotations();
                const reasons = conditions.map(cond => {
                    const actual = annotations[cond.schema];
                    return `${cond.schema} ${cond.operator} ${JSON.stringify(cond.value)} (actual: ${JSON.stringify(actual)})`;
                });
                state[schemaName].reason = `Conditions not met (${rule.logic || 'all'}): ${reasons.join(', ')}`;
            }
        });

        return state;
    }

    /**
     * Enable debug logging.
     */
    enableDebug() {
        this.debug = true;
        console.log('[DisplayLogic] Debug mode enabled');
    }

    /**
     * Disable debug logging.
     */
    disableDebug() {
        this.debug = false;
    }
}

// Labels that coexist with a schema's real answer instead of competing with it.
// Mirrors EXEMPT_LABEL_NAMES in potato/server_utils/answer_collapse.py.
DisplayLogicManager.EXEMPT_LABELS = new Set(['free_response']);

// Types whose stored value is the answer itself. Mirrors SCALAR_ANSWER_TYPES in
// potato/server_utils/annotation_keys.py.
DisplayLogicManager.SCALAR_TYPES = new Set([
    'text', 'textbox', 'number', 'slider', 'range_slider', 'vas',
    'soft_label', 'constant_sum', 'span', 'span_link',
]);

// Global instance
let displayLogicManager = null;

/**
 * Initialize the display logic manager.
 * Called automatically when the page loads.
 */
function initDisplayLogic() {
    if (displayLogicManager) {
        console.warn('[DisplayLogic] Already initialized');
        return displayLogicManager;
    }

    displayLogicManager = new DisplayLogicManager();
    displayLogicManager.initialize();

    return displayLogicManager;
}

/**
 * Get the global display logic manager instance.
 */
function getDisplayLogicManager() {
    return displayLogicManager;
}

// Exported for the Python/JS parity test (tests/jest/display-logic-collapse.test.js).
// Same guarded pattern as static/instance-display.js; no effect in the browser.
if (typeof module !== 'undefined' && module.exports) {
    module.exports = { DisplayLogicManager, getDisplayLogicManager };
}
