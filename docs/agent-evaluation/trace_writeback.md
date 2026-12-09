# Trace Score Write-Back

Langfuse and LangSmith have annotation queues of their own, with one reviewer
per trace. Potato can take the same traces in (the trace webhook, or the
Langfuse poller), have several people judge each one blind, and then send the
result back to the trace: a Langfuse score or a LangSmith feedback holding the
merged answer, the number of annotators, and how far they agreed. The team
sees it next to the trace, in the tool it already uses. Traces that came in
over OTLP go back to an OpenTelemetry collector as `gen_ai.evaluation.result`
records; see [OpenTelemetry](#opentelemetry).

## Configuration

```yaml
trace_ingestion:
  enabled: true
  api_key: ingest-secret
  sources:
    - type: langfuse
      api_url: https://cloud.langfuse.com
      public_key: pk-lf-...
      secret_key: sk-lf-...
  writeback:
    trigger: fully_annotated   # or: adjudicated
    min_annotators: 2
    score_prefix: potato
```

| Key | Default | Meaning |
|---|---|---|
| `trigger` | `fully_annotated` | `fully_annotated` sends once `min_annotators` people have answered. `adjudicated` waits for an adjudication decision. An adjudication is sent in either mode |
| `min_annotators` | the study's per-item cap, or 2 | How many people must answer before a trace is sent |
| `score_prefix` | `potato` | Scores are named `<score_prefix>.<scheme name>`, for example `potato.outcome` |
| `langfuse.score_configs` | `false` | Attach a Langfuse score config to each score; see [Score configs](#score-configs) |
| `langfuse.host` | the langfuse source's `api_url`, else `https://cloud.langfuse.com` | Langfuse base URL |
| `langfuse.public_key_env`, `langfuse.secret_key_env` | `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Environment variables holding the keys. Without them, the langfuse source's keys are used |
| `langsmith.api_url` | `https://api.smith.langchain.com` | LangSmith API base URL |
| `langsmith.api_key_env` | `LANGSMITH_API_KEY` | Environment variable holding the key |
| `otel.endpoint` | none | An OTLP/HTTP collector's base URL; records go to `<endpoint>/v1/logs`. Without it, OTel traces are not sent |
| `otel.headers_env` | `OTEL_EXPORTER_OTLP_HEADERS` | Environment variable holding the collector's headers, as `key=value` pairs separated by commas |

Keys are read from the environment, not from the config, so they stay out of
the project folder and out of [snapshots](../tools/snapshots.md).

Write-back to Langfuse was run end to end against a self-hosted Langfuse
4.63: traces from the Langfuse Python SDK, pulled in by the poller, judged by
two annotators, and read back through `GET /api/public/v3/scores`, including
step scores and score configs. LangSmith delivery follows LangSmith's published
API and Python client and has not been run against the service.

## Eligible traces

Only traces Potato ingested from Langfuse, LangSmith or over OTLP. The webhook
receiver, the Langfuse poller and the OTLP endpoint record where each trace
came from in its item data (`metadata.source` is `langfuse`, `langsmith` or
`otel`, and `metadata.original_id` is the trace or root run id), and write-back
sends to that trace. Items from data files, and traces posted to the generic
webhook, are never sent.

## Score values

One score per scheme:

| Scheme type | Value | Data type |
|---|---|---|
| radio, select | The answer most annotators chose. A tie is held, not sent (see below) | Categorical |
| multiselect | The classes more than half of the annotators chose, comma-separated, or `none` | Categorical |
| likert (without `labels`) | The median point | Numeric |
| slider, number | The mean | Numeric |

Text answers are not sent. The comment says how the value was reached, for
example `Potato: 2 of 3 annotator(s) chose success`. The metadata holds the
annotator count, the distribution of answers, the share of annotator pairs who
agreed (or the standard deviation, for numbers), and Potato's item id. An
adjudicated value replaces the vote, with the comment `Potato: adjudicated` and
`adjudicated: true` in the metadata.

In LangSmith a numeric value goes in `score` and a categorical one in `value`,
with the comment and metadata on the feedback (`feedback_source.type: api`).

### Step scores

Step-level trace schemes (`process_reward`, `trajectory_eval`,
`tool_call_review`, `failure_attribution`, `gui_trajectory`) label each step of
the trace. For a trace from the Langfuse poller, each step whose label
`min_annotators` people gave gets its own score on that step's observation
(`observationId`), named `potato.<scheme>` like the trace-level scores. The
value is the label most annotators gave the step; a tied step is not sent.
`process_reward` rewards are sent as words: `correct`, `incorrect`,
`neutral`. LangSmith items carry no ids for their child runs, so LangSmith gets
trace-level feedback only.

### Score configs

With `langfuse.score_configs: true`, each score carries a Langfuse score
config named after it (`potato.<scheme>`). Potato creates the config from the
scheme the first time it sends one: the scheme's labels as categories for
radio, select, labelled likert and `process_reward` steps, and the scale's
bounds for unlabelled likert, slider and number. Langfuse then shows the
categories in its filters and charts.

Langfuse accepts a score with a config and then drops it in the background if
its value is not one of the config's categories, so a config is attached only
where every value Potato can send is a category. Multiselect scores (a
comma-separated set) and text are sent without one. If a config with the same
name already exists with other categories, for example after the scheme's
labels changed, Potato sends without it and lists the name under
`score_config_mismatches` in `/admin/api/trace_writeback`. Archive or rename
the old config in Langfuse to let Potato create a new one.

### Fields sent

Only these fields are sent:

- the trace or run id, the score name and value, and for a step score the
  observation id
- with `score_configs`, the config id
- the comment
- in the metadata: the annotator count, the count of each answer (or the
  numeric values, for sliders and numbers), the pairwise agreement or standard
  deviation, whether the value was adjudicated, the step index for a step
  score, Potato's item id, and `source: potato`

Nothing names a person. Usernames and the adjudicator's name are not sent,
and neither is any free-text answer, since text schemes are not sent at all.
Labels are sent as written in the config.

### Ties

A tied vote on a radio, select or labelled likert scheme sends nothing,
because neither answer is the group's. The trace shows up as `held` in
`/admin/api/trace_writeback`, with the reason, for example
`tie: fail 1, pass 1; adjudicate to send`. An adjudication decision, or a
later answer that breaks the tie, sends it.

## OpenTelemetry

```yaml
trace_ingestion:
  enabled: true
  api_key: ingest-secret
  writeback:
    otel:
      endpoint: http://otel-collector:4318
```

A trace that came in through
[`/api/traces/otel`](../integrations/tracing_sdk.md#live-otlp-openinference-ingest-endpoint)
gets one log record per scheme, sent as OTLP/JSON. The record is the GenAI
semantic conventions' evaluation event, on the trace's root span:

| Field | Value |
|---|---|
| `eventName` (and an `event.name` attribute) | `gen_ai.evaluation.result` |
| `traceId`, `spanId` | the trace and its root span |
| `gen_ai.evaluation.name` | `<score_prefix>.<scheme name>` |
| `gen_ai.evaluation.score.value` | the number, for sliders, number fields and unlabelled Likert scales |
| `gen_ai.evaluation.score.label` | the label, for every other scheme type |
| `gen_ai.evaluation.explanation` | the same text as the Langfuse comment |
| `potato.evaluator.type` | `human` |
| `potato.annotators`, `potato.agreement` | the number of annotators and their pairwise agreement |

The conventions have no names for who judged and how far they agreed, so those
go under `potato.*`. The conventions' evaluation event was still at
Development stability when this was written. A log record cannot be updated
once sent: a changed answer goes as a new record, and an unchanged one is not
sent again. Records are not sent for step-level schemes, since an OTel trace's
steps carry no span ids in the item.

## Delivery

Sending happens in the background, from a queue in
`<task_dir>/trace_writeback.sqlite`. An annotator's save never waits on
Langfuse, LangSmith or the OTel collector, and a service that is down loses
nothing.

- A failure the service might recover from (a network error, HTTP 408, 429 or
  5xx) is retried with growing delays, up to 8 attempts.
- A rejection (any other 4xx, missing keys, or a Langfuse 207 partial accept)
  is not retried. Langfuse asks clients not to retry a 207.
- Each trace and scheme has a fixed id. When an answer changes (another
  annotator saves, or an adjudicator decides), the new value replaces the old
  one: Langfuse overwrites a score with the same id, name and date, and
  LangSmith feedback is updated in place. A log record cannot be updated, so
  for OTel the new value goes as a new record. A value identical to the one
  already sent is not sent again.
- Langfuse servers older than the batch scores API reject a list; the score is
  then sent again as a single object.

`GET /admin/api/trace_writeback` (admin API key) reports how many scores are
pending, sent, failed and held, the latest errors, and why each held trace is
waiting:

```bash
curl -H "X-API-Key: $KEY" http://localhost:8000/admin/api/trace_writeback
```

## Troubleshooting

**Nothing is sent.** Look at `held` in `/admin/api/trace_writeback`: a tied
vote waits there with its reason. Otherwise check that the trace has
`metadata.source` set to `langfuse`, `langsmith` or `otel` (the generic
webhook sets `webhook`), that an `otel` trace has `otel.endpoint` configured,
and that it has `min_annotators` answers.

**Why `trigger` and not `on`.** YAML reads a bare `on:` key as the boolean
`true`, so the key has a name YAML leaves alone.

**`no Langfuse keys` in the errors.** Set `LANGFUSE_PUBLIC_KEY` and
`LANGFUSE_SECRET_KEY`, or name other variables with `public_key_env` and
`secret_key_env`, then restart the server. A failed trace is queued again the
next time anyone saves an answer on it.

**A Langfuse score appears twice.** Langfuse overwrites a score only when its
id, name and date all match, so a trace whose answer changes on a later day
gets a second score dated that day.

## Related

- [Three-Pane Agent Trace Evaluation](eval_trace.md)
- [Adjudication](../administration/adjudication.md)
- [Tracing SDK](../integrations/tracing_sdk.md)
