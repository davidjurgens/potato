# Annotation Filtering

Filtering the item pool by what annotators already decided, so the output of one annotation phase becomes the input to the next.

## Common Use Cases

1. **Triage -> Full Annotation**: Filter items that were "accepted" in a rapid triage phase
2. **Quality Control**: Filter items that passed quality checks
3. **Expert Review**: Filter items flagged for expert review
4. **Multi-stage Annotation**: Chain annotation tasks together

## Option 1: CLI Tool

The `filter_by_annotation` CLI tool filters data files based on prior annotations.

### Basic Usage

```bash
# Filter for accepted items from triage
python -m potato.filter_by_annotation \
    --annotations annotation_output/ \
    --data data/items.json \
    --schema data_quality \
    --value accept \
    --output accepted_items.json
```

### CLI Options

| Option | Description |
|--------|-------------|
| `--annotations`, `-a` | Path to annotation_output directory (required) |
| `--data`, `-d` | Path to original data file (JSON or JSONL) |
| `--schema`, `-s` | Name of the annotation schema to filter by (required) |
| `--value`, `-v` | Value(s) to filter for (e.g., `accept` or `accept maybe`) |
| `--output`, `-o` | Output file path for filtered data |
| `--id-key` | Key in data items containing the instance ID (default: `id`) |
| `--invert` | Invert filter: return items that DON'T match |
| `--rule` | With several annotators per item: `majority` (default), `any` or `all` of them must have chosen a value |
| `--format` | Output format: `json` or `jsonl` (default: `json`) |
| `--summary` | Show annotation summary instead of filtering |
| `--verbose`, `-V` | Enable verbose logging |

### Examples

**Filter for multiple values:**
```bash
python -m potato.filter_by_annotation \
    --annotations annotation_output/ \
    --data data/items.json \
    --schema quality \
    --value good acceptable \
    --output filtered.json
```

**Invert filter (get rejected items):**
```bash
python -m potato.filter_by_annotation \
    --annotations annotation_output/ \
    --data data/items.json \
    --schema triage \
    --value accept \
    --invert \
    --output rejected_items.json
```

**Show annotation summary:**
```bash
python -m potato.filter_by_annotation \
    --annotations annotation_output/ \
    --schema data_quality \
    --summary
```

Output:
```
Annotation summary for schema 'data_quality':
----------------------------------------
  accept: 150 (60.0%)
  reject: 75 (30.0%)
  skip: 25 (10.0%)
----------------------------------------
  Total answers: 250
```

The summary counts answers, not items: an item three annotators labelled
`accept` adds 3 to `accept`.

## Option 2: Config-Based Filtering

Filter data automatically during server startup using configuration.

### Configuration

In your config YAML, use a dict format for data_files with `filter_by_prior_annotation`:

```yaml
data_files:
  - path: data/items.json
    filter_by_prior_annotation:
      annotation_dir: ../triage-task/annotation_output/
      schema: data_quality
      value: accept
```

### Configuration Options

| Option | Type | Description |
|--------|------|-------------|
| `annotation_dir` | string | Path to the annotation_output directory from the prior task |
| `schema` | string | Name of the annotation schema to filter by |
| `value` | string or list | Value(s) to filter for |
| `invert` | boolean | If true, return items that DON'T match (default: false) |
| `rule` | string | With several annotators per item: `majority` (default) matches when more than half of the annotators who answered chose a filter value, `any` when one did, `all` when every one did |
| `database` | dict | The prior task's `database` block, when it stored annotator state in MySQL. The annotators are read from that database instead of `annotation_dir` |

Every annotator's answer is read. For a multiselect, an annotator counts
toward a value when they ticked it, whatever else they ticked.

### Examples

**Filter for single value:**
```yaml
data_files:
  - path: data/all_items.json
    filter_by_prior_annotation:
      annotation_dir: ../triage/annotation_output/
      schema: triage
      value: accept
```

**Filter for multiple values:**
```yaml
data_files:
  - path: data/all_items.json
    filter_by_prior_annotation:
      annotation_dir: ../quality-check/annotation_output/
      schema: quality
      value:
        - good
        - acceptable
```

**Invert filter (exclude rejected items):**
```yaml
data_files:
  - path: data/all_items.json
    filter_by_prior_annotation:
      annotation_dir: ../review/annotation_output/
      schema: review_status
      value: rejected
      invert: true
```

## Workflow Example: Triage -> Full Annotation

### Step 1: Create Triage Task

```yaml
# triage-task/config.yaml
annotation_task_name: "Data Quality Triage"
task_dir: .

data_files:
  - data/raw_items.json

item_properties:
  id_key: id
  text_key: text

annotation_schemes:
  - annotation_type: triage
    name: data_quality
    description: Is this data suitable for annotation?
    auto_advance: true

output_annotation_dir: annotation_output
```

### Step 2: Run Triage

```bash
python potato/flask_server.py start triage-task/config.yaml -p 8000
```

Annotators rapidly accept/reject/skip items.

### Step 3: Create Full Annotation Task

**Option A: Using CLI to create filtered data file**

```bash
# Filter accepted items
python -m potato.filter_by_annotation \
    --annotations triage-task/annotation_output/ \
    --data triage-task/data/raw_items.json \
    --schema data_quality \
    --value accept \
    --output full-annotation-task/data/accepted_items.json
```

```yaml
# full-annotation-task/config.yaml
annotation_task_name: "Full Annotation"
task_dir: .

data_files:
  - data/accepted_items.json  # Pre-filtered data

annotation_schemes:
  - annotation_type: span
    name: entities
    description: Annotate named entities
    labels:
      - PERSON
      - ORGANIZATION
      - LOCATION

output_annotation_dir: annotation_output
```

**Option B: Using config-based filtering**

```yaml
# full-annotation-task/config.yaml
annotation_task_name: "Full Annotation"
task_dir: .

data_files:
  - path: ../triage-task/data/raw_items.json
    filter_by_prior_annotation:
      annotation_dir: ../triage-task/annotation_output/
      schema: data_quality
      value: accept

annotation_schemes:
  - annotation_type: span
    name: entities
    description: Annotate named entities
    labels:
      - PERSON
      - ORGANIZATION
      - LOCATION

output_annotation_dir: annotation_output
```

## Carrying answers into the next stage

Filtering chooses which items reach the next stage but carries none of the
first stage's answers with them. To have a second stage review what the first stage said, export the
first stage's answers with the `pre_annotation` format and give them to the
second stage as its `pre_annotation.predictions_file`. Each item then opens
with the first stage's answer already filled in, and the reviewer confirms or
corrects it.

### Step 1: Export stage 1's answers

```bash
python -m potato.export --config stage1/config.yaml --format pre_annotation \
    --option schemas=sentiment,topics,entities \
    --output stage2/data/
```

This writes `stage2/data/predictions.json`, one entry per item:

```json
{
  "item_001": {"sentiment": "positive", "topics": ["news"], "entities": [{"start": 0, "end": 4, "name": "ORG"}]},
  "item_003": {"sentiment": "negative", "topics": ["sports", "tech"]}
}
```

With several annotators per item, the default (`source=majority`) writes the
answer most of them gave and leaves ties out. Use `--option source=consensus`
to keep only answers that cleared the
[consensus](../data-export/consensus_aggregation.md) agreement threshold, or
`--option source=annotator:alice` to take one annotator's answers. The export
prints how many answers it left out and why, and repeats the count in
`stage2/data/README.txt`. Radio, likert, multiselect, slider, number,
single-box text and span answers are written; other scheme types are named in
a warning and left out. See
[Pre-annotation](../data-export/export_formats.md#pre-annotation-pre_annotation)
for every option.

### Step 2: Choose the items

If stage 1 also triaged the items, keep the accepted ones:

```bash
python -m potato.filter_by_annotation \
    --annotations stage1/annotation_output/ \
    --data stage1/data/items.json \
    --schema data_quality \
    --value accept \
    --output stage2/data/accepted_items.json
```

Config-based filtering (`filter_by_prior_annotation`, above) works here too.
An entry in `predictions.json` for an item that stage 2 does not load is
ignored.

### Step 3: Configure stage 2

Stage 2's schemes need the same names and labels as stage 1's.

```yaml
# stage2/config.yaml
annotation_task_name: "Review"
task_dir: .

data_files:
  - data/accepted_items.json

pre_annotation:
  enabled: true
  predictions_file: data/predictions.json   # relative to task_dir
  allow_modification: true

annotation_schemes:
  - annotation_type: radio
    name: sentiment
    description: Is the first stage's sentiment right?
    labels: [positive, negative, neutral]
  - annotation_type: multiselect
    name: topics
    description: Check the topics
    labels: [news, sports, tech]
  - annotation_type: span
    name: entities
    description: Check the entities
    labels: [ORG, PERSON, LOCATION]

output_annotation_dir: annotation_output
```

A seed fills the form only until the reviewer saves the item; after that the
reviewer's own answer is shown. Potato records each seed in the reviewer's
behavioral data for that item as `pre_annotation_seeds` (see
[Acceptance records](quality_control.md#acceptance-records)), so you can tell
which answers the reviewer left as stage 1 wrote them.

The same file also works as the `predictions_file` of a
[labeling engine](../labeling-engine/overview.md) `static` source, so
`potato label migrate-config` can move stage 2 onto the engine without
converting it.

## Output Format

The filtered output preserves all original fields from the input data:

**Input (`raw_items.json`):**
```json
[
  {"id": "item_001", "text": "Hello world", "category": "greeting"},
  {"id": "item_002", "text": "Bad data", "category": "noise"},
  {"id": "item_003", "text": "Good data", "category": "content"}
]
```

**Triage annotations:**
- item_001: accept
- item_002: reject
- item_003: accept

**Output (`accepted_items.json`):**
```json
[
  {"id": "item_001", "text": "Hello world", "category": "greeting"},
  {"id": "item_003", "text": "Good data", "category": "content"}
]
```

All original fields (`id`, `text`, `category`) are preserved, making the filtered output immediately usable as input to another Potato task.

## Python API

For programmatic use:

```python
from potato.filter_by_annotation import (
    filter_items_by_annotation,
    get_annotation_summary,
    load_annotations_from_dir,
)

# Filter items
filtered = filter_items_by_annotation(
    annotation_dir="annotation_output/",
    data_file="data/items.json",
    schema_name="triage",
    filter_value="accept",
    id_key="id"
)

# Get summary
summary = get_annotation_summary("annotation_output/", "triage")
print(summary)  # {'accept': 100, 'reject': 50, 'skip': 25}

# Load raw annotations
annotations = load_annotations_from_dir("annotation_output/")
# Returns: {'item_001': {'triage': {'name': 'accept', 'value': 'accept'}}, ...}
```

## Troubleshooting

### No items after filtering

Check the annotation summary to see what values exist:
```bash
python -m potato.filter_by_annotation \
    --annotations annotation_output/ \
    --schema YOUR_SCHEMA \
    --summary
```

### Items not matching

Ensure the schema name matches exactly (case-sensitive) and the annotation_dir points to the correct location.

### ID mismatch

Verify the `id_key` matches between your data file and annotations. Both should use the same field name (default: `id`).
