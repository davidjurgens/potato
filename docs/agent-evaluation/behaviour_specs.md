# Behaviour Specs

An agent's system prompt is full of rules: "verify the customer before you look
up an order", "never issue a refund over $100 without a supervisor". Potato can
have a model read the prompt and write each rule down as a checkable
requirement, with the sentence it came from. People then accept, reject or
reword each rule beside its source, and the accepted rules become evaluators
you can run on the agent's conversations.

Extraction makes mistakes: it adds rules the prompt does not give, misreads
them, and drops the exception in the next clause. That is why nothing becomes
an evaluator until a person has accepted it.

## Extract

```bash
curl -X POST localhost:8000/datasets/api/specs \
  -H "X-API-Key: <admin key>" -H "Content-Type: application/json" \
  -d '{"name": "acme-support", "agent": "support-bot"}'
```

`agent` names an agent in `datasets.agents` whose `system_prompt` (or
`instructions`) and `tools` are read; or send `system_prompt` and `tools`
(`[{name, description, parameters}]`) in the request. The model is the
judge's (`judge_alignment.ai_support`, else `ai_support`). The prompt may be up
to 60,000 characters, and a spec's `name` is 1 to 64 letters, digits, `.`,
`_` or `-`; a name already used is refused.

Each rule has:

| Field | Meaning |
|---|---|
| `text` | The rule as one checkable sentence, with its conditions and exceptions |
| `source` | The sentence of the prompt it comes from; `source_found: false` when that sentence is not in the prompt as written (or as a remote model saw it, with personal data masked under `evaluators.pii_redaction`), which usually means the rule was invented or paraphrased |
| `tool_policy` | When the rule constrains tool calls alone: `required`, `forbidden`, `require_before`, `forbidden_transition`, `confirmation_before` or `max_calls`, on tools the agent has |

A tool constraint that is malformed, or names a tool the agent does not have,
is dropped (`tool_policy_dropped` says why) and the rule is kept as a behaviour
a judge reads for. Specs are stored in `<eval store>/specs/<name>.json`, with
the prompt's hash and the model that extracted them.

## Review

The task needs these schemes:

```yaml
annotation_schemes:
  - annotation_type: radio
    name: spec_rule
    description: "Is this a rule the instructions give?"
    labels: [accept, reject]
  - annotation_type: text
    name: spec_rule_edit
    description: "Corrected wording (optional)"

instance_display:
  fields:
    - {key: rule, type: text, label: "Rule"}
    - {key: source, type: text, label: "From this sentence"}
    - {key: context, type: text, label: "Around it"}
```

`POST /datasets/api/specs/<name>/review` sends every rule to the annotation
queue as an item holding `rule`, `source` and `context` (the instructions
around the sentence). Sending again adds nothing new, and an item already in
the queue keeps its annotations. A spec made again under a name whose file
was deleted gets new item ids, so it does not inherit the old one's votes. A task with a `spec_rule` scheme gives
annotators no item cap by default, so rules sent after boot reach them.

`GET /datasets/api/specs/<name>` gives each rule's status, decided by a strict
majority of its reviewers: `accepted`, `rejected`, `split` (a tie) or
`pending`. When more than half of the reviewers who accepted a rule typed the
same corrected wording, that wording replaces the extracted one
(`accepted_text`).

## Run

The same response holds `evaluators`, the accepted rules as evaluator specs to
pass to an experiment run:

```json
[
  {"name": "agent_as_judge", "key": "spec:acme-support",
   "params": {"requirements": ["Escalate every refund over $100 to a supervisor."]}},
  {"name": "tool_policy", "key": "spec:acme-support:tools",
   "params": {"require_before": {"lookup_order": ["verify_identity"]},
              "forbidden": ["delete_account"]}}
]
```

Behaviours go to [`agent_as_judge`](evaluators.md#agent-as-a-judge-per-requirement-with-evidence)
as requirements; tool constraints are merged into one
[`tool_policy`](evaluators.md), which checks them without a model. When two
accepted rules limit the same tool's calls, the lower limit is kept. A tool rule
whose wording a reviewer changed is judged as worded, by `agent_as_judge`,
since the change may have changed the constraint. Rejected, split and pending
rules are left out.

Rules taken from a long prompt can contradict each other, a general rule and
its exception, or two sections that disagree. Constraints that no run could
meet together are left out of the `tool_policy` and listed under `conflicts`,
each with its rule ids, for a person to settle: a tool both required and
forbidden, a tool required and allowed no calls, prerequisites in a cycle
(`a` before `b` before `a`), and a required tool one of whose prerequisites,
followed through, is forbidden or allowed no calls.

## Related

- [Programmatic Evaluators](evaluators.md)
- [Datasets & Experiments](datasets_and_experiments.md)
- [Red Teaming](red_teaming.md)
