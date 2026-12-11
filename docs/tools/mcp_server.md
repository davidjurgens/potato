# MCP Server

Potato ships a [Model Context Protocol](https://modelcontextprotocol.io) server
with two halves.

- **Authoring tools** run on your machine. A coding agent (Claude Code, Codex,
  Cursor) lists annotation types, reads a working example, writes a config,
  validates it with the validator the server uses, and looks at the rendered
  page. If the page throws, the agent gets the exception and fixes it.
- **Live study tools** run inside a study server. An agent can annotate as a
  declared machine annotator, going through the same consent, instructions and
  training pages a person does. It can also operate the study: find
  disagreements, read agreement and annotator quality, adjudicate, add items. Clients connect over HTTP at `/mcp`, either with a token or by
  signing in with OAuth.

Every tool is named `potato__<method>`, such as `potato__validate_config` or
`potato__get_next_item`. Claude Code shows them as
`mcp__potato__potato__get_next_item`.

## Install

```bash
pip install 'potato-annotation[agent]'
playwright install chromium
```

The `agent` extra is the MCP SDK plus the headless browser used for rendering.
`[mcp]` alone gives you everything except `render_task_screenshot`. The server
needs Python 3.10 or newer and the 2.x MCP SDK (`mcp>=2.3`). Potato itself still
runs on 3.9 without them.

## Connect an agent to the authoring tools

```bash
potato mcp config --client claude-code --root .
```

That prints a config block for the current directory in the format the client
reads. `--client` takes `claude-code`, `claude-desktop`, `cursor` or `codex`.
Codex gets TOML for `~/.codex/config.toml`, and the others get JSON. For Claude
Code you can also run:

```bash
claude mcp add potato -- python -m potato mcp serve --root .
```

`--root` is the only directory the server will read or write. Paths outside it
are refused. So are symlinks that point out of it, since paths are resolved
before they are checked.

## Authoring tools

| Tool | What it answers |
|------|-----------------|
| `potato__list_annotation_types` | What can this thing do? |
| `potato__describe_annotation_type` | What fields does `bws` take, and what does a real one look like? |
| `potato__list_display_types` | How can an item be displayed? |
| `potato__describe_display_type` | What keys does an `image` field take? |
| `potato__list_plugins` | Which plugins are installed, and what types do they add? |
| `potato__list_config_keys` | What top-level keys exist? |
| `potato__describe_config_key` | What is `attention_checks.frequency`? |
| `potato__get_config_schema` | The JSON Schema for one key, such as `attention_checks` |
| `potato__list_examples` | Is there an example that already does most of this? |
| `potato__get_example` | Show me its config |
| `potato__validate_config` | Is this config correct? |
| `potato__validate_data` | Do the data files load, and does every row have an id and text? |
| `potato__preview_config` | What form does it declare? |
| `potato__render_task_screenshot` | What does it look like, and did anything break? |

**`validate_config`** runs `validate_yaml_structure()`, the code `potato start`
runs at boot. An agent that satisfies it has satisfied the server, so it can
correct itself instead of guessing. Errors name the alternatives: an unknown
`annotation_type` comes back with the list of valid ones.

**`validate_data`** reads the config's data files (JSON, JSONL, CSV, TSV or
Parquet) and reports unreadable rows, rows that are not objects, missing or
duplicate ids, rows without the text field, and how many rows carry each field.
It reads only files inside the server's `--root`, like the config itself.

**`list_examples`** and **`list_config_keys`** say which filter matched
nothing. An unknown annotation type comes back with the valid ones, and an
unknown category with the categories. A key category matches without case or
as a substring, so `auth` finds `Authentication / Login`.

**`get_config_schema`** without a key returns the top-level key names and what
is required. `full: true` returns the whole schema, over 200,000 characters.

**`render_task_screenshot`** boots the task on a spare port, opens it in a
headless browser, and returns a picture of the annotation page. With it come
every uncaught exception, `console.error` and failed request. `instance_id`
picks the item shown. A config can validate cleanly and still render a broken
interface: most of the annotation UI is built by JavaScript after the HTML
arrives, so nothing server-side sees those failures. The tool reports progress
while the browser starts.

### On a study's `/mcp`

A study server can serve the authoring tools that take no path: all of the
above except `validate_data`, `preview_config` and `render_task_screenshot`.
Each is off until it is named in `mcp.tools`, like the live tools, and a
credential issued with `--tools` gets only the ones it names.

```yaml
mcp:
  enabled: true
  tools: [get_task_spec, validate_config, list_examples, get_example]
```

There, `validate_config` takes the YAML as text and checks it apart from the
study. A `${VAR}` in it stays as written, `task_dir` is read as the config's
own directory, and files the config names are not looked for. The study
server's environment holds its admin key, so a check that expanded the
variable would hand it to whoever asked. YAML anchors and aliases are
refused, as is a config over 512 KB: a few hundred bytes of nested aliases
expand to billions of nodes. Run `potato validate` beside the data for the
checks that need files.

### Examples over field lists

`describe_annotation_type` returns an `example`, a scheme lifted from a config
in `examples/` that uses that type. CI already checks that those configs run
and use the type they claim, so the example is known to work. Every built-in
type has one, and a test fails when a new type ships without one.

```json
{
  "name": "likert",
  "example": {
    "annotation_type": "likert",
    "name": "awesomeness",
    "description": "How awesome is this?",
    "min_label": "Not Awesome",
    "max_label": "Completely Awesome",
    "size": 5
  },
  "example_source": "examples/classification/likert/config.yaml"
}
```

Results come back as compact JSON text. Every authoring tool except
`render_task_screenshot` is marked read-only, so a client can run them without
asking first.

### Resources and prompt

Resources, for clients that read them directly:

- `potato://config-schema`
- `potato://annotation-types`, and `potato://annotation-types/{name}` for one type
- `potato://examples`, and `potato://examples/{category}/{slug}` for one example's config
- `potato://guide`

One prompt, `author_potato_task`, takes a plain-English description and returns
the authoring loop with it filled in.

### Checking the install

```bash
potato mcp tools
```

Lists the tools and the registry counts behind them, without starting a server or
needing the SDK. If this works and `serve` does not, the problem is the SDK
install rather than Potato.

## Live study tools

### Turning them on

Nothing is on until an admin writes an `mcp:` block naming every tool. There is
no default set.

```yaml
machine_annotators:
  enabled: true
  annotators:
    - id: claude-labeller          # the user id the agent annotates under
      kind: llm
      model: claude-sonnet-5-5

mcp:
  enabled: true
  tools:
    - get_task_spec
    - get_current_page
    - submit_page
    - get_next_item
    - submit_annotation
    - get_annotations
    - get_progress
    - search_items
    - get_agreement
  destructive: []                  # second, separate opt-in for tools that discard work
  audit_log: mcp_audit.jsonl
```

`mcp.tools` takes bare method names (`get_next_item`), not the `potato__` names
clients show. An unknown name stops the server at startup rather than warning:
an admin who mistypes an allowlist entry must not believe they granted
something they did not. So does a tool that records annotations
(`submit_annotation`, `submit_page`, `get_next_item`, `get_current_page`,
`adjudication_submit`) when no machine annotator is declared.

The study server then answers MCP at `/mcp` (Streamable HTTP, stateless) and the
same tools as plain JSON at `/api/mcp/tools/<method>`. `/mcp` answers POST
only. A client that opens an event stream with GET gets 405 and carries on
without one, as the protocol allows. An open stream would hold a server thread
for as long as it stayed open.

The resources and the prompt are Potato's own documentation, readable with any
credential. The review form for `propose_annotation` is listed only to a
credential that can call that tool.

### Credentials

**Agent tokens** suit clients that send a bearer header: Claude Code, Codex,
Cursor, scripts.

```bash
potato mcp issue-token --config config.yaml --name labeller --role annotator \
    --machine-id claude-labeller --expires 30d
potato mcp issue-token --config config.yaml --name ops --role admin \
    --tools get_progress,search_items,get_agreement
potato mcp tokens --config config.yaml
potato mcp revoke-token --config config.yaml --name labeller
```

| Flag | Meaning |
|------|---------|
| `--role` | `annotator`, `adjudicator` or `admin`. Decides which tools the token can use. |
| `--machine-id` | The declared machine annotator the token records annotations as. Without it the token can read and operate but cannot record annotations. |
| `--tools` | A comma-separated subset of `mcp.tools`. |
| `--expires` | A lifetime such as `30d`, `12h`, `90m` or `2w`. Default: never. |

The token is shown once. Only its SHA-256 digest is stored, in
`{task_dir}/mcp_tokens.json` (`mcp.auth.tokens_file` moves it). Agents send it as
`Authorization: Bearer <token>`. `potato deploy` leaves `mcp_tokens.json` out,
so a token issued against a local copy does not open the deployed study. Issue
tokens on the server, or name a different `tokens_file` to ship one on purpose.

**OAuth** suits remote connectors that sign in through a browser, such as a
custom connector in Claude.ai or Claude Desktop. See
[Remote connectors and OAuth](#remote-connectors-and-oauth) below.

### Connecting a client

The study server answers at `/mcp` whenever `mcp.enabled` is set. Set
`mcp.http.enabled: false` to serve only the `/api/mcp/*` JSON routes, which
the `potato mcp connect` bridge below uses.

```bash
potato mcp config --client claude-code --url https://study.example.org
```

prints the block for that client, pointing at `https://study.example.org/mcp`
with the token read from `POTATO_AGENT_TOKEN`. For Claude Code:

```bash
claude mcp add --transport http potato https://study.example.org/mcp \
    --header "Authorization: Bearer $POTATO_AGENT_TOKEN"
```

Claude Desktop's config file starts only local processes, so for it the command
prints a block that runs the stdio bridge. To sign in with OAuth instead, add
the `/mcp` address as a custom connector in the app.

The stdio bridge, `potato mcp connect`, also serves studies you cannot redeploy.
It forwards over the JSON routes and adds the local authoring tools beside them:

```bash
export POTATO_AGENT_TOKEN=...
potato mcp connect --url https://study.example.org
```

The bridge sends the token only to an https address, or to plain http on this
machine, and it does not follow redirects. Otherwise a single sign-on gateway
in front of the study would receive the token with its redirect. Pass the
address the study answers on. Keep the token in `POTATO_AGENT_TOKEN` rather than
`--token`, which other users of the machine can read in the process list.

Either way, `tools/list` shows only the tools this credential can call. The
list comes from the server, filtered by `mcp.tools`, the token's tool subset,
its role and whether it has a machine id. A destructive tool also has to be
in `mcp.destructive`.

### Who an agent records as

An agent never records an answer as a person. Every tool that records work
writes as the machine annotator its credential is bound to, and that id must be
declared under [`machine_annotators`](../advanced/machine_annotators.md). A
`username` argument is refused. The write goes through the same save path the
browser uses, so the item's annotator set, progress, agreement and exports all
see it. The annotator is stamped with its origin. Agreement, MACE and IRT then
keep it apart from people and report machine-to-human agreement separately.

### The study phases

By default a machine annotator goes through every phase a person does: consent,
prestudy, instructions, training, annotation and poststudy. Training answers
are graded with the feedback a person gets. Qualification gating applies too,
so a model that fails training does not reach the annotation phase.

The loop an agent runs:

1. `get_task_spec`: the questions and the shape each answer takes.
2. `get_current_page`: the page in front of the machine, with its text and
   questions, or `annotation` once it is through.
3. `submit_page`: answer that page and move on. Pass the `page` name you were
   shown; if the machine has moved on since, the call is refused with 409.
4. `get_next_item`: the next assigned item. Before the annotation phase it says
   which phase the machine is in and to call `get_current_page`.
5. `submit_annotation`: record answers for that item.
6. Repeat 4 and 5 until `get_next_item` returns `done: true`.

Admins can switch phases off for machines:

```yaml
machine_annotators:
  enabled: true
  phases:
    consent: false
    instructions: false
    training: true        # still graded before annotation
    poststudy: false
  annotators: [...]
```

`consent`, `prestudy`, `instructions`, `training` and `poststudy` can be
switched; annotation cannot. Each skipped page is recorded in the
participant's flow record with the reason `machine_annotator`. A page whose
`show_when` names `participant.kind` is not switched off with its phase: it
was written for a kind of participant, so `instructions: false` drops the
generic instructions and keeps a briefing written for machines.

To give machines their own page, use `show_when` on a phase with
`participant.kind`, which is `human`, `llm` or `tool`:

```yaml
phases:
  order: [consent, model_briefing, training, annotation]
  model_briefing:
    type: instructions
    file: model_briefing.jsonl
    show_when:
      - {schema: participant.kind, operator: equals, value: llm}
```

### Answer shapes

`get_task_spec` describes each scheme's answer. `submit_annotation` takes
`answers` keyed by scheme name:

| Scheme types | Answer |
|---|---|
| radio, select | one label: `"positive"` |
| likert | an integer from 1 to `size`: `4` |
| multiselect | a list of labels: `["sports", "tech"]` |
| text | text: `"looks fine"`, or `{field: text}` for a scheme with several boxes |
| number, slider | a number within the scheme's range: `72.5` |
| multirate | `{row: column}`: `{"grammar": "good"}` |
| affect_grid | a point on the pad, in the axes' ranges (`-1` to `1` by default): `{"x": 0.4, "y": -0.2}`. The axes' configured names work in place of `x` and `y`. With `shape: circle` the point must lie inside the circle. The continuous trace cannot be written over MCP |
| span | in `spans`, not `answers`: `[{"schema": "entities", "label": "PER", "start": 0, "end": 4}]` |

Span offsets count code points in the item text that `get_next_item` returned.
Other types are reported with `writable: false` and a note that a person can
answer them on the annotation page.

A required marking scheme that offers **Nothing to mark here** (see
[Nothing to mark](../annotation-types/schemas_and_templates.md#nothing-to-mark))
is reported with `nothing_here: true`, even when its marks cannot be written
over MCP. To answer it that way,
list it in `nothing_here`: `{"instance_id": "i1", "nothing_here": ["entities"]}`.
The list replaces the one stored for the item, `[]` clears it, and leaving it
out keeps it. Marks written later for a ticked scheme are its answer, but the
tick stays stored until a list without it is sent. A scheme that does not offer
the option is refused. `get_annotations` returns the stored list as
`nothing_here`. `adjudication_submit` takes `nothing_here` the same way, to
decide an item as having nothing to mark.

Every answer is checked before anything is written, and every problem is
returned at once, naming the valid labels or range. `dry_run: true` validates
without writing. `items` submits up to 50 items in one call. All of them are
validated before any is written. A write that leaves a required scheme
unanswered is refused; answers the machine already stored on the item count.
The annotation page does not let a person move on without them either. `rationale` is stored in
the audit log.

A machine that fails training gets `done: true` and `training_failed: true`
from `get_next_item`, and annotates no items.

`get_annotations` returns stored answers in the shape `submit_annotation`
accepts. A machine reads its own. An operator with `view_admin_dashboard` can
pass `annotator` to read anyone's.

A machine gets an item the way an annotator's browser does: without other
machines' labels, held-out pre-annotations, cloze answers or the fields named
in `item_properties.private_keys`. A training question comes without its
correct answer and explanation, which the machine sees as feedback after it
answers, as a person does. An attention check or gold item comes without its
expected answer.

### Review before recording

`propose_annotation` shows a person the machine's proposed answer in an inline
form, in clients that support MCP Apps. The person confirms or corrects it, and
the form calls `submit_annotation` with `review: {status: confirmed}` or
`{status: corrected, proposed: {...}}`. Confirm saves what the form shows,
and turns off once an answer is changed. The answer is still recorded as the
machine's. The review is stored beside it, with the time and, for a
correction, what the machine had proposed and its rationale, and exports carry it: CSV and TSV
add `_review_status` and `_review` columns. A later write without a review
clears it. A correction is never recorded as a person's annotation. A machine proposes only for an item it was given; an operator with
`view_admin_dashboard` may propose for any. Unless the client declared that it renders apps, the result also tells the
model what to do either way: wait for the person if they can see the form, and
otherwise ask them in chat. The note is conditional because some hosts render
apps without declaring it, and over HTTP a client on the older `initialize`
handshake declares its capabilities in a request the server no longer sees. `mcp.app.enabled: false` turns the form
off.

### Operator tools

| Tool | Permission | Notes |
|------|------------|-------|
| `get_status` | view_admin_dashboard | |
| `get_progress` | view_admin_dashboard | |
| `list_annotators` | view_admin_dashboard | phase, kind (human or machine), assigned and done |
| `search_items` | view_admin_dashboard | `status`: any, unannotated, annotated, disagreed; `annotator`; `has_machine_label`; `query`; paged with `cursor` |
| `get_item` | view_admin_dashboard | |
| `get_item_disagreement` | view_admin_dashboard | answers per scheme and how far apart they are |
| `get_agreement` | view_admin_dashboard | people with people, and machines against the human majority |
| `get_annotator_quality` | view_admin_dashboard | attention and gold checks, MACE competence |
| `get_config` | view_admin_dashboard | secrets redacted, `mcp` block removed |
| `engine_status`, `engine_requests`, `engine_scheme_report` | view_admin_dashboard | [labeling engine](../labeling-engine/overview.md) only |
| `adjudication_queue`, `adjudication_item` | adjudicate | |
| `adjudication_submit` | adjudicate | the machine must be in `adjudication.adjudicator_users`; the item must be in the queue, and a decision another adjudicator made stands |
| `add_items` | manage_assignment | up to 500 items a call; refused, adding nothing, if any id already exists |
| `engine_run`, `engine_certify` | manage_assignment | |
| `engine_certificate` | export_data | |
| `assign_items` | manage_assignment | |
| `export_data` | export_data | writes under `<output_annotation_dir>/exports/`; see below |
| `delete_annotations` | manage_assignment | destructive |

The annotator tools need `annotate`, which every role carries.

**Annotator names are hidden by default.** Operator output passes each person
through a stable pseudonym such as `annotator_3f9a12c4`, derived from an HMAC
under a key in `{task_dir}/.mcp_state_key`. The same person gets the same
pseudonym on every call and across restarts. A tool argument that names an
annotator takes the pseudonym, and a real username is refused, so an agent
cannot confirm a guess. Machine annotator ids are shown as they are. Set
`mcp.expose_usernames: true` when the study's admin has decided the names may
leave the server. `potato deploy` leaves the key file out of what it ships, so
a deployed study makes its own and its pseudonyms differ from a local copy's.

`get_config` replaces every secret with `[redacted]`. That covers:

- a value at any depth whose key names a secret (`api_key`, `password`,
  `client_secret`, `hf_token` and the like);
- the password in a `user:password@` URL;
- any value equal to an environment variable whose name contains `KEY`,
  `TOKEN`, `SECRET`, `PASSWORD` or `CREDENTIAL`. Writing a key as `${VAR}`
  does not keep it out of the config, because Potato expands the variable when
  it loads the file.

`export_data` writes to a folder inside the exports directory. It returns
`output` exactly as the caller wrote it, and the files it wrote relative to
`output`, with annotators in file names shown by their pseudonyms. The files
themselves are the same files a web export writes, for the people who run the
study, and name annotators by their real usernames. Options that name a path or
a credential (`corpus_dir`, `write_into_corpus`, `synonyms`, `token`, and any
option starting with `_`) are refused, and `filename` must be a bare file name;
it is read only by exporters that take one. The `huggingface` format, which
publishes to the Hub, does not run over MCP. Run `potato export` on the server
for those. An unknown format, or one that does not fit the study, is a 400
listing the formats.

Items added with `add_items` are recorded in
`<output_annotation_dir>/runtime_items.jsonl` and loaded again after a restart.

**Item content comes back marked as untrusted**, inside an `untrusted_item`
object, and the server's instructions tell the model to treat it as data. A
study's items can contain text written to steer a model.

### Destructive tools

`delete_annotations` must be listed in both `mcp.tools` and `mcp.destructive`.
A call then asks the person to confirm, through the client's confirmation
prompt where it has one. Otherwise the call must pass `"confirm": true`.

### The checks a call must pass

In order, each failing closed with a reason the agent can act on:

1. `mcp.enabled`, otherwise the endpoints do not exist
2. A valid, unexpired, unrevoked token or OAuth grant
3. The tool is in `mcp.tools`
4. The tool is in the credential's own tool subset, if it has one
5. A destructive tool is also in `mcp.destructive`, and the call is confirmed
6. A tool that records annotations has a credential bound to a declared
   machine annotator
7. The credential's role carries the tool's permission. A token's name is not
   looked up as a username, so a token named after a person on the
   adjudicator roster does not get that person's permissions.
8. `mcp.scope.users`, if set, includes the annotator named. It must be a list.

Then the rate limit: by default 600 calls and 120 writes a minute per
credential, set with `mcp.rate_limit.calls_per_minute` and
`writes_per_minute`. Over the limit the call gets 429 with `Retry-After`. The
limits are counted per worker process, per token or per OAuth grant.

Every attempt, allowed or refused, is appended to the audit log. A record names
the credential, its source (token or OAuth), the client, the machine id, the
transport and the argument names. A recorded annotation adds the rationale and
any review.

## Remote connectors and OAuth

Connectors that cannot take a bearer header sign in with OAuth 2.1. Potato acts
as its own authorization server, and an admin approves each connection.

```yaml
mcp:
  enabled: true
  tools: [...]
  http:
    public_url: https://study.example.org     # the address connectors reach
  oauth:
    enabled: true
    max_role: annotator          # highest role the consent page offers
    max_grant_days: 90
    access_token_minutes: 60
    allowed_client_hosts: []     # e.g. [claude.ai] to accept only those connectors
    allow_dynamic_registration: false
```

What happens when someone adds `https://study.example.org/mcp` as a connector:

1. `/mcp` answers 401, pointing to
   `/.well-known/oauth-protected-resource/mcp` (RFC 9728).
2. The connector reads `/.well-known/oauth-authorization-server` (RFC 8414)
   and opens `/mcp-oauth/authorize` in a browser.
3. An admin signs in on that page with the admin API key, or is already signed
   in with an RBAC role that carries `manage_users`. Debug mode does not count.
   A signed-in user is offered only the roles whose permissions they hold
   themselves, so a user manager cannot approve an admin connector.
4. The consent page names the connector and where it will return to. The admin
   picks which machine annotator it records as (or none, for an operator),
   which role, which tools and for how many days. Destructive tools start
   unticked. Tools the chosen role cannot use are left out of the grant.
5. The connector receives a code, exchanges it with its PKCE verifier, and gets
   an access token (60 minutes by default) and a refresh token.

Connectors identify themselves with a client ID metadata document: an https URL
serving the connector's name and redirect addresses. Potato fetches it through
its SSRF guard (64 KB, 10 seconds in all, no private addresses, at most four
at a time) and caches it for an hour. Connectors that need RFC 7591 dynamic registration instead work
when `allow_dynamic_registration` is on. Registering grants nothing by itself.
One address may register 10 clients an hour, and all together 500, and a
client no admin approves within a day is dropped. `allowed_client_hosts`
closes registration: with it set, only the listed connectors can sign in.
After five wrong admin keys from one address the sign-in form makes it wait,
twice as long after each further miss, and answers 429 with `Retry-After`. Behind a reverse proxy, set
`POTATO_PROXY_FIX=1` ([Reverse Proxy](../deployment/reverse-proxy.md)) so
these limits see each caller's address. Without it
every request carries the proxy's address, so a stranger's wrong guesses make
the admin wait too, and the registration limit is shared by everyone.

Each refresh token works once. Presenting a used one ends the whole grant,
because two parties holding the same refresh token means one of them copied it.
Replaying an authorization code does the same. Codes last 60 seconds, PKCE S256
is required, a refresh names its `client_id`, and everything is stored as a
SHA-256 digest in `{task_dir}/mcp_oauth.sqlite`. Lowering `max_role` lowers the
role of every grant already made. Each refresh, and each refused one with its
reason (`replayed`, `expired`, `revoked`, `unknown`), is written to the audit
log.

The endpoints, all on the study's own origin:

| Path | What it does |
|---|---|
| `/.well-known/oauth-protected-resource/mcp` | Resource metadata (RFC 9728) |
| `/.well-known/oauth-authorization-server` | Server metadata (RFC 8414) |
| `/mcp-oauth/authorize` | The sign-in and consent page |
| `/mcp-oauth/token` | Code and refresh exchanges |
| `/mcp-oauth/register` | Dynamic registration, when allowed |
| `/mcp-oauth/revoke` | Token revocation (RFC 7009) |

See and end connections at **`/admin/mcp/grants`**, or from a shell. Revoking
a grant stops its tokens immediately. The page takes the same sign-in as the
consent page (the admin key entered there, or an RBAC role with
`manage_users`). An `X-API-Key` header is not accepted there.

```bash
potato mcp grants --config config.yaml
potato mcp revoke-grant --config config.yaml g_8Hc2...
```

Behind a proxy that serves the study under a path prefix, the proxy must also
route `/.well-known/` at the domain root to the study. Connectors look for the
metadata there. Remote connectors require https, so put the study behind TLS.

### DNS rebinding

When `mcp.http.public_url` or `mcp.http.allowed_hosts` is set, `/mcp` checks
the `Host` and `Origin` headers against them and loopback. Set one of them in
production. A bearer credential is required on every call either way.

## Debug mode

`debug: true` opens admin pages without a key to requests from the server's own
machine. A tunnel or reverse proxy on that machine that adds no forwarding
header makes every caller look local, so an MCP surface on a debug server could
hand control of the study to anyone who reaches the tunnel. Potato refuses the
combination in two places: config validation fails at startup, and the routes
do not register even if validation is bypassed. `mcp.allow_debug: true`
overrides both. Tokens and OAuth still apply with it set.

`potato deploy check` reports on all of this before you ship.

## Upgrading from 2.14

- **Agents no longer write as people.** `submit_annotation` lost its `username`
  argument. Declare a machine annotator and reissue the token with
  `--machine-id`.
- **Tool names changed.** Every tool is `potato__<method>`. The `live_` prefix
  is gone. `list_items` is now `search_items`, and `mcp.tools` must say so.
  Operator tools take `annotator` where they took `username`.
- **The SDK changed.** The MCP server needs `mcp>=2.3` and Python 3.10.
  `pip install -U 'potato-annotation[mcp]'`.
- **Past agent writes.** To find annotations a 2.14 agent recorded under a
  person's name:

  ```bash
  jq -c 'select(.event == "annotation_submitted" and .target != null)
         | {time, agent, target, instance_id}' mcp_audit.jsonl
  ```

## Not included

- **Running the simulator from a tool.** It needs a second server process.
- **Idempotency keys.** A submit replaces the machine's answer for that item,
  so a retry changes nothing.
- **Tool list change notifications.** The config is read once at boot, and
  stateless HTTP has no channel to push them on.

## Troubleshooting

**The client lists no live tools.** The credential sees only what it can call.
Check `mcp.tools`, the token's `--tools`, its role, and whether a tool that
records annotations has a `--machine-id`. `potato mcp tokens` shows each
token's binding.

**`/mcp` answers 503.** The SDK is missing or older than 2.3 in the server's
environment. The body says which.

**"not bound to a machine annotator".** The token was issued without
`--machine-id`. Issue a new one.

**The OAuth sign-in page says the connector could not be identified.** Its
client ID document could not be fetched or did not match. If the connector
uses dynamic registration, set `mcp.oauth.allow_dynamic_registration: true`.

**`potato mcp connect` says the study redirected.** The address given answers
with a redirect, often to a sign-in gateway, and the token is not sent on.
Pass the address the redirect leads to if it is the study's own, or put the
study's `/api/mcp/` and `/mcp` paths outside the gateway.

**Only local tools, plus `potato__connection_status`.** The study refused the
`potato mcp connect` bridge, for example because the token was revoked or has
expired. The status tool, and the server's instructions, give the study's
reason. Run `potato mcp connect` in a terminal to see it directly.

**The OAuth sign-in page says the connector could not be identified, and the
fetch looked fine.** Addresses that resolve to loopback or private networks
are refused the same way a failed fetch is, so the page does not tell a caller
what the server can reach. The server log has the reason.

**The server never starts in a client.** The stdio server writes protocol
traffic to stdout and everything else to stderr. A stray `print()` in a plugin
corrupts the stream, and the failure looks like the server never started.

## Related

- [Machine Annotators](../advanced/machine_annotators.md): declaring
  machine raters and how they are kept apart in agreement
- [Agent Instructions](authoring-agents.md): the skill pack that teaches an
  agent to use these tools
- [Preview CLI](preview_cli.md): the same validation and rendering from a shell
- [Machine-Readable Specs](../api-reference/machine_readable.md): the JSON
  Schema, OpenAPI spec and examples catalog the tools are built on
- [Configuration Reference](../configuration/config_reference.md): every config key
