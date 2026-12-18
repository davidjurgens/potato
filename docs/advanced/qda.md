# QDA Mode

**QDA Mode** turns Potato into a qualitative data analysis workspace. It
composes Potato's universal qualitative-coding features — the
[codebook](codebook.md), [memos](memos.md), [cases](cases.md), and
full-text [search](search.md) — into one workflow tuned for reading and
coding a whole corpus (interview transcripts, open-ended survey
responses, field notes, documents), by one analyst or by a team that
codes the same transcripts and compares (see
[Intercoder agreement](#intercoder-agreement)).

Each of those features also works on its own in standard annotation and
in [solo mode](../solo-mode/solo_mode.md). QDA Mode is the switch that
turns them on together with sensible defaults, so you don't have to wire
each one up by hand.

## What "QDA Mode" changes

Setting `qda_mode.enabled: true` flips the universal features to their
qualitative defaults:

| Feature | Standard default | Under `qda_mode.enabled: true` |
|---------|------------------|--------------------------------|
| [Codebook](codebook.md) mode | `fixed` | **`open`** — add / rename / recolor / move / delete codes while coding (opt a scheme in with `codebook: true`) |
| [Memos](memos.md) sidebar | off | **on** (unless `annotation_ui.memos: false`) |
| [Cases](cases.md) | off | **on** + auto-detect (unless `cases.enabled: false`) |
| Admin [search](search.md) | on (universal) | on |
| Annotator search-and-claim | off | allowed — opt in with `search.annotator_claim: true` |
| In-vivo coding key | `i` | `i` (active for any `span` + `codebook: true` scheme) |

A **crowdsourcing backend force-locks the codebook to `fixed`** even
under QDA Mode — paid annotators must not reshape the shared codebook.

Every default above can be overridden explicitly; QDA Mode only changes
the *starting point*.

## Coming from another QDA tool

Potato reads and writes REFI-QDA `.qdpx`, the interchange format NVivo,
ATLAS.ti, MAXQDA, Quirkos and QDA Miner all support:

```bash
python -m potato.importers --input project.qdpx --output-dir my-study/
python -m potato.export -c my-study/config.yaml -f qdpx -o ./export/
```

The import comes ready for QDA Mode: the codebook keeps its hierarchy,
colours and descriptions, notes become memos, and cases with their variables
come across. Add `--keep-annotators` to bring each coder's codings in as that
coder's own work, so agreement can be computed straight away. See
[Bringing a Project Into Potato](../guides/migrating-into-potato.md) for what
carries over and what does not.

## Interview audio

Interviews arrive as audio, and Potato handles both halves of getting them
ready to code.

If you already have transcripts, it reads Whisper, WhisperX, whisper.cpp,
Deepgram, AssemblyAI and AWS Transcribe output directly, in whichever of their
formats you have, and it handles the trap those formats share: some report time
in seconds and some in milliseconds.

If you only have the recordings, it transcribes them:

```bash
pip install "potato-annotation[transcribe]"
potato transcripts ./interviews --transcribe --diarize --num-speakers 2 \
    -o data/interviews.json
```

That runs Whisper and speaker clustering on your own machine. The audio never
leaves it. No account, no credits, no per-minute charge.

Speaker labels come across when the upstream tool produced them, or from
`--diarize`. Either way annotators can correct or supply them in the interface,
which on a small corpus is usually faster than tuning a clustering threshold.

See [Working with Transcripts](../guides/working_with_transcripts.md) for model
choices, air-gapped installs, and the rest.

## Quick start

```yaml
annotation_task_name: My Qualitative Study
task_dir: .
output_annotation_dir: annotation_output/
data_files:
- data/interviews.json
item_properties:
  id_key: id
  text_key: text

qda_mode:
  enabled: true            # compose codebook + memos + cases + search

codebook_invivo_key: i     # mint a code from a text selection (span schemes)

cases:                     # group excerpts into units of analysis
  enabled: true
  key: participant_id
  attributes: [condition]

search:                    # let the coder add matching excerpts to their queue
  enabled: true
  annotator_claim: true

annotation_schemes:
- annotation_type: span    # span + codebook = in-vivo coding
  name: codes
  description: Highlight a passage and apply (or mint, via `i`) a code
  codebook: true
  labels: [access barriers, cost concerns, provider trust]
```

The `cases`, `search`, and `annotation_ui.memos` blocks are optional —
QDA Mode already turns cases and memos on. Write them only to tune the
defaults (e.g. choose the `cases.key`, or enable `annotator_claim`).

A complete runnable example lives in
[`examples/advanced/qda-mode-example/`](https://github.com/davidjurgens/potato/tree/master/examples/advanced/qda-mode-example/):

```bash
python potato/flask_server.py start \
  examples/advanced/qda-mode-example/config.yaml -p 8000
```

## Configuration

```yaml
qda_mode:
  enabled: true
  memos:
    enabled: true                 # with the next key: start the Notes sidebar open
    show_sidebar_by_default: true
  codebook:
    enabled: true                 # informational; see the table
    mode: open                    # open | extensible | fixed
```

| Option | Default | Description |
|--------|---------|-------------|
| `qda_mode.enabled` | `false` | Master switch. Initialises QDA Mode and applies the qualitative defaults above. |
| `qda_mode.memos.enabled` | `true` | Together with `show_sidebar_by_default`, decides whether the Notes sidebar starts open; set it to `false` and the sidebar starts closed. It does not turn memos off: use `annotation_ui.memos: false` for that. (Memo storage is universal — see [Memos](memos.md).) |
| `qda_mode.memos.show_sidebar_by_default` | `true` | Whether the Notes sidebar starts open (only while `qda_mode.memos.enabled` is true). On a screen narrower than 1024px it starts closed either way, because the panel covers most of the page there. |
| `qda_mode.codebook.enabled` | `true` | Informational: reported by `/qda/status`, read by nothing else. The codebook is on under QDA Mode either way; set top-level `codebook.enabled: false` to turn it off. |
| `qda_mode.codebook.mode` | `open` | Annotator edit rights — `open` / `extensible` / `fixed` (see [Codebook modes](codebook.md#modes)). Equivalent to top-level `codebook_mode`; when both are set, `codebook_mode` (or `codebook.mode`) wins. A crowdsourcing backend still force-locks `fixed`. |

Other `qda_mode.*` keys are kept rather than rejected, but nothing reads
them.

## Endpoints

QDA Mode mounts a small blueprint at `/qda` (it never collides with the
universal `/api/*` namespace):

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/qda/status` | `200` for a signed-in user, including when QDA Mode is off (`{"enabled": false}`); `401` with no session. Reports whether QDA Mode is enabled and the resolved memo/codebook config — use it to confirm the mode is wired correctly. |
| GET | `/qda/codebook` | QDA-scoped read view: the project codebook tree, flat labels, and cases. Returns `503` when QDA Mode is not enabled. |

The full codebook CRUD, memos, cases, and search APIs live in their own
universal namespaces — see the linked feature docs.

## How the pieces fit together

- **Codebook** is the shared, mutable set of codes. Opt a scheme into it
  with `codebook: true`; under QDA Mode you can grow and reorganise it
  while coding.
- **In-vivo coding** (a `span` scheme that is also `codebook: true`) lets
  you mint a code straight from a highlighted passage — press
  `codebook_invivo_key` (default `i`). The composer surfaces
  near-duplicate codes so you reuse instead of fragmenting.
- **Memos** capture analytic notes on an instance or a specific text
  selection, private to you or shared with the team.
- **Cases** group excerpts into units of analysis (a participant, a
  document) and lift case-level attributes (e.g. `condition`) so the
  admin dashboard's **Codes** tab can tabulate codes by participant-level
  variables.
- **Search** (FTS5) finds excerpts by text. With
  `annotator_claim: true`, Claim adds a match to the end of your queue;
  it does not open it, and you reach it by paging forward with Next.

## Coded segments

`/codebook/segments` lists every passage coded with a code, across items,
with up to 80 characters of text on each side. Open it from **Coded
segments** in the codebook tray or on the codebook page.

- Pick a code on the left. The count beside each code follows the other
  filters, so it says how many segments picking that code would show.
- Filter by case, or by an attribute and a value. For an admin the
  attribute is read from the item's own fields first and then from its case,
  as the crosstab does. For an annotator it is read from the case only,
  since an item's fields can hold what annotators are not shown, such as a
  gold label. Leave the value empty to keep every item that has the
  attribute.
- Codes from a codebook-backed radio, multiselect or select scheme apply to
  the whole item. They are listed too, marked *Whole item*, with the start of
  the item's text.
- **Open item N** moves your annotation queue to that item and opens it. It
  appears only for items in your own queue.
- The filters are kept in the page address, so a view can be bookmarked or
  shared.
- With a code picked, **Memos on this code** lists the memos about it and
  adds one. See [Memos on codes](memos.md#memos-on-codes).

A signed-in annotator sees only their own segments, and the case list
holds only the cases of items in their queue. An admin (the admin API key,
or an RBAC admin role) or an adjudicator sees every coder's, and gets a
coder filter.

The page reads `GET /api/codebook/segments`:

| Parameter | Meaning |
|---|---|
| `code` | `scheme::name`, or a bare code name |
| `schema` | one scheme only |
| `coder` | repeatable; narrows within what the caller may see |
| `case` | a case id (listed under `facets`) |
| `attribute`, `value` | an item or case attribute (case only for an annotator); leave out `value` to keep any item that has one |
| `limit`, `offset` | paging; `limit` defaults to 100, at most 500 |
| `facets=1` | also return the cases, case-attribute keys, schemes and code colours |

Each segment has `kind` (`span` or `item`), `code`, `schema`, `name`,
`coder`, `instance_id`, `start`, `end`, `field`, `text`, `before`, `after`,
`case_id`, `case_name`, and `position` (the item's place in the caller's
queue) when the item is in it. `total` counts every match; `codes` counts
segments per code under every filter except `code`.

## Code all matches

**Code all matches** on the coded-segments page applies one code to every
match of a phrase, or to every turn of one speaker, as a single run.

- **A phrase** matches the words in order, each as the start of a word, case
  insensitively: `commut` finds *commute* and *Commuting*. Each match
  becomes a span.
- **A speaker's turns** reads transcript lines written `Name: words`
  (a dialogue field renders its turns this way, and an optional `[3]` turn
  number is allowed) and codes the words of each of that speaker's turns,
  without the name.
- Matching reads each item's main text (`item_properties.text_key`).
  Other fields an `instance_display` page shows are not searched.
- A whole-item code (a codebook-backed multiselect) is added to each
  matching item's answer instead. The item's other choices stay as they
  were.

**Preview** lists every match with the words around it, grouped by item,
marks those already coded, and lets you untick items. Nothing is written
until **Apply**. Matches are found again on the server when you apply, in
the text span offsets index, so a run lands on the words the page shows.
A run writes through the same save as the annotation page. One run codes at
most 2,000 matches, and each coder has one run going at a time: a second
**Apply** while the first is still saving gets a `429`.

Each run is listed under **Your recent runs** with **Undo**, which removes
what that run added and still exists; a span you deleted since stays
deleted, and a span a later run added at the same place stays. Only the
coder who made a run can undo it. For a whole-item code, undo unticks the
code on the items the run ticked it on, even if you have since unticked and
ticked it again yourself.

Auto-coding is part of QDA Mode. It codes the items in your queue; with
`search.annotator_claim: true` it also codes matching items outside your
queue, claiming them first as **Claim** does, under the same
`max_annotations_per_user` and `max_annotations_per_item` caps. An item
that cannot be coded is reported and, if the run claimed it, given back.

Endpoints: `GET /api/codebook/autocode/preview` (`kind` of `search` or
`speaker`, `q`, `code`), `POST /api/codebook/autocode` (the same, plus an
optional `instance_ids` list), `GET /api/codebook/autocode/runs`,
`POST /api/codebook/autocode/<run_id>/undo`, and `GET /api/codebook/speakers`
for the speaker list.

## Words

`/codebook/words` (also linked from the tray and the coded-segments page)
has two panels.

- **Most frequent words** counts the words in all the text you can read, or
  only in the passages coded with one code. Each row gives the count and the
  number of items the word occurs in. Common English words (*the*, *and*,
  *of*) are left out unless you untick the box, and the speaker names of
  transcript lines are never counted.
- **Keyword in context** lists every occurrence of a word or phrase with the
  text on either side, one per line, with a button to open the item. Click a
  word in the frequency list to see its lines.

An admin or adjudicator reads the whole corpus. An annotator reads the
items in their queue, or every item when `search.annotator_claim` is on.
A participant the study has sent away (screened out, failed training or
blocked by attention checks) gets a `403` here, on the coded-segments page
and in auto-coding, as on the item pages. The frequency list counts at
most 20,000 items and sets `capped` when there were more.
Endpoints: `GET /api/codebook/words` (`code`, `stopwords=0`, `min_length`,
`limit`) and `GET /api/codebook/kwic` (`q`, `limit`).

## AI code suggestions

With [`ai_support`](../ai-intelligence/ai_support.md) configured, the
codebook tray has **Suggest codes for this item**. The model is given the
codebook, each code with its short definition, and the item's text, and
proposes up to 8 codings: a code, the passage it applies to, and a sentence
on why the definition fits. Nothing is saved until you press **Accept** on a
suggestion, which codes that passage as your own span, the same as
highlighting it yourself. **Dismiss** drops a suggestion.

The model's passage is found in the item's text on the server. A suggestion
is dropped when its passage is not in the text, when its code is not in the
codebook, or when you have already coded that passage with that code, so
asking again after accepting does not offer the same coding twice.

It needs QDA Mode, a span scheme with `codebook: true`, and `ai_support`. It
uses the project's AI endpoint and its `assist_policy`, like the other
assistants. The text sent is cut at 12,000 characters, and passages are
looked for only in that part. A passage that occurs more than once goes to
the first occurrence you have not already coded with that code. Each coder
can ask once every 5 seconds; sooner is a `429`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/codebook/suggest` | `{instance_id}`: suggestions for that item, each with `code`, `name`, `start`, `end`, `text`, `before`, `after` and `reason`. `429` within 5 seconds of your last request, `502` when the endpoint does not answer, `503` when none is configured |
| POST | `/api/codebook/suggest/accept` | `{instance_id, code, start, end}`: save one as your span |

## Layers and coding stripes

An item coded in more than one span scheme draws every layer's highlights on
top of each other. With two or more span schemes on the page, a **Show
layers** box above the first span question turns each scheme's highlights off
and on. It hides highlights only; the annotations stay, and saving is
unaffected.

**Coding stripes** draws a margin beside the text with one column per code
and a bar wherever that code covers the text, so codes that overlap in the
text sit side by side. A line under the text names the columns from left to
right, and hovering a bar outlines its passage. Codes in a hidden layer are
left out. The text gives up the margin's width while stripes are on.

Both choices are kept per project in the browser.

## Co-occurrence and crosstab

The admin dashboard's [Codes tab](../administration/admin_dashboard.md#7-codes-tab)
shows which codes appear on the same items or on overlapping spans, and how
codes spread across the values of an item or case attribute, as counts or
percentages. Its cells link back to the coded segments.

## Intercoder agreement

When two or more coders code the same items, the admin dashboard's
[Codes tab](../administration/admin_dashboard.md#7-codes-tab) scores
agreement per code and compares any two coders.

- **Agreement by code.** For a span code each character is a unit, coded
  or not by each coder who saved the item; for a whole-item code each item
  is a unit. The table gives Cohen's κ for each pair of coders, averaged
  over the pairs (Light's κ; with two coders, their Cohen's κ; a pair whose
  κ is undefined, because both coders applied the code everywhere or nowhere,
  is left out of the average),
  Krippendorff's α over all coders, percent agreement, and overlap (the
  share of what either coder coded that both coded). Pick two coders to see
  that pair alone. An item counts only once two or more coders have saved
  it, and a coder who never saved an item is not counted as disagreeing on
  it.
- **Compare two coders.** Lists the items both saved, the ones they
  differ on most first. **Show** displays the item's text once per code,
  marked where both coders applied the code, where only the first did, and
  where only the second did, with whole-item codes in a table.

Percent agreement runs high for a code that covers little of the text,
because uncoded text counts as agreement; read it next to overlap.

The project-wide [IAA report](../administration/admin_dashboard.md) still
scores each scheme as a whole. If coders claim their own items through
search (`search.annotator_claim`), they decide which items get a second
coder, so plan the overlap you need before turning claiming on.

The numbers come from `GET /admin/api/code_agreement` (`schema`, and
`coder` repeated for a pair) and `GET /admin/api/code_comparison`
(`coder_a`, `coder_b`, optional `schema` and `instance_id`).

## Exporting your coding

Two exporters turn coded data into qualitative-research deliverables:

- **`codebook`** — one row per code (hierarchy, description, colour, use
  count).
- **`quotation_report`** — one row per coded span (the quote, its
  character offsets, instance, and coder); add `include_memos=true` to
  append memo rows too.
- **`qdpx`** — a REFI-QDA project for NVivo, ATLAS.ti or MAXQDA, with the
  codebook, coded passages, memos (including memos on codes), and cases.

```bash
python -m potato.export -c config.yaml -f quotation_report \
  --option include_memos=true -o ./export/
```

See [Export formats](../data-export/export_formats.md) for the column
reference.

## Related

- [Codebook](codebook.md) — the mutable code set + in-vivo coding
- [Memos](memos.md) — analytic notes
- [Cases](cases.md) — units of analysis + attributes
- [Search](search.md) — FTS5 full-text search and claim
- [Solo mode](../solo-mode/solo_mode.md) — single-annotator deployments
