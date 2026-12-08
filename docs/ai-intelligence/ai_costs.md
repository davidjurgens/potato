# AI Cost Estimates and Spend Caps

Users of the commercial annotation platforms complain less about the price than
about finding out too late: credits consumed by auto-labelling and discovered
at export time, when the work is done and the bill is already owed.

Potato's bring-your-own-key model avoids the lock-in and used to reproduce that
exactly. The bill was unbounded and invisible until the provider sent it.

---

## Quick start

Ask what the next judge run would cost, before running it:

```bash
curl -H "X-API-Key: $KEY" http://localhost:8000/admin/api/ai-cost
```

```json
{
  "next_judge_run": {
    "n_items": 400,
    "total_tokens": 486400,
    "model": "gpt-4o",
    "cost_usd": 3.1,
    "priced": true,
    "as_of": "2026-08",
    "summary": "400 item(s), about 486,400 tokens, roughly $3.10 at 2026-08
                prices. An estimate, not a quote."
  },
  "spent": { "cost_usd": 0.42, "n_runs": 3, "cap_usd": 25.0 }
}
```

Set a ceiling:

```yaml
ai_budget:
  cap_usd: 25.0
```

---

## When the cap is checked

A judge batch or probe projected to cross the cap is refused before the first model call, and
the endpoint returns `402` with `"ran": false`:

```json
{
  "ran": false,
  "cap_usd": 25.0,
  "spent_usd": 24.80,
  "error": "This run is projected to cost $3.10, which would take the project
            to $27.90 against a cap of $25.00 ($24.80 already spent). Nothing
            has been run. Raise ai_budget.cap_usd, or run fewer items."
}
```

For these two the check runs once, so a run either goes ahead in full or does
not start. Halting
halfway leaves a part-labelled dataset and a bill for it, so refusing up front
is the refusal that saves money.

The two corpus-labeling paths are long-running, so they check again as they
go, and can stop partway:

- **Solo Mode labeling** checks the cap before background labeling starts and
  again before every batch (`potato/solo_mode/spend.py`). A refusal pauses
  labeling and records the reason; the items already labelled stay labelled.
- **The labeling engine** checks the cap before each chunk of
  `runtime.batch_size` items (`potato/labeling_engine/runtime/runner.py`). A
  refusal ends the run with status `paused`. Chunks already finished are
  committed, and a later run resumes with the items that have no prediction.

Money already spent counts toward the cap. Otherwise the cap applies per run,
which caps nothing.

Currently enforced on:

- the judge batch (`/admin/api/judge-alignment/run`)
- the [position-bias probe](../advanced/presentation_order.md)
  (`/admin/api/judge-position-bias`)
- Solo Mode background labeling (before it starts and before every batch)
- labeling engine runs (before every chunk)

---

## Token and price assumptions

Two choices make it lean pessimistic rather than flattering.

**Output is counted at the configured maximum**, not an average. Estimates that
assume short answers are the ones that surprise you.

**Prompt overhead is charged per item.** The rubric, the label list and the
JSON instruction ride along with every single item, and leaving them out
understates a short-text project by more than the items themselves.

Token counts come from a characters-per-token rule of thumb. Real tokenizers
vary by 20–30% and by language, so this is for deciding whether a run is
affordable, never for reconciling an invoice.

### Actions that call more than once

The position-bias probe judges every item twice. Its estimate says so:

```json
"notes": ["This action queries the model 2 times per item."]
```

### An unknown price reports as unknown

A model absent from the price table reports its token count and
`cost_usd: null`.

"Free" and "unknown" are different, and only one is safe to budget against. A
guessed price would be believed.

Under a cap, an unpriced model is refused. The cap is a dollar ceiling, and
a run with no dollar figure cannot be checked against it. The refusal says
`has no price on record` and how to give the model one.

What `ai_budget.cap_usd` does and does not bind:

| Model | Cap |
|---|---|
| priced above the cap | refuses before the first call |
| priced below the cap | runs |
| a local endpoint (vLLM, Ollama, …) | runs; priced at zero, not unpriced |
| absent from the price table | refuses before the first call, and says how to price it |

The last row is the one you are most likely to hit: the models most often
missing are the newest ones, and a study starting today is likely to use one. Set `ai_budget.prices` for the model (`[0, 0]` for one you host
yourself), or add it to `PRICE_TABLE` in `potato/ai/cost.py`. Without a cap,
an unpriced model runs and its spend is reported as unpriced.

A red-team run whose judges are partly priced is refused the same way: the
cap cannot cover the judge it has no price for. A run with nothing to send is
never refused.

Before 2026-12-08 an unpriced model logged a warning and ran under a cap.

### Prices matched from a model's family

Prices are matched on the longest table row contained in the model name, so
a model with no row of its own inherits its family's. A future
`claude-opus-4-9` would be priced from `claude-opus-4` at $15/$75, the
retired generation's rate, while its real siblings `claude-opus-4-5` through
`4-8` cost $5/$25. Those runs are not unpriced — they carry a confident
number that belongs to a different model, and the cap is checked against it.

The error runs both ways. An unlisted new generation is usually priced from
an older, cheaper row, so a cap lets spend through. An unlisted cheap
variant is priced from its expensive parent, so a cap refuses runs that were
affordable.

A capped run whose price came from the family rather than the model logs
`matched to the nearest family in PRICE_TABLE`. A dated snapshot of a listed
model — `gpt-4o-2024-08-06` — is the same model and stays quiet.
`gpt-4o-2024-05-13` is listed separately because it costs twice what the
`gpt-4o` alias costs.

Set `ai_budget.prices` to give a model its own price without editing Potato.

### Self-hosted models

vLLM, Ollama, Laya and the local vision models report `cost_usd: 0` and
`local: true`. The marginal cost of a local call is electricity.

The token count is still reported, since it predicts how long the run takes.

For these endpoints the type alone does not set the price:

| Endpoint | Priced as |
|---|---|
| `systemone` on your own server (OpenJev, `laya-serve`) | zero |
| `systemone` at `typesafe.ai`, or a hosted Jev model (`jev-latest`, `jev-1.13.0`) on any host | unpriced: hosted Jev bills per call |
| `systemone` with no `base_url` | unpriced: Potato cannot tell which it is |
| `huggingface` | unpriced: it is Hugging Face's hosted inference, billed per use, and it ignores `base_url` |
| any other type whose `base_url` is on this machine (`localhost`, `127.0.0.1`), for a model with no price row | zero: a tunnel to a server you run |

A model that has a price row keeps it behind a `localhost` proxy, since a
proxy in front of a paid API still bills that API's rate.

PII redaction in the labeling engine and the judges uses a stricter rule,
because a free endpoint can still be someone else's server. A prompt counts as
staying local only for a self-hosted endpoint type (vLLM, Ollama, Laya, …), or
for a `base_url` on this machine whose model has no price row. So a
`systemone` server on another host is priced at zero and its prompts are still
masked, and so are prompts to `gpt-4o` through a `localhost` proxy, hosted
Jev and Hugging Face.

Before 2026-12-08 `huggingface` was priced at zero, so a cap never counted
it, and `systemone` was unpriced except for the labeling engine's calls to
`localhost`, which it charged at zero after the call.

### The price table goes stale

Every estimate carries `as_of`, and the table was last checked on 2026-09-05
against the three vendors' own pricing pages. A stale price still gives you
the order of magnitude; presented as a quote it would not.

That refresh is the argument for checking it yourself. Three Anthropic rows
carried a retired generation's prices: `claude-opus` said $15/$75 when Opus
4.5 and later cost $5/$25, so every current Opus was priced at three times
its rate, in the direction that makes a cap refuse work you could afford.
Rows are now per generation rather than per family, because a family does not
have one price.

New models arrive faster than Potato releases do. Rather than wait for one,
set `ai_budget.prices` with the number from the vendor's page:

```yaml
ai_budget:
  cap_usd: 25.0
  prices:
    # USD per million tokens, [input, output]
    some-vendor-model-v9: [3.00, 24.00]
```

Keys are matched by the same longest-substring rule as the built-in table,
so a family name or a single dated snapshot both work, and an override wins
over the built-in row. A malformed entry is refused at load rather than
warned about: the cap is the only thing that reads these numbers, so a
transposed pair produces a cap that quietly refuses affordable runs from a
config that looks fine.

The table lives in `potato/ai/cost.py`.

---

## The running total

```json
"spent": {
  "cost_usd": 0.42,
  "total_tokens": 138400,
  "n_runs": 3,
  "n_unpriced_runs": 1,
  "cap_usd": 25.0,
  "note": "1 run(s) used a model with no price on record and are not in the
           dollar total."
}
```

Unpriced runs are counted apart from the dollar total. Folding them in as zero
would report a project using an unpriced model as having spent nothing.

A run is recorded once it finishes, for the items it attempted. A batch that
stops partway — the judge service goes away, a position-bias probe dies on its
second scheme — is charged for the part that reached the model, not for the
whole projection. Failed calls count: a call that came back empty was billed.

Every figure in the total is an estimate, scaled per item rather than measured.
The endpoints do not report token usage, so every row carries `estimated: 1` and
nothing writes a measured one yet. The column is there anyway, because a total
that mixed the two without saying which was which could not be checked against
an invoice, which is how anyone finds out an estimate was wrong.

---

## Configuration

| Key | Type | Default | What it does |
|---|---|---|---|
| `ai_budget.cap_usd` | number | none | Dollar ceiling. A run projected to cross it is refused before it starts |
| `ai_budget.prices` | object | none | Per-model `[input, output]` USD per million tokens, merged over the built-in table |

---

## Related

- [AI Support](ai_support.md) — configuring an endpoint
- [Presentation Order](../advanced/presentation_order.md) — the most expensive
  action in Potato
- [Judge Calibration](judge_calibration.md)
