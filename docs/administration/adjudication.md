# Adjudication Mode

## Overview

Adjudication is a quality assurance workflow in which designated reviewers (adjudicators) resolve disagreements between annotators and produce gold-standard final labels. In any multi-annotator project some items will be labeled differently by different people, whether because the text is ambiguous, the guidelines have a gap, or an annotator was wrong. A subject-matter expert reviews those disagreements, reads each annotator's response alongside timing data and agreement scores, and makes the final call.

Adjudication in Potato is implemented as a **parallel workflow**, not a phase. Adjudicators access a dedicated `/adjudicate` route with its own interface, separate from the standard annotation flow. That keeps the phase progression (consent, instructions, training, annotation, post-study) untouched and gives adjudicators an interface built for reviewing conflicts.

### When to Use Adjudication

- You have multiple annotators labeling the same items and need to produce a single gold-standard label per item.
- You want a human-in-the-loop process for resolving inter-annotator disagreements rather than relying solely on majority vote.
- You need provenance tracking that records whether each final label came from unanimous agreement or an adjudicator's decision.
- You want to categorize sources of disagreement (ambiguous text, guideline gaps, annotator error) to improve your annotation guidelines over time.

---

## Configuration

Adjudication is configured through the `adjudication` section of your project's YAML config file. Below is a complete example with all available options and their descriptions.

```yaml
# Adjudication configuration
adjudication:
  # Enable or disable adjudication mode.
  # Type: bool
  # Default: false
  enabled: true

  # List of usernames authorized to access the adjudication interface.
  # These users can log in and navigate to /adjudicate. Regular annotators
  # cannot access this route.
  # Type: list of strings
  adjudicator_users:
    - "adjudicator"
    - "senior_annotator"

  # Minimum number of annotations an item must have before it becomes
  # eligible for adjudication. Items with fewer annotations are excluded
  # from the queue.
  # Type: int
  # Default: 2
  min_annotations: 2

  # Agreement threshold (0.0 to 1.0). Items with overall agreement at or
  # above this threshold are considered resolved and excluded from the
  # adjudication queue (unless show_all_items is true). Lower values mean
  # fewer items need adjudication; higher values are more conservative.
  # Type: float
  # Default: 0.75
  agreement_threshold: 0.75

  # How agreement settles an item without the adjudicator.
  #   unanimous: every annotator gave the same answer (or the agreement
  #              score reaches agreement_threshold)
  #   majority:  on each one-answer question (radio, select, likert), a label
  #              more than half the annotators gave; with three coders a 2-1
  #              split is settled and only a three-way split is queued. Other
  #              questions still need every annotator to agree.
  # Type: string
  # Default: unanimous
  consensus: unanimous

  # Share of settled items (0.0 to 1.0) sent to the adjudicator anyway, as an
  # audit of the agreement. Despite the name, it samples every settled item,
  # including ones a majority settled. Each is marked Audit in the queue, and its
  # decision is recorded with audit: true. The sample is drawn from the item
  # id and audit_seed, so the same items are drawn after every restart.
  # Type: float
  # Default: 0
  audit_unanimous_rate: 0.1
  audit_seed: 0

  # When true, all items that meet the min_annotations criterion appear
  # in the queue, including items where annotators unanimously agree.
  # Useful for auditing or when you want adjudicators to verify even
  # unanimous decisions.
  # Type: bool
  # Default: false
  show_all_items: false

  # Whether to display annotator usernames in the adjudication interface.
  # When false, annotations are shown as "Annotator" without identifying
  # information, which can reduce bias.
  # Type: bool
  # Default: true
  show_annotator_names: true

  # Whether to display per-annotator timing data (how long each annotator
  # spent on the item). Helps adjudicators identify rushed annotations.
  # Type: bool
  # Default: true
  show_timing_data: true

  # Whether to display per-schema agreement scores in the interface.
  # Type: bool
  # Default: true
  show_agreement_scores: true

  # Time threshold in milliseconds. If an annotator spent less than this
  # amount on an item, their annotation is flagged with a warning icon
  # to alert the adjudicator that the decision may have been rushed.
  # Set to 0 to disable the warning.
  # Type: int
  # Default: 2000
  fast_decision_warning_ms: 2000

  # Whether the adjudicator is required to select a confidence level
  # (high, medium, low) for each decision.
  # Type: bool
  # Default: true
  require_confidence: true

  # Whether the adjudicator must provide notes when overriding all
  # annotators' choices (i.e., when the final decision does not match
  # any annotator's response).
  # Type: bool
  # Default: false
  require_notes_on_override: false

  # List of error category labels that adjudicators can assign to
  # classify the source of disagreement. Customize these to match your
  # project's needs.
  # Type: list of strings
  # Default: [ambiguous_text, guideline_gap, annotator_error,
  #           edge_case, subjective_disagreement, other]
  error_taxonomy:
    - "ambiguous_text"
    - "guideline_gap"
    - "annotator_error"
    - "edge_case"
    - "subjective_disagreement"
    - "other"

  # Similarity-based item grouping (not yet available -- reserved for
  # a future release). When enabled, similar items would be shown
  # alongside the current item to help adjudicators maintain consistency.
  # Type: object
  similarity:
    enabled: false
    # model: "all-MiniLM-L6-v2"
    # top_k: 5
    # precompute_on_start: true

  # Whether declared machine annotators (see machine_annotators.md) count
  # toward min_annotations and appear in the queue. When false, their
  # labels are left out of the queue entirely.
  # Type: bool
  # Default: false
  include_machine_annotators: false

  # Minimum number of human (non-machine) annotations an item needs before
  # it can be queued, separate from min_annotations. 0 allows an item
  # labeled only by machine annotators, with the adjudicator as the human.
  # Type: int
  # Default: 0
  min_human_annotations: 0

  # Subdirectory name within the annotation output directory where
  # adjudication decisions are stored.
  # Type: string
  # Default: "adjudication"
  output_subdir: "adjudication"
```

### Required Supporting Configuration

Adjudication requires that multiple annotators can be assigned to the same item. Make sure your main config includes:

```yaml
# Allow multiple annotators per item (must be >= min_annotations)
max_annotations_per_item: 3
```

---

## The three stages

The adjudication workflow consists of three stages: annotation, adjudication, and export.

### Stage 1: Annotation

Regular annotators complete their work through the standard `/annotate` interface. As annotations accumulate, the adjudication system monitors each item's annotation count and inter-annotator agreement.

### Stage 2: Queue Building and Adjudication

When an adjudicator logs in and navigates to `/adjudicate`, the system builds the adjudication queue by scanning all items. An item enters the queue when:

1. It has at least `min_annotations` completed annotations. Adjudicator users never count, and declared [machine annotators](../advanced/machine_annotators.md) count only when `include_machine_annotators` is true.
2. It has at least `min_human_annotations` annotations from humans (default 0).
3. Its overall agreement score falls below `agreement_threshold` (unless `show_all_items` is true), or it has no score at all.

The queue is rescanned from the current answers when it is read and the
last scan is more than 15 seconds old: loading the page, changing the filter,
and submitting or skipping a decision all read it. The **Refresh** button at
the end of the filter row rescans at once. No restart is needed when
annotators go on working, or go back and change their answers, while
adjudication is under way.

On a rescan an item that now meets these conditions joins the queue, and one
that stopped meeting them leaves it, for example when an annotator changes an
answer or a machine rater's answers are replaced. A decided item stays, and so
does the one an adjudicator has open, until they decide it, skip it or open
another item. If its annotators come to agree in the meantime, it keeps the
answers from the last scan on which it still qualified. The Refresh button reloads the queue and
leaves the open item's decision form, and any choices made in it, as they are.

An item has no score when none of its schemas can be compared: a span-only item,
or one where every schema was answered by a single annotator. Such items are
queued with a **no score** badge, ahead of the scored ones: without a score,
nothing says their annotators agreed.

An annotator who ticked **Nothing to mark here** on a required marking question
(see [Nothing to mark](../annotation-types/schemas_and_templates.md#nothing-to-mark))
has answered it. Two annotators who both ticked it agree, and one who ticked it
disagrees with one who marked something. On `image_annotation` and on audio and
video segments the tick is scored as no shapes beside the other annotators'
shapes. On spans, links and the other marking types, which have no score of
their own, the tick is scored against whether the others marked anything. If
an annotator also drew marks for the scheme, the marks are their answer.

The page lists who ticked it in the annotator summary and under the scheme's
decision form. Where the scheme offers the option, the form has its own
**Nothing to mark here** checkbox, and a decision can be submitted with only
that. It is stored in the decision's `nothing_here` list. The
`adjudication` export gives it a row with an empty `value` and `nothing_here`
set to `true`. In the final dataset from the [export CLI](#export-cli), an item
carries a `nothing_here` list (a `<scheme>.nothing_here` column in CSV). An
item where every annotator ticked it counts as unanimous on that scheme.

Agreement is computed as pairwise percentage agreement: for each annotation schema, the system counts how many annotator pairs chose the same label and divides by the total number of pairs. The overall agreement is the mean across all schemas.

The queue is sorted with pending items first (lowest agreement first), followed by in-progress items, and finally completed items. Adjudicators therefore reach the most contentious items first.

### Stage 3: Export

After adjudication is complete (or at any point during the process), you can generate a final dataset using the export CLI. The export merges three categories of items:

- **Unanimous items**: All annotators agreed. The shared label is used directly.
- **Adjudicated items**: An adjudicator reviewed the disagreement and submitted a decision. The adjudicator's decision is used.
- **Unresolved items**: Annotators disagreed but no adjudication decision has been submitted yet. These are excluded by default but can be included with a flag.

Each item in the exported dataset includes a `source` field indicating its provenance (`"unanimous"`, `"unanimous_machine"`, `"unanimous_mixed"`, `"adjudicated"`, or `"unresolved"`). A unanimous item is `"unanimous"` when every annotator who agreed is human, `"unanimous_machine"` when all of them are declared machine annotators, and `"unanimous_mixed"` when they include both. Under `consensus: majority`, an item a majority settled reads `"majority"`, `"majority_machine"` or `"majority_mixed"`, by who gave the winning label.

### Scoring the raters

Once items have been decided, `/admin/rater-accuracy` scores every annotator, person or machine, against the adjudicated labels: accuracy per question and a confusion table of the adjudicated label against the rater's answer. Items settled by agreement are left out, because there the raters made the label. When `audit_unanimous_rate` is set, the page also reports how often the adjudicator's ruling on an audited item differed from the answer its raters settled on, an estimate of how often the settled items are wrong. A ruling that matches the settled answer is not an overturn, even when one rater was outvoted. The page needs the admin API key and is linked from the admin dashboard. Ask for `?format=json` for the numbers.

### Data Flow Diagram

```
Annotators                    Adjudicator                   Export
    |                              |                           |
    |-- annotate items -->         |                           |
    |   (via /annotate)            |                           |
    |                              |                           |
    |   [items reach min_annotations and low agreement]        |
    |                              |                           |
    |                    view queue at /adjudicate              |
    |                    review annotations + timing            |
    |                    submit decisions                       |
    |                              |                           |
    |                              |-- decisions saved -->     |
    |                              |   (annotation_output/     |
    |                              |    adjudication/           |
    |                              |    decisions.json)         |
    |                              |                           |
    |                              |           python -m potato.adjudication_export
    |                              |                    merges unanimous + adjudicated
    |                              |                    outputs final dataset
```

---

## Setting Up

Follow these steps to add adjudication to an existing annotation project.

### Step 1: Configure Multiple Annotators Per Item

Ensure your config allows multiple annotators to label the same items:

```yaml
max_annotations_per_item: 3
```

### Step 2: Add the Adjudication Section

Add the `adjudication` block to your config file. At minimum:

```yaml
adjudication:
  enabled: true
  adjudicator_users:
    - "adjudicator"
  min_annotations: 2
  agreement_threshold: 0.75
```

### Step 3: Create Adjudicator Accounts

Adjudicators sign in on the same login page as annotators, and the server checks the username against `adjudicator_users` to let them into `/adjudicate`.

The names on `adjudicator_users` are reserved. An adjudicator cannot register their own account, because whoever registered the name first would get the role. You issue each account instead:

```bash
curl -X POST http://localhost:8000/admin/create_reset_token \
  -H "X-API-Key: $POTATO_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"username": "expert_1"}'
```

Send the adjudicator the `reset_link` from the response. They open it and set a password. They sign in with that password even on a study with `require_password: false`. On the server itself, `potato reset-password config.yaml --username expert_1` creates the account and sets its password in one step. See [Roles & Permissions](../auth-users/roles_and_permissions.md#accounts-for-names-that-hold-a-role).

### Step 4: Run Annotations

Start the server and have annotators complete their work:

```bash
python potato/flask_server.py start config.yaml -p 8000
```

Annotators use the standard `/annotate` interface. Adjudicators should wait until a sufficient number of items have been annotated before beginning adjudication.

### Step 5: Begin Adjudication

Once annotations are underway, an adjudicator logs in and navigates to:

```
http://localhost:8000/adjudicate
```

The adjudication queue automatically populates with items that meet the configured criteria.

### Step 6: Export the Final Dataset

After adjudication is complete, generate the merged dataset:

```bash
python -m potato.adjudication_export --config config.yaml --output final_dataset.jsonl
```

---

## Using the Adjudication Interface

The adjudication interface is a dedicated page with three main areas: the sidebar queue, the main content area, and the bottom navigation bar.

On a wide screen the first pending item opens as soon as the page loads. If the queue is empty, the main area says why: nothing left to adjudicate, no decisions yet (on the **Done** filter), or no item has met `min_annotations` and `agreement_threshold` yet.

### Sidebar Queue

The left sidebar displays the adjudication queue as a scrollable list. Each item shows:

- The instance ID, with "Done" or "Skipped" beside it once it has been handled.
- The first line of the item's text, so you can triage without opening each one.
- The number of annotators who labeled it.
- An agreement badge such as "33% agree", colored by level: red below 50%, amber from 50% to 74%, green from 75%.

Items are sorted by status (pending first) and then by agreement score (lowest first). Three filter buttons at the top of the sidebar switch between views:

- **Pending** -- Items that have not yet been adjudicated (default view).
- **All** -- All items in the queue regardless of status.
- **Done** -- Only items that have been adjudicated.

The **Refresh** button beside them rescans every item for new disagreements
(see [Stage 2](#stage-2-queue-building-and-adjudication)).

A progress bar at the top of the sidebar shows overall completion percentage.

The queue is one stop in the Tab order. Tab into it to reach the open item, move with Up/Down (Home/End jump to either end), and press Enter or Space to open the focused item.

On a phone the queue sits above the item as a drawer. It is open when the page loads; choosing an item folds it into a "Queue (N)" bar, and tapping the bar opens it again.

### Main Content Area

The main area shows the open item:

1. **Item Header** -- The instance ID, agreement badge, and annotator count.

2. **The Item** -- Rendered through the project's `instance_display` when one is configured, so the adjudicator sees exactly what the annotators saw, images included. Projects without `instance_display` fall back to the item's text fields, captioned with their keys when there is more than one. Fields Potato writes for itself, such as `displayed_text`, and the id field (already in the header) are not shown.

3. **Annotators** -- One row per annotator, in a section you can fold away (the page remembers the choice). Each row shows:
   - The annotator's username, or a per-item alias if `show_annotator_names` is false.
   - What they answered on every schema, side by side.
   - Time spent on the item (if `show_timing_data` is true), with a warning icon if the time was below `fast_decision_warning_ms`.
   - Quality flags, where any apply, once per annotator. Each names its own scope: "many edits on this item" is about this item, "low agreement across all items" is about the annotator's record across the whole task, so an annotator can carry it on a schema everyone agreed on. Hover a flag for the number behind it.

4. **Your decision** -- For each schema, a compact decision form based on the annotation type, with the schema's agreement badge (if `show_agreement_scores` is true) on its heading:
   - **Radio/single-choice**: Options listed vertically. Beside each option, a chip for every annotator who chose it, with their time. Click anywhere on the row to select it.
   - **Multiselect/checkbox**: The same, with checkboxes for multiple selection.
   - **Likert/slider**: A track showing a dot for each annotator's rating, plus a slider for the adjudicator's decision. Click an annotator's dot to adopt their value.
   - **Text/number**: Each annotator's text response is shown as a clickable card. Select one or more and use **Use Selected** or **Merge Selected** to fill your response, or type your own.
   - **Span, image, audio and video**: Each annotator's spans, shapes or segments, with adopt controls. Here every annotator has their own outline color, and the chip that names them carries a matching swatch, because their work is drawn over the same text or image. Elsewhere the chips are neutral gray.
   - **3D volumes** (`volume_annotation`): the volume viewer itself, editable, started from a majority vote, a STAPLE consensus or one reader's masks, with each reader's outline and a disagreement heat map. See [3D Medical Volumes](../annotation-types/multimedia/volume_annotation.md#adjudication).
   - **Everything else**: A list of the answers annotators actually gave, one radio each. Pick one and it becomes the decision, in the same shape and value space as the answers it resolves. This covers the composite widgets, whose answers cannot be re-elicited from a generic input: `constant_sum`, `soft_label`, `hierarchical_multiselect`, `ranking` and `card_sort`.

   A likert that declares a `labels:` list renders as a radio group here, not a slider, because that is how the annotators answered it. A slider would store `3` against their `"Good"`.

5. **Decision Metadata** -- Below the schema forms:
   - **Confidence** (if `require_confidence` is true): A dropdown for high, medium, or low, with nothing preselected. Submit without a choice and a message appears under the dropdown and nothing is saved. The submit endpoint also returns HTTP 400 for a decision without a confidence, so a script cannot skip it either.
   - **Error type**: One checkbox row per entry in `error_taxonomy`. Select any that apply.
   - **Notes**: A free-text area for optional notes about the decision.
   - **Flag for guideline update**: A checkbox to flag items that reveal a gap or ambiguity in the annotation guidelines, with an optional text field to describe the issue.

   Reopening an item you already decided shows the confidence, error types and notes you saved with it.

### Bottom Navigation Bar

The navigation bar has three actions, plus a reminder of the keyboard shortcuts:

- **Previous** -- Go back to the item you were on before.
- **Skip** -- Mark the current item as skipped and move to the next.
- **Submit and continue** -- Submit the decision and advance to the next item.

If a decision cannot be submitted, the reason appears next to the buttons.

---

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `n` or Right Arrow | Navigate to the next item in the queue |
| `p` or Left Arrow | Navigate to the previous item |
| `Ctrl+Enter` (`Cmd+Enter` on a Mac) | Submit the current decision and advance to the next item |
| Up/Down, Home/End | Move through the queue when it has focus |

`n`, `p` and the arrow keys are ignored while you are typing in a field or using a dropdown. `Ctrl+Enter` also works while typing, so you can submit from the notes box.

---

## Getting the decisions out

`python -m potato.export -c <config.yaml> -f adjudication -o <dir>` writes the decisions themselves:
`adjudicated.csv`, one row per (item, schema) with the value, its source and the
adjudicator's confidence, plus `adjudication_log.jsonl` with the notes, error
taxonomy and timings. It runs from the same place as every other format,
including the admin export API. See
[Export formats](../data-export/export_formats.md).

The CLI below merges those decisions with the items annotators already agreed
on, to make one final dataset. Reach for it if you want that merge. The
exporter gives you the decisions on their own.

The `csv`, `jsonl` and `parquet` formats carry neither. They read per-annotator
state, so an export made after adjudication ships the disagreements and not the
resolution.

## Export CLI

The export CLI generates a final dataset by merging unanimous agreements and adjudication decisions. It reads the project's annotation output directory, loads all user annotations and adjudication decisions, and produces a single output file.

### Basic Usage

```bash
# Export as JSONL (default format, one JSON object per line)
python -m potato.adjudication_export --config config.yaml --output final_dataset.jsonl

# Export as CSV
python -m potato.adjudication_export --config config.yaml --output final_dataset.csv --format csv

# Export as JSON (single JSON array)
python -m potato.adjudication_export --config config.yaml --output final_dataset.json --format json
```

### Including Unresolved Items

By default, items where annotators disagreed but no adjudication decision has been submitted are excluded from the output. To include them:

```bash
python -m potato.adjudication_export --config config.yaml --output final_dataset.jsonl --include-unresolved
```

### Verbose Output

For detailed logging during the export process:

```bash
python -m potato.adjudication_export --config config.yaml --output final_dataset.jsonl --verbose
```

### Command Reference

```
python -m potato.adjudication_export [OPTIONS]

Required:
  --config CONFIG       Path to the Potato config YAML file
  --output OUTPUT       Output file path

Optional:
  --format {jsonl,json,csv}
                        Output format (default: jsonl)
  --include-unresolved  Include items without adjudication or consensus
  --verbose, -v         Verbose output with debug logging
```

### Output Format

Each item in the exported dataset includes the following fields:

| Field | Description |
|-------|-------------|
| `instance_id` | The unique identifier for the item |
| `item_data` | The original item data (JSONL/JSON only) |
| `labels` | The final label decisions (keyed by schema name) |
| `source` | Provenance: `"unanimous"`, `"unanimous_machine"`, `"unanimous_mixed"`, `"adjudicated"`, or `"unresolved"` |
| `adjudicator` | Username of the adjudicator (adjudicated items only) |
| `confidence` | Adjudicator's confidence level (adjudicated items only) |
| `provenance` | Per-schema source mapping (adjudicated items only) |
| `num_annotators` | Number of annotators (unanimous/unresolved items) |
| `nothing_here` | Schemes decided as "Nothing to mark here", by the adjudicator or by every annotator. Present only when there are any. In CSV, a `<scheme>.nothing_here` column per scheme |

### Export Summary

After export, a summary is printed to the console:

```
Export complete: final_dataset.jsonl
  Total items: 150
  Unanimous:   98
  Adjudicated: 47
  Format:      jsonl
```

If `--include-unresolved` is used, unresolved items are included in the count:

```
Export complete: final_dataset.jsonl
  Total items: 155
  Unanimous:   98
  Adjudicated: 47
  Unresolved:  10
  Format:      jsonl
```

---

## Decisions Storage

Adjudication decisions are persisted to disk automatically after each submission. They are stored in:

```
<output_annotation_dir>/<output_subdir>/decisions.json
```

With the default settings, this is:

```
annotation_output/adjudication/decisions.json
```

The file contains a JSON object with a `decisions` array and a `last_updated` timestamp. Each decision record includes:

- `instance_id` -- The item that was adjudicated.
- `adjudicator_id` -- Who made the decision.
- `timestamp` -- ISO format timestamp of the decision.
- `label_decisions` -- The final labels (keyed by schema name).
- `span_decisions` -- Any span annotation decisions.
- `source` -- Per-schema provenance (which annotator's response was adopted, or `"adjudicator"` for a novel decision).
- `source_origins` -- Recorded only in a study with declared [machine annotators](../advanced/machine_annotators.md). Per schema, what produced the final answer, as it stood when the decision was made: the adopted annotator (`"human"`, or e.g. `"pipeline_a 2.1.0 (tool)"`), or, when the adjudicator chose the value themselves, everyone who had given that value, joined with `"; "`. A value no annotator gave has no entry.
- `confidence` -- The adjudicator's confidence rating.
- `notes` -- Free-text notes.
- `error_taxonomy` -- Selected error classification tags.
- `guideline_update_flag` -- Whether the item was flagged for guideline review.
- `guideline_update_notes` -- Description of the guideline issue (if flagged).
- `time_spent_ms` -- Time the adjudicator spent reviewing the item.

Previously saved decisions are automatically loaded when the server restarts, so adjudication progress is not lost.

---

## Example Project

A complete, self-contained example project is available at:

```
examples/advanced/adjudication/
```

This example includes a sentiment analysis task with two annotation schemas (single-choice sentiment and multi-select topics), sample data with 8 review texts, and pre-created annotation output from three simulated annotators.

### Running the Example

From the repository root:

```bash
python potato/flask_server.py start examples/advanced/adjudication/config.yaml -p 8000
```

Then:

1. Open `http://localhost:8000` in your browser.
2. Log in as `user_1`, `user_2`, or `user_3` to view or add annotations.
3. Create the adjudicator's account once, since the name is reserved: `python potato/flask_server.py reset-password examples/advanced/adjudication/config.yaml --username adjudicator`. Then log in as `adjudicator` with that password to reach the adjudication interface at `http://localhost:8000/adjudicate`.

The example config has `show_all_items: true` so all items with sufficient annotations appear in the queue, including those with unanimous agreement.

### Example Data

The sample data (`data/adjudication-example.json`) contains items designed to produce a mix of agreement and disagreement:

```json
[
  {
    "id": "item_001",
    "text": "The restaurant had amazing food but terrible service. I waited 45 minutes for my appetizer."
  },
  {
    "id": "item_002",
    "text": "This product exceeded my expectations in every way. Highly recommend!"
  }
]
```

Items like `item_001` with mixed sentiment ("amazing food but terrible service") are likely to produce disagreement between annotators, so they are good candidates for adjudication.

---

## Supported Annotation Types

The adjudication interface renders custom decision forms for the following annotation schema types:

| Annotation Type | Adjudication Form |
|-----------------|-------------------|
| `radio` / `select` | Radio buttons with annotator chips showing who chose each option |
| `multiselect` | Checkboxes with annotator chips |
| `likert` | Visual track with annotator dots plus a slider |
| `slider` | Same as likert (visual track with slider) |
| `text` / `number` | Clickable response cards with a textarea for the final answer |

Display-only types (`pure_display`, `video`) are skipped in the adjudication interface since they do not produce annotation data.

---

## Troubleshooting

### "Not authorized as adjudicator" error

The logged-in username must exactly match one of the entries in `adjudicator_users`. Usernames are case-sensitive. Verify the username in your config:

```yaml
adjudication:
  adjudicator_users:
    - "adjudicator"    # Must match exactly
```

### Empty adjudication queue

If the queue shows no items, check:

1. That annotators have completed annotations on items. Each item needs at least `min_annotations` completed annotations.
2. That `agreement_threshold` is not set too low. A threshold of 0.0 would exclude all items unless `show_all_items` is true.
3. That annotator usernames are not listed in `adjudicator_users`. Annotations from adjudicator users are excluded from agreement calculations.

### New disagreements do not appear

The queue rescans when it is read and more than 15 seconds old, so a
disagreement from an answer changed a moment ago shows up on the next load.
Click **Refresh** to rescan at once. In 2.16.2 and earlier the queue was
built once per server process, and a restart was the only way to rescan it.

### Adjudication is not enabled error (export CLI)

The export CLI requires `adjudication.enabled: true` in the config file. If you see this error, verify your config.

### Decisions not persisting after restart

Decisions are saved to `<output_annotation_dir>/<output_subdir>/decisions.json`. Ensure the output directory exists and is writable. Check the server logs for any "Failed to save adjudication decisions" error messages.

---

## Related Documentation

- [Quality Control](../workflow/quality_control.md) -- Attention checks and gold standards for annotator quality.
- [Task Assignment](../advanced/task_assignment.md) -- Configuring how items are assigned to annotators.
- [Behavioral Tracking](../advanced/behavioral_tracking.md) -- Understanding the timing data shown in adjudication.
- [Admin Dashboard](admin_dashboard.md) -- Monitoring overall annotation progress.
- [Data Format](../configuration/data_format.md) -- Input and output data format details.
