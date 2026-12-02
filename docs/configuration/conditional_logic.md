# Conditional Schema Branching (Display Logic)

Conditional schema branching shows or hides annotation schemas according to what the annotator answered elsewhere on the page. This is useful for:

- Follow-up questions when specific answers are selected
- Branching survey-style annotation flows
- Requiring additional details only when relevant
- Creating cleaner interfaces by hiding irrelevant options

## Quick Start

Add a `display_logic` block to any annotation scheme:

```yaml
annotation_schemes:
  # Primary question - always visible
  - annotation_type: radio
    name: contains_pii
    description: "Does this text contain PII?"
    labels:
      - name: "Yes"
      - name: "No"

  # Follow-up - only shown when "Yes" is selected above
  - annotation_type: text
    name: pii_explanation
    description: "Describe the PII found:"
    display_logic:
      show_when:
        - schema: contains_pii
          operator: equals
          value: "Yes"
```

## Configuration Reference

### Basic Structure

```yaml
display_logic:
  show_when:
    - schema: <schema_name>      # Name of the schema to watch
      operator: <operator>       # Comparison operator
      value: <value>             # Value(s) to compare against
      case_sensitive: false      # Optional, default: false
  logic: all                     # Optional: 'all' (AND) or 'any' (OR)
```

### Conditions as references

With a [`conditions`](../workflow/experiment_flow.md#conditions) block, a rule
can test the participant's assigned level of a factor as
`condition.<factor>`:

```yaml
display_logic:
  show_when:
    - schema: condition.feedback
      operator: equals
      value: immediate
```

The same grammar gates whole phase pages with `show_when` and ends the study
with `exit_when`; see [Experiment Flow](../workflow/experiment_flow.md).

### Supported Operators

#### Value Comparison

| Operator | Description | Example |
|----------|-------------|---------|
| `equals` | Exact value match | `value: "Yes"` or `value: ["Yes", "Maybe"]` |
| `not_equals` | Value doesn't match | `value: "No"` |

#### Collection Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `contains` | List/text contains value | `value: "keyword"` |
| `not_contains` | Doesn't contain | `value: "spam"` |

#### Regex Matching

| Operator | Description | Example |
|----------|-------------|---------|
| `matches` | Regex pattern match | `value: "^[A-Z]{2}\\d{4}$"` |

#### Numeric Comparison (for sliders, number inputs)

| Operator | Description | Example |
|----------|-------------|---------|
| `gt` | Greater than | `value: 5` |
| `gte` | Greater than or equal | `value: 5` |
| `lt` | Less than | `value: 5` |
| `lte` | Less than or equal | `value: 5` |
| `in_range` | Within range (inclusive) | `value: [3, 7]` |
| `not_in_range` | Outside range | `value: [3, 7]` |

A question that has not been answered matches none of `gt`, `gte`, `lt`, `lte` and
`in_range`, so `lt 3` on a skipped optional number does not show its follow-up.
It does match `not_in_range`. To branch on a skipped question, use `empty`.

`equals` with a number compares numbers: `value: 3` matches a likert or slider
answer of 3, which the form stores as the string `"3"`.

#### Emptiness Checks

| Operator | Description | Example |
|----------|-------------|---------|
| `empty` | Field is empty/not set | (no value needed) |
| `not_empty` | Field has a value | (no value needed) |

#### Text Length

| Operator | Description | Example |
|----------|-------------|---------|
| `length_gt` | Text length > value | `value: 50` |
| `length_lt` | Text length < value | `value: 10` |
| `length_in_range` | Length within range | `value: [10, 100]` |

#### Number Selected (multiselect, ranking)

| Operator | Description | Example |
|----------|-------------|---------|
| `count_gt` | More than `value` options selected | `value: 1` |
| `count_lt` | Fewer than `value` options selected | `value: 3` |
| `count_equals` | Exactly `value` options selected | `value: 0` |

A single answer counts as one and an unanswered question as zero.

### Groups: mixing AND and OR

An item of `show_when` can be a group instead of a condition: `all` (every
item holds), `any` (at least one holds), or `not` (negates one item, or all of
a list). Groups nest, up to 8 levels.

```yaml
display_logic:
  show_when:
    - schema: age
      operator: gte
      value: 18
    - any:
        - schema: country
          operator: equals
          value: US
        - not:
            schema: region
            operator: empty
```

This shows the question to adults who are in the US or who named a region.
The top-level `logic` key still applies to the outer list. Groups work
everywhere this grammar is used: `display_logic`, page `show_when`, and
`exit_when`. The survey importers write them when translating Qualtrics,
SurveyJS, XLSForm or REDCap logic.

## Examples

### 1. Single Condition

Show a text box when "Other" is selected:

```yaml
- annotation_type: multiselect
  name: categories
  description: "Select categories:"
  labels: [Category A, Category B, Other]

- annotation_type: text
  name: other_category
  description: "Describe the other category:"
  display_logic:
    show_when:
      - schema: categories
        operator: contains
        value: "Other"
```

### 2. Multiple Values (OR within condition)

Show when ANY of the specified values is selected:

```yaml
display_logic:
  show_when:
    - schema: rating
      operator: equals
      value: ["Bad", "Very Bad", "Terrible"]  # Matches any of these
```

### 3. Multiple Conditions with AND Logic

Show only when ALL conditions are met:

```yaml
display_logic:
  show_when:
    - schema: sentiment
      operator: equals
      value: "Negative"
    - schema: confidence
      operator: gte
      value: 7
  logic: all  # Both conditions must be true (default)
```

### 4. Multiple Conditions with OR Logic

Show when ANY condition is met:

```yaml
display_logic:
  show_when:
    - schema: urgent
      operator: equals
      value: "Yes"
    - schema: priority
      operator: in_range
      value: [8, 10]
  logic: any  # Either condition can be true
```

### 5. Numeric Range Branching

Show different questions based on slider value:

```yaml
# Low score follow-up
- annotation_type: text
  name: improvement_suggestions
  description: "What could be improved?"
  display_logic:
    show_when:
      - schema: quality_score
        operator: in_range
        value: [1, 3]

# High score follow-up
- annotation_type: text
  name: positive_feedback
  description: "What worked well?"
  display_logic:
    show_when:
      - schema: quality_score
        operator: in_range
        value: [8, 10]
```

### 6. Text Length Trigger

Show when the user provides a detailed response:

```yaml
- annotation_type: text
  name: initial_feedback
  description: "Brief feedback:"

- annotation_type: radio
  name: wants_detailed_review
  description: "Would you like a detailed review of your feedback?"
  labels: [Yes, No]
  display_logic:
    show_when:
      - schema: initial_feedback
        operator: length_gt
        value: 50
```

### 7. Regex Matching

Show a follow-up for specific patterns:

```yaml
display_logic:
  show_when:
    - schema: user_input
      operator: matches
      value: "error|exception|bug"
      case_sensitive: false
```

### 8. Chained Conditions (Multi-level Branching)

```yaml
annotation_schemes:
  # Level 1
  - annotation_type: radio
    name: main_category
    description: "Select main category:"
    labels: [Product, Service, General]

  # Level 2 - appears for "Product" selection
  - annotation_type: radio
    name: product_type
    description: "Product type:"
    labels: [Hardware, Software, Other]
    display_logic:
      show_when:
        - schema: main_category
          operator: equals
          value: "Product"

  # Level 3 - appears for "Software" product type
  - annotation_type: multiselect
    name: software_issues
    description: "Software issue types:"
    labels: [Bug, Feature Request, Performance, UI/UX]
    display_logic:
      show_when:
        - schema: product_type
          operator: equals
          value: "Software"
```

## Behavior Details

### Initial Visibility

Schemas with `display_logic` are **hidden by default** when the page loads. They become visible only when their conditions are met.

### Value Preservation

When a schema becomes hidden because its conditions are no longer met, the annotation values are **preserved** (not cleared). This allows users to change their primary answer and return to the same state without re-entering data.

### Stale Annotations

On annotation pages, answers to hidden schemas are kept and exported unchanged,
with no mark in the export. Hiding a schema that has a value records an
`annotation_stale` interaction event in the behavioral data, with the schema,
its value and the reason it was hidden.

On survey and other phase pages, answers to questions the page hides are
dropped when the participant leaves the page, and are left out of the phase
data the server exports unless `exclude_hidden_survey_answers: false` (see
[Server-side enforcement](#server-side-enforcement)).

### Locking an answer before the next question

Changing an answer hides and shows the questions that depend on it. Some
protocols need the first answer to be final before the second phase is
revealed. Set `lock_after_answer: true` on the first scheme:

```yaml
annotation_schemes:
  - annotation_type: radio
    name: overall
    description: "Which clip sounds better overall?"
    labels: [A, B, Tie]
    lock_after_answer: true

  - annotation_type: multiselect
    name: reasons
    description: "What made the difference?"
    labels: [clarity, naturalness, prosody]
    display_logic:
      show_when:
        - schema: overall
          operator: not_empty
```

The scheme gets a **Lock in answer** button. The button is enabled once the
scheme has an answer, and pressing it saves the page and locks that answer
on the item. Until then, `display_logic` treats the scheme as unanswered, so
`reasons` stays hidden while the annotator can still change their choice.

After the lock:

- The scheme's controls are disabled, and its keyboard shortcuts do nothing.
- The page leaves the scheme out of later saves.
- The server refuses (409) any save that would change or clear the answer,
  whether it comes from the page, a script posting to `/updateinstance` or
  `/submit_annotation`, or the legacy one-input format. A save that sends the
  same answer is accepted.
- The lock holds on that item after navigating away and back, and after a
  server restart. Each item is locked separately.

An answer is locked only when the annotator presses the button; a script
that saves answers locks one by posting to `/api/answer_locks` (below).
Nothing on the page removes a lock. Locks are stored with each annotator's
state in the output directory (`instance_id_to_answer_locks` in
`user_state.json`). With `database.type: mysql` they are kept in memory
only, like the presentation order, and are lost when the server restarts.

`GET /api/answer_locks?instance_id=<id>` lists the locked schemes on an item,
and `POST /api/answer_locks` with `{"instance_id": ..., "schema": ...}` locks
one. A scheme with no saved answer on the item cannot be locked (409).

`lock_after_answer` is not available on `span`, `span_link`, `coreference`,
`event_annotation` and `multi_document_event` schemes, whose answers are
saved by the span routes, or together with `collab.enabled`, where a
collaborative session's shared answer is written by its own merge.
`potato validate` refuses both.

### Smooth Animations

Show/hide transitions use smooth CSS animations (300ms). Users who prefer reduced motion will see instant transitions.

### Validation

- Schemas that are hidden are excluded from required field validation
- The configuration is validated at startup to detect:
  - Invalid operators
  - Missing referenced schemas
  - Circular dependencies

## Troubleshooting

### Schema Not Showing

1. **Check the schema name**: The `schema` field in conditions must exactly match the `name` of another schema.
2. **Check the value**: String comparisons are case-insensitive by default. Set `case_sensitive: true` if needed.
3. **Check the operator**: Use `contains` for multiselect (checking if a value is in the list of selected items), use `equals` for radio/select.
4. **Browser console**: Open browser developer tools and look for `[DisplayLogic]` messages.

### Circular Dependency Error

```
Display logic validation errors:
  - Circular dependency detected: schema_a -> schema_b -> schema_a
```

This means schema_a depends on schema_b AND schema_b depends on schema_a. Remove one of the dependencies to fix this.

### Debugging

Enable debug mode in your browser console:

```javascript
displayLogicManager.enableDebug();
```

This will log all condition evaluations to help diagnose issues.

## SurveyFlow / Phase Questions

The same `display_logic` grammar works for questions in **SurveyFlow phases** —
`consent`, `prestudy`, and `poststudy` surveys loaded from a JSON/JSONL file (or a survey
instrument). This lets you build adaptive surveys without splitting the workflow into extra
phases: show a follow-up only when relevant, reveal a free-text box when "Other" is picked,
ask for an explanation only on a low rating, and so on.

Because SurveyFlow questions are ordinary annotation schemes, you reference other questions by
their **`name`** (exactly as on the annotation page), *not* by `id`:

```json
[
  {
    "name": "prior_experience",
    "annotation_type": "radio",
    "description": "Have you previously worked on a text-annotation task?",
    "labels": ["Yes", "No"],
    "label_requirement": {"required": true}
  },
  {
    "name": "experience_details",
    "annotation_type": "text",
    "description": "Please briefly describe your previous annotation experience.",
    "label_requirement": {"required": true},
    "display_logic": {
      "show_when": [
        {"schema": "prior_experience", "operator": "equals", "value": "Yes"}
      ],
      "logic": "all"
    }
  }
]
```

`experience_details` stays hidden — and is **excluded from required-field validation**, so it
never blocks the *Continue* button — until the participant answers "Yes". Answer values are
preserved (not cleared) if a question is hidden again, matching annotation-page behavior.

### Cross-page conditions

A question may condition on an answer given on an **earlier** phase, not just a sibling on the
same page. For example, a poststudy question can be shown only when a prestudy answer was "Yes":

```json
{
  "name": "experience_match",
  "annotation_type": "radio",
  "description": "You told us you had prior experience. Did this task match your expectations?",
  "labels": ["Yes", "No"],
  "display_logic": {
    "show_when": [
      {"schema": "prior_experience", "operator": "equals", "value": "Yes"}
    ]
  }
}
```

Earlier-phase answers are injected into each phase page by the server, so the condition is
evaluated on load. References resolve against questions on **any** phase.

### Server-side enforcement

Because the form preserves hidden answers (so nothing is lost if a participant toggles a
trigger back and forth), a question that was answered and then hidden could otherwise linger in
the exported data. When `export_include_phase_data: true`, Potato re-evaluates each
participant's answers server-side (cross-page aware) and **excludes answers to questions they
never actually saw** from the exported phase responses. Opt out with
`exclude_hidden_survey_answers: false` (answers are then kept, each tagged with a `hidden`
boolean instead).

### Scope and limitations

- **JSON/instrument questions only.** An `instructions` phase that points at a raw `.html`
  file bypasses the schema pipeline, so `display_logic` does not apply there. Put conditional
  questions in a JSON survey file instead.
- **Validated at startup.** Invalid survey `display_logic` (unknown operator, a reference to a
  question that exists on no phase, or a circular dependency) fails fast when the server
  starts, with a clear error.
- **Reference by `name`.** Conditions reference other questions by their `name`, the same key
  used on the annotation page — not by `id`.

### SurveyFlow example project

`examples/advanced/surveyflow-conditional-logic/` demonstrates conditional consent, a prestudy
survey with two branches (a follow-up gated on prior experience, and an "Other → please
specify" free-text field), and a poststudy survey that asks for improvement feedback only on a
low rating.

```bash
python potato/flask_server.py start examples/advanced/surveyflow-conditional-logic/config.yaml -p 8000
```

## Complete Example

See the full example project at:
`examples/advanced/conditional-logic/`

Run it with:
```bash
python potato/flask_server.py start examples/advanced/conditional-logic/config.yaml -p 8000
```

## Technical Notes

### Files Involved

- `potato/server_utils/display_logic.py` - Core validation and evaluation logic
- `potato/static/display-logic.js` - Frontend condition evaluation
- `potato/static/display-logic.css` - Show/hide animations
- `potato/server_utils/schemas/registry.py` - Wraps schema HTML with display_logic attributes

### Performance

- Conditions are only evaluated when a relevant schema changes (not on every keystroke)
- Large forms with many conditional schemas perform well due to efficient dependency tracking
