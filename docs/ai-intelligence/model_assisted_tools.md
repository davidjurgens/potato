# More Model-Assisted Tools

Four tools that use small models trained or run on the study's own server, alongside the [decision-model helpers](decision_helpers.md):

| Tool | Key | For | Model |
|---|---|---|---|
| [Informative pairs](#informative-pairs) | `active_pairs` | Ranking a pool with a pairwise scheme | Bradley-Terry fit, with the decision model as an optional prior |
| [Region label suggestions](#region-label-suggestions) | `region_labels` | Image annotation | A CLIP classifier fitted on the study's labelled regions |
| [Span boundary snapping](#span-boundary-snapping) | `span_snapping` | Span annotation | The scheme's newest `hf-token-classification` run |
| [Segment proposals](#segment-proposals) | `segment_proposals` | Audio segments | Voice-activity detection or speaker diarization |

Each records what it showed on the item's AI usage record, and each surface (`region_label`, `span_snapping`, `segment_proposals`) can be included in or left out of an [assistance arm](assistance_arms.md).

## Informative pairs

A pairwise study that ranks a pool of items does not need every pair judged. `active_pairs` turns the loaded items into a pool and serves pairs of them, round by round:

```yaml
annotation_schemes:
  - annotation_type: pairwise
    name: preference
    description: Which response is better?
    items_key: text
active_pairs:
  scheme: preference
  pairs_per_round: 20
  max_rounds: 10
  random_share: 0.2
  audit_rate: 0.1
  confident: 0.95
  seed: 0
```

Round 1 pairs the pool at random, each item at least once. When every pair of a round has a judgment, the next round is generated: a Bradley-Terry model is fitted on the judgments so far, and the pairs with the most expected information (how uncertain the outcome is, times how uncertain the two items' scores still are) are chosen from those not yet asked. `random_share` of each round is drawn at random instead. An annotator who runs out of pairs before a round is complete sees a page saying the next round is not ready yet, and reloads once the others have finished it.

With a [decision model](decision_assist.md), the model is asked about candidate pairs in both orders and the two answers are averaged, which cancels a preference for the first or second position. Its answers enter the fit as a weak prior. A pair the model is `confident` about goes to people only at `audit_rate`, and only once a temperature fitted on the study's own judged pairs passes the calibration gate (`decision_assist.min_calibration_labels` pairs). The ranking reported at `GET /admin/api/active_pairs` is fitted on human judgments only.

The gain is modest. In a simulation with 30 items and 120 judgments per run, the ranking's Kendall tau against the true order averaged 0.678 with informative pairs and 0.659 with random pairs, over 20 seeds. Round 1 is written to `<task_dir>/.potato/active_pairs_round1.json` and later rounds are written as runtime items, so a restart picks the study up at the round it reached with the same pairs, even if the seed or `pairs_per_round` changed. The server refuses to start when that file cannot be read, when annotators have judged round-1 pairs but the file is missing (the `.potato` directory is not copied with a project by default), or when the pool no longer holds an item a round-1 pair compares. `active_pairs` cannot be combined with `bws_config` or `ibws_config`.

## Region label suggestions

In image annotation the label is chosen before drawing. After a shape is drawn and saved, a classifier looks at its crop; when it is at least `confident` sure the shape is something else, a chip under the canvas offers that label ("This shape looks like "person" (94%)"), with **Use** to relabel the shape and **Dismiss**. Nothing is shown otherwise, and nothing is relabelled without a click.

```yaml
region_labels:
  enabled: true
  schemes: [objects]       # image_annotation schemes
  confident: 0.9
  critique_below: 0.2
  min_labels: 100
```

**The classifier** is a logistic regression on CLIP image embeddings (`model`, `clip-ViT-B-32` by default, through sentence-transformers) of the crops of the study's own labelled regions. An admin fits it with `POST /admin/api/region_labels` once enough regions are drawn; its probabilities are temperature-scaled on held-out folds, and `GET` reports the fit's size, cross-validated accuracy and calibration error. It stays off until it was fitted on `min_labels` regions. Only shapes the annotator has saved are checked, each once, at most 20 per item, and every check is recorded whether a chip was shown or not.

**The critique gate.** With the [VLM critique](annotation_critique.md) on the same scheme, a "wrong label" flag reaches the review queue only when the classifier also gives the drawn label under `critique_below`. Other flags become "uncertain", with the classifier's probability in the rationale, so nothing is lost and the queue holds fewer false alarms.

## Span boundary snapping

When an annotator releases a drag over text, an edge that lands within a token or two of a likely span boundary snaps to it. A note under the scheme says so, with **Undo**; holding **Alt** while selecting skips snapping. Only edges move; the label is never changed.

```yaml
span_snapping:
  enabled: true
  schemes: [entities]
  threshold: 0.8
  max_tokens: 2
```

The boundaries come from the newest successful `hf-token-classification` [training run](model_training.md) for the scheme: from its B, I and O tag probabilities, each token gets the chance that a span starts on it and that a span ends on it. Without such a run nothing snaps. Token-classifier probabilities are not calibrated, which is why every snap is shown and can be undone. Snapping can bias boundaries in a consistent direction, so compare it with an arm that does not snap on exact-match span F1. The item's record counts snaps and undos.

## Segment proposals

Instead of finding every stretch of speech by ear, the annotator sees grey "proposed" segments where speech was found. Clicking one on the waveform, or **Add** in the list below it, makes it a real segment with the selected label, to adjust as usual; **Add all** accepts the rest. Proposals are never saved as they are, and proposals overlapping a segment already drawn are not offered.

```yaml
segment_proposals:
  enabled: true
  schemes: [utterances]     # audio_annotation schemes
  source: vad               # vad (Silero) or diarization (sherpa-onnx, with speakers)
  min_seconds: 0.4
```

They come from the same offline models `potato transcripts` uses (`pip install "potato-annotation[transcribe]"`), run on this server on the item's media file under the task directory; a remote URL gets no proposals. Each file is processed once and cached under `<task_dir>/.potato/segment_proposals`. Only the audio player shows them so far, not the video player, and labelling each proposed segment with a set of likely labels from its transcript is not built yet.

## Related

- [Decision-Model Helpers](decision_helpers.md)
- [Assistance Arms](assistance_arms.md)
- [Model Training](model_training.md)
