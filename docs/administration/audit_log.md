# Audit Log

Potato records who did what on the admin side: every export, every change to
assignment, user accounts or the project config, and every other admin write.
Each action is one line of JSON in `admin_audit.jsonl` in the output
directory (`output_annotation_dir`), written once the request has been
answered.

## Fields

```json
{"ts": "2026-12-12T20:41:07+00:00", "actor": "alice", "via": "token",
 "token": "nightly export", "method": "POST", "path": "/admin/api/export",
 "endpoint": "admin_api_export", "permission": "export_data", "status": 200,
 "ip": "10.0.0.7", "args": {"format": "jsonl"}}
```

| Field | Meaning |
|---|---|
| `actor` | Who acted: the username behind a personal API token or a signed-in admin session, or `admin_api_key` for the shared key |
| `via` | `token`, `session` or `admin_key` |
| `token` | The token's name, for `via: token` |
| `session_user` | With the shared key, the signed-in user, if any |
| `permission` | The permission the action needs (`export_data`, `manage_assignment`, ...) |
| `status` | The HTTP status of the answer; refused attempts are recorded too |
| `args` | What was acted on: item, user, format, scheme. Never passwords, tokens or config values; a config change records only the names of the settings it changed |

The shared admin key names nobody, so actions taken with it read
`admin_api_key`. To have admin actions recorded under a person's name, give
the people who administer the study an admin role in
[`rbac`](../auth-users/roles_and_permissions.md) and have them sign in, or
use [personal API tokens](../auth-users/api_tokens.md).

Reads that only show the dashboard are not recorded; reads that hand over
data (archive downloads and the like) are. The log covers admin routes, the
ones the admin role guards. Work done through the annotation-side tools is
recorded elsewhere or not at all: codebook edits in the codebook's change
log, adjudication decisions in the adjudication records, annotators' saves
in [annotation history](annotation_history.md); solo-mode actions are not
logged.

A refusal of a caller who presented no credentials at all is not written:
anyone can send those, and a line each would let a stranger grow the file.
An admin key that does not match counts as no credentials. A refused attempt
by a signed-in user or a token is written. An action counts as the shared
key's only when the key matches, so an admin who signs in with a role and
also sends a wrong key is recorded by name.

Values in `args` that look like a credential (a provider API key, a Potato
token) are written as `[redacted]`, and free text is cut at 200 characters.
`args` keeps plain values and flat lists of them: an object is written as
`[object]`, and a line that would pass 16 KB is written without `args`
(`args_dropped: true`). The file is created readable by its owner only
(mode 600).

## Configuration

The log is on by default; `admin_audit_log` moves it or turns it off:

```yaml
admin_audit_log: true                 # default: <output_annotation_dir>/admin_audit.jsonl
# admin_audit_log: logs/admin.jsonl   # a path inside task_dir, or an absolute path
# admin_audit_log: false              # off
```

## Reading it

`GET /admin/api/audit_log` (admin) returns the newest entries first;
`limit` (default 200, at most 1000) and `actor` filter them. The file is
plain JSON lines, so `jq` reads it too:

```bash
jq -c 'select(.permission == "export_data")' admin_audit.jsonl
```

## Related

- [Admin Dashboard](admin_dashboard.md)
- [Roles and Permissions](../auth-users/roles_and_permissions.md)
- [Hardening a deployment](../deployment/hardening.md)
