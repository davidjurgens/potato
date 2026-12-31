# Tracing SDK (`potato_trace`)

`potato_trace` is a lightweight, dependency-light SDK that captures your agent's
runs and ships them to Potato's [trace-ingestion](../agent-evaluation/agent_traces.md)
pipeline — so Potato sits in the runtime path and you evaluate real runs as they
happen, instead of only importing offline dumps.

It is a **top-level package** (importing it never pulls in Flask or the ML
stack) and uses only the standard library plus `requests` at send time.

## Install

`potato_trace` ships with Potato:

```bash
pip install -e .        # from the repo, makes `potato_trace` importable anywhere
# or, running from the repo without installing:
PYTHONPATH=. python your_agent.py
```

## Quick start

```python
import potato_trace

potato_trace.configure(
    potato_url="http://localhost:8000",   # or env POTATO_TRACE_URL
    api_key="",                            # or env POTATO_TRACE_API_KEY
    project_name="my-agent",
)

@potato_trace.traceable(run_type="tool")
def search(query):
    return run_search(query)

@potato_trace.traceable(run_type="llm")
def summarize(text):
    potato_trace.add_metadata(model="gpt-4o", prompt_tokens=120, completion_tokens=40)
    return call_llm(text)

@potato_trace.traceable           # the outermost call is the trace root
def agent(task):
    return summarize(search(task))

agent("weather in NYC")
potato_trace.flush()              # ensure sends finish before a short script exits
```

[Trace Analytics](../agent-evaluation/trace_analytics.md) reads `model`,
`prompt_tokens` and `completion_tokens` from `add_metadata`. A trace without a
model is priced at the `default` rate, and a trace that records only
`total_tokens` has no cost.

Nested `@traceable` calls form a **run tree**; when the root returns, the whole
tree is POSTed to `/api/traces/webhook` in a background thread (tracing never
blocks or crashes your agent). If no `potato_url` is configured, tracing is a
safe no-op.

## API

| Symbol | Purpose |
|--------|---------|
| `configure(potato_url=, api_key=, project_name=)` | Set the global client |
| `@traceable` / `@traceable(run_type=, name=, tags=)` | Trace a function (sync or async). `run_type`: `chain` (default), `llm`, `tool`, `retriever` |
| `trace(name, run_type=...)` | Context-manager form: `with trace("step"): ...` |
| `set_outputs({...})` | Set/merge outputs on the current run |
| `add_metadata(**kw)` | Attach extra metadata (e.g. token usage) to the current run |
| `current_run()` | The `Run` currently executing (or `None`) |
| `flush(timeout=30)` | Wait for pending background sends |
| `PotatoTraceClient(...)` | Construct a client explicitly (advanced) |

## OpenTelemetry interop (optional)

If your stack emits OpenTelemetry spans (GenAI semantic conventions), export them
to Potato directly. `opentelemetry-sdk` is an optional extra:

```python
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from potato_trace.otel_exporter import build_exporter

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(build_exporter(project_name="my-agent")))
```

`build_exporter()` maps spans (using `gen_ai.*` attributes where present —
prompt, completion, token usage, model) to Potato run trees and submits them.
`potato_trace.otel_exporter.is_available()` reports whether `opentelemetry` is
installed.

### Live OTLP / OpenInference ingest endpoint

You don't need the Potato SDK if your agent framework already emits
OpenTelemetry. Point its OTLP/HTTP exporter at Potato and the spans become
traces. The endpoint accepts what an OTel SDK sends by default: protobuf or
JSON, gzipped or not, at the path the SDK appends to the base endpoint.

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/traces/otel
export OTEL_EXPORTER_OTLP_HEADERS="X-API-Key=<trace_ingestion.api_key>"
# The SDK posts to $OTEL_EXPORTER_OTLP_ENDPOINT/v1/traces.
```

Protobuf needs the `opentelemetry-proto` package:
`pip install "potato-annotation[otel]"`. Without it, a protobuf export is
refused with 415 and a message saying so; set
`OTEL_EXPORTER_OTLP_PROTOCOL=http/json` to send JSON instead. The decompressed
body is limited by `max_request_mb` (default 64).

You can also post an OTLP/JSON file yourself:

```bash
curl -X POST localhost:8000/api/traces/otel \
  -H "Content-Type: application/json" -H "X-API-Key: <key>" \
  -d @otlp-spans.json
# -> {"status": "accepted", "ingested": <n>, "trace_ids": [...]}
```

A JSON export with no spans returns `"ingested": 0`. Spans with no message
attributes still make a trace, with whatever turns their tool and timing
attributes give.

Messages are read from any of these, so frameworks instrumented with the OTel
GenAI instrumentations, OpenInference or OpenLLMetry (LangGraph, CrewAI,
OpenAI Agents SDK, Pydantic AI, LlamaIndex, ...) need no Potato-specific code:

| Convention | Where the messages are |
|---|---|
| OTel GenAI, current | `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, as attributes or on the `gen_ai.client.inference.operation.details` event |
| OTel GenAI, earlier | `gen_ai.user.message`, `gen_ai.choice` and the other per-message events; `gen_ai.prompt` / `gen_ai.completion` strings |
| OpenLLMetry | `gen_ai.prompt.<i>.content`, `gen_ai.completion.<i>.content` |
| OpenInference (Arize/Phoenix) | `llm.input_messages.<i>.message.*`, `llm.output_messages.<i>.message.*`, or `input.value` / `output.value`; tools in `tool.name` / `tool.parameters`, the model in `llm.model_name` |

An `invoke_agent` span names the agent and its first user message becomes the
task. An OpenInference retriever span becomes one Retrieval turn and a typed
retrieval set with its documents, which the
[retrieval metrics](../agent-evaluation/evaluators.md#retrieval-metrics) score. `execute_tool` spans (`gen_ai.tool.name`, `gen_ai.tool.call.arguments`,
`gen_ai.tool.call.result`) become a tool call and its result. Each message is
shown once, even though every chat span repeats the conversation so far.
Token counts and the model land in the trace metadata, so they flow into
[Trace Analytics](../agent-evaluation/trace_analytics.md). The provider, the
agent name and `gen_ai.conversation.id` are recorded in the metadata too.

An SDK exports spans in batches as they finish, so one trace often arrives in
several requests, the agent span last. Each later batch is merged into the
trace by span id and the item is updated in place; annotations already made on
it are kept. The spans received so far are stored under
`<task_dir>/ingested_traces/otel_spans/`, so a batch that arrives after a
restart still merges.

- Only an item that an earlier OTLP batch created is updated. A trace id that
  names any other item (one from a data file, or from the webhook) is refused
  as a duplicate, and that item is left alone.
- Once a trace has been annotated, a batch is taken only if it adds turns after
  the existing ones. Annotations refer to turns by position, so a batch that
  would change or insert earlier turns is held: the item keeps its annotated
  version, the server logs a warning, the JSON response lists the trace under
  `"held"`, and `/api/traces/status` counts it.
- Each batch re-converts the whole trace and appends it to the restart journal
  (`runtime_items.jsonl`) again. The journal grows with every batch, so a
  long-running agent exporting every few seconds makes a large journal. Raising
  the exporter's batch interval (`OTEL_BSP_SCHEDULE_DELAY`) reduces the number
  of batches.

#### Messages sent as logs

Some instrumentations record the chat span with no message content and send
the messages as OTLP log records instead: `gen_ai.user.message`,
`gen_ai.choice` and the other per-message events, or
`gen_ai.client.inference.operation.details`. With
`OTEL_EXPORTER_OTLP_ENDPOINT` pointed at `/api/traces/otel`, the SDK's log
exporter posts them to `/api/traces/otel/v1/logs`, which takes JSON or
protobuf, gzipped or not, with the same key.

Each record joins the span named by its `traceId` and `spanId`, and the trace
is converted again, so the conversation comes out the same whether the spans or
the logs arrive first. Records whose spans have not arrived yet are kept with
the trace's spans and wait for them (`"waiting_for_spans"` in the JSON
response). The event name is read from the record's `eventName`, or from an
`event.name` attribute for SDKs before OTLP 1.5. A record sent twice is kept
once. Records that are not GenAI events are ignored, and GenAI records with no
trace or span id are counted under `"skipped"`.

#### Where a trace came from

Each item from this endpoint records `metadata.source: otel`,
`metadata.original_id` (the trace id) and `metadata.span_id` (the root span).
That makes OTel traces count as ingested traces for
[curating a dataset](../agent-evaluation/datasets_and_experiments.md)
(`import_traces` with `"source": "otel"`) and lets
[write-back](../agent-evaluation/trace_writeback.md) send annotators' verdicts
back to the collector.

An agent that an [experiment run](../agent-evaluation/datasets_and_experiments.md#running-an-agent)
called receives the run's trace context (`traceparent`). When it exports its
spans here under that trace id, the item also records
`metadata.experiment_run` (experiment, example and run), and the experiment's
result for that example (`GET /datasets/api/experiments/<id>`) names the item
in `trace_item`, so a scored run and the trace annotators read find each
other.

### Masking personal data on arrival

```yaml
trace_ingestion:
  enabled: true
  api_key: <secret>
  pii_redaction:
    enabled: true
    categories: [email, phone, card]   # default: all
```

Personal data in a trace is masked before anything is stored: the item that
annotators see, `ingested_traces/`, the OTel span store and the restart
journal. The ids that link a trace together (trace, span, run and tool call
ids) and timestamps are left alone; they are often long runs of digits that a
card or phone pattern would otherwise match. Ids an application sets, such as
`user.id`, `enduser.id` or `session.id`, are masked like any other text.
Masking applies to traces as they arrive: traces ingested before it was turned
on stay as they were in `ingested_traces/`, the span store and the journal. The item records how many of
each kind were masked under `pii_redaction`. Masking is off by default, because
a task that judges how an agent handles personal data needs to see it. The same
patterns as [judge-prompt masking](../agent-evaluation/evaluators.md#personal-data-in-judge-prompts)
are used.

## Payload format

The SDK emits the LangSmith-format run payload (`{"runs": [...], "project_name"}`)
that Potato's webhook already normalizes — so no server-side configuration is
needed beyond enabling trace ingestion:

```yaml
trace_ingestion:
  enabled: true
  api_key: ""    # set a key in production; the SDK sends it as a Bearer token
```

## Related

- [Agent trace annotation](../agent-evaluation/agent_traces.md)
- [Datasets & Experiments](../agent-evaluation/datasets_and_experiments.md)
- [LangChain callback](langchain_integration.md) — the framework-specific alternative
- Example: `examples/agent-traces/sdk-capture/`
