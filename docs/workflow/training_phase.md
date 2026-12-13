# Training Phase Documentation

The training phase is an optional step before the main task, in which annotators answer practice questions and get feedback on their answers. It is where a misunderstanding of the guidelines surfaces cheaply, before it is spread across a corpus.

## Overview

The training phase gives you:
- **Practice Questions**: Users answer questions with known correct answers
- **Immediate Feedback**: Users receive feedback on their answers with explanations
- **Retry Functionality**: Users can retry incorrect answers until they get them right. Only first attempts count toward passing
- **Progress Tracking**: Administrators can monitor training completion and performance
- **Quality Assurance**: Only users who pass training can proceed to annotation

## Configuration

### Basic Training Configuration

To enable the training phase, add a `training` section to your YAML configuration:

```yaml
training:
  enabled: true
  data_file: "training_data.json"
  annotation_schemes: ["sentiment", "topic"]
  passing_criteria:
    min_correct: 3
    require_all_correct: false
  allow_retry: true
  failure_action: "repeat_training"  # or "move_to_done"
```

### Configuration Options

| Option | Type | Required | Default | Description |
|--------|------|----------|---------|-------------|
| `enabled` | boolean | Yes | false | Whether to enable the training phase |
| `data_file` | string | Yes* | - | Path to training data file (required if enabled) |
| `annotation_schemes` | list | No | All schemes | Which annotation schemes to use in training |
| `passing_criteria.min_correct` | integer | No | number of questions | Minimum questions answered correctly on the first try. Checked once the last question is answered, or earlier as soon as it is reached unless `require_all_correct` is set |
| `passing_criteria.require_all_correct` | boolean | No | false | Whether every question must be answered correctly on the first try. Every question is asked before this is decided |
| `passing_criteria.count_retries` | boolean | No | false | Count a question answered correctly on a retry toward `min_correct` and `require_all_correct`. This was the behaviour before 2.16.0 |
| `passing_criteria.max_mistakes` | integer | No | -1 | Training ends when the annotator's total mistakes reach this number, so `5` fails on the fifth (-1 or 0 = unlimited). Counted across retakes |
| `passing_criteria.max_mistakes_per_question` | integer | No | -1 | Training ends when the mistakes on one question reach this number, so `1` fails on the first wrong answer (-1 or 0 = unlimited) |
| `passing_criteria.max_attempts` | integer | No | unlimited | How many times the training may be taken with `failure_action: repeat_training`. After the last attempt a failing annotator's task ends |
| `allow_retry` | boolean | No | true | Whether to allow retrying incorrect answers. `feedback.allow_retry` is read when this is not set. Without retries a wrong answer moves on to the next question, and the passing criteria decide the result |
| `feedback.show_explanations` | boolean | No | true | Whether an incorrect answer's feedback includes the question's explanation |
| `failure_action` | string | No | "move_to_done" | Action when user fails: "move_to_done" ends the task; "repeat_training" starts the training again from the first question. Exceeding `max_mistakes` or `max_mistakes_per_question` ends the task either way. |

Unknown keys under `passing_criteria` and `feedback` are reported in the log at
startup.

### Which answers count toward passing

Only a question answered correctly on the first try counts toward
`min_correct` and `require_all_correct`. With `allow_retry` on, an annotator who
answers wrong sees the explanation and tries again. A correct retry does not
count toward passing; the page says so, and its "Correct" count leaves it out.

`min_correct` defaults to the number of questions, so with the default settings
one first-try mistake fails training. Set `min_correct` lower to allow some. At
startup the log states the rule in force, for example "Training: passing needs
all 3 question(s) answered correctly on the first try". A `min_correct` larger
than the number of training questions stops the server from starting, since no
annotator could pass.

Before 2.16.0 a correct retry counted. With the default settings (retries
allowed, no mistake limit) every annotator eventually answered every question
correctly, so nobody failed training: someone could pass by trying each option
in turn. To keep that behaviour, for training meant to teach rather than to
screen, set:

```yaml
training:
  passing_criteria:
    count_retries: true
```

When `min_correct` can no longer be reached and the result would end the task
(`failure_action: move_to_done`, or `repeat_training` with no attempts left
under `max_attempts`), the training ends at that answer instead of offering a
retry that cannot count or asking the remaining questions. A round that will be repeated is played to the end,
so a retaking annotator sees every question and its explanation first.

Category qualification (see [Category Assignment](../advanced/category_assignment.md))
has always scored first attempts only.

On a crowd platform, an annotator who fails training reaches the end page with
the platform's screen-out code (`screened_out_code`, or `failed_code` when that
is not set), never the success code.

### Training Strategies

Potato supports multiple training strategies that can be combined:

1. **Minimum Correct**: User must answer at least N questions correctly on the first try
   ```yaml
   passing_criteria:
     min_correct: 3
   ```

2. **Require All Correct**: User must answer every question correctly on the first try
   ```yaml
   passing_criteria:
     require_all_correct: true
   ```

3. **Maximum Mistakes**: User is kicked out after N total mistakes
   ```yaml
   passing_criteria:
     max_mistakes: 5  # Fail after 5 wrong answers total
   ```

4. **Maximum Mistakes Per Question**: User is kicked out after N mistakes on any single question
   ```yaml
   passing_criteria:
     max_mistakes_per_question: 2  # Fail after 2 wrong answers on same question
   ```

5. **Allow Retry**: Let users retry incorrect answers. A correct retry does not count toward passing unless `count_retries: true` is set
   ```yaml
   allow_retry: true
   ```

These can be combined for complex qualification requirements. For example:
```yaml
passing_criteria:
  min_correct: 3           # Need 3 correct
  max_mistakes: 5          # But no more than 5 total mistakes
  max_mistakes_per_question: 2  # And no more than 2 per question
```

### Phase Integration

Add the training phase to your workflow by including it in the phases order:

```yaml
phases:
  order: ["consent", "instructions", "training", "annotation"]
  consent:
    type: "consent"
    file: "consent.json"
  instructions:
    type: "instructions"
    file: "instructions.json"
  training:
    type: "training"
    file: "training.json"
```

## Training Data Format

Training data is stored in a JSON file with the following structure:

```json
{
  "training_instances": [
    {
      "id": "train_1",
      "text": "This is a positive sentiment text.",
      "correct_answers": {
        "sentiment": "positive",
        "topic": "emotion"
      },
      "explanation": "This text expresses positive emotions and opinions."
    },
    {
      "id": "train_2",
      "text": "This is a negative sentiment text.",
      "correct_answers": {
        "sentiment": "negative",
        "topic": "emotion"
      },
      "explanation": "This text expresses negative emotions and opinions."
    }
  ]
}
```

### Training Instance Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Unique identifier for the training instance |
| `text` | string | Yes | The text to be annotated |
| `correct_answers` | object | Yes | Map of schema names to correct values |
| `explanation` | string | No | Explanation shown when user answers incorrectly |

### Correct Answers Format

The `correct_answers` field should match your annotation schemes:

```json
{
  "sentiment": "positive",           // Radio button selection
  "topic": ["emotion", "personal"],  // Multi-select options
  "rating": 4,                      // Numeric rating
  "text_field": "example response"  // Text input
}
```

A question whose answer is that there is nothing to mark takes
`{"nothing_here": true}`:

```json
{
  "people": {"nothing_here": true}
}
```

The trainee gets it right by ticking **Nothing to mark here** under the
scheme and drawing nothing; a drawn shape beside the tick makes it wrong.
Only a scheme that shows the checkbox can take this answer: a required
marking scheme without `nothing_option: false` (see
[Nothing to mark](../annotation-types/schemas_and_templates.md#nothing-to-mark)).
A training file that gives it to any other scheme stops the server at
startup with an error naming the question.

A `span` question's answer is the list of spans to mark. Give each one a
`label` and either `start` and `end` (character offsets into the question's
text, end exclusive) or `text`, the words it covers:

```json
{
  "people": [
    {"label": "PER", "text": "Ada Lovelace"},
    {"label": "PER", "start": 17, "end": 32},
    {"label": "PER", "text": "Ada", "occurrence": 2}
  ]
}
```

`text` finds the first place those words occur; `occurrence` picks a later
one, counting from 1. A span on another item field than the main text names
it with `field` and needs `start` and `end`.

The trainee is right when every answer span is matched by one of their
spans with the same label that overlaps it by at least half (the overlap
divided by the two spans' combined extent), and they marked nothing else.
A missed span, a wrong label or an extra span makes the answer wrong. An
empty list asks for no spans. Spans that do not fit the text, labels the
scheme does not have, and words that do not occur stop the server at
startup with an error naming the question.

Link, coreference and event schemes are not graded in training. Their
questions can only be answered `{"nothing_here": true}`.

## User Experience

### Training Interface

Users see a dedicated training interface with:
- Clear indication they're in the training phase
- The training question text
- Annotation forms matching the main task
- Submit button to answer the question

### Feedback System

After submitting an answer, users receive:

**Correct Answers:**
- Green feedback message: "Correct! Moving to next question." After a retry the message says the answer does not count toward passing
- Automatic progression to the next question
- No retry option needed

**Incorrect Answers:**
- Red feedback message with explanation
- Option to retry the question (if enabled)
- Clear explanation of why their answer was wrong

### Progress Tracking

Users can see their progress through:
- Current question number
- Total questions remaining
- Training completion status

## Admin Monitoring

### Dashboard Statistics

The admin dashboard shows training statistics for each user:

- **Training Completed**: Whether the user has passed training
- **Correct Answers**: Number of correct answers given
- **Total Attempts**: Total number of attempts across all questions
- **Pass Rate**: Percentage of correct answers
- **Current Question**: Which question the user is currently on
- **Total Questions**: Total number of training questions

### API Endpoints

Training statistics are available through the admin API:

```bash
# Get all annotators with training stats
GET /admin/api/annotators

# Get specific user state including training
GET /admin/user_state/{user_id}
```

### Example API Response

```json
{
  "annotators": [
    {
      "user_id": "user123",
      "phase": "TRAINING",
      "training_completed": false,
      "training_correct_answers": 2,
      "training_total_attempts": 3,
      "training_pass_rate": 66.67,
      "training_current_question": 2,
      "training_total_questions": 5
    }
  ]
}
```

## Best Practices

### Designing Training Questions

1. **Start Simple**: Begin with straightforward examples
2. **Cover All Cases**: Include examples for each possible answer
3. **Clear Explanations**: Provide helpful explanations for incorrect answers
4. **Realistic Examples**: Use examples similar to the actual annotation task
5. **Appropriate Difficulty**: Set reasonable passing criteria

### Configuration Recommendations

1. **Enable Retries**: Allow users to learn from mistakes
2. **Set Reasonable Criteria**: Don't require 100% accuracy unless necessary
3. **Use Explanations**: Help users understand why answers are correct/incorrect
4. **Monitor Performance**: Use admin dashboard to track training effectiveness

### Training Data Guidelines

1. **Consistent Format**: Ensure training data matches your annotation schemes
2. **Clear Examples**: Use unambiguous examples with obvious correct answers
3. **Cover every label**: include at least one training example for each annotation value
4. **Helpful Explanations**: Provide explanations that help users understand the task

## Troubleshooting

### Common Issues

**Training not appearing:**
- Check that `training.enabled` is set to `true`
- Verify the training phase is in the phases order
- Ensure the training data file exists and is valid

**Training data not loading:**
- Check the `data_file` path is correct
- Verify the JSON format is valid
- Ensure annotation schemes match between config and training data

**Users stuck in training:**
- Check passing criteria are reasonable
- Verify training data has correct answers
- Monitor admin dashboard for training progress

**Feedback not showing:**
- Check `allow_retry` setting
- Verify explanations are provided in training data
- Ensure training template is properly configured

### Debugging

Use the admin dashboard to:
- Monitor user training progress
- Check training statistics
- Verify training data loading
- Track user phase progression

## Example Configurations

### Basic Sentiment Training

```yaml
training:
  enabled: true
  data_file: "sentiment_training.json"
  annotation_schemes: ["sentiment"]
  passing_criteria:
    min_correct: 2
    require_all_correct: false
  allow_retry: true
  failure_action: "repeat_training"
```

### Advanced Multi-Scheme Training

```yaml
training:
  enabled: true
  data_file: "advanced_training.json"
  annotation_schemes: ["sentiment", "topic", "confidence"]
  passing_criteria:
    min_correct: 5
    require_all_correct: false
  allow_retry: true
  failure_action: "repeat_training"
```

### Strict Training (No Retries)

```yaml
training:
  enabled: true
  data_file: "strict_training.json"
  annotation_schemes: ["sentiment"]
  passing_criteria:
    min_correct: 3
    require_all_correct: true
  allow_retry: false
  failure_action: "move_to_done"
```

## Integration with Existing Workflows

The training phase fits into an existing annotation workflow as follows:

1. **Phase Progression**: Users automatically advance through phases
2. **State Persistence**: Training progress is saved and restored
3. **Admin Monitoring**: Training stats appear in existing admin interfaces
4. **Template System**: Uses existing template and styling systems
5. **Authentication**: Works with existing authentication systems

## Performance Considerations

- Training data is loaded once at server startup
- Training state is stored in memory (same as other user state)
- No additional database requirements
- Minimal performance impact on existing functionality

## Security

- Training data is validated against annotation schemes
- User training state is isolated per user
- Admin access controls apply to training statistics
- No sensitive data exposure through training interface