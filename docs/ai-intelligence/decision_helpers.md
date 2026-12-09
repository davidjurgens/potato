# Decision-Model Helpers for Specific Tasks

The study's [decision model](decision_assist.md) can help with more than choosing a label. Each helper below is configured under `decision_assist` and uses the same model, cache, calibration gate and exposure record:

| Helper | Key | Who sees it | Needs a fit |
|---|---|---|---|
| [Rationale check](#rationale-check) | `rationale_check` | Annotators writing a "why?" text | the label scheme's calibration |
| [Where to look](#where-to-look) | `where_to_look` | Annotators of long items | no (it ranks) |
| [Code-definition check](#code-definition-check) | `code_fit_check` | QDA coders | yes, from the study's coding |
| [Candidate ranking](#candidate-ranking) | `candidate_ranking` | Coreference, entity linking, ontology terms | no (it ranks) |
| [First-error locator](#first-error-locator) | `trace_locator` | Agent-trace annotators | yes, from the study's marked first errors |
| [Model promotion](#promoting-a-study-adapted-model) | `adapt` | Admins | compares on held-out answers |
| [Disagreement explainer](#disagreement-explainer) | `disagreement_explainer` | Adjudicators | the scheme's calibration, for its tags |

A seventh, the [calibrated prior for psychometrics](../advanced/psychometrics.md#a-calibrated-prior), sets how many people label each item.

Every helper that shows something follows the same rules as the second look:

- Nothing is shown on quality-control items, hold-out pairs, items blind for the labeling engine, or pairs whose [assistance arm](assistance_arms.md) does not list the helper's surface (`rationale_check`, `where_to_look`, `code_fit`, `candidate_ranking`, `trace_locator`).
- Each thing shown gets an exposure record on the item's AI usage list: what it showed, before or after the annotator's answer, the arm and the model.
- The helpers that send what annotators write to the model (the rationale check and the code-definition check) refuse to start unless the decision model runs on this server.

## Rationale check

A study that pairs a "why?" text box with a choice can ask the model to read the annotator's explanation. Once the explanation is saved (the page saves a text box shortly after typing stops), and again once a changed label is saved, the model answers the label scheme's question with the explanation as its only input. A note appears under the box only when the explanation contradicts the saved label: "Your explanation reads closer to negative." Otherwise nothing is shown, and the page is told nothing.

```yaml
decision_assist:
  rationale_check:
    enabled: true
    pairs:
      - {text: why, label: sentiment}
    model_threshold: 0.8    # how sure the model must be of another label
    label_threshold: 0.1    # the most it may give the chosen label
    min_chars: 20
```

The label scheme must be radio, select or likert, and the text scheme a text box. The check uses the label scheme's calibration, which was fitted on items rather than explanations; that is why the default threshold is high. It also catches misclicks: a label one row away from what the explanation says gets the note when the label changes.

It checks only against the annotator's saved answer, not a label the page sends before it is saved, so the box cannot be used to ask the model about labels before answering. The first check for each saved label gets a record, whatever it finds; when a note is shown, the record adds the label the explanation reads closer to, both probabilities and the explanation's length. The explanation itself is saved as the annotation, not copied into the record. The [reference monitor](decision_assist.md#the-reference-monitor) counts the saved label at the first check as the unassisted answer.

The model reads only the explanation saved in the text box, never text the page sends alongside it. An explanation that is mostly copied from the item (runs of six or more of the item's words making up three quarters of it, or half the item reproduced) is not sent, since the model would then be labelling the item. Each item and saved label gets at most 12 checks, counted on the record. A paraphrase of the item still gets through, within that limit. Unlike the [second look](decision_assist.md#the-second-look), which names no label by default and adds placebo prompts, the rationale check names a label, so in an [assistance-arms](assistance_arms.md) study give it its own arm.

## Where to look

For long items, the model reads each paragraph on its own and answers the scheme's question about it. The paragraphs whose answers are most decisive are where the evidence probably is, and the page marks the top few with bars in a strip beside the text. A line above the text says how many are marked, that unmarked text may hold evidence too, and how much of the document the annotator has scrolled through.

```yaml
decision_assist:
  where_to_look:
    enabled: true
    schemes: [sentiment]
    top: 3
    min_paragraphs: 4
```

Paragraphs are split on blank lines; items with fewer than `min_paragraphs` get no strip. The marks are drawn outside the text, so span offsets and selections are unaffected.

It marks places, not answers. Because it ranks and sets no threshold, it needs no calibration. A paragraph that points clearly at any answer, including a neutral one, counts as decisive. For schemes the model cannot answer as one question (multiselect), it asks a yes-or-no "does this passage hold evidence?" instead. In one test with Laya, that question ranked a first-person aside about kitchen counter space above the paragraphs about the product failing, so prefer a single-question scheme.

The risk is that annotators stop reading unmarked text. The record keeps the marked paragraphs and, once the annotator saves, the share of the document they scrolled through; compare an arm without `where_to_look` to see whether accuracy on evidence in unmarked paragraphs drops.

## Code-definition check

After a coder applies a codebook code to an excerpt, the model answers one question: does this excerpt fit the code's current definition (its short definition, or its definition)? When the calibrated probability is below `threshold`, a note says "This excerpt may not match the current definition of "cost concerns"", with **Keep**, **Recode** (back to the code list; nothing is removed) and **Revise the definition** (opens the code's definition in the codebook drawer). **Not this session** turns the notes off until the tab closes.

```yaml
decision_assist:
  code_fit_check:
    enabled: true
    threshold: 0.1
    min_definition_chars: 40
    max_rate: 0.1
```

It needs a span scheme with `codebook: true`, and a definition of at least `min_definition_chars` for a code to be checked. Only a coding the coder has saved is checked, each once and at most 20 per item. Spans already on the page when an item opens are not checked.

**Fitting it.** No training run fits this question, so the study fits it from its own coding. Once coders have coded some excerpts, an admin calls `POST /admin/api/code_fit`. The model scores every coded excerpt against every code with a definition: the excerpt's own code is a "yes", the other codes a "no", and a temperature is fitted on those answers. The check stays off until the fit used `decision_assist.min_calibration_labels` coded excerpts. Codes that overlap make some of the "no" answers wrong, which pulls the fitted probabilities toward the middle; a low `threshold` keeps notes rare for that reason.

`GET /admin/api/code_fit` returns the fit's size and its NLL before and after, and lists coded excerpts that fit none of the definitions well: candidates for a new code or a broader definition.

At most `max_rate` of a coder's checks show a note. The record keeps the code, the excerpt's offsets, the calibrated probability, whether a note was shown and the coder's choice.

## Candidate ranking

Three tasks ask the annotator to pick one of many candidates. The model scores the candidates in one pass, with the item text and the marked mention as its input, and the page uses the order:

- **Entity linking**: search results are listed in the model's order instead of the search's.
- **Ontology picker**: matching terms are listed in the model's order once it answers. A term the annotator has moved to with the arrow keys stays highlighted.
- **Coreference**: when the annotator selects a mention to start a chain, numbered chips (1, 2, 3) mark the three earlier mentions the model finds most likely to be its antecedent. Every mention stays clickable.

```yaml
decision_assist:
  candidate_ranking:
    enabled: true
    kinds: [coreference, entity, ontology]
    chips: 3
    max_candidates: 52
```

The server checks the lists the page sends against what it knows. A coreference mention and its candidates must be the annotator's saved spans, the candidates earlier in the text, and their text is taken from the item. An entity-linking mention must be a saved span. Ontology terms must be terms of the scheme's ontology file. A list in which two candidates name different labels of a scheme, exactly or inside their text ("a negative review"), is refused. Candidate ids over 200 characters and texts over 500 are refused, and each annotator gets one ranking every half second and at most 100 per item; each ranking is two model calls. Entity-linking candidates come from a knowledge base the server does not keep (Wikidata, for instance), and ontology terms from an OLS server are not kept either, so their texts are taken as the page sends them: a determined annotator could still use the entity-linking search to ask the model about other text, and an arms study should treat `candidate_ranking` as exposure on every item where it ran.

A model reading a list can favour the first or last options, so every ranking is asked twice, once in the order given and once reversed, and the two are averaged. Candidates past `max_candidates` (or the model's own limit) keep their search order after the ranked ones. It ranks and never thresholds, so it needs no calibration. The record keeps the kind of picker, the top candidates' ids and how many candidates there were.

## First-error locator

Finding the first wrong step of a long agent trace means reading it. Once the annotator's verdict says the run failed, the page outlines the run of steps where the first error probably is, and a panel above the process-reward scheme offers bisection: "Is step 14 already wrong?" Each **Yes** or **No** narrows the range, and the server picks the next step to ask about. **Show step N** scrolls to it. The annotator still marks the first error in the process-reward scheme; the locator marks nothing.

```yaml
decision_assist:
  trace_locator:
    enabled: true
    schemes: [step_rewards]                         # process_reward schemes
    verdict: {scheme: outcome, failed: [failure]}   # shown only after this answer
    region_mass: 0.8
```

For each step, the model answers whether the step is wrong, given the task and the steps before it. With p_i for step i, the first error is at step i with probability p_i × (1 − p_1) × … × (1 − p_{i−1}). The outlined region is the shortest run of steps holding `region_mass` of that probability, so its width follows the model's uncertainty. It never offers a single step as the answer: automatic first-error attribution is weak (on the hand-crafted systems of the Who&When benchmark, the best method found the decisive step 8.77% of the time).

**Fitting it.** An admin calls `POST /admin/api/trace_locator` once annotators have marked first errors. For each marked trace, the steps before the first error count as "not wrong" and the first error as "wrong", and a temperature is fitted. The locator stays off until the fit used `decision_assist.min_calibration_labels` traces. Uncalibrated Laya gave a correct and an incorrect arithmetic step the same probability of being wrong, so expect a wide region until the fit has the study's own labels to work from.

The probabilities stay on the server: the page gets the region and the next step to ask about. The record keeps the region, the number of steps and the bisection answers.

## Promoting a study-adapted model

`laya-finetune` [training runs](model_training.md#decision-models) fit Laya on the study's labels. `adapt` decides whether a finished run's model should replace the one the page uses:

```yaml
decision_assist:
  source: {endpoint_type: laya, model: convaiinnovations/laya}
  adapt:
    enabled: true
    scheme: sentiment
    promote: manual          # or auto: after every successful laya-finetune run
    min_eval_labels: 40
```

Both models answer the study's unassisted answers (the hold-out pairs) on items no recorded training run used for fitting or model selection (its train and val splits). If the run ledger cannot be read, there is no comparison. Those answers are split in two by a hash of the item id: each model's temperature is fitted on one half, and its negative log-likelihood, calibration error and accuracy are measured on the other. The run is promoted only when its NLL on that half is lower. Answers given after assistance never enter the comparison, so a model cannot win by matching answers it helped produce.

`GET /admin/api/decision_assist/promotion` runs the comparison (it asks both models about up to 600 items) and reports the numbers. `POST` promotes the run when it is better; `{"force": true}` promotes it whatever the numbers. With `promote: auto`, the comparison runs after every successful `laya-finetune` run of the scheme.

Promotion writes `<task_dir>/.potato/decision_model.json`, which points the study's decision model at the run's checkpoint and at a calibration. Once the halves have chosen the model, its temperature is fitted again on both halves, and the calibration counts every answer in the comparison. When that count is below `min_calibration_labels`, the result says `gate_closed: true` and the server logs it: the features that act on a probability stay off until there are more answers. A run that loses is remembered and not compared again. Exposure records name the model, so analyses can be split by model; changing models in the middle of an [assistance-arms](assistance_arms.md) study confounds the arms unless they are analysed within one model.

## Disagreement explainer

On an item its annotators disagree about, the adjudication page shows what the decision model makes of it, for each scheme they split on:

- the model's probability for each label;
- the sentences whose removal moves that distribution most, each with the label it pulls toward (the model answers once per sentence left out, in one batch);
- a tag. **Likely guideline gap**: the calibrated model is confident and people split, so the guidelines may leave the case open. **Genuinely ambiguous**: the model is unsure as well, so the disagreement may be worth keeping as a soft label rather than forcing one answer.

```yaml
decision_assist:
  disagreement_explainer:
    enabled: true
    confident: 0.8     # model top probability for "likely guideline gap"
    unsure: 0.6        # below this, "genuinely ambiguous"
    top: 3             # sentences shown
    max_sentences: 40
```

Only adjudicators see it, and only after the labels exist, so no annotator's answer is anchored by it. The tags need a calibration that passes the [calibration gate](decision_assist.md#the-calibration-gate); without one the distribution and sentences are shown with a note and no tag. When the study shows item text only as an image, the sentences are left out. It covers schemes the model answers as one question (radio, select, likert, slider, triage). `GET /adjudicate/api/explain/<instance_id>?scheme=` returns the same data.

## Related

- [Decision Models on the Annotation Page](decision_assist.md)
- [Assistance Arms](assistance_arms.md)
- [Psychometrics](../advanced/psychometrics.md)
- [Codebook](../advanced/codebook.md)
- [Model Training](model_training.md)
- [More Model-Assisted Tools](model_assisted_tools.md)
- [Adjudication](../administration/adjudication.md)
