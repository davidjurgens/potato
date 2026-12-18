# Machine Annotators

A machine annotator is a rater that is a program rather than a person: an
annotation pipeline, a detector, a language model. Declaring one lets Potato
measure it as a rater — computing agreement between tools, routing their
conflicts to a human, estimating each one's reliability — without counting it
as a person in statistics that describe people.

This matters when several automated systems label the same data and no ground
truth exists to say which is right. Benchmarks of genome annotation pipelines,
OCR engines, ASR systems and LLM extractors all have that shape: the tools
disagree, the disagreement is measurable, and the question of who was right on
any given item goes unanswered.

## Why a declaration is needed

Without a declaration, machine output reaches Potato by one of two paths, and
neither measures it as a rater.

The importers refuse to write machine output into a user state at all, because
a fabricated user "would make machine output indistinguishable from human work
and fabricate agreement between annotators who never touched the item."
Imported predictions live in item data as pre-annotations, where no agreement,
adjudication or psychometric code can reach them.

The simulator does the opposite. It registers over HTTP, authenticates and
saves through the ordinary route, so an LLM-driven annotator gets a real user
state — and is counted as a person by `/admin/iaa`, MACE and the IRT engine,
because nothing on the state says it is not one.

A declaration fixes both. The importers' guard is against machine output posing
as a person, and a declared rater is a machine rater on the record.

## Configuration

```yaml
machine_annotators:
  enabled: true
  annotators:
    - id: prokka                  # the user id this rater annotates under
      kind: tool                  # tool | llm
      tool: prokka
      version: "1.14.6"
      database_version: "2023-05"
      run_date: "2024-11-03"

    - id: gpt4o_judge
      kind: llm
      endpoint_type: openai
      model: gpt-4o
      version: "2024-08-06"
```

| Field | Meaning |
|---|---|
| `id` | The user id the rater annotates under. This is the join key between the declaration and the state on disk. |
| `kind` | `tool` or `llm`. Anything else is accepted, logged, and treated as a machine — not being human is what the metrics depend on. |
| `tool`, `model`, `endpoint_type` | Which program produced the answers. |
| `version`, `database_version`, `run_date` | Which *version* of it, and when. |

In a study with `mcp.enabled`, a declared id is reserved. Registration, the
sign-in form (with or without `require_password`), single sign-on and crowd
links all refuse it, because an agent token is bound to the id and a person
signed in under it would share the token's state and have their answers
counted as the machine's. The match ignores letter case and surrounding
spaces, since `Claude-Labeller` and `claude-labeller` share a folder on macOS
and Windows. A program that signs in through those pages instead,
such as the simulator, needs `web_login: true` on its entry:

```yaml
    - {id: sim_user_0000, kind: llm, model: my-model, web_login: true}
```

Without MCP, declared ids sign in through the web pages as any account does,
which is how a pipeline posting its output through `/updateinstance` works.
`web_login: false` reserves an id there too. An id that signs in is an
ordinary account as far as signing in goes: with `require_password: false`
anyone who types it signs in as it.

Fill in the version fields. A benchmark of four genome annotation
tools could not analyse how annotations drifted between releases because the
prior annotation's date was never recorded: a re-run that finds 139 more
features cannot be told apart from a reference database that gained them.

### Absent means human

A participant with no declaration is a person. Every user state written before
this feature existed loads as human, so adding the block changes nothing for
raters you do not name, and a study with no `machine_annotators` block produces
the same output it produced before.

Disabling the block stops new stamping. It does not unmake origins already
written to disk, because a rater that was a tool last week was still a tool.

## Effects on the measurement surfaces

### Agreement

`/admin/iaa` reports three partitions instead of one:

| Partition | What it measures |
|---|---|
| `human_human` | Inter-human reliability. This is the headline. |
| `machine_machine` | Whether the tools agree with each other. |
| `pooled` | Everyone in one matrix. |

The headline figures cover humans only. The top-level number is read as
inter-human reliability, so if it pooled everyone, a run of the LLM simulator
against a live study would change it with nothing on the page to say why.

The pooled figure is still reported, under a name that says what it mixes. A
coefficient over a mixed human/machine reliability matrix is not an estimate of
either group's reliability — two groups that are each perfectly self-consistent
can pool to worse than chance, because the number is then describing the
distance between them.

The admin page says which raters were excluded and which versions produced
them, so an admin can see why the annotator count dropped.

`/admin/api/agreement` excludes machine raters for the same reason and lists
them under `machine_annotators_excluded`.

### MACE

MACE estimates per-annotator competence, and its output is used to decide whose
labels to trust. Declared machines are excluded with no opt-in: a competence
score for an annotation pipeline is a different claim from a competence score
for a person, and mixing them puts a tool's number beside a colleague's.

### Psychometrics (IRT)

The IRT engine is the exception, because modelling a tool's ability is the
point:

```yaml
psychometrics:
  enabled: true
  schema: sentiment
  include_machine_annotators: true
```

Off by default, so an existing study's estimates do not move when a machine
annotator is declared. On, the model fits an ability per rater and a difficulty
per item from the disagreement pattern alone, with no gold labels — which is
how you get a reliability estimate per tool on a corpus that has no ground
truth. Annotator rows carry an `origin` label for machine raters.

!!! warning "Correlated error"

    GLAD assumes raters err independently given the true label. Tools that
    share a reference database do not: they make the same mistake together,
    which inflates the apparent ability of whichever cluster is largest. An
    ability estimate over machine raters needs someone who knows which tools
    share evidence before it is published. The psychometrics dashboard says so
    above the ability chart whenever a machine rater is in it, and marks each
    machine's row.

### Gold auto-promotion

Machine raters never count toward `gold_standards.auto_promote`, and no setting
lets them. Gold is what later annotators are graded against, and agreement
between tools that share evidence is correlated error. Enough people agreeing
still promotes an item, whatever the tools answered.

### Adjudication

```yaml
adjudication:
  enabled: true
  adjudicator_users: [curator]
  include_machine_annotators: true
  min_human_annotations: 0
```

The names under `adjudicator_users` cannot register themselves, and they sign
in with a password even when `require_password` is false. Create each account
on the server with `potato reset-password config.yaml --username curator`, or
issue a link; see
[Create Adjudicator Accounts](../administration/adjudication.md#step-3-create-adjudicator-accounts).

Machines stay out of the queue unless `include_machine_annotators` is set,
which extends the exclusion the queue already applies to adjudicators. When
they are in, each of their answers carries a badge (`TOOL` or `LLM`) on its
response card and on its chip in the decision form; hovering it shows the tool
or model and its version. Under `show_annotator_names: false` the badge still
appears beside the alias, because knowing an answer came from a tool is part
of judging it.

`min_human_annotations` is a floor on *people*, counted separately from the
participant total. Zero is allowed: several tools and no human
annotator is a valid queue, because the adjudicator is the person in that
design.

Queue items carry `annotator_origins`, so a curator choosing between two labels
can see that one came from a tool and which version produced it. Each decision
records `source_origins`: per schema, which raters had given the answer the
adjudicator settled on, e.g. `pipeline_a 2.1.0 db refdb-2024-03 (tool);
pipeline_b 1.8.2 db refdb-2024-03 (tool)`. A label only two tools that share a
database ever gave is a different result from one the curators gave. It is
recorded when the decision is made, so a later config edit cannot change what
a past decision appears to have meant.

The final dataset distinguishes who agreed. A study with no machine rater still
writes `source: "unanimous"`; one with machine raters writes
`unanimous_machine` or `unanimous_mixed` where they apply, because several
tools agreeing is not the same as several people agreeing.

### Export

Once any machine rater has annotated, the per-annotator export formats mark
every row with who produced it. csv, tsv, parquet, HuggingFace and the publish
bundle get an `annotator_origin` column (`human`, `tool` or `llm`) and an
`annotator_origin_detail` column holding the declaration as JSON; jsonl gets
the whole declaration under `annotator_origin`. The columns sit next to
`user_id`:

```
instance_id,user_id,annotator_origin,annotator_origin_detail,function_category.information_processing,...
TOY_00030,curator_1,human,,,...
TOY_00030,pipeline_a,tool,"{""database_version"": ""refdb-2024-03"", ""declared_in"": ""config"", ""id"": ""pipeline_a"", ...}",,...
```

A study with no machine rater exports without them. An export run before the
server has loaded a declared rater's state (right after an import, for
example) still labels it, from the config.

The adjudication outputs record what was adopted: `adjudicated.csv` adds a
`source_origin` column beside `source`, and the `potato.adjudication_export`
dataset carries `source_origins` on each adjudicated item. See
[Export Formats](../data-export/export_formats.md#annotator-origin).

## Getting machine output in

### From a run you already have

When the models or tools ran somewhere else, give each declared rater a
`predictions_file`. The server reads it at every boot and writes the answers
as that rater's saved work, so agreement, adjudication and the export see them
at once. Nobody signs in as the rater.

```yaml
machine_annotators:
  enabled: true
  annotators:
    - {id: gpt_a, kind: llm, model: gpt-4o, version: "2024-08-06",
       predictions_file: data/panel.jsonl}
    - {id: sonnet_a, kind: llm, model: claude-sonnet-5-5,
       predictions_file: data/panel.jsonl}
    - {id: gemma_a, kind: llm, model: gemma-4-12b,
       predictions_file: data/panel.jsonl}
```

One file can hold the whole panel. A row with an `annotator` belongs to the
rater with that id, and a row without one belongs to every rater that reads
the file:

```
{"id": "post_1", "annotator": "gpt_a", "schema": "stance", "label": "favor"}
{"id": "post_1", "annotator": "sonnet_a", "schema": "stance", "label": "against"}
{"id": "post_1", "annotator": "gemma_a", "schema": "stance", "label": "favor"}
```

The file takes the shapes the labeling engine's `static` source reads: JSON
Lines rows of `{id, schema, label}`, a JSON object of
`{item_id: {scheme: label}}`, or records with an `id` and
`{scheme: label}` under `predictions`. A multiselect answer is a list, or one
row per ticked label. Paths are relative to `task_dir`, and a missing file
stops the server at load.

A spreadsheet works too (`.csv`, `.tsv` or `.xlsx`, first sheet). The wide
layout has an `id` column and one column per coder:

```
id,text,gpt_a,gpt_a:rationale,sonnet_a,gemma_a
post_1,"Raise it, finally",favor,Supports the claim,favor,against
```

A bare header such as `gpt_a` labels the study's only question. With several
questions, head each column `coder:scheme` (`gpt_a:stance`). A column headed
`coder:rationale` or `coder:scheme:rationale` holds the coder's explanation,
which the adjudicator sees under the coder's answer. A multiselect cell lists
its labels joined with `|`. Columns named like an item field (`text` here) are
item data, not coders. The long layout, one label per row with `id`,
`annotator`, `schema`, `label` and an optional `rationale` column, is read
too, and a JSON row can carry `rationale` the same way.

On each scheme it covers, the file is the rater's whole answer. Change a
label or delete a row, restart, and the rater's answer changes or is cleared
to match. An answer that is not one of the scheme's labels is refused, the
rater's earlier answer on that item is kept, and the boot log names the item
and the reason.

The declared `model` and `version` are what the adjudication badge shows on
hover (`gpt_a: gpt-4o 2024-08-06 (llm)`), so fill them in. When the prompt
matters to the result, record its version in `version` as well.

Machine raters count toward the per-item cap (`num_annotators_per_item`), as
an agent over MCP does. A file loads every item's machine answers before
anyone signs in, so with a cap of 3 and a three-rater file every item it
covers is already full and no person is served it. When people label the same
items as well, set the cap to the number of raters plus the number of people
you want per item, or leave it unset. A study where people only adjudicate
needs no change, since adjudicators are served items from the queue rather
than assigned them.

### People's codes from an earlier round

Codes people made outside Potato, such as a spreadsheet from an earlier round
of coding, load at boot through `human_annotations_file`:

```yaml
human_annotations_file: data/human_codes.csv   # or a list of files
```

The file takes the same layouts as a `predictions_file`. Each coder in it
becomes a person in the study, with those answers as their saved work, so
agreement, the adjudication queue, the
[alternative annotator test](#can-the-machine-replace-an-annotator) and the
rater accuracy page compare the people with the machine raters. A column or
row for a declared machine annotator is refused, since a model's labels belong
in its own `predictions_file`.

A person's file never overrides that person's own work in Potato. Each boot
writes the file's answer where the person has none, and replaces an answer
only when it is still the one the previous import wrote and the file now says
something else, which is how a corrected file reaches the study. An answer the
person gave or changed in Potato is kept, and the boot log counts those. The
file never clears an answer. Loading a file does not move a person through
the study either: a coder who later signs in still sees consent, instructions
and training.

A coder from the file has saved work but no account. On a study with
`require_password: false` they sign in by name. With passwords required,
`/register` refuses the name, so that nobody else can take over that work, and
the administrator issues the account: `potato reset-password config.yaml
--username coder_1` on the server once it has started at least once (the boot
writes the coder's saved state), or a link from
[`POST /admin/create_reset_token`](../administration/adjudication.md#step-3-create-adjudicator-accounts).

A coder whose file covers every item assigned to them has nothing left to
annotate, so signing in takes them to the end of the study, where answers
cannot be changed. To have them revise particular items, send each one back
with [Send back for rework](../agent-evaluation/review_workflow.md#send-back-for-rework)
on the review board. Disagreements among them reach the adjudication queue
without that.

#### With the importer

The importers can also write one rater from another tool's export:

```bash
python -m potato.importers \
  --input-format coco --input predictions.json \
  --output-dir myproject \
  --seed-user prokka --as-machine-annotator tool
```

The seeded state then carries an origin. Declare the same id under
`machine_annotators` in the project config so the server keeps the declaration
when it reloads that state. Text formats take the same flags; a doccano JSONL
file of document labels seeds each record's labels as the rater's answers.
Each run writes one rater and rewrites the project's `config.yaml` and data
file, so for several raters a `predictions_file` is the simpler route.

Without `--as-machine-annotator`, `--seed-user` still fabricates an
undeclared annotator and still warns that its rows must be kept out of
agreement analysis.

### From models Potato runs with a fixed prompt

The [labeling engine](../labeling-engine/overview.md) calls the models
itself, with a `prompt` you write, and records the model, the prompt and every
call. Mark each source `machine_annotator: true` and its current predictions
become a declared rater under the source's id. A `jury` over the sources
makes each one label every item:

```yaml
labeling_engine:
  enabled: true
  sources:
    - id: gpt_a
      kind: llm
      endpoint_type: openai
      model: gpt-4o
      machine_annotator: true
      prompt: &stance_prompt |
        Read the post and decide its stance toward the claim.
        {instructions}
        Answer with one of:
        {labels}

        Post: {text}
    - {id: sonnet_a, kind: llm, endpoint_type: anthropic,
       model: claude-sonnet-5-5, prompt: *stance_prompt, machine_annotator: true}
    - {id: gemma_a, kind: llm, endpoint_type: vllm, model: gemma-4-12b,
       base_url: "http://localhost:8001/v1", prompt: *stance_prompt,
       machine_annotator: true}
    - {id: panel, kind: jury, members: [gpt_a, sonnet_a, gemma_a]}
  cascade: [panel]
```

The prompt's placeholders are `{text}`, `{labels}`, `{instructions}` (the
scheme's description) and `{description}`; write a literal brace as `{{` or
`}}`. The YAML anchor gives all three sources the same prompt. An `llm` source
labels one-of-N schemes (radio, select, likert).

To keep the prompt under version control, put it in a file and name it with
`prompt_file` (relative to `task_dir`) in place of `prompt`. The source's
version follows the file's text, so editing the prompt is a new version. For a
study with several questions, either key takes a mapping of question to prompt,
with `default` for the questions it does not name:

```yaml
    - id: gpt_a
      kind: llm
      endpoint_type: openai
      model: gpt-4o
      machine_annotator: true
      prompt_file: {stance: prompts/stance.txt, default: prompts/general.txt}
```

An `llm` source with the default `verbalized` confidence asks the model for
one sentence of reasoning with its label, and the adjudication card shows that
sentence under the model's answer.

The raters are written when the server starts and after each pass of the
engine's planner, so the adjudication queue fills as the models answer.
Only the current version of a source counts. A changed prompt or model is a
new version, and the rater's answers on that scheme are cleared until the new
version has labeled the items, so one id never holds answers from two prompts. Nobody can sign in under an engine rater's id.

### From a script that posts answers

A script can also sign in as each declared id and post its answers to
`/updateinstance`, the route the annotation page saves through. In a study
with `mcp.enabled`, each id's entry needs `web_login: true` for that, as
[Configuration](#configuration) describes. The server
accepts an answer only on an item assigned to that id, so the script takes
items in the order Potato hands them out, as the simulator does, and cannot
post a whole file at once. Each answer is keyed `scheme:::label`:

```json
{"instance_id": "post_1", "annotations": {"stance:::favor": "favor"}}
```

A body whose keys are all nested, like `{"stance": {"favor": ...}}`, is
refused with a 400, and a nested key sent beside valid ones is dropped. A declared id also
goes through the consent and instruction pages unless
[`machine_annotators.phases`](#which-pages-a-machine-sees) switches them off.
For output that already exists, a `predictions_file` loads the same answers
with none of these steps.

### From a model running against the server

The simulator's `llm` and `agent` strategies drive a real endpoint. Declare the
user ids it will use:

```yaml
machine_annotators:
  enabled: true
  annotators:
    - {id: sim_user_0000, kind: llm, model: my-model, web_login: true}
    - {id: sim_user_0001, kind: llm, model: my-model, web_login: true}
```

`web_login: true` is needed when the target study has MCP on, because the
simulator registers and signs in through the web pages, which then refuse a
declared id.

The simulator warns at startup when a model-backed strategy is selected,
naming the ids that should be declared. It cannot fix the problem itself — the
roster lives in the target server's config, not the simulator's.

### From an agent over MCP

An agent connected to the study's [MCP server](../tools/mcp_server.md)
annotates as a declared machine annotator and nothing else. Issue its token with
the id it should record under:

```bash
potato mcp issue-token --config config.yaml --name labeller \
    --machine-id gpt4o_judge --expires 30d
```

A token without `--machine-id`, or bound to an id the config no longer
declares, cannot record annotations. The agent never names a user.

### Which pages a machine sees

A machine annotator goes through the same phases a person does, unless the
config says otherwise. Consent and survey pages are answered, and training is
graded, so a model that fails qualification does not reach the annotation
phase. To skip phase types for machines:

```yaml
machine_annotators:
  enabled: true
  phases:
    consent: false
    instructions: false
    training: true
  annotators: [...]
```

`consent`, `prestudy`, `instructions`, `training` and `poststudy` take `true`
or `false`. Skipped pages are recorded in the participant's flow record with
the reason `machine_annotator`.

A page shown only to machines, or only to people, uses `show_when` on
`participant.kind`, which is `human`, `llm` or `tool`:

```yaml
phases:
  model_briefing:
    type: instructions
    file: model_briefing.jsonl
    show_when:
      - {schema: participant.kind, operator: equals, value: llm}
```

## Requiring every participant to be declared

By default an undeclared participant is treated as a person, which is what
makes the feature safe to add to a running study. A study that wants the
stronger guarantee can refuse annotations from anyone it does not recognise:

```yaml
machine_annotators:
  enabled: true
  require_declaration: true
  annotators:
    - {id: prokka, kind: tool, version: "1.14.6"}

user_config:
  allow_all_users: false
  users: [alice, bob]
```

A write is refused when the participant is neither declared under
`machine_annotators.annotators` nor on the human roster, and the annotator is
told to ask the administrator rather than being left with a save that silently
did nothing.

Two deliberate limits:

**It is checked where annotations are written, not at login, and never from a
request header.** A header asserting "I am a machine" is supplied by the
caller, so honouring one would let anybody opt out of the human count — the
opposite of the guarantee. Only the study's config can declare an origin.

**It requires a roster to compare against, and says so at load.** Under open
registration every username that registers becomes a valid account, so the
setting would have nothing to refuse, so the config is rejected at startup unless
`user_config.allow_all_users` is false and a roster is named — inline under
`user_config.users`, or as a file at `authentication.user_config_path`.

Consent, instruction and survey pages are exempt. Those are not dataset
annotations, and a rater that never reaches an item has nothing to contaminate.

## Prioritising what the tools disagree about

Cross-tool disagreement is a per-item number, so it drives the existing triage
queue with no new machinery. Compute it when the data is built, put it on the
item, and point `triage` at the field:

```yaml
triage:
  enabled: true
  signal_field: tool_disagreement

assignment_strategy: priority
```

`signal_field` is read as items are added, before any annotation exists, so it
works for a batch import: the contested items are served first and a human never opens the ones every tool already agreed on.

## Can the machine replace an annotator?

Agreement between a machine and your annotators does not answer this on its own: a model can agree with the majority 80% of the time while each person agrees with the rest even more often. The Alternative Annotator Test (Calderon, Reichart and Dror, ACL 2025) asks the question directly. For each human annotator in turn, it compares how well the machine matches the *other* annotators with how well that annotator does, and tests whether the machine is at least as good, within a margin ε. The machine passes when it does as well as at least half the annotators after a Benjamini–Yekutieli correction across them.

```
GET /admin/api/alt-test?annotator=<machine user id>&schema=<scheme name>&epsilon=0.2
```

The request needs the `X-API-Key` header with `admin_api_key`. Called without `annotator` or `schema`, it returns HTTP 400 with the declared machine annotators and the scheme names to choose from.

| Parameter | Meaning |
|-----------|---------|
| `annotator` | The machine's user id. It has to be a declared machine annotator; a person is refused |
| `schema` | The scheme to test on: `radio` and `select` are scored by exact match, `likert`, `slider` and `number` by negative RMSE |
| `epsilon` | How much better than the machine an annotator has to be before the machine fails against them. The paper suggests 0.2 for experts, 0.15 for skilled annotators and 0.1 for crowd workers. Default 0.2 |

The response gives `passed`, the winning rate `winning_rate` (the share of annotators the machine matched), the average advantage probability `advantage_probability`, and a row per annotator with their item count, p-value and adjusted p-value. It reads labels the same way `/admin/iaa` does.

The test needs enough data to mean anything. By default each human annotator needs at least 30 items that the machine also labelled, and at least three annotators have to qualify. Below that, `passed` is null and `insufficient` says what is missing; annotators with too few items are listed under `skipped_annotators`. A Solo Mode study has one human annotator and cannot run the test. Its [blind agreement](../solo-mode/solo_mode_advanced.md#blind-suggestions) is the measure there.

## Example project

In `examples/advanced/llm-panel-adjudication/`, three models have coded the
stance of twelve posts with one prompt, in a wide spreadsheet with a reasoning
column, and two people coded six of the posts in an earlier round. Potato loads
both at startup and settles each post a majority of its raters agree on. The
adjudicator gets the posts no majority settles, plus a quarter of the settled
posts as an audit. The config's header says how to run it and sign in as the
adjudicator.

`examples/advanced/machine-annotators/` is a synthetic gene-function curation
task: three annotation pipelines and one LLM have labelled twelve predicted
genes, and two curators have labelled eight of them. It shows agreement by
partition, triage on tool disagreement, adjudication with machine raters, IRT
over tools, and the export columns. It leaves `require_declaration` and MACE
off.

```bash
python examples/advanced/machine-annotators/setup_demo.py
python potato/flask_server.py start examples/advanced/machine-annotators/config.yaml -p 8000
```

Log in with any new username to curate (the contested loci come first). The
adjudicator name `lead_curator` holds a role, so it signs in only with a
password, even though the demo runs without passwords. Set one on the server:

```bash
python potato/flask_server.py reset-password examples/advanced/machine-annotators/config.yaml --username lead_curator
```

Then log in as `lead_curator` to open `/adjudicate`, and open
`/admin/iaa?format=html` with the admin key `demo-admin-key` for the agreement
report.

## Related

- [MCP Server](../tools/mcp_server.md) — agents annotating a live study as machine annotators
- [Heterogeneous Coverage](heterogeneous_coverage.md) — overlap samples, adaptive boost, and the agreement report
- [Psychometrics](psychometrics.md) — the IRT model and adaptive routing
- [MACE](mace.md) — competence estimation over human annotators
- [Task Assignment](task_assignment.md) — assignment strategies including `priority`
