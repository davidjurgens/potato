# Roles & Permissions (RBAC)

Potato supports **role-based access control (RBAC)**: a config-driven mapping of
roles to permissions, plus per-user and SSO-based role assignment. This
generalizes the older model (a single shared admin API key + an adjudicator
allow-list) into a coherent permission system, while remaining fully backward
compatible.

## What you get

- A small, fixed set of **permissions**.
- Built-in **roles** (`admin`, `adjudicator`, `annotator`) plus any **custom
  roles** you define.
- Role assignment by **username**, by **SSO/OAuth claim** (e.g. GitHub org), or
  via the existing quota `user_roles` map.
- The shared `admin_api_key` remains a **superuser bypass**, so existing setups
  keep working with no changes.

## Permissions

| Permission | Grants access to |
|------------|------------------|
| `view_admin_dashboard` | The `/admin` dashboard and its read APIs |
| `manage_assignment` | Changing assignment settings (`POST /admin/api/config`), setting a user's items, and reclaiming items |
| `manage_users` | Resetting passwords and creating password-reset links |
| `manage_crowdsourcing` | The crowd-platform panel: publishing studies, approving submissions, paying bonuses |
| `adjudicate` | The `/adjudicate` interface and adjudication APIs, and codebook merges, splits and proposal reviews |
| `export_data` | Data leaving the server: `/admin/api/data/manifest`, `/admin/api/data/archive`, `POST /admin/api/export`, `/admin/api/perspectivist`, creating snapshots, dataset publishing, and the exports of the arena, datasets, Boundary Lab, psychometrics, think-aloud, truth serum, solo mode, sessions and rooms (a room's host can export it without the permission) |
| `manage_study` | Any other admin action that changes something: running MACE, ICL, BWS scoring, judge, judge-calibration and training jobs, refreshing data sources, clearing caches, sending a test webhook, curation and arena runs, editing eval datasets, solo-mode refinements and forced phase jumps, recording a model-review verdict on an item that is not yours |
| `annotate` | The annotation interface |

`view_admin_dashboard` is read access. A role that holds only it can open the
dashboard and call its read APIs. Every admin request that changes something,
and every export, needs the permission listed for it above, so a "viewer" role
cannot reset someone else's password, download the study, or start a paid
judge run. A custom role that used to run jobs with `view_admin_dashboard`
alone needs `manage_study` added to its list.

## Built-in roles

| Role | Permissions |
|------|-------------|
| `admin` | all of the above |
| `adjudicator` | `adjudicate`, `export_data`, `annotate` |
| `annotator` | `annotate` |

## Configuration

All fields are optional. With **no `rbac` block**, behavior is identical to
before: only the shared admin key (and the `adjudicator_users` allow-list)
confers elevated access.

```yaml
# Shared admin key still works as a superuser bypass (unchanged).
admin_api_key: "your-shared-key"

# Legacy adjudicator allow-list still works (folded into the adjudicator role).
adjudication:
  enabled: true
  adjudicator_users: ["ed@example.com"]

# Quota labels still drive per_annotator_quota (unchanged). A label only confers
# permissions if it also names a role in rbac.roles below.
user_roles:
  alice@example.com: expert
  bob@example.com: novice

rbac:
  enabled: true

  # Define or override roles -> permissions (merged over the built-in defaults).
  roles:
    lead: [view_admin_dashboard, export_data, annotate]

  # Assign roles to specific users (highest precedence).
  user_role_assignments:
    carol@example.com: admin
    dave@example.com: lead

  # Map SSO/OAuth claims to roles. Claims currently include "provider:<name>"
  # and, for GitHub, "org:<org>".
  sso_role_mapping:
    "org:my-github-org": adjudicator
```

### Role resolution

A user's roles are the union of:

1. `rbac.user_role_assignments[username]`
2. any `rbac.sso_role_mapping` entry matching the user's SSO claims
3. the legacy `adjudicator_users` list → `adjudicator`
4. `user_roles[username]` **only if** that label names a role in the permission
   map (otherwise it stays a pure quota label, e.g. `novice`/`expert`)

A user's permissions are the union of the permissions of all their roles. The
shared `admin_api_key` bypasses all checks. So does `debug: true`, but only for
requests from the machine the server runs on: every request when it is bound to
a loopback address (`127.0.0.1`, `localhost`), and on `0.0.0.0` a request that
arrives over loopback with no proxy forwarding header. Requests from other
machines, or through a proxy, still need the admin key. A debug request must
also be addressed to `localhost`, `127.0.0.1` or `[::1]`, and a write must come
from the server's own page. Without those two rules, a web page the developer
visited could reach a debug server on their machine through their browser.

### Accounts for names that hold a role

A role is attached to a username, so a name that the config gives more than
the `annotator` role is reserved: through `rbac.user_role_assignments`,
`adjudication.adjudicator_users`, a `user_roles` entry that names a role, or
`solo_mode.owner`. Nobody can create that account themselves: `/register`,
sign-in without a password, and crowd study links all refuse the name.
Otherwise whoever registered the name first would hold the role. A name given
only the `annotator` role registers as any participant does.

An identity provider (OAuth, SAML, LDAP) vouches for the names it signs in, so
a reserved name can still arrive that way. Give roles to provider identities
only when the provider controls the name, for example an email address it has
verified.

The administrator issues the account instead:

```bash
curl -X POST https://your-server/admin/create_reset_token \
  -H "X-API-Key: $POTATO_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"username": "carol@example.com"}'
```

For a reserved name that has no account yet, this creates the account and
returns a link. The person opens the link and sets their password. On a study
with `require_password: false`, a reserved name still signs in with its
password, and the sign-in form asks for one.

The same call, and `potato reset-password`, also creates the account for a
name that already has saved work but no account, such as a coder whose codes
were loaded from `human_annotations_file`. `/register` refuses that name too,
so that a newcomer cannot take over the work. On the MySQL backend use the
API call: `potato reset-password` looks for saved work in the output directory
only.

## How it's enforced

A single helper, `RBACManager.check(permission, request, session)`, backs every
guard, and one decorator, `require_permission(...)`, replaces the previously
duplicated `admin_required` decorators across the codebase. This means:

- The admin dashboard, adjudication, export, and destructive endpoints all route
  through the same permission model.
- One check in front of every admin route
  (`potato/server_utils/admin_permissions.py`) holds the table of which
  permission each admin write and each export needs. An admin write that is not
  in the table needs `manage_study`. An admin route is one under `/admin`, or
  one guarded by `view_admin_dashboard` wherever it is mounted (`/datasets`,
  `/solo`, `/judge_calibration` and the other feature dashboards).
- Some participant routes let an admin act on things that are not theirs: a
  collaborative session or room over any items, or another user's live agent
  session. On those routes a read needs `view_admin_dashboard` and a write
  needs `manage_study`.
- A logged-in user with an admin-capable role reaches admin endpoints **without**
  needing the shared key.
- Requests with a valid shared key always pass, and so do requests to a debug
  server from the machine it runs on.

## Backward compatibility

- No `rbac` block → unchanged behavior (shared key + `adjudicator_users` only).
- `user_roles` with non-role labels → still purely workload-quota labels.
- `adjudicator_users` → still authorizes adjudication. The names on it are
  now reserved, so an adjudicator who has not registered yet needs an account
  issued with `POST /admin/create_reset_token` (see above).

## Related

- [Users & Collaboration](user_and_collaboration.md)
- [SSO & OAuth Authentication](sso_authentication.md)
- [Adjudication](../administration/adjudication.md)
- [Per-Cohort Schemas](../advanced/per_cohort_schemas.md)
- [Heterogeneous Coverage](../advanced/heterogeneous_coverage.md) (per-annotator quotas)
