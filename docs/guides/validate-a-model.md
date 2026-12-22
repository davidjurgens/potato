# Validating a Model

This guide follows one loop: a model labels items, people label the same
items, and Potato reports how often the model agrees with them, next to how
often the people agree with each other. That second number is the ceiling: a
model is not expected to agree with people more than they agree among
themselves.

The same loop works for classification, numbers, boxes and masks, audio and
video segments, 3D cuboids, agent traces, text spans and music tiers.

## 1. Get the model's answers into the study

Pick the route that matches where the model runs.

| The model | How its answers arrive | Run key in the report |
|---|---|---|
| Already ran somewhere; you have its output | A `predictions` field on each item ([pre-annotation](../ai-intelligence/ai_support.md)) | `field:predictions` |
| Trained in Potato | The run's own held-out predictions ([model training](../ai-intelligence/model_training.md)) | `training:<run id>` |
| Trained in Potato, labelling new items | A `trained` source with `options.run_id` in the [labeling engine](../labeling-engine/configuration.md#kind-specific-options) | `engine:<source version>` |
| Served by you, Roboflow, Label Studio ML, CVAT Nuclio, Hugging Face or OpenAI | An [`endpoint` source](../labeling-engine/endpoint-protocol.md) | `engine:<source version>` |
| Trained in Potato and deployed | [`potato serve-model`](../ai-intelligence/serve_model.md), which keeps a sample of requests as items | `field:predictions`, with a `served` section |

For a `training:` run, the items the model was trained on are left out of
the report. For an `engine:` run, the items the engine sent to people
instead of answering are not scored; the report's coverage counts them. The
page's run list shows each key.

## 2. Have people label the same items

Two settings decide what the numbers can say:

- **Overlap.** The ceiling needs two or more people on an item. Set
  `num_annotators_per_item: 2` (or more) on at least part of the study.
- **Which items.** A model is often reviewed least confident first, which is
  the quickest way to find its errors and the wrong way to measure it. The
  `model_review` strategy mixes a random sample into that queue, the
  [audit](../ai-intelligence/model_review.md#the-audit-accuracy-without-the-worst-first-bias),
  and scores it separately.

```yaml
assignment_strategy: model_review
num_annotators_per_item: 2
model_review:
  audit_rate: 0.1
  empty_rate: 0.1
```

Showing people the model's answer changes what they answer: they accept more
than they should. For a clean measurement, have some items labelled without
the prelabel shown (for example, a share of items in a study without
`pre_annotation`), or compare the audit figures with and without it.

## 3. Read the report

Open **Model validation** on the admin dashboard
(`/admin/model-validation`), or export it:

```bash
python -m potato.export -c config.yaml -f model_validation -o out/
```

For each scheme the run covers:

- **Model accuracy** against each person, each item counted once, with a 95%
  interval once ten items count.
- **Ceiling**: the same between people, on items with two or more.
- **Gap**: model minus ceiling, on the same items. Near zero means the model
  agrees with people about as often as they agree with each other.
- **Detail** for the scheme's kind: per-class precision, recall and F1 and the
  confusion matrix; error for numbers; span F1, exact and overlapping;
  average precision for scored boxes; nuScenes-style mAP and box errors for
  3D boxes; the music measures.
- **Calibration**: whether a confidence of 0.8 means right four times in
  five (ECE, Brier, the reliability bins).
- **Coverage**: how many of the items people answered the model predicted.

Add `compare=` to compare two runs on the same items, and `slice=` to break the
figures down by an item field. [Model review](../ai-intelligence/model_review.md#scoring-a-model-against-annotators)
lists the measures and how each is computed.

## 4. Keep measuring after deployment

A model that passed on the study can drift on live traffic. With
`potato serve-model`, a share of real requests comes back as items, and the
report's `served` section estimates accuracy on all the traffic each model
revision answered, weighting each labelled request by its chance of having
been kept.

## 5. Let the numbers decide what people label

The [labeling engine](../labeling-engine/overview.md) turns the same
comparison into a rule: a model's labels are accepted only where its measured
error, against people's labels, is under a target the study sets, and people
label the rest. A `trained` or `endpoint` source takes part like any other.

## Related

- [Reviewing Model Output](../ai-intelligence/model_review.md)
- [Model Training](../ai-intelligence/model_training.md)
- [Serving a Trained Model](../ai-intelligence/serve_model.md)
- [Labeling engine contracts](../labeling-engine/contracts.md)
