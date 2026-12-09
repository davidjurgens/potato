# Decision Models on the Annotation Page

A decision model answers "which label?" with a probability for every option, in one forward pass: Laya in-process, or OpenJev, laya-serve or hosted Jev behind `/v1/systemone` (see [Model Training](model_training.md#decision-models)). It writes no text, so it cannot give hints, but it is fast and, once calibrated to the study, its probabilities can be trusted as probabilities. `decision_assist` puts one on the annotation page, where four features use it:

- [The second look](#the-second-look): after the annotator answers, a short note asks them to look again when the model confidently disagrees.
- [Option sets](#option-sets): an outline around the options that hold the annotators' answer with a stated probability.
- [The reference monitor](#the-reference-monitor): an admin tab with each annotator's rate of confident disagreement with the model.
- [Local-first assistance](#local-first-assistance): a study-wide rule for where item text may go, and the model's confidence as a gate on the generative assistants.

[Assistance arms](assistance_arms.md) compares these features with each other and with no assistance, inside one study.

[Decision-model helpers](decision_helpers.md) covers more uses of the same model: a rationale check, paragraph marks in long documents, a code-definition check for QDA, candidate ranking, a first-error locator for agent traces, and promoting a study-adapted model.

On an Apple-silicon laptop, Laya answers a ~300-token item in about 80 ms on the GPU (MPS) and 270 ms on the CPU. OpenJev (`wev-8b`) answered in 284 ms (median) through an SSH tunnel to the server running it. These are single requests, measured 2026-12-09.

## Configuration

```yaml
decision_assist:
  enabled: true
  source:
    endpoint_type: systemone          # or laya
    base_url: http://localhost:3000
    model: openjev
    calibration: annotation_output/training/runs/<id>/artifacts/calibration.json
  min_calibration_labels: 100
  second_look: {enabled: true}
  option_sets: {enabled: true}
  reference_monitor: {enabled: true}
```

| Key | Default | Description |
|---|---|---|
| `source.endpoint_type` | required | `systemone` or `laya` |
| `source.base_url` | required for systemone | The server's root |
| `source.model` | `convaiinnovations/laya` for laya, `jev-latest` for systemone | `openjev`, `jev-latest`, `convaiinnovations/laya`, ... |
| `source.calibration` | none | A `decision-calibrate` run's `calibration.json`, relative to `task_dir` |
| `source.api_key_env` | none | Environment variable holding the key (hosted Jev). The key never goes in the config |
| `source.device` | `cpu` | Laya only: `cpu`, `mps` or `cuda` |
| `min_calibration_labels` | `100` | Labelled items a scheme's calibration must have been fitted on before a feature acts on its probabilities |
| `schemes` | all it can answer | Schemes the model is asked about |

The model answers radio, select, likert, slider (up to 21 steps), triage (accept or reject) and multiselect (one yes-or-no question per label).

### The calibration gate

A feature that acts on a probability ("only when the model is 90% sure") stays off for a scheme until the calibration file covers it with at least `min_calibration_labels` labelled items. Without one, nothing says the model is right 90% of the time when it says 0.9. To fit it, run a `decision-calibrate` training run on the scheme (see [Model Training](model_training.md#decision-calibrate)) and name its `calibration.json` as `source.calibration`. The run finds the model in `decision_assist.source` and asks it the question the page asks. A multiselect scheme is one question per label, and the gate needs a calibration for each. A new calibration is a new cache key, so answers from the old one are not reused.

`GET /admin/api/decision_assist` reports the model, the calibration and, per scheme, whether the gate is open and why not. `?live=1` also checks the calibrated model against the study's unassisted answers (hold-out pairs) and adds the expected calibration error and a reliability curve. That asks the model about up to 300 items a scheme.

The page asks the model about each item when it renders, so the check when the annotator presses Next is usually a lookup. The model's answer never reaches the browser before a feature shows something.

## The second look

The annotator answers and presses Next. The answer is saved, then checked: if the calibrated model gives some other label at least `model_threshold` and theirs less than `annotator_threshold`, a note takes the place of moving on: "Take a second look at this one before moving on", with **Keep my answer** and **Change**. Keep moves on. Change returns focus to the question, and the next Next moves on without asking again. The note does not say what the model thinks unless `reveal` asks it to.

```yaml
decision_assist:
  second_look:
    enabled: true
    schemes: [sentiment]
    model_threshold: 0.9
    annotator_threshold: 0.05
    reveal: none            # none | label | distribution
    placebo_rate: 0.03
    max_rate: 0.15
```

- **Placebo prompts.** A `placebo_rate` share of answers the model agrees with get the same note. Without them, on a two-option scheme the note would say "you are wrong", and nothing would measure how often people change an answer just because they were asked.
- **Rate cap.** At most `max_rate` of an annotator's answered items get a note.
- **Once per item.** The first Next that finds a saved answer and a model answer uses up the item's check, whether or not a note appears. Otherwise an annotator could save one answer after another and see which one brings up the note. When there is no note, the page is told only that; the reason (the model agrees, the rate cap, ...) stays in the server log.
- **Never on** attention checks, gold items, hold-out pairs, items blind for the labeling engine, or pairs whose [arm](assistance_arms.md) does not include `second_look`.
- **Keyboard.** The note takes focus with **Keep my answer** focused; Escape is Change.

Every check is recorded on the item's AI usage record (`exposure`): the first answer, the model's distribution, whether a note was shown (`prompted`), and for a note the disagreement, whether it was a placebo, the arm, the model and calibration, and Keep or Change. The saved answer is the final one. The first answer is kept, so every item still has an answer given without assistance.

`reveal: label` names the model's label in the note and `distribution` shows its top three. Run those as separate arms: they change what the annotator is told.

On a subjective scheme, where careful annotators disagree with each other, a confident model enforces one view. Leave the second look off there, or raise `model_threshold`.

## Option sets

For a radio or select scheme with at least `min_options` options, the page outlines a set of options that holds the annotator's answer with probability `coverage`. On items the model finds easy the set is one or two options, on hard ones it is more, and when it would be every option nothing is outlined. Options keep their order and none are dimmed. For a select, the note under it names the options instead.

```yaml
decision_assist:
  option_sets:
    enabled: true
    coverage: 0.9
    min_options: 4
    show: after_answer        # or before
    score: lac                # or aps
    min_coverage_labels: 100
```

The set comes from split conformal prediction: a threshold fitted on the study's unassisted answers (the hold-out pairs, which in an [arms](assistance_arms.md) study are the `none` arm) gives sets that hold the answer at least `coverage` of the time for items like those it was fitted on. The guarantee is about matching the study's annotators, not gold. Sets are off until `min_coverage_labels` such answers exist (the fit needs at least 9 for a coverage of 0.9). The threshold is refitted as answers come in, and each time the previous threshold is checked on the answers it was not fitted on: when the upper end of an anytime-valid interval on that coverage falls below the target, sets switch off. `GET /admin/api/decision_assist` shows each scheme's threshold, its coverage on the fitting answers, the mean set size and the monitor.

With `show: after_answer` (the default) the server sends the set only once the answer is saved. `show: before` outlines from the start, which is when earlier studies found sets helped experts most, and anchors more; run it as an arm.

Option sets differ from [option highlighting](option_highlighting.md), which dims all but a fixed number of options from a generative model's ranking: the set's size follows how hard the item is, and its coverage is measured.

## The reference monitor

An admin tab, **Reference monitor**, with one row per annotator: the share of their answers the calibrated model was confident were wrong (it gave their label under `implausible` and another label at least `confident`), an interval on that share, the share per label they used, their median seconds per item, and flags. Annotators see nothing. A scheme waits for the [calibration gate](#the-calibration-gate); until it opens, the tab says why.

```yaml
decision_assist:
  reference_monitor:
    enabled: true
    confident: 0.9
    implausible: 0.05
    alpha: 0.05
    min_labels: 30
    every: 25
```

The interval is the anytime-valid confidence sequence the labeling engine's drift audit uses, so it can be looked at after every answer without false alarms piling up. An annotator with at least `min_labels` counted answers is flagged:

- **above the team**, when the lower end of their interval is above the team's median rate. The median is taken over annotators with at least `min_labels` counted answers, and this flag needs at least three of them;
- **rising**, when the lower end on their later answers is above the upper end on their earlier ones.

The items behind a flag are listed. A flag means "look at these items", never pass or fail, and nothing happens automatically: the model can be the one that is wrong.

Only answers given before any assistance count: hold-out pairs, the first answers the second look keeps, and answers on items where the page showed nothing first. The last needs a study with no hint assistants, chat assistant or keyword highlights, and an item with no pre-annotation (the page records one when it shows it). Quality-control items are left out. The report is recomputed after every `every` new answers.

The monitor needs no overlap and no gold, so it covers items one person labelled. In a test with simulated annotators (`careless_after` in the simulator: accurate, then random from the 31st item), it flagged the careless one within 90 items on each of the five random seeds tried.

## Local-first assistance

`assist_policy` says once where item text may go, for every AI feature that shows something on the page:

```yaml
assist_policy:
  data_locality: local_only      # local_only | redact_remote | any
  remote_fields: [text]          # with redact_remote: item fields a remote call may carry
  escalation:
    - {tier: decision}
    - {tier: local_llm, when: "decision.max_p < 0.8"}
```

**Locality** follows the rule the labeling engine uses for redaction, which is stricter than the [cost ledger](ai_costs.md)'s: vllm, ollama and laya are local wherever they run. A systemone server is local only on this machine (`localhost`, `127.0.0.1` or `::1`) and when its `model` is not a hosted Jev name (`jev-...`); one you run on another host is remote, since Potato cannot tell who runs it. Any other endpoint on this machine is local when no price is on record for its model. Hosted APIs (OpenAI, Anthropic, Gemini, OpenRouter, Hugging Face, hosted Jev) are remote.

- `local_only`: the server refuses to start when `ai_support` (including its visual endpoint), `chat_support`, `decision_assist.source`, a solo-mode labeling model or the judge-alignment model is remote, and names it. It checks only those. The labeling engine's model sources, arena, judge calibration, the quality judges, the live agent and the agent proxy have their own endpoint settings and are not checked, so a study whose data may not leave the site has to set those to local models too.
  Laya also checks huggingface.co for model updates when the server starts. Those requests carry no item text, but an air-gapped site needs `HF_HUB_OFFLINE=1`.
- `redact_remote`: remote calls from the page's assistants (hints, rationales, keywords, highlights, chat) and to a remote `decision_assist.source` (hosted Jev) have emails, URLs, phone numbers and similar masked by the labeling engine's patterns first. A decision model's calibration was fitted on unmasked text, so masked items can score differently. Names are not masked. The patterns err toward masking but are not a compliance tool. With `remote_fields`, the item's text field must be listed, since the assistants send it.
- `any` (default): no restriction.

**The decision gate.** With an escalation step `{tier: local_llm or remote_llm, when: "decision.max_p < X"}`, the hint, rationale and keyword assistants are not offered on an item the calibrated decision model is at least X sure of. It needs `decision_assist` with a calibration that passed the gate for the scheme; otherwise the assistants are always offered.

Missing hint buttons tell the annotator the model is sure of the item, so the gate is itself assistance given before the answer. Each item it applies to gets an exposure record (`withheld: decision_gate`), and in an [arms](assistance_arms.md) study it applies only in arms that get hints.

**Provenance.** Each hint and rationale says where it came from: "From a model on this study's own server" or "From a remote model".

A local model that is down means no assistance; it never falls back to a remote one.

## Example

`examples/ai-assisted/decision-assist/` runs all of this on Laya in-process, with a calibration fitted on the example's own gold labels, three [assistance arms](assistance_arms.md) and `data_locality: local_only`:

```bash
pip install 'potato-annotation[decision]'
python potato/flask_server.py start examples/ai-assisted/decision-assist/config.yaml -p 8000
```

## Related

- [Assistance Arms](assistance_arms.md)
- [Decision-Model Helpers](decision_helpers.md)
- [Measuring AI Influence](assist_effect.md)
- [Option Highlighting](option_highlighting.md)
- [Model Training](model_training.md) (`decision-calibrate`)
- [AI Costs and Spend Caps](ai_costs.md)
