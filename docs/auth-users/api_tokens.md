# Personal API Tokens

A personal API token lets a script act as one named person: read their items,
save their annotations, and, if their role allows, call admin endpoints. It is
the way to automate work that should be recorded under a person's name. The
shared [admin API key](../administration/admin_dashboard.md#api-key-authentication)
names nobody, and the [MCP agent tokens](../tools/mcp_server.md) act as declared
machine annotators, never as a person.

## Configuration

Tokens are off unless the project turns them on:

```yaml
api_tokens:
  enabled: true
  max_days: 365      # longest lifetime a new token may have (default 365)
```

## Creating a token

Signed in, open `/account/tokens`. Give the token a name (so you can tell your
tokens apart later), a lifetime in days, and tick **Read-only** if the script
only reads. **Create token** shows the token once; copy it then. Potato keeps
only a SHA-256 hash of it, so a lost token cannot be shown again: revoke it
and create another.

The same page lists your tokens (name, last four characters, access, expiry,
last use) and revokes them.

## Using a token

Send it in the `Authorization` header:

```bash
curl -H "Authorization: Bearer potato_pat_..." \
  https://potato.example.org/api/current_instance
```

Or with the [Python client](../api-reference/python_client.md):

```python
from potato.client import PotatoClient

potato = PotatoClient("https://potato.example.org", token="potato_pat_...")
item = potato.current_item()
potato.save(item["id"], labels={"sentiment": "positive"})
```

A request carrying a token is signed in as the token's owner for that request
only. No session cookie is set, and the owner's role decides what it may do,
as in the owner's browser: an annotator's token reaches the
annotator's items, an admin's reaches the admin endpoints. Admin actions made
with a token are recorded under the owner's name in the
[audit log](../administration/audit_log.md).

A token that is unknown, expired or revoked is refused with `401`; it never
falls back to a cookie the request also carries. A read-only token is refused
`403` on anything but `GET`, `HEAD` and `OPTIONS`. The check goes by method,
so a `GET` that changes something still runs; opening the annotation page for
the first time, for example, assigns items.

A request made with a token cannot create tokens. That limit covers the token
itself, not its owner's role: a token of an admin who may manage users can
reset another account's password, sign in as that account and create tokens
there. Revoking the leaked token does not undo that, so after a leak of an
admin's token, check the [audit log](../administration/audit_log.md) for
password resets made with it.

## Revoking

An owner revokes their own tokens at `/account/tokens`. Changing or
resetting a user's password (an admin reset, a reset link, or
`reset-password` on the command line) revokes all of that user's tokens,
since a reset usually follows a suspected leak. Signing out of the browser
does not revoke tokens, and a request made with a token to `/logout` does
not sign the owner out of their browsers. An admin lists and revokes
anyone's:

| Method | Path | Who |
|---|---|---|
| GET | `/api/tokens` | the signed-in user's tokens |
| POST | `/api/tokens` | create one: `{"name", "days", "read_only"}`; the answer holds `token` |
| DELETE | `/api/tokens/<id>` | revoke one of your own |
| GET | `/admin/api/tokens` | admin: every token |
| DELETE | `/admin/api/tokens/<id>` | admin: revoke any token |

## Security notes

- Anyone holding a token can act as its owner until it expires or is revoked.
  Keep tokens out of shared notebooks and repositories; read them from an
  environment variable.
- Tokens are stored as hashes in the project database (`project.sqlite`).
- Give a token the shortest lifetime that works, and make it read-only when
  the script only reads.

## Related

- [Roles and Permissions](roles_and_permissions.md)
- [Python client](../api-reference/python_client.md)
- [Audit log](../administration/audit_log.md)
