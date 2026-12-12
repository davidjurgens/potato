# Search

Universal full-text search over instance text, backed by SQLite **FTS5**.
Not gated to QDA Mode — admins/adjudicators can search any project to
locate instances. An optional, guarded **annotator search-and-claim**
lets annotators pull rare candidates into their own queue.

## Overview

- Lexical search via a `SearchBackend` abstraction. FTS5 ships now; a
  `VectorBackend` stub documents the contract for future semantic search.
- The index is built from instance text on server start and lives in the
  universal `<task_dir>/project.sqlite` (`instance_fts` table).
- If the SQLite build lacks FTS5, search is cleanly disabled (endpoints
  return `503`); the rest of Potato is unaffected.

## Configuration

```yaml
search:
  enabled: true            # default true (universal)
  backend: fts5            # only fts5 in this release
  max_instances: 100000    # cap on indexed instances
  annotator_claim: false   # opt-in annotator search-and-claim (guarded)
```

| Option | Default | Description |
|--------|---------|-------------|
| `search.enabled` | `true` | Build the index and enable endpoints. |
| `search.backend` | `fts5` | Search backend. |
| `search.max_instances` | `100000` | Maximum instances indexed. |
| `search.annotator_claim` | `false` | Enable annotator-facing search + claim (see guard below). |

## Endpoints

- `GET /admin/api/search?q=<query>&limit=<n>` — admin/adjudicator,
  **read-only**. Always safe (no self-selection). Requires the admin
  API key (`X-API-Key`) or adjudicator status. `limit` defaults to `50`
  and is capped at `500`.
- `GET /api/search?q=<query>&limit=<n>` — annotator search (only when
  `annotator_claim: true`). `limit` defaults to `50`, capped at `200`.
- `POST /api/search/claim {instance_id}` — add a matching instance to the
  end of the annotator's queue (only when `annotator_claim: true`). It
  does not open the item: you reach it by paging forward with Next.
  Claiming an item already in your queue changes nothing
  (`already_assigned: true`). A claim that would take your queue past
  `max_annotations_per_user`, or give the item more annotators than
  `max_annotations_per_item` (or the item's own override) allows, is
  refused with `409`.

Each result carries a `snippet` with the matched term wrapped for
highlighting and the `instance_id`.

### Query syntax

Queries are **tokenized on non-word characters**, and each token becomes
a **prefix match** combined with AND. Concretely:

- `copay` matches `copay`, `copays`, `copayment` (prefix).
- `bus line` requires **both** `bus*` **and** `line*` to appear (AND),
  in any order.
- Punctuation is split and dropped, so `cost—of—care` searches the same
  as `cost of care`. Arbitrary punctuation (including FTS5 operators and
  injection attempts) is safe — user input is never interpreted as FTS5
  syntax.

There is no phrase, OR, or boolean-operator syntax exposed; it is a
deliberately simple "find excerpts containing these words" search.

## Annotator search-and-claim: compatibility guard

Letting annotators search and **claim** instances is *self-selection*,
which corrupts designs where the platform — not the annotator — must
choose the next item. When `search.annotator_claim: true`, Potato
**refuses to start** (raises a configuration error naming the conflict)
if any of these are also configured:

| Conflicting feature | Why |
|---------------------|-----|
| `assignment_strategy`: random / diversity_clustering / max_diversity / active_learning / llm_confidence / least_annotated / category_based / batch / psychometric / model_review / engine | Self-selection breaks sampling/ordering |
| `max_annotations_per_item`, `num_annotators_per_item` (its `default` or `overlap_sample.count`), or `min_annotators_per_instance` > 1 | IAA overlap can't be guaranteed |
| `attention_checks.enabled` / `gold_standards.enabled` | QC items could be located/avoided |
| `icl_labeling.enabled` | Blind LLM-verification tasks must not be findable |
| `adjudication.enabled` | The adjudication queue is curated |
| Any crowdsourcing backend: `login.type` `mturk` or `prolific`, a top-level `mturk:` or `prolific:` block, or any `crowdsourcing.provider` except `expert` (an empty or unrecognised provider is refused too) | HIT = the assigned unit; breaks payment/coverage |

Annotator claim is supported with **solo_mode/qda_mode** (single coder
over the whole corpus), or with `assignment_strategy` set to
**`fixed_order`** or **`priority`** (or not set at all) and no overlap,
QC injection, ICL verification, adjudication, or crowd backend. For
every other design, use read-only admin search instead.

QDA mode skips these checks. If a QDA config also sets one of the overlap
keys above, the server starts and logs a warning: annotators who choose
their own items decide which items get a second coder, so the overlap is
not guaranteed.

> Note: claims count toward `max_annotations_per_user`. Once your queue
> holds that many items, further claims are refused (`409`) and the
> search panel shows "Queue full". `fixed_order` fills the queue up to
> the cap when you log in, and with no `max_annotations_per_user` set the
> cap is the size of the corpus, so every item is already in your queue.
> Claim adds something only when the queue has room: set
> `max_annotations_per_user: -1` (unlimited, so `fixed_order` hands out
> one item at a time), or use `priority`, which tops the queue up a few
> items at a time.

## Example

```bash
python potato/flask_server.py start examples/advanced/search-example/config.yaml -p 8000
# then, with the admin key from the config:
curl -H "X-API-Key: search-example-key" \
  "http://localhost:8000/admin/api/search?q=rare"
```

## Related

- [QDA Mode](qda.md) — search as part of the qualitative-coding workspace
- [Memos](memos.md)
- [Task Assignment](task_assignment.md)
- [Data Export](../data-export/export_formats.md)
