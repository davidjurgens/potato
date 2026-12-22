# Reviewing Model Output

Model pre-labels, then human QC — check the least confident, correct what is
wrong, ship. This is how most annotation pipelines run once there is a model
worth running.

Potato had the parts and not the workflow. `ai_prelabel` writes predictions,
active learning ranks by uncertainty, curation slices the data, and
adjudication compares one human against another. Comparing a human against the
model had no home.

---

## Quick start

```yaml
assignment_strategy: model_review
pre_annotation:
  enabled: true
  field: predictions
```

Annotators are now served prelabelled items least-confident first.
Prelabels can also come from [model training](model_training.md): its
write-back puts predictions in the same `predictions` field by default.

> **Successor in 2.11:** `pre_annotation` still works in 2.11 and is planned for
> removal in 3.0. In the [labeling engine](../labeling-engine/overview.md),
> existing predictions are a `static` source.
> `potato label migrate-config config.yaml --out config-engine.yaml` writes the
> equivalent `labeling_engine` block; see
> [Migrating to the labeling engine](../labeling-engine/migration.md).

The report:

```bash
curl -H "X-API-Key: $KEY" http://localhost:8000/admin/model-review
```

```json
{
  "n_items": 12,
  "n_prelabelled": 9,
  "queue": ["r00", "r01", "r02", "..."],
  "worst_first": ["r00", "r01"],
  "empty_prediction_ids": ["r03", "r07", "r11"],
  "n_empty": 3,
  "metrics": { "precision": null, "recall": null, "..." : "..." }
}
```

---

## Two separate review jobs

### Worst-first review

An item's rank is its **lowest** prediction confidence. One bad box makes an
item worth reviewing even beside nine good ones, and a mean would average that
signal away.

Items whose predictions carry no confidence sort after the ones that do. A
model that does not report confidence is not thereby unsure, and treating it as
confidence zero fills the worst-first queue with items nobody has a reason to
doubt.

A trainer's `acquisition` score (see
[Choosing what to ask next](model_training.md#choosing-what-to-ask-next)) does
not change this order. It ranks the items most worth labelling, and a
core-set score in particular can put a confidently right prediction first.
The `llm_confidence` strategy uses it.

The convention is to check the worst 10–20%. `worst_first` is the least
confident 20% of the queue, and never fewer than one item.

### Items the model said nothing about

A wrong prediction is visible in a review UI. It is right there, wrong. A
missing prediction is invisible: the reviewer sees an empty item and moves on.

A confidence-ordered queue cannot surface one either, since an item with no
prediction has no confidence to be low. So missing detections survive review
unless someone goes looking for them.

Potato ships a built-in slice for that, `model-found-nothing`. You do not
have to save it, but it lives in the curation catalog, so the project needs
`curation: {enabled: true}`; without it the `/admin/catalog` routes are not
registered. See [Semantic curation](../agent-evaluation/semantic_curation.md).

```bash
curl -H "X-API-Key: $KEY" \
  "http://localhost:8000/admin/catalog/api/slices/model-found-nothing/resolve"
```

It appears in `/admin/catalog` alongside your own slices, and can become a
review dataset through the normal slice-to-dataset path. With model training
on, "Train on these" pins it to the next runs' training data (see
[Semantic curation](../agent-evaluation/semantic_curation.md#train-on-a-slice)).

`GET /admin/model-review` names, under `provenance`, the training run behind
each prelabel in the queue: its id, trainer and held-out score.

!!! note "An empty prediction list is an answer"
    `"predictions": {"boxes": []}` means the model looked and found nothing.
    That is what puts an item in the pool. An item with no `predictions` key at
    all counts the same way.

---

## Verdicts

A reviewer's judgement of a prelabel is stored separately from an annotation.
Verdicts are posted to the API; the annotation page has no verdict buttons.

```bash
curl -X POST -H "Content-Type: application/json" -H "X-API-Key: $ADMIN_KEY" \
     -d '{"instance_id": "r00", "verdict": "accept", "schema_name": "tone"}' \
     http://localhost:8000/api/model-review/verdict
```

An annotator's session can record a verdict only on an item assigned to
them; an admin with `X-API-Key` can record one on any item. Anything else
gets `403`, as does a request from another site's page.

| Verdict | Meaning |
|---|---|
| `accept` | The model was right |
| `correct` | Partly right; the human changed something |
| `reject` | Wrong |

"The model was right" and "a human independently chose this label" are
different facts. Storing the first as the second makes model precision
unmeasurable, because every accepted prelabel then looks like human work.

A `correct` verdict also moves the item into the `train` split of every
later [training run](model_training.md#corrections-and-pinned-items-always-train),
so a correction teaches the next model and is never used to score it.

A verdict records whether the item showed a prelabel when it was given. A
`reject` takes the prelabel down, and the item then reads as empty; the
verdict still counts as a rejected prelabel, not as something the model
missed. Verdicts stored before 2.14 did not record this, and a `reject`
among them counts as a rejected prelabel when training still holds a
prediction for that item.

Re-reviewing replaces a verdict rather than appending, so an annotator who
changes their mind is counted once. An unknown verdict is refused: a silently
stored typo would make the precision denominator wrong with nothing to show
for it.

---

## The audit: accuracy without the worst-first bias

Reviewing least confident first finds the model's errors quickly, and for
the same reason it cannot say how good the model is: the reviewed items are
the ones the model doubted. Their accept rate understates the model's
precision, and the items it said nothing about are never opened.

So the `model_review` strategy also draws a random sample of both pools, the
prelabelled items and the empty ones, and mixes it into the queue: one in
four served items comes from the sample while any are left. Whether an item
is in the sample is fixed by a seeded hash of its id, so it does not depend
on the order anyone works in, and each item's chance of being sampled is
known.

```yaml
assignment_strategy: model_review
model_review:
  audit_rate: 0.1     # share of prelabelled items sampled
  empty_rate: 0.1     # share of items with no prediction sampled
  audit_share: 0.25   # share of served items taken from the sample
  seed: 0
```

The sample is scored from the answers reviewers save, so no verdict buttons
are needed. A prelabelled item counts as right when the reviewer's answer
agrees with the prelabel by the [labeling engine's test](#scoring-a-model-against-annotators)
for the scheme (the same label; boxes and segments overlapping at IoU 0.5 or
more; the same spans). An empty item counts as right when the reviewer found
nothing either. That applies only where "nothing" is an answer: boxes,
segments, spans, cuboids and label sets. A question that always has a label
is not scored on items the model gave no answer for.

`GET /admin/model-review` reports it under `audit`:

```json
"audit": {
  "rates": {"prelabelled": 0.1, "empty": 0.1},
  "pool_sizes": {"prelabelled": 900, "empty": 100},
  "n_sampled": {"prelabelled": 92, "empty": 11},
  "schemes": {
    "objects": {
      "family": "geometry",
      "prelabelled": {"n_answered": 60, "accuracy": 0.82, "interval": [0.70, 0.90]},
      "empty": {"n_answered": 9, "accuracy": 0.67, "interval": [0.35, 0.88]},
      "accuracy": 0.80,
      "objects": {"estimated_counts": {"kept": 1240.0, "relabelled": 60.0,
                                       "deleted": 110.0, "added": 290.0},
                  "precision": 0.88, "recall": 0.78}
    }
  },
  "verdicts": {"precision": 0.85, "...": "..."},
  "sample": {"prelabelled": ["r12", "..."], "empty": ["r03", "..."]}
}
```

- `accuracy` per pool, over the sampled items someone answered, each item
  once and its reviewers averaged, with a 95% Wilson interval. `population`
  is the pool's size for the scheme: the items with a prediction for it, and
  the items with no prediction at all where "nothing" is an answer. An item
  the model prelabelled for other schemes only is in neither pool for this
  one, so the model's silence there is not scored. The
  project-wide `accuracy` weights the two pools by those sizes.
- `objects`, for boxes, segments and spans: how reviewers treated the
  model's objects. A matched object with the same label was kept; one
  matched with another label was relabelled; the model's unmatched objects
  were deleted, and the reviewer's unmatched ones were added (the model
  missed them). The counts over the answered sampled items are scaled up to
  the pool's population, so they are estimates for the whole project
  however much of the sample has been answered, and `precision` and
  `recall` are kept over the model's objects and over the reviewers'.
- `verdicts`: the [precision and recall](#precision-and-recall) below,
  from explicit verdicts on the sampled items only.

The estimate covers the items people answered. A sampled item nobody has
reached yet is not counted, so the figures firm up as the sample is worked
through, and `n_answered` says how far that is.

Items with no prediction are served only when they are in the sample. In a
project where few items are prelabelled, the rest would never be served, so
`audit.unserved_note` says how many there are: raise `empty_rate` (1.0
serves them all) or review them through the `model-found-nothing` slice.

## Disagreement

`GET /admin/model-review` also lists, under `disagreement`, the prelabelled
items where a reviewer's saved answer disagrees with the prelabel, or two
reviewers disagree with each other, most disagreement first. Those are the
items worth an adjudicator's time: either the model is wrong there, or the
guidelines are unclear.

```json
"disagreement": [
  {"instance_id": "r17", "scheme": "objects", "n_people": 2,
   "disagree_with_model": ["ana", "ben"], "people_disagree": false}
]
```

## Precision and recall

These come from explicit verdicts posted to the API, over every reviewed
prelabel. `metrics.precision_note` says so: reviewers are served the least
confident first, so `metrics.precision` understates the model's precision.
Use the audit above for the model's accuracy on the project.

**Precision** is the accepted share of reviewed prelabels. A *corrected*
prelabel does not count as a true positive — it was partly wrong, and counting
corrections as correct lets a model that is always nearly-right score
perfectly.

**Recall** requires someone to have opened the empty-prediction pool. Until
they have, Potato reports:

```json
"recall": null,
"recall_note": "The empty-prediction pool was not reviewed, so there is no
                evidence about what the model missed and recall cannot be
                computed. Sample it from the empty-prediction slice."
```

A recall computed over an unreviewed denominator would be an assumption
reported as a measurement.

Once the pool is sampled, a verdict on an item that showed no prelabel can only mean the reviewer
found something the model had not, so each is a confirmed false negative and
recall becomes computable. Only items a human actually opened count; anything
else moves recall by assumption.

Both sides are samples, so each is scaled to its own pool before recall is
computed: the share of reviewed prelabelled items the model got right stands for
every prelabelled item, and the share of reviewed empty items that held
something stands for every empty item. One miss in 2 sampled empty items out of
1,000 is about 500 misses, not 1. `recall_note` says what was sampled and
scaled.

Verdicts on empty items stay out of the precision denominator, so the model is
not penalised for a prediction it never made. When two reviewers judge the same
item, both verdicts count.

---

## Scoring a model against annotators

Review verdicts measure a model on the items reviewers were sent. To measure
it on everything people labelled, open **Model validation** in the admin
dashboard (`/admin/model-validation`, shown when pre-annotation or model
training is enabled; JSON without a browser, with `run`, `compare`, `slice`,
`scheme` and `n_boot` query parameters), or export the report:

```bash
python -m potato.export -c config.yaml -f model_validation -o out/
python -m potato.export -c config.yaml -f model_validation -o out/ \
    --option run=training:<run id> --option compare=field:predictions \
    --option slice=genre
```

The run is `field:<name>`, the predictions in the items' data (the default,
from the field the page pre-fills from); `training:<run id>`, a training
run's own predictions with the items it trained on left out;
`engine:<source version>`, a [labeling engine](../labeling-engine/overview.md)
source's latest prediction per item; or `gene_model:<scheme>:<source>`, one
gene predictor on a [gene model](../annotation-types/science/gene_models.md#scoring-the-predictors)
scheme. An engine abstention (the engine sending
the item to people) or error is not scored, and coverage counts it. For every
scheme the predictions cover, the report gives:

- the model's accuracy against each person who labelled an item, each item
  counted once and its people averaged;
- the same between people on the same items: the ceiling, since a model is
  not expected to agree with people more than they agree with each other;
- the gap between the two, on the items with two or more people;
- per-class precision, recall and F1 and the confusion matrix for
  single-choice schemes, per-label counts for multi-label schemes, error for
  numbers, span precision, recall and F1 for text spans, exact and
  overlapping (same label), overall and per label, with the people's F1
  against each other beside the model's, average precision for scored boxes (against one
  person per item, drawn at random and averaged over 50 draws, so each item
  counts once), nuScenes-style measures for 3D boxes (below), and the
  [music measures](../annotation-types/multimedia/music_annotation.md#measures)
  for music tiers;
- coverage: how many of the items people answered the run predicted. A
  prediction that is null, or that is not a value the scheme can hold (a
  label it does not have), counts as wrong, and the report says how many;
  an item the run has no prediction for is left out of the accuracy and
  counted in coverage;
- for items kept by [`potato serve-model`](serve_model.md), a `served`
  section per model revision: accuracy weighted by one over each item's
  chance of having been kept, which estimates accuracy on all the requests
  it answered;
- calibration (ECE over ten equal-width bins, [0, 0.1) up to [0.9, 1.0];
  Brier score; the bins) when ten or more items carry a confidence, read
  from the prediction, from an item-level `confidence` beside the schemes,
  or from a training run's record;
- 95% bootstrap intervals over items, for each figure once ten items count
  towards it (the ceiling counts only items with two or more people), a
  breakdown by an
  item field (`slice`; numbers are split into quartiles), and a paired
  comparison with a second run (`compare`).

"Agrees" is the labelling engine's test for the scheme's family: the same
label; for boxes and segments, a mean overlap (IoU) of at least 0.5 over the
matched objects, with an unmatched object counting 0; for numbers, within 5%
of the scale; for text spans, exactly the same spans (characters, label and
display field). A person with no spans on an item counts as answering "no
spans" when they ticked "Nothing to mark here", which a required span scheme
offers. Span predictions are a list of `{"start", "end",
"label"}` in characters, optionally with a `score` per span. spaCy's
`start_char`/`end_char`/`label_` and a Hugging Face pipeline's
`entity_group` are read too, and a pipeline's `B-`/`I-` token output is
merged into spans. A predicted span that ends past the item's text counts as
wrong. A model is judged against a person exactly as two people are
judged against each other. Machine raters, attention checks and gold items
never count as people. The export writes `model_validation.json`,
`model_validation.md` and `model_validation_items.csv` (one row per item,
scheme and person).

### 3D boxes

For `spatial_annotation` cuboids the detail is nuScenes' detection measures
(Caesar et al. 2020), computed as the nuScenes devkit computes them, against
one person per item as for image boxes:

- **mAP**: a predicted box matches an annotated one of the same class when
  their centres are closer than 0.5, 1, 2 or 4 m on the ground plane, the
  most confident prediction first. Precision is interpolated at 101 recall
  points, and AP at each distance is its mean above 10% recall, less 10%
  precision and rescaled to 0-1. mAP averages AP over the four distances and
  over the classes people annotated. The devkit also counts each configured
  class nobody annotated, as 0; here the classes come from the answers, so
  such a class is left out.
- **Translation error**: centre distance of the matches at 2 m, in metres.
- **Scale error**: 1 minus the IoU of the matched boxes once their centres and
  headings are aligned, so only their sizes count.
- **Orientation error**: the smallest heading difference, in radians; modulo
  half a turn for `barrier`, and not measured for `traffic_cone`, as in the
  devkit.
- **Detection score (subset)**: nuScenes' NDS formula,
  (5 mAP + the sum of 1 - min(1, error)) / 8, over these three errors. NDS
  also uses velocity and attribute errors, which annotations here do not
  have, so compare this figure between runs here, not with published NDS.

Each error is first worked out per class: the running mean over the matches
in confidence order, read at the 101 recall points and averaged from 10%
recall up to the highest the class reaches. A class with no match there
counts 1. The report gives the mean over classes. A box with no score ranks
after the scored ones, and boxes with the same score rank last-given first,
as the devkit's sort leaves them.

A sequence is scored frame by frame: each track's boxes are interpolated
between keyframes as the viewer shows them, and each box takes its track's
mean confidence as its score. Its tracks are also scored by **AMOTA**, the
nuScenes tracking score: boxes match when their centres are closer than 2 m,
tracks are followed from frame to frame, and the prediction scores give 40
thresholds, one for each recall level from 10% to 100%. At each threshold,
MOTAR = max(0, 1 - (ID switches + false positives + misses - (1 - r) P) /
(r P)), where r is the recall reached and P the number of annotated boxes; a
recall level no threshold reaches counts 0. AMOTA is the mean over the 40
levels, averaged over classes. A box with no track id counts as a track of
its own. Predictions with no score all score the same, so every threshold
is the same and AMOTA is MOTAR at the recall the run reaches. A single-cloud prediction cannot match a
sequence's frames, or the other way round, and the report counts the items
where that happens.

---

## Assignment behaviour

`assignment_strategy: model_review` serves the queue least confident first,
with the [audit](#the-audit-accuracy-without-the-worst-first-bias) sample
mixed in (`serving_order` in the report). Items with no prediction are served
only when they are in the sample; review the rest through the slice.

The strategy is incompatible with `search.annotator_claim`, which lets
annotators reorder a queue whose order is what makes it useful.

---

## Related

- [AI Support](ai_support.md) — generating the prelabels
- [Active Learning](active_learning_guide.md) — a different use of the same
  uncertainty signal
- [Near-Duplicate Detection](../advanced/near_duplicates.md) — the other
  curation pass worth running before annotation starts
- [AI Costs](ai_costs.md)
