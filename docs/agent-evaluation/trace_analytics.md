# Trace Analytics & Regression Alerts

Aggregate the operational metrics your ingested agent traces already carry — token
usage, latency, error status, and (when pricing is configured) cost — into totals,
per-model breakdowns, and latency percentiles, and **flag regressions** between a
recent window and a baseline.

Potato sits *offline* in the human-in-the-loop path, so this **flags** problems for
review; it never blocks a live request.

## Viewing analytics

With the eval-datasets feature enabled, the analytics endpoint aggregates over the
runtime-ingested traces, up to the 5,000 that arrived last:

```bash
# JSON (totals, per-model, latency percentiles)
curl localhost:8000/admin/eval/analytics -H "X-API-Key: <admin-key>"

# HTML dashboard
open "localhost:8000/admin/eval/analytics?format=html"

# Flag regressions of the latest 100 traces vs the rest
curl "localhost:8000/admin/eval/analytics?recent=100" -H "X-API-Key: <admin-key>"
```

The dashboard shows trace count, total tokens, total cost, error rate, average and
p95 latency, a per-model table, and any regression alerts. When some traces have no
known cost, it says how many were priced, overall and per model.

With more than 5,000 traces, every figure covers the 5,000 that arrived last, and
the page says so. An abridged JSON response:

```json
{
  "trace_count": 5000,
  "trace_total": 5100,
  "truncated": true,
  "cap": 5000,
  "analytics": {
    "count": 5000,
    "cost_count": 4200,
    "total_cost": 12.6,
    "error_rate": 0.012,
    "avg_latency_ms": 840.5,
    "per_model": {"gpt-4o": {"count": 4200, "cost_count": 4200, "cost": 12.6}}
  },
  "comparison": {"requested": 100, "recent": 100, "baseline": 4900},
  "alerts": []
}
```

`trace_total` counts every ingested trace and `trace_count` the ones analysed;
`truncated` says whether some were left out, and `cap` is the limit.
`cost_count` is the number of traces whose cost is known, overall and per model.
`comparison` is null unless `?recent=N` is set.

## Metric extraction

Extraction is tolerant of the many shapes traces arrive in. For each trace it looks
for `model`, token usage (`usage.prompt_tokens` / `completion_tokens` / `total_tokens`
and common aliases), `latency_ms`, `cost`, and a `status`/`outcome` (error detection),
using dotted paths with a converter `metadata_table` fallback. Total tokens are
derived from prompt + completion when a total isn't recorded.

Traces sent through the OpenTelemetry endpoint or the tracing SDK already record
tokens, latency and status:

- **Tokens** are summed over the model calls. A parent span that repeats the
  total of its children is not counted again.
- **Latency** is the time from the first span to the last (OpenTelemetry), or the
  root run's latency (tracing SDK).
- **Errors** follow the root span or run. A tool call that failed and that the
  agent recovered from does not count the trace as failed.

## Cost from pricing

If a trace doesn't record cost but you provide a per-model price table, cost is
computed from the trace's input and output tokens. A trace that records only a
total has no cost, because input and output tokens are priced differently:

```yaml
analytics:
  pricing:
    gpt-4o:    {in: 0.0025, out: 0.01}   # $ per 1K prompt / completion tokens
    claude-sonnet-4-6: {in: 0.003, out: 0.015}
  thresholds:
    cost_per_trace: 0.5    # alert if recent cost/trace is ≥ 50% over baseline
    avg_latency_ms: 0.3    # alert if avg latency is ≥ 30% over baseline
    error_rate: 0.05       # alert if error rate rises ≥ 5 percentage points
```

A model missing from the table has no known cost. A `default` entry prices every
such model; leave it out unless they really cost that much. A price of 0 gives a
known cost of $0, so `default: {in: 0, out: 0}` counts every unlisted model as
free, which pulls cost per trace down and hides how many traces have no real price.

## Regression alerts

`?recent=N` splits the traces analysed into a recent window (the last N to arrive)
and a baseline (the rest) and compares them. Each alert carries a metric, a severity,
the baseline and recent values, a message such as *"Error rate up 50.0 points"* or
*"Cost per trace up 100%"*, and the number of traces on each side
(`baseline_count`, `recent_count`). Thresholds are configurable (above). An alert
is high severity when cost per trace rises by 100% or more, average latency by 75%
or more, or the error rate by 15 points or more, and medium otherwise.

Cost per trace is the average over the traces whose cost is known. The analytics
JSON reports their number as `cost_count`, and the cost alert as
`baseline_cost_count` and `recent_cost_count`. An alert resting on a few priced
traces can be high severity, so check those counts before acting on it.

`comparison` gives the size of each window: `requested` (N), `recent` and
`baseline`. If N is at least the number of traces analysed, the baseline is empty
(`baseline: 0`) and no alert can be raised; the page says so.

## Related documentation

- [Tracing SDK](../integrations/tracing_sdk.md) — capture traces (with token usage)
- [Automation Rules](automation_rules.md) — route/alert on incoming traces
- [Datasets & Experiments](datasets_and_experiments.md) — curate flagged traces
