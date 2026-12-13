# Memos

Memos are free-text notes an annotator can attach to an instance, to a text
selection within an instance, or to a shape drawn on an image. Anyone who can
read a note can reply to it, and a note can be raised as an issue that stays
open until someone resolves it. They are a **universal** feature —
available in standard annotation, [solo mode](../solo-mode/solo_mode.md), and QDA mode
— useful for flagging ambiguous cases, recording rationale, and building
an audit trail.

## Overview

- Each memo belongs to its author and is attached to one instance.
- A memo can be **instance-level**, anchored to a **text selection**
  (character offsets, shown with a `quote` badge), or anchored to a **drawn
  shape** (shown with the shape's label, for example `car box`).
- Notes form **threads**: replies sit under the note they answer.
- A note can be an **issue**, open or resolved, optionally assigned to
  someone.
- Memos persist immediately and survive navigating away and back.
- Memos are stored in the universal project database
  (`<task_dir>/project.sqlite`), not in the annotation JSON files.

## Configuration

```yaml
annotation_ui:
  memos: true            # enable the Notes sidebar
  visibility: private    # default visibility for new memos: private | shared
```

| Option | Default | Description |
|--------|---------|-------------|
| `annotation_ui.memos` | off in standard mode; **on** when `qda_mode.enabled`, `solo_mode.enabled` or `collab.enabled` | Shows the Notes sidebar and enables `/api/memos`. |
| `annotation_ui.visibility` | `private` | Visibility the composer starts on, and returns to after each note is added or edited. Also the default for an API `POST` that leaves `visibility` out. |

When disabled the `/api/memos` endpoints return `503` and no sidebar
toggle is shown — the standard annotation page is unchanged.

## Visibility model

| Visibility | Author | Adjudicator | Other annotators |
|------------|:------:|:-----------:|:----------------:|
| `private`  | ✅ | ✅ (always) | ❌ |
| `shared`   | ✅ | ✅ (always) | ✅ |
| `personal` | ✅ | ❌ | ❌ |

`personal` is a note to yourself: no other user can open it in the interface,
adjudicators included. It is still a row in `project.sqlite` and is included
in exports that read the memo store. Whoever holds the server's files can
read it, and so can whoever downloads the admin data archive
(`potato deploy pull`, or `GET /admin/api/data/archive` with the admin API key):
the archive carries the whole of `project.sqlite`. Tell annotators this if
their notes may be sensitive. The composer offers it as **Only me**. A
personal note cannot be an issue, since nobody else could see it to resolve
it, and an issue cannot be made personal.

"Adjudicator" here means a user listed in `adjudication.adjudicator_users`
while `adjudication.enabled` is true. Nobody else gets the extra rights:
RBAC admins and requests carrying the admin API key cannot read, edit or
delete other people's memos. The admin key can list issues, private ones
included, through `GET /admin/api/memo_issues`, but it cannot list memos.

- Adjudicators can read every `private` and `shared` memo (oversight/QC), but
  not `personal` ones.
- Only the **author** may edit a memo's body or visibility. Adjudicators
  cannot edit other people's memos either.
- The **author or an adjudicator** may delete a memo (moderation).
  Deleting a thread's first note deletes its replies.
- A reply takes its thread's visibility, and follows it if the first note's
  visibility changes: anyone who can read the first note can read and reply
  to the whole thread.
- A participant reads and writes memos only on items in their own queue (or a
  live session's), as with the item itself. Their issue list holds issues on
  their own items and issues they raised or were assigned. Adjudicators and
  admins reach every item.

### Team threads

In a [live collaborative session](collaborative_sessions.md), the session
panel's **Discussion** tab writes `shared` memos that carry the session's team.
Those reach the team's members (and adjudicators), not every annotator on the
project. `POST /api/memos` takes the team as `team_id` and answers 403 to a
user who is not on that team. The panel's **My notes** tab writes `personal` memos.

## Threads and issues

| Action | Who may do it |
|---|---|
| Reply | Anyone who can read the thread |
| Resolve or reopen an issue | The issue's author, its assignee, or an adjudicator |
| Assign an issue | The issue's author or an adjudicator |

Assigning an issue lets the assignee read and reply to its thread, even when
it is private, so they can work on it; clearing the assignment takes that
back. For a memo you cannot read, every action answers 404, the same as for
a memo that does not exist.

An issue records who resolved it and when. The admin dashboard's overview
shows how many issues are open and how many are resolved, and
`GET /admin/api/memo_issues?status=open` lists them, private ones included.

### Issues assigned to you

The Notes tab counts the open issues assigned to you on any item, for example
`Notes · 2 assigned to you`, so an assignment shows even with the panel
closed. The panel lists them at the top. An issue on an item in your own queue
has a **Go to item** link; one on an item you are not assigned says so. The
links are left out when `jumping_to_id_disabled` is set.

To hear about assignments outside Potato, subscribe a
[webhook](../integrations/webhooks.md) to `memo.issue_assigned`. It fires when
an issue gets an assignee, when it is raised or later, and carries the memo
id, the item id, the assignee, who assigned it and the status. The note's text
is not sent, because an issue can be private.

### Issues on an image region

Select a shape on an image annotation canvas, then open the Notes panel: the
composer offers **Attach to the selected shape**. Clicking the shape's badge
on the note selects that shape on the canvas again.

Shapes have no stored id, so the note records the shape as it was drawn (its
scheme, type, label and normalised coordinates) and finds it again by
position. If the shape has since been moved or deleted, the panel says so.

> **Bias caution.** Setting memos to `shared` lets annotators read each
> other's notes during labeling, which can anchor judgments and inflate
> apparent agreement. For inter-annotator-agreement studies, prefer
> `private` (the default). Use `shared` for collaborative qualitative
> coding where shared context is desirable.

## Using the sidebar

1. Click the **Notes** toggle on the right edge of the annotation page.
2. Type a note. Optionally select text in the instance first and tick
   "Attach to selected text", or select a shape on the image and tick
   "Attach to the selected shape".
3. Tick **Raise as an issue to resolve** to make it an issue, and optionally
   name who should resolve it.
4. Choose a visibility and click **Add note**.
5. Each note shows the actions you may take: **Reply** on every thread,
   **Resolve** / **Reopen** and **Assign** on issues where you are allowed,
   and **Edit** / **Delete** on your own notes.

## API

| Request | Does |
|---|---|
| `GET /api/memos?code_id=…` | Memos about a code (see [Memos on codes](#memos-on-codes)) |
| `GET /api/memos?instance_id=…` | Notes and replies on an instance, each with `can_edit`, `can_delete`, `can_resolve` and `can_assign` for you |
| `POST /api/memos` | A note: `instance_id` (or `code_id`, for a memo about a code), `body`, `visibility`, `anchor`, and `issue: true` with an optional `assignee` |
| `POST /api/memos/<id>/reply` | A reply: `body` |
| `PATCH /api/memos/<id>` | Any of `body`, `visibility`, `status` (`open` or `resolved`), `assignee` (empty to clear) |
| `GET /api/memos/issues?status=open&assignee=me` | Issues across the project that you can see. Each issue on an item in your queue has `position`, its 0-based place there |

## Memos on codes

A memo can be about a code rather than an item: what the code means in this
study, how its use has drifted, a question for the team. In QDA Mode, pick a
code on the [coded segments page](qda.md#coded-segments) and **Memos on this
code** lists them, with a box to add one. A memo on a code is private unless
you tick **Shared with the team**; it cannot be an issue or have an anchor.

`GET /api/memos?code_id=<id>` lists the memos on a code that you can see, and
`POST /api/memos` with `code_id` in place of `instance_id` adds one. A
participant the study has sent away, or who has not reached the items yet,
gets a `403` from both. A shared memo on a code is seen by everyone in the
project, whatever team they are in, since the codebook is the project's. A
[`.qdpx` export](../data-export/export_formats.md) writes them as notes on the
code, and a `.qdpx` import brings notes on codes back as memos on them.
Deleting a code deletes the memos about it and about the codes under it,
everyone's private ones included.

## Exporting memos

The [`quotation_report`](../data-export/export_formats.md) exporter can include
memos for audit trails and qualitative deliverables:

```bash
python -m potato.export --config config.yaml \
  --format quotation_report --output ./out/ \
  --option include_memos=true
```

Memo rows appear with `schema` set to `(memo)`, `(memo reply)`, or
`(issue: open)` / `(issue: resolved)`, `code = <visibility>` (a reply
reports its thread's), `text = <memo body>`, and offsets from the memo anchor
when span-anchored.

## Example

A runnable example is in `examples/advanced/memos-example/`:

```bash
python potato/flask_server.py start examples/advanced/memos-example/config.yaml -p 8000
```

## Related

- [QDA Mode](qda.md) — turns memos on alongside the codebook, cases & search
- [Solo Mode](../solo-mode/solo_mode.md)
- [Quality Control](../workflow/quality_control.md)
- [Data Export](../data-export/export_formats.md)
