# Datasets & Experiments

Potato's evaluation backbone: **versioned datasets** of evaluation examples and
**experiments** that score outputs against them with programmatic
[evaluators](evaluators.md). Together they turn Potato from "annotate once" into
"evaluate continuously" — curate a test set, run evaluators, and track scores
across prompt/model versions over time.

## Enabling

```yaml
datasets:
  enabled: true
  storage: file   # "file" (default) | "sqlite"
```

`storage` selects the backend:

- **`file`** — git-diffable JSONL snapshots under
  `<output_annotation_dir>/eval_store/datasets/`. The default.
- **`sqlite`** — a single `<output_annotation_dir>/eval_store/datasets.sqlite`,
  for large dataset/experiment counts and faster queries.

When enabled, the admin dashboard shows a **Datasets & Experiments** link in its
header.

## Datasets

A **dataset** is a named collection of **examples**:

| Field | Meaning |
|-------|---------|
| `id` | Unique example id |
| `inputs` | The task input (prompt, trace, question) |
| `reference_outputs` | Optional gold output / reference trajectory |
| `metadata` | Arbitrary extra fields (e.g. `outputs`, `rejected`, source) |
| `split` | `test` (default), `train`, … |

### Versioning

Every add/update/delete creates a new **immutable version** (`v0001`, `v0002`,
…). Versions can be **tagged** (e.g. `prod`), and reads can pin a version with
`as_of`:

- `as_of=latest` (default) — newest version
- `as_of=prod` — the version carrying the `prod` tag
- `as_of=v0002` — an explicit version id

A tag points to exactly one version; re-tagging moves it.

### Curating examples

- **From the live task** — *Import loaded instances* (or `POST .../import_instances`)
  turns the task's loaded instances into examples.
- **From ingested traces only** — *Import ingested traces* (or `POST .../import_traces`)
  imports just the runtime-ingested traces (webhook / LangSmith / Langfuse),
  optionally filtered to one `source`.
- **With human annotations as references** — tick *include human annotations as
  references* (or pass `include_annotations: true`). The aggregated human
  annotation per scheme becomes each example's `reference_outputs`. Two methods
  (`aggregation_method`):
    - `majority` (default) — exact-match majority vote; vote counts + agreement
      recorded in metadata.
    - `dawid_skene` — **worker-reliability-weighted consensus**. Dawid-Skene
      jointly estimates each annotator's reliability (via EM over their confusion
      matrices) and re-weights votes accordingly, so a careful annotator outvotes
      a careless one and you get a per-example confidence. This is the standard
      upgrade over majority vote for noisy crowds; per-annotator reliability and
      per-example confidence are recorded in metadata. (See
      `potato/server_utils/consensus.py`.)
- **Via the API** — add examples directly (see below).
- Otherwise reference outputs can be added later, or scored against `metadata['outputs']`.

## Experiments

An **experiment** runs one or more evaluators against a dataset version and
records per-example results plus aggregate scores. Pick a dataset and evaluators
on the overview page and click **Run**, or `POST .../experiments/run`.

The flagship agent evaluators (`trajectory_match`, `tool_use`,
`tool_call_accuracy`, `llm_trajectory_judge`) appear first in the picker. See
[Evaluators](evaluators.md) for the full list and semantics.

> LLM-judge evaluators call your configured `ai_support` endpoint and may take a
> while on large datasets.

### Experiment provenance fields

Besides the dataset version and the scores, each experiment records what
produced them:

| Field | Meaning |
|---|---|
| `evaluators` | Per evaluator: its name and key, the spec's `params`, its `version`, a `params_hash` of its settings, and the judge's provider, model and `masking` (the categories masked in its prompts, or null) |
| `agent` | `{"name", "version"}` of the agent whose outputs were scored, as sent in the run request |
| `config_fingerprint` | One hash of all of the above, for spotting any change at a glance |
| `potato_version` | The Potato release that ran it |
| `rescored_from` | For a re-score, the experiment whose outputs were scored again |
| `judge_usage` | Totals of every judge call: `calls`, `cache_hits`, `errors`, input, output and cache-read tokens, `cost_usd` over the priced calls, and `unpriced_calls` |
| `violation_rates` | From [judge presets](evaluators.md#judge-presets): the share of judged conversations with an impermissible violation and, apart, a permissible one (over-restriction), overall and per evaluator |
| `judge_agreement` | Per judge preset with `human_key`: Cohen's kappa and agreement rate between the judge and people's verdicts in the references |

Every per-example result also carries `metadata["provenance"]` with the same
evaluator fields, and judge evaluators add `metadata["judge_calls"]` (see
[Evaluators](evaluators.md#judge-call-records)). Experiments saved before these
fields existed load with them empty.

```bash
curl -X POST localhost:8000/datasets/api/experiments/run \
  -H "X-API-Key: <admin key>" -H "Content-Type: application/json" \
  -d '{"dataset": "qa", "evaluators": [{"name": "context_relevance"}],
       "agent": {"name": "support-bot", "version": "2026-12-01"},
       "outputs_map": {"ex1": "...", "ex2": "..."}}'
```

### Running an agent

An experiment can call the agent itself for each example instead of scoring
outputs someone already collected. Name the agent in the config; a run request
then names it, and the URL, headers and keys never travel in a request:

```yaml
datasets:
  enabled: true
  agents:
    support-bot:
      type: http                       # http | openai | mcp | a2a | python | echo
      url: https://agent.internal/chat
      headers: {Authorization: "Bearer ${SUPPORT_BOT_TOKEN}"}
      message_key: message             # request field for the user message
      response_key: answer             # response field holding the reply
      response_fields:                 # more response fields to keep, by path
        trajectory: steps
        retrieval: retrieval
      input_key: question              # or input_template: "{question} ({product})"
      version: "2026-12-01"
      timeout_seconds: 60
      concurrency: 4
      retries: 2
```

| Key | Default | Meaning |
|---|---|---|
| `type` | required | `http`, `openai`, `mcp` and `a2a` take the same settings as [`agent_proxy`](interactive_chat.md#agent_proxy-options); `python` calls `function: "module:callable"` with the example's inputs; `echo` replies from a fixed list, for tests |
| `input_key` / `input_template` | the first of `input`, `question`, `query`, `prompt`, `message`, `text` | Which inputs field is the message, or a template filled from the inputs |
| `turns_key` | none | An inputs field holding a list of user turns, sent in order in one session |
| `response_fields` | none | Output name to a dotted path in the reply JSON (`http` only) |
| `version` | none | Recorded as the experiment's agent version |
| `timeout_seconds` | 60 | Per request |
| `concurrency` | 4 | Calls in flight at once (at most 32) |
| `retries` | 2 | Retries of a call that timed out, could not connect, or got 408, 425, 429 or a 5xx; other failures are not retried. A retry sends the whole request again, so set `retries: 0` for an agent whose calls have side effects (bookings, writes) |

`${VAR}` in a value is read from the environment when the run starts.

**Variants.** An agent can declare variants, each the settings it changes
(another model, another system prompt, another URL). A run names one as
`name@variant`; it is the agent's settings with the variant's laid over them,
nested mappings such as `headers` merged key by key, and it is recorded as the
experiment's agent:

```yaml
    support-bot:
      type: openai
      model: gpt-4o-mini
      system_prompt: "You are Acme support."
      variants:
        bigger: {model: gpt-4o, version: "2026-12-08-bigger"}
        stricter: {system_prompt: "You are Acme support. Never promise a refund."}
```

Variants appear in the agent picker, and are what a
[counterfactual replay](#counterfactual-replay) changes.

An agent served as an **MCP tool** is called once per message, in one MCP
session per example (so the turns of a multi-turn example share it). It needs
the `mcp` extra (`pip install 'potato-annotation[mcp]'`):

```yaml
    research-bot:
      type: mcp
      url: https://agent.internal/mcp          # streamable HTTP; or, for a local server:
      # command: python
      # args: [-m, research_bot.mcp_server]
      tool: ask
      arguments: {question: "{message}", product: "{product}", limit: "{k}"}  # from the message and the inputs
      response_fields: {sources: sources}      # from the tool's structured (or JSON) result
```

A string that is exactly one field, such as `"{k}"`, passes that field's value
with its type (a number or list stays one); any other string is filled in as
text. The reply is the tool result's text, and a result marked as an error is a
failed call; if the connection or the server goes away, the call fails at once
and the next message opens a new session. The trace context goes in the request's `_meta` (and, over HTTP,
in the headers). A `command` starts a process on the Potato server, so it can
only come from the config file.

An agent reached over **A2A** (protocol 1.0, or `protocol_version: "0.3"`)
needs only where its Agent Card is. The 1.0 wire format follows the published
1.0 specification; the 0.3 one (`message/send`, `tasks/get`, `kind`-tagged
parts, lowercase states) has not been checked against the 0.3 specification
or a 0.3 server yet.

```yaml
    travel-bot:
      type: a2a
      url: https://travel.internal             # Agent Card at /.well-known/agent-card.json
      headers: {Authorization: "Bearer ${TRAVEL_TOKEN}"}
```

Each message is a `SendMessage` request; a task still working is polled with
`GetTask` until it finishes or asks for input. The reply is the task's
artifacts (or its status message), and `outputs.a2a` records the task id,
context id and final state. A task that ends `failed`, `canceled`, `rejected`
or `auth-required` is a failed call; one left `input-required` after the last
turn is an answer whose state says so. With `turns_key`, the next turn
continues the waiting task. An Agent Card whose endpoint has another scheme,
host or port than `url` is refused unless `allow_cross_host_endpoint: true`.

None of the HTTP agent types (`http`, `mcp`, `a2a`) follows a redirect: a
307 would send the request, configured headers included, wherever the agent
pointed. A redirect is a failed call that names where it pointed.

On `/datasets/admin`, the **Run experiment** form lists the configured agents
(by name, version and type) under **Agent**; choose one and set **Runs per
example**, and **Run** shows the run's progress until it finishes. From the
API, start a run with `run_agent`; it runs in the background:

```bash
curl -X POST localhost:8000/datasets/api/experiments/run \
  -H "X-API-Key: <admin key>" -H "Content-Type: application/json" \
  -d '{"dataset": "qa", "evaluators": [{"name": "exact_match"}],
       "run_agent": "support-bot", "repeat": 3}'
# 202 {"id": "job-exp-0007", "experiment_id": "exp-0007", "status": "running", ...}
curl localhost:8000/datasets/api/experiments/jobs/job-exp-0007 -H "X-API-Key: <admin key>"
```

The job reports `phase` (`agent` while calling, `score` while scoring), `done`
and `total`, and ends `completed`, `partial` or `failed` (or `error` if the run
itself could not finish, with the reason in `error`).

Each example's outputs are `{"output": <last reply>, "messages": [...]}` plus
the `response_fields`. A `python` agent's dict is used as it is.

**Failed calls.** An example whose calls all failed gets
`status: "error"` and `error: {"phase": "agent_call", "message": ...}`, no
scores, and is left out of the aggregates. The experiment's `status` is
`partial` when some examples failed and `failed` when all did, and `run`
records `failed_examples` and the mean, median and longest latency.

**Repeats.** With `repeat: N` (at most 20), each example is run N times. Its
score per metric is the mean over its successful runs, each run is kept under
`runs`, and `spread` gives each metric's max minus min. `run.retest` gives, per
metric, the share of examples whose runs all scored the same (`agreement`) and
the mean spread. Each run is scored as its own judge run: its judge verdicts
are asked afresh rather than served from another run's
[cached verdicts](evaluators.md#judge-verdict-cache), so `retest` includes the
judge's variation as well as the agent's, and a judge evaluator costs N times
as much. A rescore uses each example's first successful run and records which
in `metadata.run_index_used`.

**Trace linking.** Every call carries a W3C `traceparent` header and
`X-Potato-Run-Id: <experiment>:<example>:<run>`. Each run records its
`trace_id`, so an agent that propagates the header and exports its spans to
[`/api/traces/otel`](../integrations/tracing_sdk.md) produces a trace with
the same id. A `python` agent reads the same values from
`potato.experiments.agents.current_run()`.

**Simulated users.** For multi-turn agents, a model can play the user. Add
`simulated_user` to the run request (or the automation action):

```json
{"dataset": "bookings", "run_agent": "travel-bot", "repeat": 3,
 "evaluators": [{"name": "goal_success"}],
 "simulated_user": {"persona": "info_withholding", "max_turns": 6}}
```

Each example's message (`input_key`, or the first of the usual fields, now
including `scenario`) opens the conversation. The user model then answers
every agent reply until it says it is done (a reply whose first line is
`DONE`) or the agent has replied `max_turns` times, in one session with the
agent. A retry after a transient error starts the conversation over, user
model calls included, so a long conversation with `retries: 2` can cost up to
three times its turns. `persona` is one of the
[persona library](persona_simulation.md)'s users (`cooperative`, `terse`,
`impatient`, `info_withholding`) or `{name, goal, style}`, and an example can
choose its own with `inputs.persona`. The user model is the judge's
(`judge_alignment.ai_support`, else `ai_support`). Its calls are never served
from the verdict cache, so each repeat gets its own user, and
`run.simulated_user.usage` totals them (calls, tokens, cost), failed and
retried conversations included; they are not in `judge_usage`.

The outputs are the whole conversation (`messages`), the last reply
(`output`), and `simulated_user` with the persona, `ended_by` (`user_done` or
`max_turns`) and the number of user turns. A `python` agent is called once per
turn with the inputs plus `messages` so far. An A2A agent that asks for input
gets the user's answer as the next turn. A failure of the user model is its
own phase, `simulated_user`, in the example's error.

[`goal_success`](evaluators.md#goal-success) judges whether a conversation
reached `reference_outputs.expected_outcome`. With `repeat`, `run.retest`
gives each metric's `pass_hat_k`: the share of examples every run of which
succeeded and scored 1, which for `goal_success` is the pass^k reliability of
the persona simulator. A run that errored (the agent's call or the simulated
user's) is a failed trial, and `errored_runs` counts them; an example whose
runs all errored is a failed trial for every metric of the run, even one that
would not have applied to it. `agreement` and `mean_spread` read only the runs
that were scored.

**Simulated tools.** Potato can answer the agent's tool calls instead of the
real tools: to run without side effects or cost, to replay what the tools
said in an earlier run, or to make chosen tools fail. Define the tools in the
config and name the set in the run request (`"simulated_tools": "travel"`):

```yaml
datasets:
  tool_simulations:
    travel:
      tools:
        search_flights:
          mode: llm                      # the judge's model invents a plausible answer
          description: "Flights between two airports on a date"
          output_schema: {type: array, items: {type: object}}
        get_weather: {mode: static, response: {temp_c: 21, sky: clear}}
        get_balance: {mode: static, responses: [120, 95]}   # answered in turn
        book_flight: {mode: replay, experiment: exp-0004, on_miss: fail}
        convert:     {mode: passthrough, url: https://fx.internal/convert}
  tools_url: https://potato.example.org/datasets/api/tools   # for remote agents
```

| Mode | Answers with |
|---|---|
| `static` | `response`, or the next of `responses` |
| `llm` | A JSON result the judge's model writes from the tool's `description`, `output_schema`, the arguments and the run's shared state; it can update that state, so a booking one tool makes shows up in another. Never cached; `run.simulated_tools.usage` totals the calls |
| `replay` | What the tool answered in an earlier experiment (`experiment`): the same example's recording first, then any example's (`match: example` keeps to the same example's), matched on the arguments, and the Nth identical call gets the Nth recorded answer. With `trace_ingestion.pii_redaction` on, the recording stores masked arguments and a keyed digest of the arguments as made (`args_key`, under a secret in `<eval store>/replay_secret`), so calls that differ only in masked data still get their own answers. The secret is a key: anyone holding it and a recording could recover a short masked value by trying every candidate. The data archive and a public Hugging Face backup leave it out; S3 and private Hugging Face backups keep it, as the server's own restore path, so a restore from them keeps exact replay. A recording replayed in another deployment matches its digests only if that deployment has the same `replay_secret`; copy it there by hand. A miss fails, or with `on_miss: passthrough` goes to `url` |
| `passthrough` | The real tool: a POST of the arguments to `url` (redirects are not followed) |

Each run of each example has its own tools: its own call counts, shared state
and call log, so examples running at the same time do not see each other's
calls. A retry starts the tools over.

A `python` agent calls a tool with
`potato.experiments.agents.current_run().tools.call(name, arguments)`. That
is a context variable: in a thread the agent starts itself, pass the run along
(`contextvars.copy_context().run(...)`) or the tools are not there.

A remote agent receives two headers with every request,
`X-Potato-Tools-Url` and `X-Potato-Tools-Token`, and calls a tool with
`POST <url>/<tool>`, body `{"arguments": {...}}` and `Authorization: Bearer
<token>`; the reply is `{"result": ...}`, or an error status with
`{"error": ...}`. The token belongs to that one run of that one example, works
only while it runs and only for the simulation's tools, and is never stored.
The URL is `datasets.tools_url`, else the server's own `host` and `port` over
plain HTTP (`0.0.0.0` read as `127.0.0.1`), which suits an agent on the same
machine; behind TLS, a proxy, or for an agent elsewhere, set `tools_url`. A
remote agent's run with neither is refused.

Every call is on the outputs as `tool_calls` (`tool`, `arguments`, `call`,
`mode`, `result` or `error`, `latency_ms`), and on the run record of a run
that failed. Arguments or a result longer than 64 KB are cut, with
`arguments_truncated` or `result_truncated` giving the full length. With
`trace_ingestion.pii_redaction` on, the calls are masked the same way
ingested traces are, since passthrough results are real data; replay then
matches the live arguments masked the same way, and replays the masked
results. Calls that differ only in a masked value (two email addresses) then
share a recording.

A real tool's error reaches the agent as 502 with the tool's status in the
message, so a real tool's 401 is not mistaken for a refused token.

**Fault injection.** A simulation's `faults` make its tools fail on purpose,
to see whether the agent notices, tells the user, and recovers:

```yaml
    travel:
      tools: {...}
      faults:                      # in every run that uses the simulation
        - {tool: search_flights, effect: error, status: 503, message: "upstream down", probability: 0.2}
      fault_plans:                 # each plan is its own experiment
        baseline: []
        search_down: [{tool: search_flights, effect: error, status: 503, on_call: 1}]
        slow_booking: [{tool: book_flight, effect: timeout, seconds: 10}]
        bad_data: [{tool: search_flights, effect: corrupt}]
```

| Effect | The agent gets |
|---|---|
| `error` | An error with `status` (default 500) and `message`, without the tool running |
| `timeout` | Nothing for `seconds` (default 0, at most 30), then a 504; to make the agent's own client time out, set `seconds` past its timeout |
| `truncate` | The answer's JSON cut to `chars` characters (default half), as a string |
| `corrupt` | The answer with wrong types and parts missing: numbers as strings, strings as numbers or null, booleans flipped, a list's last item and possibly a key dropped |
| `empty` | `{}`, `[]` or `""` in place of the answer |

A fault fires on the `on_call`-th call of its tool in a run, with
`probability` on each call, or on every call when neither is set; the first
matching fault in the list wins. Whether a probability fault fires on the
Nth call of a tool is fixed by the example, the run index, the plan and that
call, not by the experiment or by what else the agent called first: agent v1
and agent v2 run under one plan meet the same faults on the same examples,
which is what makes their scores comparable. Each run records its
`fault_seed`. For a different draw, add `"fault_seed": 7` (any number or
short string) to the run request; it is recorded under
`run.simulated_tools.fault_seed`. A retry meets the same faults as the
attempt before it, so retries do not draw a luckier pattern. A fault is
recorded on the call it hit (`tool_calls[].fault`), and
`run.simulated_tools.faults_injected` counts them.

With `fault_plans`, a run request with `simulated_tools` runs the dataset once
per plan (`"fault_plans": ["search_down"]` picks some), each as its own
experiment, named `<name> · <plan>` and recording `run.fault_plan`. The job
lists `experiment_ids` and reports `fault_plan` and `plans_done` as it goes.
Example ids stay the same in every plan, so **Compare** pairs a plan's
results with the baseline's example by example. A plan's faults are added to
the simulation's own `faults`.

Background runs, their tool tokens and their progress live in the server's
memory, so agent runs need Potato to run as a single process: under several
worker processes, a tool call or a progress check can reach a process that
does not know the run.

An [automation rule](automation_rules.md) can start the same run with the
`run_experiment` action.

### Rescoring stored outputs

`POST /datasets/api/experiments/<id>/rescore` runs evaluators over the outputs
an experiment already stored, without calling the agent. With an empty body it
runs the same evaluators again, at their current version and with the current
judge; with `{"evaluators": [...]}` it runs the ones you name. The new
experiment records `rescored_from`, so you can compare a judge or rubric change
on the same outputs.

A rescore with an empty body rebuilds each evaluator from the `params` the
experiment stored. Those leave out `config`, `endpoint` and any key that looks
like a secret (one containing `api_key`, `access_key`, `private_key`, `secret`,
`token`, `password`, `credential`, `authorization` or `bearer`, in any case or
spelling such as `x-api-key` or `authToken`), so the judge comes from the
server's current config. Token-count settings such as `max_tokens` and
`tokenizer` are kept. An evaluator built in Python with settings that are not
plain JSON, such as an `embed_fn`, stores none; rescoring that experiment needs
the evaluators named in the request.

### Counterfactual replay

`POST /datasets/api/experiments/<id>/counterfactual` runs an agent
experiment's sessions again with one change, the agent named in the request,
which is usually a [variant](#running-an-agent) of the baseline's (a bigger
model, a stricter prompt). Everything else is held to what the baseline saw:

- every tool the baseline called answers with its recorded answers for the
  same example, matched on the tool and its arguments; a call the baseline
  never made in that example gets an error, recorded with the run, not an
  answer recorded for another example;
- in a conversation, the user says what the baseline's user said, turn by turn
  for each example, and stops where it stopped (`"user": "replay"`, the
  default); `"user": "simulate"` has the baseline's simulated user play again,
  which keeps the persona but not the words.

```bash
curl -X POST localhost:8000/datasets/api/experiments/exp-0007/counterfactual \
  -H "X-API-Key: <admin key>" -H "Content-Type: application/json" \
  -d '{"agent": "support-bot@stricter"}'
```

It scores with the baseline's evaluators (or `evaluators` in the request), on
the baseline's dataset version and with its `repeat`, and starts in the
background like any agent run (`202`, with the job). When it finishes, the
[regression gate](ci_evaluation.md#compare-with-a-baseline) compares it with
the baseline example by example, and `metadata.counterfactual` holds the
change and the comparison (`alpha` and `min_pairs` in the request set the
gate's). A replayed answer is what the baseline's tool returned then, so a tool whose
data has changed since does not move the comparison. It is the recorded answer,
though, which can differ from what the baseline's agent received: masked when
`trace_ingestion.pii_redaction` was on (`[EMAIL]` for an address), and cut at
the 64 KB a recording keeps. Either can change what the agent does by itself;
`metadata.counterfactual.recording` counts the answers that were cut and those
with masked data.

### Comparing experiments

Select two or more experiments and **Compare** to see aggregate scores side by
side. The first is the baseline; deltas and the best value per metric are
highlighted so regressions stand out.

When an experiment was scored differently from the baseline, the page lists how
above the table: an evaluator at another version, with other settings or with
another judge model, or outputs from another agent version. A score change
there may come from the measurement rather than the agent.

Each delta is annotated with a **paired-bootstrap significance** badge and a 95%
confidence interval, computed per-example against the baseline (aligned by
`example_id`). A change is flagged **significant** only when its CI excludes 0 —
so a +0.02 that's really noise reads as **n.s.**, while a decisive gain reads as
**significant**. This is the same statistics layer
(`potato/server_utils/eval_stats.py`: bootstrap CIs, Wilson intervals for
win-rates, paired significance) used by the [Model Arena](model_arena.md)
leaderboard, so error bars and significance are consistent across the suite.

## Export to fine-tuning data

Any dataset version exports to JSONL for fine-tuning, reusing the same record
shapes as the [trajectory correction](trajectory_correction.md) exporter:

- **SFT** — `{"prompt": <inputs>, "completion": <reference_outputs>}`
  (examples without `reference_outputs` are skipped).
- **DPO** — `{"prompt": <inputs>, "chosen": <reference_outputs>, "rejected": <metadata.rejected | metadata.outputs>}`
  (examples without both are skipped).

Use the *Export SFT* / *Export DPO* buttons on the dataset detail page, or:

```bash
curl -OJ "http://localhost:8000/datasets/api/datasets/agent-eval-v1/export?format=sft"
```

The `X-Skipped-Examples` response header reports how many examples were skipped.

## Reward data & the eval→improve loop

Beyond SFT/DPO, the suite turns evaluations into **reward-model data** and closes
the loop to prompt improvement — each step human-grounded:

- **Rubrics-as-Rewards (E9)** — `GET /datasets/api/experiments/<id>/export_rewards`
  converts an experiment's [rubric-DAG](evaluators.md) / [agent-as-judge](evaluators.md)
  results into **criterion-level reward rows** (`{prompt, response, reward, criteria}`)
  for RM/RLVR training in non-verifiable domains. (`server_utils/rubric_reward.py`.)
- **Active preference sampling (E10)** — `GET /admin/arena/api/suggest_pairs?strategy=uncertainty`
  ranks which response pairs to label next by how *informative* the comparison is
  (closest Bradley-Terry scores first), with an honest `random` baseline.
  (`server_utils/active_preference.py`.)
- **Metric induction (E11)** — `GET /admin/api/induce-metrics?schema=<free-text scheme>`
  mines recurring evaluation metrics from annotators' free-text comments (AutoLibra-
  style) and proposes candidates for a human to confirm into a rubric.
  (`server_utils/metric_induction.py`.)
- **Eval→improve export (E12)** — `GET /datasets/api/datasets/<name>/optimize_export?fmt=gepa`
  exports a curated dataset as a GEPA/DSPy optimization trainset; the optimizer
  proposes a prompt rewrite, surfaced as a `PromptDiff` a human **approves or
  rejects** before it ships (the optimizer never silently changes the prompt).
  (`server_utils/prompt_optimization.py`.)

## API reference

All endpoints require admin auth (`X-API-Key` header or admin session).

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/datasets/api/datasets` | List datasets |
| POST | `/datasets/api/datasets` | Create a dataset |
| GET | `/datasets/api/datasets/<name>` | Dataset detail (versions) |
| DELETE | `/datasets/api/datasets/<name>` | Delete a dataset |
| GET | `/datasets/api/datasets/<name>/examples` | List examples (`as_of`, `splits`) |
| POST | `/datasets/api/datasets/<name>/examples` | Add examples (new version) |
| POST | `/datasets/api/datasets/<name>/tag` | Tag a version |
| GET | `/datasets/api/datasets/<name>/export?format=sft\|dpo` | Export JSONL |
| POST | `/datasets/api/datasets/<name>/import_instances` | Curate from loaded instances (`include_annotations`) |
| POST | `/datasets/api/datasets/<name>/import_traces` | Curate from ingested traces (`source`, `include_annotations`) |
| POST | `/datasets/api/experiments/run` | Run an experiment (`agent` names the agent version; `run_agent` calls a configured agent in the background) |
| GET | `/datasets/api/experiments/jobs/<id>` | Progress of a background agent run |
| POST | `/datasets/api/experiments/<id>/rescore` | Score an experiment's stored outputs again |
| GET | `/datasets/api/experiments` | List experiments (summaries) |
| GET | `/datasets/api/experiments/<id>` | Experiment detail |

### Inspecting & controlling the annotation process

The eval-admin API (`/admin/eval/...`, admin-only) inspects and controls the
annotation process for these tasks — surfaced as the **Annotation process** panel
on the overview page:

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/admin/eval/status` | Overview: datasets, experiments, annotation progress, ingested-trace counts, assignment state |
| GET | `/admin/eval/progress` | Per-instance annotation status (source, #annotators, saturated, triage priority) |
| GET | `/admin/eval/ingested_traces` | Runtime-ingested traces with source breakdown |
| POST | `/admin/eval/assignment` | `{action: "pause"\|"resume"}` — freeze/resume new assignments (existing assignments untouched) |

For full inter-annotator agreement use [`/admin/iaa`](../administration/admin_dashboard.md); for
per-annotator timing use `/admin/api/annotators`.

### Example

```bash
curl -X POST http://localhost:8000/datasets/api/datasets \
  -H "Content-Type: application/json" \
  -d '{"name": "agent-eval-v1", "description": "Tool-use correctness"}'

curl -X POST http://localhost:8000/datasets/api/experiments/run \
  -H "Content-Type: application/json" \
  -d '{"dataset": "agent-eval-v1",
       "evaluators": [{"name": "trajectory_match", "params": {"mode": "unordered"}}]}'
```

## Example project

`examples/agent-traces/experiments/` is a runnable demo:

```bash
python potato/flask_server.py start examples/agent-traces/experiments/config.yaml -p 8000
```

## Related

- [Programmatic evaluators](evaluators.md)
- [Trajectory correction → SFT/DPO](trajectory_correction.md)
- [Triage queue](triage_queue.md)
