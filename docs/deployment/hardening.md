# Hardening a Deployment

What Potato does itself to protect a deployment reached over a network, and
what to turn on.

## HTTPS

Serve the study over HTTPS: put it behind a reverse proxy that terminates TLS
([Reverse Proxy](reverse-proxy.md)), or give Potato a certificate with
`--ssl-cert` and `--ssl-key`. The session cookie is marked `Secure` whenever a
request arrives over HTTPS; `session_cookie_secure: true` marks it always.

## Security headers

Most proxies can add security headers. Where yours does not, or the server is
reached directly, Potato can:

```yaml
security_headers:
  enabled: true
  hsts_max_age: 31536000            # Strict-Transport-Security; 0 sends none
  hsts_include_subdomains: false
  referrer_policy: strict-origin-when-cross-origin
  https_redirect: false             # true: plain HTTP is redirected (308)
  redirect_host: ""                 # host the redirect sends browsers to
```

With `enabled: true` every response carries `X-Content-Type-Options: nosniff`
and `Referrer-Policy`, and every response served over HTTPS carries
`Strict-Transport-Security`. A header a route sets itself is kept.

`https_redirect: true` sends a plain-HTTP request to the same path over HTTPS
with status 308, which keeps the method and body. `/health` and
`/admin/health` stay reachable over HTTP for load-balancer probes.

Behind a proxy that terminates TLS, start Potato with `POTATO_PROXY_FIX=1`
so it reads the original scheme from `X-Forwarded-Proto` (see
[Reverse Proxy](reverse-proxy.md)). Without it every request reaches Potato
as plain HTTP and is redirected forever; Potato logs a warning at start when
`https_redirect` is on and `POTATO_PROXY_FIX` is not set. Most proxies can
do the redirect themselves, which is the simpler setup.

The redirect goes to `redirect_host` when it is set, else to Flask's
`SERVER_NAME`, else to the host the request named in its `Host` header. A
client chooses that header, so set `redirect_host` when the server can be
reached under names you do not control. Without either setting, a `Host`
header that is not a plain host name or address, with an optional port, gets
a 400 instead of a redirect.

Annotation pages get no `X-Frame-Options`: crowd platforms show them in a
frame. Admin pages refuse framing whatever the setting.

## Secrets in the config

Write credentials as environment variable references, not values:

```yaml
ai_support:
  ai_config:
    api_key: ${OPENAI_API_KEY}
authentication:
  providers:
    google:
      client_secret: ${GOOGLE_CLIENT_SECRET}
```

Server start and `potato validate` warn about any value that looks like a
pasted credential (an API key, a client secret, a token), naming the key and
the `${VAR}` form to use. A value that announces itself as a stand-in
(containing `demo`, `example`, `replace`, `your-`, `changeme` or
`placeholder`, as the shipped examples do) is not reported. `potato deploy`
refuses to upload any of them (D006). A `${VAR}` is expanded when the config
loads.

## At rest

Potato does not encrypt what it stores. Annotations (`annotation_output/`),
the project database (`project.sqlite`), memos and logs are plain files in
the task directory. Passwords are stored as salted PBKDF2 hashes, and API and
agent tokens as SHA-256 hashes. Protect the task directory with disk or
volume encryption and file permissions.

## Accounts and access

- [Roles and Permissions](../auth-users/roles_and_permissions.md) gives each
  person only the access they need.
- [Personal API tokens](../auth-users/api_tokens.md) let scripts act as a
  named person, revocably, instead of sharing the admin key.
- The [audit log](../administration/audit_log.md) records every admin write
  and export, with who made it.
