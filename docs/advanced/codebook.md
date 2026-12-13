# Codebook

A **codebook** is a project's mutable, optionally nested set of codes
(labels). It is a **universal** feature — available in standard
annotation, [solo mode](../solo-mode/solo_mode.md), and QDA mode. Opt a
scheme in with `codebook: true` and its labels come from the codebook
instead of being static YAML, so codes can be added, renamed, recolored,
moved, and deleted without editing the config.

## Overview

- Codes live in the universal project database
  (`<task_dir>/project.sqlite`), not the YAML config.
- A scheme with `codebook: true` is **seeded once** from its YAML
  `labels`; thereafter the database is the source of truth.
- Codes can be nested (a code may have a parent), forming a tree.
- Every mutation is audited (`created_by` records the human username or
  the model id, so human + LLM edits in solo mode share one trail).
- All writes go through one service path; the ICL prompt set is kept in
  sync with the current codebook automatically.

## Configuration

```yaml
codebook_mode: open          # fixed | extensible | open

annotation_schemes:
- annotation_type: multiselect
  name: themes
  description: Which themes appear?
  codebook: true             # this scheme's labels come from the codebook
  labels: [access barriers, cost concerns]   # seeds the codebook once
```

| Option | Default | Description |
|--------|---------|-------------|
| `codebook_mode` (or `codebook.mode`) | `open` under qda/solo; `fixed` in standard mode | Governs annotator edit rights (see below). |
| `annotation_schemes[].codebook` | `false` | Opt this scheme into codebook-sourced labels. |

A **crowd backend force-locks `fixed`** regardless of the requested
mode — recruited annotators must not reshape the shared codebook. What
counts as one:

| Configuration | Codebook |
|---|---|
| `crowdsourcing.provider`, any value except `expert` | locked |
| `crowdsourcing.provider` Potato does not recognize | locked |
| top-level `prolific:` or `mturk:` block | locked |
| `login.type: prolific` or `mturk` | locked |
| `crowdsourcing.provider: expert` | as requested |
| `login.type: url_direct` alone | as requested, with a warning |
| anything else | as requested |

An unrecognized provider name locks because a control a typo can switch
off is not a control, and because a provider added later should arrive
locked and be trusted deliberately.

`crowdsourcing.provider: expert` is exempt. Experts are hired by name and
pre-authorized by invite token, which makes them collaborators rather
than anonymous workers on a HIT, and an open codebook is a legitimate
design for expert coding.

`login.type: url_direct` with no provider named is **not** locked, even
though the crowd registry treats that config as a crowd deployment. A
public self-registration study is a legitimate design, and locking it
would change what existing studies do. It warns instead: anyone who has
the link can self-register, so anyone who has the link can rename and
delete codes. Set `codebook_mode: fixed`, or name the platform with
`crowdsourcing.provider` and the force-lock applies.

### Seeding colors and definitions from the config

The seed takes more than the name. A label written in the object form
starts its code off with a color and a definition:

```yaml
  labels:
  - name: access barriers
    color: "#4682b4"
    description: >
      Anything the speaker names as standing between them and care they
      wanted: distance, waiting lists, a referral that never arrived.
  - name: cost concerns
    color: "#b44682"
    tooltip: Money, insurance, or the fear of a bill.
```

`color` becomes the code's dot in the tray and on the full codebook
page. It is a CSS colour: `#rrggbb` (or `#rgb`), `rgb(...)`, `hsl(...)` or a
colour name, and the `(r, g, b)` form used for span colours also works. A
code added or recoloured through the API takes the same forms; anything else
gets a `400`. `description` becomes the code's **Short definition** block,
which is what the tray shows under the name and what the distiller sends to
a model.
`tooltip` is used when there is no `description`; it is the documented
per-label spelling, so a config that uses it seeds a codebook too.

A label with `parent` is seeded under the code of that name, so a nested
codebook keeps its tree:

```yaml
  labels:
  - name: barriers
  - name: cost
    parent: barriers
  - name: distance
    parent: barriers
```

The parent can be listed after its children. A `parent` that names no label
leaves the code at the top level. This is the form a
[QDPX import](../guides/migrating-into-potato.md) writes, so an imported
code tree survives turning `codebook: true` on.

The seed runs once, on an empty codebook. It never overwrites wording a
researcher has since edited.

### Modes

| Mode | Annotators may… | Typical use |
|------|-----------------|-------------|
| `fixed` | nothing (config/CLI only) | controlled studies, crowd work |
| `extensible` | **add** codes | grounded coding with a fixed core |
| `open` | add / rename / recolor / move / delete | solo & QDA exploratory coding |

Adjudicators are privileged and may edit in any non-`fixed` mode.

## The Codebook tray

When a codebook is enabled, a **Codebook** toggle appears on the right
edge of the annotation page (below Notes). It lists the codes with each
code's short definition underneath, so an annotator can check what a
code means without leaving the item they are coding. Definitions are clamped
to two lines; "Open full codebook" has the whole entry, and "Coded
segments" lists every passage coded with each code (see
[QDA Mode](qda.md#coded-segments)). When
`codebook_mode` is `extensible`/`open`, the tray also shows an "Add a
code…" composer. With `ai_support` on, **Suggest codes for this item** asks
the model for codings from the codebook's definitions (see
[AI code suggestions](qda.md#ai-code-suggestions)).

Notes and the Codebook tray share the right edge, and one is open at a time:
opening one puts the other away. On a screen 1024px or wider, the other's tab
sits at the open panel's edge. Narrower than that, Notes does not open on its
own, and Escape closes either panel.

### Add a code while coding

A code added from the tray is **usable immediately** on the current
instance — it is appended to the codebook-backed scheme's options
in place, no reload required. Because the annotation form template is
built once at server start, the tray re-applies any missing codes to
the form on every page load (it polls a lightweight
`/api/codebook/version` and only re-downloads the full codebook when
the revision moved), so codes added mid-session keep working across
navigation and their selections are restored.

### Image schemes

`codebook: true` works on an `image_annotation` scheme too: its label palette
comes from the codebook, and a code added from the tray appears in the
palette at once and can be drawn with. Boxes and other shapes are saved under
the code's name, as for any image label. They count as codings of that code,
and renaming, merging or splitting the code updates the shapes drawn with it.

```yaml
- annotation_type: image_annotation
  name: animals
  description: Box each animal
  source_field: image_url
  tools: [bbox]
  codebook: true
  labels:
    - name: deer
      color: "#f58231"
```

### In-vivo coding (code from a selection)

For a scheme that is both `annotation_type: span` **and**
`codebook: true`, you can mint a code straight from the text:

1. Select the passage in the instance.
2. Press the in-vivo key (`codebook_invivo_key`, default `i`).
3. A small composer opens, pre-filled with a code name derived from
   the selection. Edit it if you like, then **Create & code**.

The code is created through the same audited path as the tray, added
to the scheme's label palette in place, and a span with that code is
laid over your selection — no reload, no losing the selection.

**Soft suggest-on-create.** As you type the name, closely matching
existing codes surface as one-click chips ("Similar existing code —
reuse instead?"). Picking one reuses that code instead of creating a
near-duplicate; the primary button then reads **Apply code**. Nothing
is blocked or silently merged — the choice is always yours. This keeps
a fast in-vivo workflow from fragmenting the codebook into
`cost` / `costs` / `cost concerns`.

| Option | Default | Description |
|--------|---------|-------------|
| `codebook_invivo_key` | `i` | Single key that opens the in-vivo composer when text is selected in a codebook-backed span scheme. Only meaningful when such a scheme exists. |

### Revision provenance & the review worklist

Every codebook change (add / rename / recolor / move / delete) bumps a
per-project `codebook_revision`, and every saved annotation is stamped
with the revision in effect. When you revisit an instance you labeled
under an older revision, a dismissible banner notes what changed
("*N codes added since you labeled this: …*", or a generic message for
non-additive changes). The tray's **Review** worklist lists exactly the
instances you labeled before later changes — only genuinely affected
instances are surfaced (an instance is listed only if its stamped
revision precedes the change) — each with a **Go** button to jump
straight there. Nothing is force-reopened; reviewing is optional.

A change to a code's meaning (its short definition, definition,
use-when or avoid-when text, saved without **minor**) also puts your
instances on the worklist, marked "codebook changed", because the codes
you chose between now mean something different.

Admins/adjudicators can see the project-wide stale set via
`GET /api/codebook/admin/stale`.

### Retroactive curation (merge / split) — admin only

A long-lived codebook accretes near-duplicate or mis-scoped codes
(more so once on-the-fly and in-vivo coding are in use). Admins and
adjudicators get a **Curate** section in the tray to fix this
**retroactively without destroying history**:

- **Merge** folds one code into another: every existing annotation
  linked to the source is re-pointed at the target (idempotent if the
  annotation already had the target), the source's links are
  *invalidated* (never deleted), and the source code is **archived**
  (it leaves the label list / ICL prompt but its row and history
  survive).
- **Split by annotator** moves just one annotator's links from a code
  to a new or existing code — the concrete fix when two coders meant
  different things by the same name. The source stays live for the
  other annotators, and is archived only when no other coder still
  uses it.

Both are **append-only**: historical links are marked superseded, not
removed, so the change is fully auditable and the codebook can never
silently lose data. Affected instances are softly re-flagged so they
resurface in each annotator's **Review** worklist (dismissible, never a
hard re-label gate — same policy as ordinary revision changes).

Merge, split and rename also rewrite the label saved in each affected
annotator's state, so their form shows the code the annotation now
belongs to and their next save keeps it there. A tab opened before the
change still has the old name ticked, and its next save posts that name.
The server moves that name to the code it was renamed or merged into.
A split moves the name to the split's target only when the split
archived the source, because no other annotator still used it. When
other annotators still use the source, it is a live code, so the stale
tab's next save writes the source back for the split annotator and drops
their coding on the target. Running the split again with the same target
(`target_id`) moves it back. Annotations saved before links were recorded
are linked from the saved labels the first time a merge, split or rename
touches their code.

Authorship/provenance lives in a **separate change log**, never on the
code records (those feed the ICL prompt verbatim). The collapsed
**Recent changes** list in the Curate section is the human-readable
before→after delta.

### LLM-proposed edits (propose → human confirm)

A model (e.g. in solo mode) must **not** mutate a shared codebook
autonomously. Instead it *proposes*: a queued, pending edit an admin
reviews as a plain sentence ("Merge «cost» into «cost concerns»") and
**Confirms** or **Rejects**. Confirmed proposals execute through the
same audited path as a human edit and are tagged in the change log as
model-originated; rejected ones change nothing. Producers (HTTP agents
or in-process callers) stage a proposal via
`POST /api/codebook/proposals` with `actor_kind: "model"`, or the
in-process helper `potato.codebook.propose_change(...)`. Queuing needs
no admin rights (nothing changes until confirmed); confirming/rejecting
is admin/adjudicator only.

## Initialising / migrating from the CLI

```bash
potato codebook path/to/config.yaml          # seed missing codes
potato codebook path/to/config.yaml --dry-run
```

Code ids are **deterministic** (`uuid5` over project + parent + name),
so re-running is a no-op and the same config yields the same ids across
machines. The server seeds a fresh codebook the same way, with the same
ids, and both carry each label's `color` and its `description` (or
`tooltip`) as the code's short definition. Running the CLI before the
first server start gives the same codebook the server would have seeded.

Each saved annotation on a `codebook: true` scheme is linked to its
code by id, one link per coder per instance. The label string stays in
the annotator's saved state, and merge, split and the review worklist
follow the link.

## API

`/api/codebook` (universal; requires an authenticated session):

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/codebook` | tree + labels + `revision` + `schemes` + `can_add`/`can_edit` |
| GET | `/api/codebook/version` | just `{revision}` — the cheap navigation poll |
| GET | `/api/codebook/similar?name=` | near-duplicate existing codes for soft suggest-on-create |
| GET | `/api/codebook/provenance?instance_id=` | is this instance stale for me + codes added since |
| GET | `/api/codebook/stale` | my review worklist (stale instances + each one's position in my queue) |
| GET | `/api/codebook/segments` | coded segments for a code across items; mine, or everyone's for an admin/adjudicator (see [QDA Mode](qda.md#coded-segments)) |
| GET | `/api/codebook/admin/stale` | project-wide stale set (admin/adjudicator) |
| POST | `/api/codebook` | add a code (`extensible`/`open`) |
| PATCH | `/api/codebook/<id>` | rename / recolor / move (`open`) |
| DELETE | `/api/codebook/<id>` | delete a code + subtree (`open`) |
| POST | `/api/codebook/admin/merge` | fold src into dst, append-only (admin) |
| POST | `/api/codebook/admin/split` | split a code by annotator (admin) |
| GET | `/api/codebook/admin/changes` | change log for the before→after delta (admin) |
| POST | `/api/codebook/proposals` | queue a model-proposed edit (`actor_kind:"model"`) |
| GET | `/api/codebook/admin/proposals` | pending proposals (admin) |
| POST | `/api/codebook/admin/proposals/<id>/confirm` | execute a proposal (admin) |
| POST | `/api/codebook/admin/proposals/<id>/reject` | discard a proposal (admin) |

`/qda/codebook` is the QDA-scoped read view (returns `503` when QDA Mode
is not enabled).

## Living document (rules, definitions, examples)

A codebook is more than a label list — it is the evolving prose that tells
humans (and, via distillation, LLMs) how to apply each code. Potato stores
that prose as an ordered list of **typed blocks** per code and per
document-level section, and renders it as a **living markdown document** at
`/codebook`.

- **Typed blocks.** Every block has a type — `short_def`, `definition`,
  `use_when` (inclusion), `avoid_when` (exclusion), `example`,
  `counter_example`, `rationale`, `notes`, `keywords`, `background`,
  `downstream_usage`, or `custom`. The vocabulary is data, not schema —
  adding a type needs no migration. Pasted markdown is parsed into blocks;
  anything unrecognized is flagged so the author assigns a type before
  saving.
- **Images.** `![alt](/media/figure.png)` shows an image from this server
  inline. An image from another site (`https://…`, or a path starting `//`)
  is shown as a link instead, whether it is written in markdown or as an
  HTML `<img>`. Video and audio from another site (a `src`, `poster` or
  `srcset` pointing there) are not loaded at all. A reader's browser
  fetches nothing from another site until they click a link.
- **Two edit surfaces.** The full-page `/codebook` document (read +
  typed-block editor, paste-import, history/diff/restore) and quick inline
  "edit definition / add example" actions from the in-annotation codebook
  tray.
- **Three revision counters.** `revision` (structural, label/tree changes)
  stays the cheap navigation poll; `content_revision` bumps on every prose
  edit (cache-bust); `sem_revision` bumps only on **semantic** edits —
  changes to meaning-bearing blocks (`short_def`, `definition`, `use_when`,
  `avoid_when`) or adding/removing a code — which softly re-flag the
  instances coded with that code for re-review. Mark any edit **Minor** to
  suppress the semantic bump.
- **Optimistic concurrency.** Saves carry a `base_version`; a stale save
  returns **409** with the current blocks and a diff to rebase onto, never a
  silent overwrite. Different codes/sections never collide. Locked-mode
  annotators route content edits through the existing proposal/confirm flow.
- **Distillation.** A configurable `CodebookDistiller` flattens chosen block
  types into the prompt appended to AI label suggestions; it refreshes on
  every content revision.

Content API on `/api/codebook` (session-auth; mutations are gated by
`codebook_mode`):

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/codebook/document` | whole living doc: doc sections + per-code blocks + revisions |
| GET | `/api/codebook/blocks?code_id=&section=` | one scope's blocks + `scope_version` |
| PUT | `/api/codebook/blocks` | save a scope (`base_version`, `minor?`); stale → **409** + diff; locked-mode → **proposal** |
| POST | `/api/codebook/parse` | markdown → typed blocks (with `classified` flags) for paste-import |
| GET | `/api/codebook/history?scope_kind=&scope_id=` | snapshot timeline for a scope |
| GET | `/api/codebook/history/<id>` | one snapshot (markdown + blocks) for diff |
| POST | `/api/codebook/restore` | re-save an older snapshot (audited, never a destructive rewind) |
| GET | `/api/codebook/distilled` | the current distilled prompt (debug/preview) |

Enable it with a `codebook.distiller` block in config; QDA Mode turns the
document on by default. See
[`examples/advanced/codebook-document-example/`](https://github.com/davidjurgens/potato/tree/master/examples/advanced/codebook-document-example/).

## Example

A runnable example is in
[`examples/advanced/codebook-example/`](https://github.com/davidjurgens/potato/tree/master/examples/advanced/codebook-example/):

```bash
python potato/flask_server.py start \
  examples/advanced/codebook-example/config.yaml -p 8000
```

The living-document example (typed blocks, full-page editor, distiller):

```bash
python potato/flask_server.py start \
  examples/advanced/codebook-document-example/config.yaml -p 8000 \
  --debug --debug-phase annotation
```
Open `/codebook` to author blocks and paste markdown; in the annotation
tray use the per-code pencil to add a definition or example inline.

## Related

- [QDA Mode](qda.md) — compose the codebook with memos, cases & search
- [Memos](memos.md) — universal annotator notes
- [Search](search.md) — universal FTS5 search
- [Cases](cases.md) — group instances into units of analysis
