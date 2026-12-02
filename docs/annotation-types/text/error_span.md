# Error Span with Typed Severity

The Error Span schema implements the MQM (Multidimensional Quality Metrics) annotation workflow. Annotators mark error spans in text, assign each an error type from a configurable taxonomy and a severity level. The system computes an overall quality score based on severity penalties.

## When to Use Error Span

- **Translation quality evaluation**: MQM annotation for MT evaluation
- **Content quality assessment**: Systematic error categorization
- **Writing quality rubrics**: Structured error identification
- **Model output analysis**: Categorize and quantify AI generation errors

## Configuration

```yaml
annotation_schemes:
  - annotation_type: error_span
    name: translation_quality
    description: "Mark errors in the translation"
    error_types:
      - name: Accuracy
        subtypes: ["Addition", "Omission", "Mistranslation"]
      - name: Fluency
        subtypes: ["Grammar", "Spelling", "Punctuation", "Register"]
      - name: Terminology
      - name: Style
    severities:
      - name: Minor
        weight: -1
      - name: Major
        weight: -5
      - name: Critical
        weight: -10
    show_score: true
    max_score: 100
```

### Configuration Options

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `error_types` | list | none | Error taxonomy with optional subtypes. Without it the annotator gives a severity only |
| `severities` | list | Minor(-1), Major(-5), Critical(-10) | Severity levels with penalty weights |
| `show_score` | boolean | `true` | Display running quality score |
| `max_score` | integer | `100` | Starting quality score |
| `source_field` | string | `text_key` | Item field holding the text to mark errors in |

### Marking a field other than the main text

An MQM task usually holds the source and the translation in separate fields,
and the errors belong to the translation. Name that field:

```yaml
item_properties:
  id_key: id
  text_key: source          # shown for reference

annotation_schemes:
  - annotation_type: error_span
    name: translation_quality
    description: "Mark errors in the translation"
    source_field: translation
    error_types:
      - name: Accuracy
```

Without `source_field` the scheme marks up `text_key`, which for an MQM layout
is the source rather than the translation. When `source_field` is set, the main
text field stays on screen as the reference to compare against.

### Marking severity without a type

Leave out `error_types` and the popup asks for a severity alone. Each error is
stored with an empty `type` and `subtype`. Contrastive ESA uses this layout.

```yaml
annotation_schemes:
  - annotation_type: error_span
    name: esa
    description: "Mark each error and how bad it is"
    source_field: translation
```

### Error Types Format

```yaml
error_types:
  - name: Accuracy                    # Top-level type
    subtypes: ["Addition", "Omission"] # Optional subtypes
  - name: Terminology                 # Type without subtypes
```

### Severities Format

```yaml
severities:
  - name: Minor
    weight: -1      # Penalty subtracted from max_score
  - name: Major
    weight: -5
  - name: Critical
    weight: -10
```

## Data Format

```json
{
  "translation_quality": {
    "errors": [
      {
        "start": 15,
        "end": 28,
        "text": "wrong phrase",
        "type": "Accuracy",
        "subtype": "Mistranslation",
        "severity": "Major"
      },
      {
        "start": 45,
        "end": 52,
        "text": "grammer",
        "type": "Fluency",
        "subtype": "Spelling",
        "severity": "Minor"
      }
    ],
    "score": 94
  }
}
```

## Usage

1. Read the text displayed in the annotation area
2. Select a text span containing an error
3. A popup appears. Choose the error type (when the scheme has types) and the severity
4. Click "Save" to add the error annotation
5. The error span is highlighted (color by severity)
6. Quality score updates automatically
7. View all errors in the list below the text
8. To change an error, click its highlight or its **Edit** button. The popup
   opens with the error's type and severity. Change either, or select other
   text to move the error, then click "Save"
9. Delete errors by clicking the × button

## Loading errors from an earlier annotation

A re-annotation study has raters review an earlier MQM annotation and correct
it. Put the earlier errors in an item field and name that field in
`pre_annotation`:

```yaml
pre_annotation:
  enabled: true
  field: earlier
  allow_modification: true
```

```json
{"id": "s1", "source": "Le chat dort.", "translation": "The cat sleep on the mat.",
 "earlier": {"translation_quality": [
   {"start": 8, "end": 13, "type": "Fluency", "subtype": "Grammar", "severity": "Minor"},
   {"text": "on the mat", "type": "Accuracy::Addition", "severity": "Major"}
 ]}}
```

Each error needs a `severity` from the scheme and, when the scheme has
`error_types`, a type from them (`type` and `subtype`, or `"Type::Subtype"`).
Give its place as `start` and `end` character offsets into the field the
scheme marks, or give its `text`. Potato places a `text` at its first match.
The value can also be `{"errors": [...]}` in the stored format. Potato leaves out
an error that names an unknown type or severity or falls outside the text,
and logs how many it left out. Of two errors that overlap, it keeps the more
severe (or, at equal severity, the earlier) and logs the one it left out.

The earlier errors are shown with a dotted underline and labelled "earlier"
in the list. Loading them saves nothing. The rater's first change saves the
whole list, earlier errors included, as the rater's answer. Each earlier
error is stored with `"prior": true`, and one the rater changed also gets
`"revised": true`. An earlier error the rater deleted is absent from the
answer. Comparing the answer with the item's `earlier` field gives the
deletions.

The stored `start` and `end` count UTF-16 code units, as the page measures
text. They match character offsets unless the text holds characters outside
the Basic Multilingual Plane, such as emoji.

## Visual Indicators

- **Minor errors**: Yellow underline
- **Major errors**: Orange underline (thicker)
- **Critical errors**: Red underline (thickest)

## Example

```bash
python potato/flask_server.py start examples/classification/error-span/config.yaml -p 8000
```

## Related

- [Span Annotation](../schemas_and_templates.md) — Generic category-labeled span annotation
- [Extractive QA](extractive_qa.md) — Single answer span highlighting
- [Text Edit](text_edit.md) — Direct text editing with diff tracking
- [Choosing Annotation Types](../choosing_annotation_types.md)
