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
| `arms` | required | Two or more `{name, weight, surfaces}`. `surfaces` lists the assistance an arm gets: `suggestion`, `option_highlighting`, `option_sets`, `second_look`, `keywords`, `rationales`, `chat`, `critique`, `pre_annotation`. An arm with no list gets every surface the study has. `pre_annotation` also covers the inline judge prediction; `keywords` covers both the AI keyword assistant and admin keyword highlights |
| `unit` | `pair` | What is randomised: each annotator-item pair; each annotator (one arm throughout); or blocks of `block_size` items in each annotator's order, for a within-person crossover |
| `salt` | `""` | Mixed into the assignment hash |
| `block_size` | `20` | Items per block when `unit` is `block` |

An arm named `none` is the comparison group. It replaces `ai_support.holdout.fraction` (set one or the other): every surface that respects the hold-out respects it, and the [AI influence tab](assist_effect.md) compares it with the other arms together. Attention checks and gold items are always in `none`. Assistance routes refuse an item whose arm does not include them, with a 403, and the page leaves out what the arm does not get: pre-annotations, the inline judge, the hint buttons, the chat sidebar and keyword highlights.

The assignment is a salted hash, the same on every request and after a restart. It is recorded in `<task_dir>/.potato/assist_experiment.json`, and once anyone has answered, the server refuses to start if the salt, unit, block size or arms have changed: pairs already answered would move to other arms.

## The Assistance arms tab

For each radio, select, likert, slider or triage scheme, one row per arm:

- **Answers.**
- **Match the model**: how often the answer equals the study's [decision model](decision_assist.md)'s top answer. The model is asked about every item, assisted or not, so this works in every arm.
- **…when the model was right / …when it was wrong.** An item's reference is the majority answer of its `none`-arm annotators. Matching the model more where it is right is help; matching it more where it is wrong is over-reliance. Shown apart, the two cannot cancel out.
- **Match unassisted majority.**
- **Median time** per item.
- **Model match vs none**: the difference from the `none` arm, with a 95% bootstrap interval over items, once both arms have 10 answers.
- **Second look**: prompts, placebo prompts, changes, and flip precision, the share of changes that ended on the reference.

`GET /admin/api/assist_arms` returns the same data.

Without `decision_assist`, the tab still counts answers and times but has no model answer to compare with.

## Related

- [Decision Models on the Annotation Page](decision_assist.md)
- [Measuring AI Influence](assist_effect.md)
