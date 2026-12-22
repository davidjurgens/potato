"""
How good is a model on this study's data, measured against the people who
labelled it, with the people's agreement with each other as the ceiling.

A *model run* is a set of predictions with an identity (:mod:`.runs`):

- ``field:<name>``: the predictions in the items' ``predictions`` field (or
  the configured pre-annotation field), as write-back and ``potato import``
  leave them;
- ``training:<run_id>``: a training run's ``predictions.jsonl``, with the
  run's own training items left out.

The report (:func:`.report.build_report`) scores a run scheme by scheme:

- **Against each person.** On every item, the model's answer is compared
  with each person who answered it, each comparison weighted 1/k for k
  people, using the labelling engine family's ``loss`` and ``correct``. That
  is the definition the engine's contracts and the agreement report use, so a
  model is judged against a person exactly as two people are judged against
  each other.
- **The ceiling.** On the same items, every pair of people is compared the
  same way. A model is not expected to agree with people more than they agree
  with each other.
- Per-family detail: per-class precision, recall and F1 and the confusion
  matrix for single-choice schemes, per-label counts for multi-label schemes,
  error for numbers, average precision for boxes, and the music measures for
  music tiers.
- Calibration (reliability bins, ECE, Brier) when the predictions carry
  confidences, and 95% bootstrap intervals over items.
- Slices by an item field, and a paired comparison of two runs.

Machine raters, attention checks and gold items are never counted as people.
"""

from .report import build_report  # noqa: F401
from .runs import list_runs, load_run  # noqa: F401
