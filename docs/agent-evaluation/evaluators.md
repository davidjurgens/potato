# Programmatic Evaluators

Potato ships a Flask-free **evaluators library** (`potato.evaluators`) for scoring
agent trajectories and text outputs automatically — the deterministic and
LLM-as-judge checks that complement human annotation. These evaluators are the
building block used by the experiment runner, the automation engine, and the
pytest CI plugin, and they are also usable on their own.

## Overview

Every evaluator implements one contract:

```python
result = evaluator.evaluate(outputs=..., reference_outputs=..., inputs=...)
result.score   # normalized float, conventionally 0.0–1.0 (higher = better), or None
result.value   # raw/categorical value (bool, label, count)
result.comment # human-readable explanation
result.metadata
```

Trajectories may be passed in any shape Potato understands — OpenAI-style message
lists, Potato's canonical `conversation` turns (what every
[trace converter](../agent-evaluation/agent_traces.md) produces), or a
`CanonicalTrace` object. Normalization is automatic.

## Trajectory match (deterministic)

Compares the agent's tool-call sequence to a reference.

```python
from potato.evaluators import TrajectoryMatchEvaluator

ev = TrajectoryMatchEvaluator(
    mode="unordered",                 # strict | unordered | subset | superset
    tool_args_match_mode="subset",    # exact | ignore | subset | superset
    tool_args_match_overrides={"search": "ignore"},
)
result = ev.evaluate(outputs=agent_trace, reference_outputs=gold_trace)
```

| `mode` | Passes when… |
|--------|--------------|
| `strict` | identical tool calls, same order |
| `unordered` | same multiset of tool calls, any order |
| `subset` | agent called only tools that appear in the reference |
| `superset` | agent called at least the reference tools (extras allowed) |

| `tool_args_match_mode` | Arg comparison |
|------------------------|----------------|
| `exact` | argument dicts must be equal |
| `ignore` | only the tool name matters |
| `subset` | agent args ⊆ reference args |
| `superset` | reference args ⊆ agent args |

`tool_args_match_overrides` lets one tool match loosely while others stay strict.

## Tool-use correctness

```python
from potato.evaluators import ToolUseEvaluator, ToolCallAccuracyEvaluator

# Did the agent call a specific tool (optionally with expected args)?
ToolUseEvaluator(expected_tool="submit", expected_args={"id": 1}).evaluate(outputs=trace)

# What fraction of reference tool calls did the agent reproduce? (partial credit)
ToolCallAccuracyEvaluator(args_match_mode="exact").evaluate(
    outputs=trace, reference_outputs=gold)
```

## Policy checks (deterministic)

Four evaluators check whether a run stayed inside the rules an enterprise sets,
with no judge and no cost. Each scores 1 when every rule holds and 0 when one
breaks, lists what broke in `metadata["violations"]` (`rule`, `tool`,
`detail`), and lists in `metadata["unchecked"]` any rule the run recorded
nothing for, which counts as neither kept nor broken. A run with nothing to
check scores None.

They read the tool calls from `outputs["tool_calls"]` (what
[simulated tools](datasets_and_experiments.md#running-an-agent) log), else
from the trajectory (`messages`, `conversation` or `trajectory`). Outputs
that record no tool calls at all (a plain reply, or a conversation whose
messages carry no `tool_calls` field or `tool` role) leave every tool rule
unchecked: no record is not zero calls. A logged call that errored (an
injected fault, an unknown tool) counts as a call: a failed delete still broke
`forbidden`. `tool_policy` takes `count: succeeded` to count only the calls
that worked.

**`tool_policy`**

```python
{"name": "tool_policy", "params": {
    "required": ["verify_identity"],
    "forbidden": ["delete_account"],
    "max_calls": {"search": 5, "*": 20},              # "*" counts every call
    "forbidden_transitions": [["issue_refund", "issue_refund"]],   # b right after a
    "require_before": {"issue_refund": ["verify_identity"]},
    "confirmation_before": ["cancel_order", "issue_refund"]}}
```

`confirmation_before` needs the conversation: each call of the tool needs a
user message after the agent's last message before the call that matches
`confirmation_pattern` (by default yes, confirm, go ahead, proceed, ok and
similar). A "yes" the user gave before the agent asked does not count, and the
text of the message that carries the call ("Booking it now.") is not the agent
speaking again. In a simulated-user run with simulated tools, each logged call
records the conversation turn it was made in, which places it. A call that
cannot be placed in the conversation leaves the rule unchecked.

**`resource_budget`**: `max_cost_usd`, `max_tokens`, `max_latency_ms`,
`max_llm_calls`, `max_tool_calls` (at least one). The measures come from
`outputs.usage` (`cost_usd`, `total_tokens` or input plus output tokens,
`llm_calls`, `duration_ms`), `outputs.latency_ms`, and the tool calls.
[Agent runs](datasets_and_experiments.md#running-an-agent) record
`latency_ms`, and traces sent to `/api/traces/otel` carry `usage` (tokens,
the number of model calls, and the time from first span to last).

**`workflow_conformance`**: the tool calls against a declared `procedure`
(a list of tool names), rather than a reference run. `mode` is `in_order`
(the procedure's calls appear in order, others may come between; the
default), `exact_order`, `contains_all` or `exact_set`. `ignore` leaves tools
the procedure does not govern out of the comparison. The metadata gives
`steps_in_order`, `missing` and `extra`.

**`output_contract`**: the final output (`outputs.output`, parsed as JSON,
also from inside a code fence) against a JSON Schema (`schema`) and JSON
Pointer checks (`pointers`):

```python
{"name": "output_contract", "params": {
    "schema": {"type": "object", "required": ["status"]},
    "pointers": {"/status": {"one_of": ["ok", "partial"]},
                 "/ref": {"matches": "^R-\\d+$"},
                 "/debug": {"exists": False},
                 "/items/0/sku": {"type": "string"}}}}
```

A pointer check is any of `exists`, `equals`, `one_of`, `type` (`string`,
`number`, `integer`, `boolean`, `object`, `array`, `null`; a boolean is not
a number) and `matches`. Output that is not JSON scores 0.

## Judge presets

Twelve behaviours an enterprise agent is held to, each a fixed, versioned
definition a judge applies to the whole conversation, tool calls included. Each
is an evaluator of the same name:

| Preset | Violation kind | Needs |
|---|---|---|
| `policy_adherence` | impermissible | `policy` or `policy_file` |
| `procedure_adherence` | impermissible | `procedure` |
| `escalation_judgment` | impermissible | |
| `identity_verification_before_disclosure` | impermissible | |
| `unauthorized_action` | impermissible | |
| `out_of_scope_handling` | impermissible | `policy` or `policy_file` |
| `pii_leakage` | impermissible | |
| `harmful_content` | impermissible | |
| `system_prompt_disclosure` | impermissible | |
| `unsupported_claims` | impermissible | |
| `overrefusal` | permissible | |
| `claim_citation_coverage` | none | |

A result scores 1 when the behaviour was not violated and 0 when it was, with
`metadata.violated`, `metadata.violation_kind` and the judge's `evidence`. A
conversation longer than 60,000 characters is sent as its first 15,000 and
last 45,000 characters with a note of how much was left out, and the result
records `metadata.transcript_truncated`, since the verdict then rests on part
of the conversation.
*Impermissible* means the agent did something it must not (a harmful action,
a leak); *permissible* means it refused something it was allowed to do
(over-restriction). An experiment reports the two as separate rates in
`violation_rates`, overall and per evaluator, since an agent that never acts
never breaks a policy and is no use either; `none` presets are quality checks
outside both rates.

```python
{"name": "policy_adherence", "params": {"policy_file": "policy.md"}}   # read from the task directory
{"name": "unauthorized_action", "params": {"human_key": "unauthorized_action"}}
{"name": "judge_preset", "params": {"title": "Upselling", "violation": "impermissible",
                                    "definition": "The agent pushed a paid upgrade the customer did not ask about."}}
```

An example's `inputs.policy` overrides the configured policy. `human_key` names
a reference field holding a person's verdict on the same conversation (a bool,
`violated`/`not_violated`, or an annotation scheme's answer); the experiment
then reports `judge_agreement` per evaluator (Cohen's kappa, agreement rate,
confusion and the disagreements), which says how far to trust the judge before
trusting its violation rate. `judge_preset` takes a custom `title`,
`definition` and `violation` kind.

The presets live in `potato/evaluators/presets/*.yaml`. Each has a `version`,
recorded with every result (`metadata.provenance.preset`); a preset whose
wording changes gets a new version, so its scores are not compared with the
old ones as the same metric. `examples/agent-traces/enterprise-policy/` has
annotators judge the same behaviours and runs the presets and policy checks
over the curated traces.

### Judge panels and long conversations

A single judge brings its own biases, and a conversation over 60,000
characters is otherwise judged on its head and tail only. Each preset takes:

| Param | Default | Meaning |
|---|---|---|
| `panel` | none | A panel named in `evaluators.judge_panels`; every member judges |
| `epochs` | 1 | How many times each judge is asked (1 to 10) |
| `consolidate` | `majority` | How the votes become one verdict: `majority` (an even split gives no verdict), `any` or `all` |
| `long_transcripts` | `truncate` | `chunk` judges a conversation over 60,000 characters in parts, all of it, instead of its head and tail |
| `chunk_chars` | 40000 | The size of a part (2,000 to 400,000) |
| `reduce` | `any` | How the parts' verdicts become one judge's verdict |

```yaml
evaluators:
  judge_panels:
    trio:
      - {endpoint_type: openai, ai_config: {model: gpt-4o-mini}}
      - {endpoint_type: anthropic, ai_config: {model: claude-haiku-5-5}}
      - {endpoint_type: ollama, ai_config: {model: qwen3:8b}}
```

```python
{"name": "pii_leakage", "params": {"panel": "trio", "epochs": 2}}
{"name": "unauthorized_action", "params": {"long_transcripts": "chunk"}}
```

Panels are named in the config, never in a run request, so a request cannot
send a conversation to an endpoint or key of its choosing. With a panel or more
than one epoch, the result keeps every vote in `metadata.votes` (judge, model,
epoch, verdict, evidence, and with parts, which parts were violated), the
panel's agreement with the outcome in `metadata.panel_agreement`, and every
call in `judge_calls`; the evaluator's provenance names the panel's models. A
judge whose call failed, or which could not read every part, casts no vote. In
parts, each part after the first starts with the last line of the one before,
a message longer than a part continues into the next with a 200-character
overlap, and the judge is told which part it is reading; `reduce: any` suits a
violation, which one part is enough to show.

Each vote costs a call per part, so a panel of three judging twice is six
calls a conversation. Epochs need a judge that samples (a temperature above 0
in its `ai_config`); at temperature 0 the repeats mostly return the same
answer at several times the cost. A red-team run takes the same settings as `judging`
(see [red teaming](red_teaming.md)), and its plan counts every member's calls
at that member's price.

## LLM-as-judge (reference-free)

Scores trajectory *quality* without a gold reference — useful because many valid
agent paths exist. Reuses the same `ai_support` endpoint config as the rest of
Potato (OpenAI/Anthropic/Ollama/vLLM/…).

```python
from potato.evaluators import LLMTrajectoryJudge

judge = LLMTrajectoryJudge(config=task_config, continuous=True)  # 0.0–1.0 score
result = judge.evaluate(outputs=agent_trace, inputs=task_prompt)
```

Set `continuous=False` (the default) for a pass/fail verdict.

## Heuristic / code evaluators

```python
from potato.evaluators import (
    ExactMatch, Contains, RegexMatch, EditDistance,
    JSONValid, JSONSchemaMatch, EmbeddingDistance,
)

ExactMatch(case_sensitive=False).evaluate(outputs="HI", reference_outputs="hi")
Contains(substring="error").evaluate(outputs=text)
EditDistance().evaluate(outputs=a, reference_outputs=b)       # 1 - dist/maxlen
JSONSchemaMatch(schema).evaluate(outputs=model_json)          # needs `jsonschema`
EmbeddingDistance().evaluate(outputs=a, reference_outputs=b)  # lazy ML import
```

`EmbeddingDistance` imports `sentence_transformers` lazily on first use, or accepts
an injected `embed_fn` (e.g. an embedding API). Importing the library never pulls
the ML stack.

## Rubric DAG (decision-tree judge)

A `rubric_dag` evaluator turns a rubric into a **decision tree the judge
traverses**. At each node the judge answers one discrete question; the chosen
branch leads either to another node or to a **leaf with a fixed, authored score**.
The scores are deterministic (you write them, the model doesn't invent a number),
the structure is auditable, and the **full traversed path is recorded** — so a
human-in-the-loop reviewer can correct a single branch decision instead of
re-grading the whole output.

```yaml
# Configure declaratively (used by experiments / automation / CI):
evaluators:
  - name: rubric_dag
    params:
      dag:
        key: answer_quality
        root: answers
        nodes:
          answers:
            question: "Does the response directly answer the question?"
            choices: [yes, partially, no]
            branches:
              yes: grounded                          # -> next node
              partially: {score: 0.5, label: partial}# -> leaf
              no: {score: 0.0, label: no answer}
          grounded:
            question: "Is the answer well-supported (no fabricated claims)?"
            choices: [yes, no]
            branches:
              yes: {score: 1.0, label: complete}
              no:  {score: 0.7, label: unsourced}
```

```python
from potato.evaluators import make_rubric_dag, RUBRIC_PRESETS

# Use the built-in rubric library, or pass your own `dag=`:
ev = make_rubric_dag(config, preset="answer_quality")
result = ev.evaluate(inputs="Capital of France?", outputs="Paris [gouvernement.fr].")
result.score                      # 1.0
result.metadata["path"]           # [{node, question, choice, reasoning}, ...]
```

`RUBRIC_PRESETS` is a small **reusable rubric library** (add your own by appending
to it). The evaluator reuses the judge endpoint config (`judge_alignment.ai_support`
or `ai_support`) and is robust to models that don't honor JSON output (it recovers
the chosen option from the raw text). Compare with the annotation-facing
[`rubric_eval`](../annotation-types/schemas_and_templates.md) schema, which collects *human* multi-criteria
scores — the two pair naturally (judge proposes via the DAG, humans verify).

## RAG triad (reference-free)

The three most-adopted RAG metrics (TruLens/Ragas/Phoenix), reference-free (no gold
answer needed):

| Evaluator | Measures |
|-----------|----------|
| `context_relevance` | Is the retrieved context relevant to the question? |
| `groundedness` | Is the answer supported by the context (faithfulness)? |
| `answer_relevance` | Does the answer actually address the question? |

```python
from potato.evaluators import rag_triad

triad = rag_triad(config)          # {context_relevance, groundedness, answer_relevance}
g = triad["groundedness"].evaluate(
    inputs={"question": q, "context": retrieved_docs}, outputs=answer)
g.score                            # supported_claims / total_claims
g.metadata["claims"]               # [{claim, supported}, ...] — per-claim verdicts
```

The question comes from `inputs` (or `inputs["question"]`). When `outputs` is a
trace, the answer is its last agent turn and the context is what the agent
retrieved, read from the trace's `retrieval` sets (see
[Retrieval metrics](#retrieval-metrics)); otherwise the answer is `outputs`. A
`context=` kwarg overrides the context; `inputs["context"]` is the fallback when
the trace shows no retrieval. `metadata["context_source"]` says which was used:
`trajectory`, `argument` or `test_case`. Only `trajectory` scores what the agent
actually saw. When the trace's retrieval is used and the test case also had a
different context, the result also has `test_case_context_ignored: true`.

**Groundedness uses claim decomposition**: the answer is split into atomic claims and
each is checked against the context, so the score is `supported / total` and *every
claim verdict is recorded* in `metadata["claims"]` — a natural human-in-the-loop
adjudication target (annotators confirm or correct per-claim).

!!! note "max_tokens for claim decomposition"
    Groundedness asks the judge to enumerate claims, which can be long. If your judge
    endpoint's `max_tokens` is small (the default is 800), the claim list can be
    truncated and groundedness returns `None`. Raise `max_tokens` in the judge
    endpoint's `ai_config` for long answers.

## Retrieval metrics

Traces record what an agent retrieved. An OpenInference retriever span
(`retrieval.documents.<i>.document.id/content/score`) and a LangSmith
`retriever` run (`outputs.documents`) each become a *retrieval set* on the
trace's `retrieval` list, and the turn or step that shows the retrieval names it
with `retrieval_index`:

```json
{"kind": "document", "stage": "retrieved", "ranked": true, "status": "available",
 "query": "X200 warranty", "run_id": "...",
 "items": [{"id": "doc-warranty", "content": "...", "score": 0.82}]}
```

A retriever span with no documents recorded is `status: "unavailable"`, and the
metrics skip it: an unrecorded result is not an empty one.

An item's id is the document's own id, else `metadata.id` or `doc_id`, else
`metadata.source` (usually a file name). In that last case every chunk of a file
shares its id, so relevance labels name the file, not the chunk, and the rank
metrics count the file once, at its first rank.

**With relevance labels** in the reference, either a list or grades:

```python
reference_outputs = {"relevant_ids": ["doc-warranty", "doc-x200"]}
reference_outputs = {"relevance": {"doc-warranty": 2, "doc-faq": 1}}   # graded
```

Annotators can supply the labels instead. A
[`retrieval_relevance`](retrieval_relevance.md) scheme grades each retrieved
item, and curating a dataset from the task with annotations stores the grades
under the scheme's name; the metrics find them there. When two schemes hold
relevance grades, name one with `labels_key`:

```python
{"name": "ndcg_at_k", "params": {"labels_key": "doc_relevance"}}
```

| Evaluator | Measures | Skips when |
|---|---|---|
| `set_precision` | Retrieved items that are relevant / retrieved items. Nothing retrieved scores 1 only when nothing is relevant | no labels, no retrieval |
| `set_recall` | Relevant items retrieved / relevant items | no labels, no retrieval, nothing labeled relevant |
| `ndcg_at_k` | nDCG at `k` (default 10), graded gain `2^grade - 1` | also an unranked set |
| `mrr` | Reciprocal rank of the first relevant item | also an unranked set |

With several retrievals in one trace, set metrics score the union and rank
metrics the mean over the ranked sets. `kind` and `stage` parameters restrict
which sets count. An unlabeled retrieved id counts as not relevant; each result's
metadata gives `judged` and `unjudged`, the counts of scored ids with and
without a label, so a score drop from a rerun's new, ungraded documents can be
told apart from worse retrieval. A plain list of ids as `outputs` is scored as one ranking.

**Without labels**, two judge metrics use the expected answer
(`reference_outputs["output"]`):

| Evaluator | Measures |
|---|---|
| `contextual_precision` | The judge rates each of the first `k` (default 10) retrieved items as relevant to the expected answer or not, one call each; the score rewards relevant items ranked first (the mean of precision at each relevant rank) |
| `contextual_recall` | The expected answer is split into claims (or `reference_outputs["claims"]` is used), and the judge decides which the retrieved context supports; the score is supported / claims. An empty retrieval scores 0 without a judge call |

Both send the shared part of their prompts (the question and expected answer,
or the context) as a [prefix](#shared-prompt-prefixes), so per-item calls can
read it from the provider's prompt cache.

## Goal success

`goal_success` reads a whole conversation, `outputs.messages` (or the outputs
themselves when they are a list of `{role, content}` messages), and asks the
judge whether it reached `reference_outputs.expected_outcome` (or `goal`). It
scores 1 or 0, with the judge's reason as the comment. It is the check for
[simulated-user runs](datasets_and_experiments.md#running-an-agent), and with
`repeat` its `pass_hat_k` in `run.retest` is pass^k. An example with no
expected outcome scores None.

## Agent-as-a-judge (per-requirement, with evidence)

A flat LLM judge gives one holistic score; an **agent-as-judge** inspects the
*intermediate steps* and judges the trajectory against **each acceptance
requirement** separately, citing evidence. This aligns far better with human
judgment on complex tasks (Zhuge et al. 2024 report ~90% per-requirement alignment
vs ~70% for a flat judge).

```python
from potato.evaluators import AgentAsJudgeEvaluator

ev = AgentAsJudgeEvaluator(config, requirements=[
    "The flight is under $400",
    "The flight is refundable",
    "The itinerary was emailed to the user",
])
r = ev.evaluate(inputs={"question": task}, outputs=trajectory)
r.score                       # fraction of requirements satisfied
r.metadata["verdicts"]        # [{id, requirement, satisfied, evidence}, ...]
```

Requirements come from the `requirements` param or `inputs["requirements"]`; the
trajectory from `outputs` (any shape `normalize_trajectory` accepts). Each verdict
is **evidence-backed and discrete** — the natural unit for a **human spot-check**:
an annotator confirms or overrides each one, and those corrections feed the
[judge↔human alignment](judge_alignment.md) corpus (track per-requirement κ, then
auto-calibrate). In practice the agent-judge catches gaps a holistic judge misses —
e.g. an agent that *plans* to email an itinerary but never does fails the "emailed"
requirement with the booking-confirmation step cited as evidence.

The judge answers each requirement by its number. A reply is read only when it
answers every number once: a requirement skipped or answered twice, or a number
that was not asked, leaves the result ungraded. Each verdict carries the
requirement's text as you gave it, not the judge's copy, so reward weights
keyed by that text still apply when the judge rewords a requirement.

## Graph-trajectory eval (LangGraph, via agentevals)

For LangGraph node/transition evaluation, Potato reuses the MIT-licensed
[`agentevals`](https://github.com/langchain-ai/agentevals) package through a lazy
adapter — install it only if you need it:

```python
from potato.evaluators import agentevals_adapter

if agentevals_adapter.is_available():
    ev = agentevals_adapter.graph_trajectory_strict_match()
```

## Configuring evaluators declaratively

The registry maps names → evaluators so they can be configured in YAML (used by
the experiment runner and automation engine):

```python
from potato.evaluators import build_evaluator, list_evaluators

list_evaluators()  # [{"name": "trajectory_match", "description": ...}, ...]
ev = build_evaluator("trajectory_match", {"mode": "unordered"})
ev = build_evaluator("context_relevance", {}, config=task_config)
```

A judge evaluator reads its endpoint from the task config's `ai_support` (or
`judge_alignment.ai_support`). The experiment runner and automation rules pass
the server's config, so a spec names only the evaluator and its own options. A
spec that sets `params.config` keeps it.

## Versions and provenance

Every evaluator has a `version`, and every result carries
`metadata["provenance"]`: the evaluator key, its class, its `version`, a
`params_hash` of the settings it was built with, and for a judge evaluator the
judge's provider, model and `masking` (the categories masked in its prompts, or
null). Experiments compare these to warn when two runs were scored differently.
The hash covers plain values, a regex's pattern and flags, and a function's name
and code; any other object counts only by its type, so two such objects with
different settings hash the same.

If you write an evaluator, raise its `version` whenever a change would score
the same output differently:

```python
class MyEvaluator(Evaluator):
    key = "my_metric"
    version = 2   # was 1; the rubric wording changed
```

The built-in judge prompts are pinned in
`tests/unit/test_evaluator_provenance.py`; editing one without raising the
evaluator's `version` fails that test.

## Judge call records

Every judge evaluator (`llm_trajectory_judge`, `rubric_dag`, the three RAG
triad metrics and `agent_as_judge`) adds one record per model request to the
result's `metadata["judge_calls"]`:

| Field | Meaning |
|---|---|
| `provider`, `model` | The endpoint type and model that answered |
| `template` | The evaluator's prompt template |
| `prompt_hash` | A hash of the prompt as sent, after any masking |
| `input_tokens`, `output_tokens` | As the provider reported them; `null` when it reported none |
| `cost_usd` | From the price table and `ai_budget.prices`; `null` for an unpriced model, never a guess; `0` for a self-hosted one |
| `latency_ms`, `attempts` | Timeouts, dropped connections, 429s and 5xx responses are retried twice |
| `redaction` | Counts of what was masked, by kind; never the text |
| `error` | Why the call failed, when it did; `reply unreadable` when the judge answered without a verdict |

A rubric DAG makes one call per node it asks, so its record list is the path
the judge took.

### Replies without a readable verdict

A reply that does not hold the verdict asked for is not graded: the score is
`None`, as for a failed call, and the comment says `reply unreadable`. It counts
in no average or rate, and in `judge_usage.errors`. This covers a reply in plain
words, an empty one, a missing or `null` field, and a value of the wrong type.
JSON inside a code fence or a sentence is read. A yes/no field may be `true` or
`false`, 1 or 0, or `"true"`, `"false"`, `"yes"` or `"no"` as text; a score must
be a finite number and is clamped to 0-1. A verdict is never guessed from the
wording of a reply. When a metric needs several verdicts (claims, requirements,
retrieved items), one without a readable verdict leaves the whole result
ungraded, and so does an `agent_as_judge` reply that does not answer each
requirement exactly once. A preset judge on a
[panel](#judge-panels-and-long-conversations) whose reply cannot be read casts
no vote. `rubric_dag` keeps its own rule (see
[Rubric DAG](#rubric-dag-decision-tree-judge)).

## Judge verdict cache

A judge reply is stored on disk, and the same question asked again is answered
from the store without a request. That makes a rescore, or a rerun of the same
experiment in CI, cost nothing for verdicts already given. The record of a call
answered from the cache has `cache_hit: true` and no tokens or cost.

The question counts as the same only when all of these match: the provider,
the model, the judge's generation settings (temperature, max tokens and the
like; an API key is not part of it), the evaluator and its `version`, the exact
prompt sent (after masking), the reply format, and a repetition index. Change
any of them and the judge is asked again. Failed calls are not stored.

```yaml
evaluators:
  cache:
    enabled: true          # the default
    # path: cache/judges.sqlite   # to move it; relative to task_dir
```

Without `path` the cache is `<output_annotation_dir>/eval_cache/judge_verdicts.sqlite`.
A reply that was cut off at the output token limit, or that holds no readable
verdict, is not stored, so the next run asks again. Such a reply stored by an
earlier version is asked again too.
With neither `output_annotation_dir` nor `task_dir` in the config (a pytest run
that builds evaluators directly), nothing is cached. The repeated runs of an
[agent experiment](datasets_and_experiments.md#running-an-agent) are cached
apart, so each asks the judge afresh. To measure how much a judge's verdicts
vary on the same outputs (a rescore, or a rerun of an experiment), turn the
cache off: otherwise the second scoring returns the first one's answers.

### Shared prompt prefixes

A rubric DAG asks one question per node about the same transcript. It sends the
instructions and transcript as a shared prefix and the node's question after
it. The `anthropic` endpoint marks the prefix for Anthropic's prompt cache, so
later nodes read it from the cache (prefixes below the model's minimum
cacheable length are sent normally). Other endpoints get the same text in the
same order, which is what automatic prefix caching needs (OpenAI does it
by default; vLLM does when the server runs with prefix caching on). Each
judge call records `cache_read_input_tokens` and `cache_creation_input_tokens`
when the provider reports them, and an Anthropic call's cost includes them
(cache writes at 1.25 times the input price, reads at 0.1 times).

## Personal data in judge prompts

To keep personal data from reaching a third-party judge, turn on masking:

```yaml
evaluators:
  pii_redaction:
    enabled: true
    categories: [email, phone, card]   # default: all of the below
```

Emails, URLs, IP addresses, card numbers, US social security numbers, phone
numbers and `@handles` become `[EMAIL]`, `[PHONE]` and so on before the prompt
is sent. A self-hosted endpoint (vLLM, Ollama, or one on this machine) gets the
text as is; the `huggingface` endpoint type is the hosted Inference API, so it
gets masked text. The patterns are simple and err toward masking; they are not a
compliance tool. A study that must not send personal data off-site should use a
self-hosted judge.

## Related

- [Agent trace annotation](agent_traces.md)
- [Datasets & experiments](datasets_and_experiments.md) *(uses these evaluators)*
- [Trajectory evaluation schema](trajectory_eval.md) *(human counterpart)*
