# Assistance Arms

Which kind of AI assistance helps annotators, and which only makes them agree with the model? `assist_experiment` answers it inside one study: each annotator-item pair is put in one of several named arms, each with its own assistance, and an admin tab compares them.

```yaml
assist_experiment:
  unit: pair              # pair | annotator | block
  salt: study-1
  arms:
    - {name: none, weight: 1}
    - {name: second_look, weight: 1, surfaces: [second_look]}
    - {name: sets, weight: 1, surfaces: [option_sets]}
    - {name: shown, weight: 1}              # no list: every surface
```

| Key | Default | Description |
|---|---|---|
| `arms` | required | Two or more `{name, weight, surfaces}`. `surfaces` lists the assistance an arm gets, by the names its exposure records use: the hint assistants `suggestion`, `keywords` and `rationales`; `option_highlighting`, `chat`, `critique` and `pre_annotation`; the [decision-model](decision_assist.md) features `second_look`, `option_sets`, `rationale_check`, `where_to_look`, `code_fit`, `candidate_ranking` and `trace_locator`; and the [model-assisted tools](model_assisted_tools.md) `region_label`, `span_snapping`, `segment_proposals` and `segment_label_sets`. An arm with no list gets every surface the study has. `pre_annotation` also covers the inline judge prediction; `keywords` covers both the AI keyword assistant and admin keyword highlights |
| `unit` | `pair` | What is randomised: each annotator-item pair; each annotator (one arm throughout); or blocks of `block_size` items in each annotator's order, for a within-person crossover |
| `salt` | `""` | Mixed into the assignment hash |
| `block_size` | `20` | Items per block when `unit` is `block` |

An arm named `none` is the comparison group. It replaces `ai_support.holdout.fraction` (set one or the other): every surface that respects the hold-out respects it, and the [AI influence tab](assist_effect.md) compares it with the other arms together. Attention checks and gold items are always in `none`. So that they are not the only withheld items, a study with attention checks or gold items also puts 10% of other pairs in `none` wherever the arms would leave fewer than that in it: with no `none` arm, a `none` arm under 10%, or a `unit: annotator` or `block` drawn into another arm. Assistance routes refuse an item whose arm does not include them, with a 403 (the routes shown after the answer, second look, rationale check, code-definition check and region labels, answer as they do when they find nothing), and the page leaves out what the arm does not get: pre-annotations, the inline judge, the hint buttons, the chat sidebar and keyword highlights.

The assignment is a hash of the salt, a per-study secret, the annotator and the item, the same on every request and after a restart. The secret is made on first use in `<task_dir>/.potato/assist_secret` (readable only by the server's user), so an annotator cannot work out their arm, the exploration pairs or second look's placebo notes from their username. Keep it with the study when you move it. A secret file that is empty or truncated stops the server with an error naming it rather than being used. The assignment is recorded in `<task_dir>/.potato/assist_experiment.json`, and once anyone has answered, the server refuses to start if the salt, the secret, unit, block size or arms have changed: pairs already answered would move to other arms.

## The Assistance arms tab

For each radio, select, likert, slider or triage scheme, one row per arm:

- **Answers.**
- **Match the model**: how often the answer equals the study's [decision model](decision_assist.md)'s top answer. The model is asked about every item, assisted or not, so this works in every arm.
- **…when the model was right / …when it was wrong.** An item's reference is the majority answer of its `none`-arm annotators. When the top answers tie, the item has no reference and is left out of this row and the next. Matching the model more where it is right is help; matching it more where it is wrong is over-reliance. Shown apart, the two cannot cancel out.
- **Match unassisted majority.**
- **Median time** per item.
- **Model match vs none**: the difference from the `none` arm, with a 95% bootstrap interval over items, once both arms have 10 answers.
- **Second look**: prompts, placebo prompts, changes, and flip precision, the share of changes that ended on the reference.

`GET /admin/api/assist_arms` returns the same data.

Without `decision_assist`, the tab still counts answers and times but has no model answer to compare with.

## Adaptive help

Some annotators are helped by a kind of assistance and some only follow it. With `adaptive`, the study learns, per annotator, whether a surface makes their answers match the unassisted reference more often, and gives or withholds it accordingly:

```yaml
assist_experiment:
  salt: study-1
  arms:
    - {name: none, weight: 1}
    - {name: second_look, weight: 1, surfaces: [second_look]}
    - {name: plain, weight: 1, surfaces: []}
  adaptive:
    enabled: true
    surfaces: [second_look]
    explore: 0.3        # share of pairs that keep their random arm
    min_answers: 20     # per annotator, with the surface on and with it off
    margin: 0.05
```

Learning from its own choices would confound the study, so `explore` of each annotator's pairs (a salted hash, fixed per pair) keep the arm the experiment assigned, and only those pairs are used to learn. For each annotator and surface, the share of those answers that match the reference (the majority answer of the item's `none`-arm annotators) is estimated with the surface on and off. Once both sides have `min_answers`, the other pairs get the surface when the estimate with it is at least `margin` higher, and do not get it when it is `margin` lower; otherwise they keep their arm. Each pair's decision is made once and kept, so help does not appear or vanish while someone is on an item. Hold-out pairs are never given assistance. A decision is not revisited when the policy later changes, so a pair decided early keeps its choice. With `adaptive` on, the Assistance arms tab compares arms on the exploration pairs only, and says how many pairs it left out (`non_exploration_pairs_left_out`): the exploration pairs are still a randomized sample for every annotator, while the others were assigned by the policy for some annotators and by their arm for the rest.

It acts only once an annotator has `min_answers` exploration answers both with and without the surface: in the three-arm example above, about one pair in ten is an exploration pair with the surface on, so the defaults take roughly 200 items per annotator.

A surface can help an annotator on one label and mislead them on another. With `per_class`, exploration answers are also counted per label class (the item's reference label), and a pair is decided on the class the [decision model](decision_assist.md) predicts for the item, since its true class is not known before the answer:

```yaml
assist_experiment:
  adaptive:
    enabled: true
    surfaces: [second_look]
    per_class:
      enabled: true
      scheme: sentiment
      min_answers: 10
```

A class with fewer than `per_class.min_answers` exploration answers on either side falls back to the annotator's overall estimate, and so does an item whose prediction the model has not made yet (it is asked in the background, never waited for); such a pair is answered with the overall estimate but not decided for good until the prediction is in. Per class needs even more data than per annotator: the estimate for each class uses only that class's items.

Two limits follow from deciding on a prediction:

- **It applies only to surfaces shown after the answer** (`second_look`, `rationale_check`, `code_fit`, `region_label`). For an annotator whose policy differs by class, whether help appears before they answer would tell them the model's predicted class, so surfaces shown before the answer use the annotator's overall estimate. For the same reason the per-class decision is made only once the annotator has saved an answer to the item (until then the pair follows its arm), and a surface it turns off answers as it does when it finds nothing, not with a 403.
- **It is applied by predicted class but learned by reference class.** On items the model gets wrong, the item is treated as the class it is not, so the class estimate is applied to the wrong class exactly where the model errs, which is also where its help is most likely to mislead. `GET /admin/api/assist_adaptive` shows, per annotator and surface, the match rates on and off and the current policy.

## Related

- [Decision Models on the Annotation Page](decision_assist.md)
- [Measuring AI Influence](assist_effect.md)
