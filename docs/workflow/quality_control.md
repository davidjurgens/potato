# Quality Control Features

Five quality control features, all optional and independent of each other:

1. **Attention Checks** - Verify annotator engagement with known-answer items
2. **Gold Standards** - Track accuracy against expert-labeled items
3. **Pre-annotation Support** - Pre-fill forms with model predictions
4. **Agreement Metrics** - Calculate inter-annotator agreement in real-time
5. **Step-Level QC** - Per-step quality control for agent trace evaluation

---

## Attention Checks

Attention checks are items with known correct answers that are periodically injected into the annotation flow to verify that annotators are paying attention and not randomly clicking.

### Configuration

```yaml
attention_checks:
  enabled: true

  # Path to JSON file containing attention check items
  items_file: "attention_checks.json"

  # How often to inject attention checks (choose one):
  frequency: 10              # Insert one every 10 items
  # OR
  probability: 0.1           # 10% chance per item

  # Optional: fail responses that arrive too fast to have been read
  min_response_time: 3.0     # Fail the check if answered in under 3 seconds

  # Failure handling
  failure_handling:
    warn_threshold: 2        # Show warning after 2 failures
    warn_message: "Please read items carefully before answering."
    block_threshold: 5       # Block user after 5 failures
    block_message: "You have been blocked due to too many incorrect responses."
```

### Attention Check Items File Format

Create a JSON file with your attention check items:

```json
[
  {
    "id": "attn_001",
    "text": "Please select 'Positive' for this item to verify you are reading carefully.",
    "expected_answer": {
      "sentiment": "positive"
    }
  },
  {
    "id": "attn_002",
    "text": "This is a test item. The correct answer is 'Negative'. Please select it now.",
    "expected_answer": {
      "sentiment": "negative"
    }
  }
]
```

**Fields:**
- `id` (required): Unique identifier for the attention check
- `text` (required): The text to display to annotators
- `expected_answer` (required): Dictionary mapping schema names to expected values.
  For a multiselect, a single label means "this box and no other"; a list means
  exactly those boxes, in any order. An annotator who ticks extra boxes fails.

### When a check is injected and what happens next

1. Attention check items are loaded at server startup
2. Based on `frequency` or `probability`, checks are injected into the annotation flow
3. When an annotator submits a response, it's compared to the expected answer
4. A response faster than `min_response_time` fails whatever it says. The clock
   runs from when the server sent the item to when it received the save, and it
   is measured on the server. The annotator's own client also reports a
   duration; that number is not what the check reads, and a large disagreement
   between the two is logged
5. Failures are tracked per-user, at most one result per annotator per check
   item, so changing an answer does not add a second result. Re-saves merge
   rather than replace. The answer is taken from the latest save, the recorded
   time is the fastest one seen, and a check that failed on speed stays failed —
   the annotation page saves twice for one answer, on selection and again on
   Next, and that second save carries the seconds spent looking at an answer
   already given
6. The comparison accepts either shape the annotation endpoint takes for a
   selection: the label in the value, or the label in the key with the form's
   own `on` as the value

If the server restarts between sending an item and receiving its answer, it
cannot time that answer. The check is skipped for that one response and a line
naming the annotator and the item goes to the log, rather than the answer
passing quietly.
7. Warnings and blocks are triggered at configured thresholds
8. Once a warning or block has been shown for a failed check, that failure
   stands: answering the same check again does not change it. An answer changed
   before any verdict was shown (a misclick corrected on the same page) still
   counts
9. Moving past a check without answering it fails it, whether with Next, a jump
   to a later item, or jump-to-unannotated
10. A blocked annotator gets no more items. Reloading the annotation page ends
    their task, and further saves are refused with HTTP 403. On a crowd
    platform the end page carries the platform's failure code; elsewhere it
    shows the block message. A block cannot be lifted by re-answering

Consent, instruction and survey pages are never graded as attention checks or
gold items, and their answers are not considered for auto-promotion.

The save response says nothing about a check unless the page shows something:
a warning or a block, or gold feedback in a study that turned feedback on.
A response that named the check and its verdict would let a worker find every
check in the browser's developer tools and change an answer until it passed.

Attention-check and gold results are written to
`<output_annotation_dir>/quality_control_results.json` as they are recorded, and
read back at startup, so a restart for a deploy or a crash does not clear an
annotator's failure history or unblock someone who had been blocked.

### Admin Dashboard

View attention check statistics in the admin dashboard at `/admin`:
- Overall pass/fail rates
- Per-annotator statistics
- Individual failure history

---

## Gold Standards

Gold standards are expert-labeled items used to measure annotator accuracy. By default, gold standards are **silent** - results are recorded for admin review in the dashboard, but annotators don't see feedback. You therefore track quality without influencing annotator behavior.

### Configuration

```yaml
gold_standards:
  enabled: true

  # Path to JSON file containing gold standard items
  items_file: "gold_standards.json"

  # How to use gold standards
  mode: "mixed"              # Options: mixed, separate, training
  # - mixed: inject into the annotation stream on the frequency below
  # - separate: accepted, and behaves exactly as mixed
  # - training: serves nothing at all. See the note below.

  # For mixed mode, how often to inject
  frequency: 20              # Insert one every 20 items

  # Accuracy requirements
  accuracy:
    min_threshold: 0.7       # Minimum required accuracy (70%)
    evaluation_count: 10     # Evaluate after this many gold items
    on_below_threshold: flag # flag (default) or block; see "Blocking on gold accuracy"
    block_message: "Your answers on the quality-check items did not reach the accuracy this study requires."
  # Evaluated whether or not feedback is on. Annotators under the threshold
  # appear in `gold_standards.below_accuracy_threshold` in
  # /admin/api/quality_control, and are named in the server log the first time
  # they cross it. Only the message TO the annotator depends on `feedback`.

  # Feedback settings (disabled by default for silent tracking)
  # Enable for training scenarios where you want to give annotators feedback
  feedback:
    show_correct_answer: false  # Show correct answer after submission
    show_explanation: false     # Show explanation if provided

  # Auto-promotion: items become gold standards when annotators agree
  auto_promote:
    enabled: true
    min_annotators: 3          # Minimum annotators before checking
    agreement_threshold: 1.0   # 1.0 = unanimous, 0.8 = 80% agree
```

### Blocking on gold accuracy

With `on_below_threshold: flag` (the default), an annotator under
`min_threshold` is listed for you and keeps annotating. With
`on_below_threshold: block`, the gold item that takes them under the
threshold also stops them, in the same way a failed attention check does:

- the save answers `status: blocked`, and the page shows `block_message` and
  ends the session
- their unfinished assignments go back into the pool for other annotators
- on Prolific or MTurk they get the failure completion code, not the success
  code
- a `quality.gold_accuracy_blocked` [webhook](../integrations/webhooks.md)
  fires once, with their accuracy, the number of gold items graded and the
  threshold

No one is checked until they have answered `evaluation_count` gold items,
so with the defaults the first check is at an annotator's tenth gold item. Set `evaluation_count`
with `frequency` in mind: at `frequency: 20` and `evaluation_count: 10`, the
first check comes after about 200 items.

The block message does not say which item was missed or what the answer
was, so a study with feedback off still tells the annotator nothing about
individual gold items. Blocks are kept in
`quality_control_results.json` next to the annotations and survive a restart.
Changing the config does not undo a block. Setting `on_below_threshold` back
to `flag`, or turning gold standards off, stops new blocks, but an annotator
who was already blocked stays blocked: their task has ended, their items have
gone to other annotators, and on a crowd platform they keep the failure code.
Attention-check blocks work the same way when attention checks are turned
off. `/admin/api/quality_control` lists annotators blocked on gold accuracy
under `gold_standards.blocked_users`.

### Lifting a block

If a block was wrong (most often a gold item with the wrong label, which
stops everyone who answered it correctly), fix the gold item first, then
lift the block. In the admin dashboard's **Annotators** tab a blocked
annotator's row says *blocked: gold accuracy* or *blocked: attention checks*
and has an **Unblock** button; click it, then **Confirm unblock**. The same
action is available as an API call for an admin with the `manage_users`
permission:

```bash
curl -X POST -H "X-API-Key: $ADMIN_KEY" \
  http://localhost:8000/admin/api/user/<username>/unblock
```

Lifting a block:

- keeps the annotator's attention and gold results on record, and in the
  reports
- stops the attention failures recorded so far from counting toward
  `block_threshold`, and measures gold accuracy for blocking from this point
  on, so the next check does not block them straight back;
  `evaluation_count` new gold items are needed before gold accuracy can block
  them again
- moves an annotator whose task the block had ended back to the annotation
  phase and gives them items again; on a crowd platform they get the success
  code if they then finish

The response lists what was lifted (`attention_checks`, `gold_standards`)
and whether the task was reopened.

`block_message` must be a non-empty string; it is all a blocked annotator is
told.

### What each mode does

`mixed` is the implemented mode: gold items are injected into the annotation
stream every `frequency` items, and graded silently unless `feedback` is on.

`separate` is accepted and takes the same code path as `mixed`. There is no
dedicated evaluation block; the server says so at boot.

`training` serves no gold items. Nothing delivers them during the training
phase, so a study configured this way loads its gold file, logs the same lines
as a working config, and measures nothing. Both the server and
`potato validate --strict` now refuse to let that pass quietly. To grade during
training, put practice questions in the training phase's own config — they use
the same comparator.

### Grading and the payload shape

Answers reach the server as `{"schema:label": value}` or
`{"schema:::label": value}`; both are accepted and both are graded the same
way. When the value is a selection marker — `on`, `true`, `yes`, `1`, `checked`
or `selected` — the answer is the **label**, which is what a browser form, the
simulator and most API callers send. When the value is anything else it is the
answer, which is what a free-text or numeric schema stores.

### Auto-promotion

An item is promoted when `min_annotators` have answered it and they agree.
Agreement is measured per schema on the resolved label, so two annotators
giving opposite answers do not promote, and a schema only one of them answered
is not treated as unanimous. A tie never promotes, whatever
`agreement_threshold` is: at 0.5, a one-to-one split has no majority label.
The promotion record's `agreement` is the share of annotators behind the
promoted label, taken from the least-agreed schema.

Raters declared under
[`machine_annotators`](../advanced/machine_annotators.md) are not counted
toward promotion. Tools that share a reference database make the same mistakes,
so counting them would let a few tools write their shared error into the answer
key before any person had looked at the item. People who agree with the tools
still promote it.

A promoted item is graded when an annotator meets it in the ordinary stream; it
is never injected. The annotators whose answers promoted it are not graded on
it, since its gold label is their own consensus. The headline gold accuracy therefore depends on when an
annotator arrived: items promoted behind them count, items promoted ahead of
them do not. `/admin/api/quality_control` reports `configured_correct` /
`configured_total` per annotator alongside the totals, because the configured
pool is the same for everyone and is the comparable number. `total_items`
counts everything currently gradeable, with `configured_items` and
`promoted_items` broken out.

### Gold Standard Items File Format

```json
[
  {
    "id": "gold_001",
    "text": "The service was absolutely terrible and I will never return.",
    "gold_label": {
      "sentiment": "negative"
    },
    "explanation": "Strong negative language ('absolutely terrible', 'never return') clearly indicates negative sentiment.",
    "difficulty": "easy"
  },
  {
    "id": "gold_002",
    "text": "The food was okay but nothing special.",
    "gold_label": {
      "sentiment": "neutral"
    },
    "explanation": "Mixed signals balance to neutral sentiment.",
    "difficulty": "medium"
  }
]
```

**Fields:**
- `id` (required): Unique identifier
- `text` (required): The text to display
- `gold_label` (required): Dictionary with correct annotations
- `explanation` (optional): Explanation shown to annotators
- `difficulty` (optional): Metadata for analysis

### Gold Standards for Drawn Answers

Image annotation gold standards work, and are graded by **overlap rather than
equality** — two annotators never produce byte-identical geometry, so a string
comparison would fail every drawn answer no matter how well it was drawn.

The `gold_label` value is the same JSON the annotation client stores: a list of
objects with normalized (0–1) coordinates.

```json
[
  {
    "id": "gold_img_001",
    "image": "images/street_042.jpg",
    "gold_label": {
      "objects": "[{\"type\": \"bbox\", \"label\": \"car\", \"coordinates\": {\"x\": 0.12, \"y\": 0.40, \"width\": 0.22, \"height\": 0.18}}]"
    },
    "explanation": "The parked car on the left; the reflection in the window is not a second car."
  }
]
```

An answer passes when **every** gold shape is matched by a drawn shape of the
**same label** at or above the IoU tolerance, with no extra shapes. Right place,
wrong label is a failure — that is what a gold standard exists to catch.

```yaml
quality_control:
  geometry_iou_tolerance: 0.5   # default; also accepted inside gold_standards
```

| Tolerance | Effect |
|---|---|
| `0.5` (default) | The Pascal VOC / COCO detection convention. The annotator clearly found and outlined the right object. |
| `0.75`–`0.9` | Strict. Appropriate for segmentation work where boundary precision is the skill being tested. |
| `0.25`–`0.4` | Loose. Appropriate for "did you spot it at all" screening, or for small objects where a few pixels dominate the IoU. |

!!! tip "IoU punishes small objects"

    A fixed pixel error costs far more IoU on a small object than a large one.
    If your gold items are dominated by small objects, a 0.5 tolerance is
    stricter in practice than it sounds — consider lowering it or choosing
    larger gold objects.

The same comparator grades training-phase practice questions, so a project's
gold standards and its training answers are held to the same standard.

### Feedback Display

After submitting a gold standard item, annotators see:
- Whether their answer was correct or incorrect
- The correct answer (if `show_correct_answer: true`)
- An explanation (if `show_explanation: true` and explanation provided)
- Accuracy warning if below threshold

### Admin Dashboard

View gold standard metrics in the admin dashboard:
- Overall accuracy across all annotators
- Per-annotator accuracy tracking
- Per-item difficulty analysis (which items are most often missed)
- Users below accuracy threshold

### Auto-Promotion to Gold Standard

You can configure Potato to automatically promote items to the gold standard pool when multiple annotators agree on the label. This is useful for:
- Growing your gold standard pool organically
- Identifying "easy" items where everyone agrees
- Reducing the burden of manually creating gold standards

```yaml
gold_standards:
  enabled: true
  items_file: "initial_gold_standards.json"  # Seed items (optional)

  auto_promote:
    enabled: true
    min_annotators: 3          # Wait for at least 3 annotators
    agreement_threshold: 1.0   # 1.0 = all must agree (unanimous)
                               # 0.8 = 80% must agree
```

**How it works:**
1. As items are annotated, the system tracks all responses
2. When `min_annotators` have annotated an item, agreement is checked
3. If agreement meets `agreement_threshold`, the item is promoted
4. Promoted items are added to the gold standard pool and used for future quality checks

**Admin visibility:**
- View promoted items in `/admin/api/quality_control`
- See "promotion candidates" (items close to threshold)
- Track which items were auto-promoted vs. manually defined

---

## Pre-annotation Support

Pre-annotation pre-fills the form with model predictions, which is useful for:
- Active learning workflows
- Correcting model outputs
- Bootstrapping from existing annotations

As of 2.11.0, `pre_annotation` still works, but the
[labeling engine](../labeling-engine/overview.md) is its successor: the same
predictions become a `static` source, and `potato label migrate-config` writes
the equivalent `labeling_engine` block (see
[Migration](../labeling-engine/migration.md)).

### Configuration

```yaml
pre_annotation:
  enabled: true

  # Field in data items containing predictions
  field: "predictions"

  # Optional: read predictions from a separate file instead (path relative
  # to task_dir). Used for an item that has no `field` of its own.
  predictions_file: "data/predictions.json"

  # Can annotators change pre-filled answers? (default: true)
  allow_modification: true

  # Show the model's confidence next to each pre-filled answer (default: false)
  show_confidence: true

  # Mark pre-filled answers whose confidence is below this number (0 to 1).
  # Leave it out to mark nothing.
  highlight_low_confidence: 0.7
```

| Key | Default | Effect |
|-----|---------|--------|
| `allow_modification` | `true` | When `false`, a pre-filled answer to a radio, multiselect, text, likert, slider or number scheme is read-only: its inputs are disabled, a line under the question says the answer was pre-filled by a model and cannot be changed, and the server refuses (HTTP 409) any save that changes or clears it. The pre-filled answer is saved as the annotator's answer when they move on. Other scheme types (spans, image, audio and video annotation, rankings, and so on) stay editable, and the server logs a warning at startup naming them. |
| `show_confidence` | `false` | Shows the prediction's confidence as a percentage. On a radio, multiselect or likert scheme a badge ("Model 92%") sits next to each pre-filled option; on other types one line under the question says "Model confidence: 92%." Predictions without a confidence show nothing. |
| `highlight_low_confidence` | unset | A question whose prediction has a confidence below this number gets a dashed outline and the line "Low model confidence: check this answer." (with the threshold when `show_confidence` is on). Option badges below the threshold read "Model 42%, low". |

The marks and the lock are applied each time the item is shown, so they are
still there when an annotator comes back to an item they already saved.

### Data Format

Include predictions in your data items:

```json
{
  "id": "item_001",
  "text": "I love this product!",
  "predictions": {
    "sentiment": "positive",
    "confidence": 0.92
  }
}
```

A prediction's confidence is a number from 0 to 1; any other value is ignored.
It is read from, in order:

1. a `confidence` beside the label, as `{"label": "positive", "confidence": 0.92}`
   or a list of those (a multiselect or span prediction). A list's lowest
   confidence is the scheme's confidence, and each option badge shows its own;
2. a number under `confidence` at the top of the item's predictions, as in the
   example above, which applies to every scheme of that item.

For span annotations:

```json
{
  "id": "item_002",
  "text": "Apple announced new iPhone in California.",
  "predictions": {
    "entities": [
      {"start": 0, "end": 5, "label": "ORG", "confidence": 0.85},
      {"start": 27, "end": 37, "label": "LOC", "confidence": 0.91}
    ]
  }
}
```

To keep predictions out of the data, put them in `predictions_file`. Two
shapes are accepted, as JSON or (for a `.jsonl`/`.ndjson` file) one record per
line:

```json
{"item_001": {"sentiment": "positive"}, "item_002": {"sentiment": "negative"}}
```

```json
[{"id": "item_001", "predictions": {"sentiment": "positive"}}]
```

In the list form each record names its item with `id` (or `instance_id`) and
holds the predictions under the configured `field`, falling back to
`predictions`. A missing or unreadable file, or one with no usable records,
logs a warning and seeds nothing.

To seed a review stage with another study's answers, the
[`pre_annotation` export format](../data-export/export_formats.md#pre-annotation-pre_annotation)
writes this file from that study's `annotation_output`, by majority,
consensus or one named annotator. See
[Carrying answers into the next stage](annotation_filtering.md#carrying-answers-into-the-next-stage).

### When predictions are applied

1. When an item is loaded, the predictions field is extracted
2. If the annotator hasn't already annotated this item, predictions are used to pre-fill the form
3. Annotators can change the pre-filled values unless `allow_modification` is `false`
4. With `show_confidence` and `highlight_low_confidence` set, the confidence and the low-confidence mark are shown on the question

### Acceptance records

When a seed is applied, Potato records it in that item's behavioral data as
`pre_annotation_seeds` (`{schema: seeded value}`, kept after later saves). Set
against the saved annotation, it shows which answers the annotator left as the
model wrote them. For AI-assistant suggestions, each AI usage event's
`final_annotation` is stamped with what was actually saved for that schema,
alongside `suggestion_accepted`. After a click on accept, `suggestion_accepted`
keeps the clicked value and `decision` says what the save did with it.

### Best Practices

- Use pre-annotation for correction workflows where you have model predictions
- Keep `allow_modification: true` (the default) to let annotators fix errors
- Use `highlight_low_confidence` to flag answers needing more attention
- Track modification rates to assess model quality

---

## Agreement Metrics

Real-time inter-annotator agreement metrics are available in the admin dashboard, using Krippendorff's alpha.

### Configuration

```yaml
agreement_metrics:
  enabled: true

  # Minimum annotators per item for calculation
  min_overlap: 2

  # Reload the dashboard's Agreement panel every 60 seconds (10 or more)
  refresh_interval: 60
```

| Key | Default | Effect |
|-----|---------|--------|
| `min_overlap` | `2` | Annotators an item needs before `/admin/api/agreement` counts it |
| `refresh_interval` | unset | Seconds between automatic reloads of the Agreement panel on the dashboard's Overview tab. Unset, the panel loads once with the page. The panel header shows when it was last updated. It does not reload while the browser tab is in the background or another dashboard tab is open. |
| `enabled` | `true` | `false` turns off the automatic reload |

### Interpreting Krippendorff's Alpha

| Alpha Value | Interpretation |
|-------------|----------------|
| α ≥ 0.8 | Good agreement - reliable for most purposes |
| 0.67 ≤ α < 0.8 | Tentative agreement - draw tentative conclusions |
| 0.33 ≤ α < 0.67 | Low agreement - review guidelines |
| α < 0.33 | Poor agreement - significant issues |

### Admin Dashboard

The Agreement panel on the dashboard's Overview tab shows, for each schema, the
headline agreement measure, its value and band, and the number of items and
annotators it was computed over. "Full report" opens `/admin/iaa`.

`/admin/api/agreement` returns Krippendorff's alpha as JSON:
- Overall average alpha across all schemas
- Per-schema agreement metrics
- Number of items evaluated
- Metric type (nominal vs interval)
- Human-readable interpretation

### When to Use Different Metrics

The system automatically selects the appropriate metric:
- **Nominal metric**: For categorical annotations (radio, multiselect)
- **Interval metric**: For numeric annotations (likert, slider, number)

An interval metric subtracts the two ratings, so a likert, slider or number
scheme whose answers are not numbers is measured nominally instead. The report
says so, in `metric_note` on the schema and in the top-level `warnings` list.

Nothing is reported for a schema until `min_overlap` annotators have answered
the same item, so a study with one annotator shows "No items with 2+
annotators" rather than a number.

---

## API Endpoints

### Quality Control Metrics

```
GET /admin/api/quality_control
```

Returns:
```json
{
  "enabled": true,
  "attention_checks": {
    "enabled": true,
    "total_checks": 50,
    "total_passed": 45,
    "total_failed": 5,
    "by_user": {
      "user1": {"passed": 10, "failed": 0, "pass_rate": 1.0},
      "user2": {"passed": 8, "failed": 2, "pass_rate": 0.8}
    }
  },
  "gold_standards": {
    "enabled": true,
    "total_evaluations": 30,
    "total_correct": 25,
    "by_user": {...},
    "by_item": {...}
  }
}
```

### Agreement Metrics

```
GET /admin/api/agreement
```

Returns:
```json
{
  "enabled": true,
  "overall": {
    "average_krippendorff_alpha": 0.82,
    "schemas_evaluated": 1,
    "interpretation": "Good agreement",
    "average_cohen_kappa": 0.79,
    "average_fleiss_kappa": 0.78
  },
  "by_schema": {
    "sentiment": {
      "krippendorff_alpha": 0.82,
      "metric_type": "nominal",
      "items_evaluated": 100,
      "total_annotations": 300,
      "interpretation": "Good agreement",
      "cohen_kappa": {"mean_kappa": 0.79, "pairs": [...], "n_pairs_evaluated": 3, "n_pairs_skipped": 0},
      "fleiss_kappa": {"kappa": 0.78, "n_items_evaluated": 100, "n_raters": 3, "n_categories": 3, "interpretation": "Substantial"}
    },
    "regions": {
      "error": "Structured answers (steps, segments, regions, glosses, links, chains or events) are scored in the agreement report at /admin/iaa, not here.",
      "see": "/admin/iaa"
    }
  },
  "warnings": [],
  "machine_annotators_excluded": [{"user_id": "llm-1", "origin": "gpt-4o (llm)"}]
}
```

- Only human annotators are counted. Declared machine annotators are listed
  in `machine_annotators_excluded` (present only when there are any), with a
  matching entry in `warnings`.
- `cohen_kappa` (pairwise, with the mean) and `fleiss_kappa` are computed for
  nominal schemas only. A schema scored on an interval scale gets
  Krippendorff's alpha alone.
- Multi-label schemas (`multiselect`, `hierarchical_multiselect` and
  `card_sort`) have `"metric_type": "masi"`; one capped at a single choice
  (`max_selections: 1`) is scored as nominal instead. Each annotator's
  answer is a set of labels: `krippendorff_alpha` uses MASI distance, so a
  partial overlap counts as partial agreement, and `mean_jaccard` is the mean
  pairwise overlap. They have no kappas, which would treat each set as one
  category. `/admin/iaa` reports the same two figures.
- `overall` averages each figure over the schemas that produced one, and is
  empty when no schema did.
- When every annotator gave the same label on every item, chance agreement is
  1 and alpha and kappa are undefined. The schema then reports
  `"krippendorff_alpha": null`, `"percent_agreement": 1.0` and
  `"interpretation": "Undefined"`. That is perfect agreement, not a failed
  computation.
- Structured schemes (steps, segments, regions, glosses, span links,
  coreference chains, events and other non-label answers) are skipped with an `error` pointing to `/admin/iaa`, which scores them.

---

## Example Configuration

Here's a complete example with all quality control features enabled:

```yaml
annotation_task_name: "Sentiment Analysis with Quality Control"

# Main annotation scheme
annotation_schemes:
  - name: sentiment
    annotation_type: radio
    labels: [positive, negative, neutral]
    description: "Select the sentiment of the text"

# Quality Control Configuration
attention_checks:
  enabled: true
  items_file: "data/attention_checks.json"
  frequency: 15
  failure_handling:
    warn_threshold: 2
    block_threshold: 5

# Optional: discard all completed work from QC-blocked users.
# If omitted, completed annotations are preserved, while the failed
# attention-check response itself is not kept.
instance_reclaim:
  quality_control:
    preserve_completed_annotations: false

gold_standards:
  enabled: true
  items_file: "data/gold_standards.json"
  mode: mixed
  frequency: 25
  accuracy:
    min_threshold: 0.7
    evaluation_count: 5
  feedback:
    show_correct_answer: true
    show_explanation: true

# Still supported in 2.11.0; the labeling engine's `static` source is its
# successor (`potato label migrate-config` translates this block).
pre_annotation:
  enabled: true
  field: "model_prediction"
  allow_modification: true

agreement_metrics:
  enabled: true
  min_overlap: 2
  refresh_interval: 60
```

---

## Step-Level Quality Control

For agent trace evaluation and trajectory annotation tasks, Potato supports step-level quality control — checking annotator performance at the granularity of individual agent steps rather than whole instances.

### Configuration

```yaml
quality_control:
  step_level:
    enabled: true

    # Gold standards with known-correct step labels
    gold_standards_file: "data/gold_steps.json"

    # Attention checks at the step level
    attention_checks:
      enabled: true
      frequency: 5  # Insert attention check every N steps
```

Step-level QC is particularly useful for:
- **Trajectory evaluation** tasks where each step has independent correctness
- **Process reward model** annotation where per-step labels are critical
- **Code review** tasks with multiple files to review

Step-level agreement metrics (Cohen's kappa) are computed per annotator pair for step-level schemas and available in the admin dashboard.

---

## Writing-Process Signals (free-text quality)

Attention checks and gold standards work on *categorical* answers. They cannot
tell you whether a free-text rationale was written by the annotator or pasted in
from an LLM — the finished text usually looks fine either way.

[Keystroke logging](../advanced/keystroke_logging.md) adds a complementary
signal for free-text fields by recording *how* the response was produced:

```yaml
keystroke_logging:
  enabled: true
  detection:
    enabled: true
    on_external_insert: flag   # allow | warn | block | flag
```

This produces per-response flags — `paste_dominant`, `silent_insertion`,
`transcription_rhythm`, `offscreen_composition`, `implausible_speed`,
`synthetic_input` — each carrying the evidence that fired it. They surface in
the **Writing Process** panel of the admin dashboard and in the
`typing_dynamics.csv` export.

!!! warning "These flags are not attention checks"
    A failed attention check is a discrete, defensible fact: the annotator gave
    a known-wrong answer. A writing-process flag is a **statistical signal about
    a behaviour that has innocent explanations** — fast typists, mobile
    keyboards, dictation, assistive technology. Do not wire them to automatic
    rejection.

    See [false positives](../advanced/writing_process_detection.md#false-positives)
    and [the ethics guide](../advanced/keystroke_logging_ethics.md) before using
    them in any decision that affects an annotator.

---

## Troubleshooting

### Attention checks not appearing

1. Verify `items_file` path is correct (relative to task directory)
2. Check that items have required fields (`id`, `expected_answer`)
3. Ensure `frequency` or `probability` is set

### Gold standard feedback not showing

1. Check `feedback.show_correct_answer` is `true`
2. Verify items have `gold_label` field
3. Check browser console for JavaScript errors

### Agreement metrics showing "No items with N+ annotators"

1. Ensure items have been annotated by multiple users
2. Reduce `min_overlap` if needed
3. Check that annotations are being saved correctly

### Pre-annotations not appearing

1. Verify `field` matches the field name in your data
2. Check that predictions format matches expected schema
3. Ensure user hasn't already annotated the item (pre-annotations only appear for un-annotated items)
