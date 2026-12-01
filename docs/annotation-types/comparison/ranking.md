# Ranking / Drag-and-Drop

The ranking schema lets annotators reorder a list of items by dragging them into their preferred sequence. Unlike Best-Worst Scaling which samples from a pool, ranking presents all candidate items simultaneously and elicits a complete ordering. This is suitable when the full item set is small enough to compare holistically (typically 3–8 items).

## Overview

Annotators see a vertical list of items with drag handles. They reorder the list from best (top) to worst (bottom) by dragging items to their desired position. With `allow_ties`, items at equal rank can be grouped as ties. With `top_k`, annotators rank only their top N and leave the rest unranked.

Key differences from Best-Worst Scaling:

| Feature | Ranking | BWS |
|---------|---------|-----|
| Items per annotation | All at once | Subset (tuple) |
| Suitable pool size | 3–8 items | Any size |
| Ties allowed | Optional | No |
| Output | Complete order | Best/worst pair |
| Annotation effort | Higher | Lower |

## Research Basis

- Kiritchenko, S., & Mohammad, S. M. (2017). "Best-Worst Scaling More Reliable than Rating Scales: A Case Study on Sentiment Intensity Annotation." *ACL 2017*. Compares full ranking, BWS, and rating scales; full ranking is reliable for small item sets but does not scale to large pools.
- Thurstone, L. L. (1927). "A Law of Comparative Judgment." *Psychological Review 34*(4). Foundational comparative judgment theory underlying ranking and paired comparison methods.

## Configuration

### Options

| Option | Default | Description |
|--------|---------|-------------|
| `annotation_type` | — | Must be `ranking` |
| `name` | — | Schema identifier (required) |
| `description` | — | Task instruction |
| `labels` | — | List of item names to rank (required, minimum 2) |
| `allow_ties` | `false` | Allow annotators to place items at equal rank. Labels may not contain `=` when this is on |
| `top_k` | none | Rank only the top N items, 1 to the number of labels. Without it every label is ranked |
| `label_requirement.required` | `false` | Require a complete ranking before proceeding. With `top_k`, complete means exactly N ranked |

### YAML Example — Static Item List

```yaml
annotation_schemes:
  - annotation_type: ranking
    name: response_quality
    description: "Drag the responses to rank them from best (top) to worst (bottom)."
    allow_ties: false
    labels:
      - Response A
      - Response B
      - Response C
      - Response D
    label_requirement:
      required: true
```

### Ties Configuration

```yaml
annotation_schemes:
  - annotation_type: ranking
    name: summary_quality
    description: "Rank these summaries. Use the = button to tie equally good summaries."
    allow_ties: true
    labels:
      - Summary A
      - Summary B
      - Summary C
```

Every ranked item after the first has an `=` button that ties it with the
item above it. Tied items share a rank number: four items with the middle two
tied are numbered 1, 2, 2, 4. Pressing `=` again unties the item, and the
items tied below it stay tied to it. Moving a tied item up or down takes it
out of its tie.

### Top-k Configuration

```yaml
annotation_schemes:
  - annotation_type: ranking
    name: top_features
    description: "Pick your three most important features and put them in order."
    top_k: 3
    labels: [Price, Battery, Camera, Screen, Size, Weight, Brand]
    label_requirement:
      required: true
```

The widget shows two boxes: "Your top 3" and "Not ranked". Every item starts
in "Not ranked", in config order. The scheme is not complete until exactly
three items are in the top box; until then a required scheme blocks Next and
says how many more to rank. Once the top box is full, adding another item is
refused with a message ("Your top 3 is full. Take one out first.").
`top_k` and `allow_ties` can be combined; the count is of items, so a tie
still uses two of the N places.

## Using the widget

- **Mouse:** drag an item by its handle, within the list or between the two
  boxes. The arrow buttons move an item up or down. With `top_k`, **Add**
  puts an unranked item at the bottom of the top box and **×** takes a
  ranked item out.
- **Keyboard:** Tab to an item (it shows a focus ring), then:
  - Arrow Up / Arrow Down move it. With `top_k`, Arrow Up on an unranked item
    adds it, and Arrow Down on the last ranked item takes it out.
  - Enter adds an unranked item or takes a ranked one out (`top_k` only).
    Delete takes it out.
  - `=` ties it with the item above, or unties it (`allow_ties` only).
  Focus stays on the item you moved, so you can keep pressing.

## Output Format

The final rank order is stored as a comma-separated string of item identifiers, from rank 1 (best) to rank N (worst):

```json
{
  "response_quality": {
    "rank_order": "B,D,A,C"
  }
}
```

When ties are enabled, tied items are grouped with a `=` separator:

```json
{
  "response_quality": {
    "rank_order": "B,D=A,C"
  }
}
```

This means B is ranked 1st, D and A are tied at 2nd, and C is ranked 4th.

With `top_k`, only the ranked items are stored. A top 3 of seven labels
stores, for example:

```json
{
  "top_features": {
    "rank_order": "Camera,Price,Battery"
  }
}
```

### Agreement, training and prelabels with top_k

- **Agreement (IAA)** and **training** read the unranked labels as one tie
  below the ranked ones, so `Camera,Price,Battery` is compared as
  `Camera,Price,Battery,Brand=Screen=Size=Weight`. Each ranked label counts as
  above each unranked one, and the unranked labels are not ordered among
  themselves. Kendall's tau skips the tied pairs. Two annotators who leave
  the same labels out get credit for that, and a label one ranked and the
  other left out is still compared. A reward model trains on "ranked beats
  unranked" pairs and skips pairs of unranked labels.
- **Prelabels** (`pre_annotation`, the labeling engine) must rank exactly N
  labels. A longer prediction, such as a trained ranking model's order of
  every label, is cut to its first N, unless the cut would split a tie. A
  prediction with ties is shown only when the scheme sets `allow_ties`.
- **Adding `top_k` to a study that already has answers.** Orders saved before
  hold every label. The page puts them all in the top box and asks the
  annotator to take the extra ones out, and the server refuses to save the
  page until they do. Agreement reads those orders as full rankings.

### Orders the server will not store

A save to `/updateinstance` from any writer (the page, the API, a script) is
refused with a 400, and nothing on the page is stored, when the order names a
label the scheme does not have, names one twice, has an empty place
(`C,,A`), ties labels without `allow_ties`, or ranks more than `top_k`. An
order with fewer than `top_k` is stored, because the page saves the order
while the annotator builds it. Whether a required ranking is complete is
checked by the page.

The stored order separates labels with `,` and ties with `=`. The page reads
a label that contains a comma correctly, but the Python readers (agreement,
exports, training) split on both characters, so keep them out of ranking
labels. Rankings are not included in the `pre_annotation` export.

## Use Cases

- **LLM response evaluation** — rank multiple model outputs for quality, relevance, or safety
- **Translation ranking** — order machine translation hypotheses by fluency or adequacy
- **Summarization evaluation** — rank document summaries by informativeness or conciseness
- **Argument strength** — order arguments from most to least persuasive
- **Search result relevance** — annotate the relevance ranking of retrieved documents
- **RLHF preference data** — collect full rankings as richer training signal than pairwise

## Troubleshooting

**Annotators find full ranking of 6+ items tiring:** Set `top_k` so they order only the items they care about, or switch to Best-Worst Scaling for large item pools. BWS achieves similar statistical efficiency with much lower per-item cognitive load.

**`potato validate` refuses `top_k`:** it must be a whole number from 1 to the number of labels.

**Next stays blocked on a top-k ranking:** the scheme is required and the top box holds fewer (or more) than N items. The error line says how many to add or take out.

## Related Documentation

- [Best-Worst Scaling](bws.md) — scalable comparative annotation for large item pools
- [Pairwise Comparison](pairwise_annotation.md) — head-to-head comparison of two items
- [Iterative BWS](iterative_bws.md) — adaptive BWS for fine-grained ordinal rankings
- [Schema Gallery](../schemas_and_templates.md) — all annotation types with examples
