"""
OAuth 2.1 for the study's `/mcp` endpoint, with Potato as its own
authorization server.

Claude.ai, ChatGPT and other remote connectors find out where to sign in from
a 401 on `/mcp` (RFC 9728), read this server's metadata (RFC 8414), and send
the admin to `/mcp-oauth/authorize`. There the admin decides, on a consent
page, which machine annotator the connector writes as, which role it holds,
which tools it gets and for how long. Approval mints a short-lived access
token and a rotating refresh token bound to that grant.

Deliberately narrow:

  * public clients only, PKCE S256 required (OAuth 2.1)
  * clients identify themselves with a Client ID Metadata Document: the
    client_id is an https URL serving the client's metadata, fetched through
    Potato's SSRF guard. Dynamic registration is available behind
    `mcp.oauth.allow_dynamic_registration` for clients that need it
  * the resource indicator (RFC 8707), when sent, must be this study's /mcp
  * only an admin can approve, with the admin key or an RBAC role carrying
    manage_users, and debug mode does not count as either
  * the redirect carries `iss` (RFC 9207)

Static agent tokens (`potato mcp issue-token`) keep working beside this, for
clients such as Claude Code that take a bearer header.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import socket
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

from flask import (Blueprint, jsonify, make_response, redirect,
                   render_template, request, session)

logger = logging.getLogger(__name__)

oauth_bp = Blueprint("mcp_oauth", __name__)

AUTHORIZE_PATH = "/mcp-oauth/authorize"
TOKEN_PATH = "/mcp-oauth/token"
REVOKE_PATH = "/mcp-oauth/revoke"
REGISTER_PATH = "/mcp-oauth/register"
GRANTS_PATH = "/admin/mcp/grants"

ROLE_ORDER = ("annotator", "adjudicator", "admin")
DEFAULT_MAX_GRANT_DAYS = 90
CLIENT_DOC_MAX_BYTES = 64 * 1024
CLIENT_DOC_CACHE_SECONDS = 3600
#: The whole client metadata fetch, not each socket read.
CLIENT_DOC_DEADLINE_SECONDS = 10
#: Dynamic registrations accepted per hour from one address, and from all.
#: Per address so one caller cannot use up everyone's registrations.
DYNAMIC_CLIENTS_PER_ADDRESS_PER_HOUR = 10
DYNAMIC_CLIENTS_PER_HOUR = 500
_REGISTRATIONS: Dict[str, List[float]] = {}


# ------------------------------------------------------------------ helpers --

def _config() -> Dict[str, Any]:
    from potato.mcp_server.live_handlers import task_config

    return task_config()


def _oauth_settings() -> Dict[str, Any]:
    return ((_config().get("mcp") or {}).get("oauth") or {})


def _enabled() -> bool:
    settings = _config().get("mcp") or {}
    return bool(settings.get("enabled") and (settings.get("oauth") or {}).get("enabled"))


def _base() -> str:
    from potato.mcp_server.wsgi_bridge import public_base

    return public_base(_config(), request.environ)


def _resource() -> str:
    return _base() + "/mcp"


def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


def _oauth_error(error: str, description: str, status: int = 400):
    return _no_store(make_response(jsonify(
        {"error": error, "error_description": description}), status))


def _is_loopback(host: Optional[str]) -> bool:
    return host in ("127.0.0.1", "localhost", "::1", "[::1]")


def _redirect_allowed(registered: List[str], presented: str) -> bool:
    """Exact match, except that a loopback redirect may use any port.

    RFC 8252 §7.3: a native client listens on an ephemeral port it cannot
    register in advance, so the port is ignored for 127.0.0.1, ::1 and
    localhost and everything else must match exactly.
    """
    if presented in registered:
        return True
    p = urlsplit(presented)
    if p.scheme != "http" or not _is_loopback(p.hostname):
        return False
    for candidate in registered:
        c = urlsplit(candidate)
        if c.scheme == "http" and _is_loopback(c.hostname) and \
                c.hostname == p.hostname and c.path == p.path and c.query == p.query:
            return True
    return False


def _safe_redirect_uri(uri: str) -> bool:
    p = urlsplit(uri)
    if p.scheme in ("javascript", "data", "vbscript", "file", ""):
        return False
    if p.fragment:
        return False
    if p.scheme == "http" and not _is_loopback(p.hostname):
        return False
    return True


def _same(a, b) -> bool:
    """Constant-time equality for two strings of any characters.

    hmac.compare_digest raises TypeError on non-ASCII str, which a client can
    send in any form field; on the refresh path that 500 came after the token
    had been spent.
    """
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


#: Wrong admin keys on the consent page, per address: failure times within
#: the window. Anyone with a client id reaches the sign-in form, so guesses
#: are slowed rather than free.
_SIGN_IN_FAILURES: Dict[str, List[float]] = {}
SIGN_IN_WINDOW_SECONDS = 900
SIGN_IN_FREE_ATTEMPTS = 5


def _note_sign_in_failure(who: str) -> None:
    import time

    now = time.time()
    recent = [t for t in _SIGN_IN_FAILURES.get(who, []) if now - t < SIGN_IN_WINDOW_SECONDS]
    recent.append(now)
    _SIGN_IN_FAILURES[who] = recent[-50:]
    if len(_SIGN_IN_FAILURES) > 10000:  # never an unbounded table
        _SIGN_IN_FAILURES.clear()


def _sign_in_wait(who: str) -> int:
    """Seconds `who` must wait before another admin-key attempt, or 0."""
    import time

    now = time.time()
    recent = [t for t in _SIGN_IN_FAILURES.get(who, []) if now - t < SIGN_IN_WINDOW_SECONDS]
    if len(recent) < SIGN_IN_FREE_ATTEMPTS:
        return 0
    # Doubles with each failure past the free ones, up to the window.
    delay = min(SIGN_IN_WINDOW_SECONDS, 2 ** (len(recent) - SIGN_IN_FREE_ATTEMPTS + 1))
    return max(0, int(recent[-1] + delay - now) + 1) if now - recent[-1] < delay else 0


def approvable_roles(admin: Optional[str]) -> Tuple[str, ...]:
    """The roles `admin` may hand a connector: none beyond its own.

    The admin key holds every permission. A signed-in user may grant a role
    only when every permission of that role is one they hold, so a user
    manager cannot mint an admin connector.
    """
    if admin is None:
        return ()
    if admin == "admin-key":
        return ROLE_ORDER
    try:
        from potato.server_utils.rbac import DEFAULT_ROLE_PERMISSIONS, get_rbac_manager

        held = set(get_rbac_manager().get_permissions_for_user(admin))
    except Exception:  # noqa: BLE001 - no RBAC means no role-based approver
        return ()
    return tuple(r for r in ROLE_ORDER
                 if set(DEFAULT_ROLE_PERMISSIONS.get(r, ())) <= held)


def admin_identity() -> Optional[str]:
    """Who the signed-in admin is, or None. Debug mode does not count.

    The consent page hands out standing access to a study, so it uses the
    strict checks: the admin API key in this session, compared against the
    real key, or a signed-in user whose RBAC role carries manage_users.
    """
    from potato.server_utils.admin_key import get_admin_api_key

    from potato.server_utils.admin_key import session_admin_key
    expected = get_admin_api_key(_config())
    presented = session_admin_key(session, _config())
    if expected and presented and _same(presented, expected):
        return "admin-key"
    username = session.get("username")
    if username:
        try:
            from potato.server_utils.rbac import Permission, get_rbac_manager

            if get_rbac_manager().has_permission(username, Permission.MANAGE_USERS):
                return username
        except Exception:  # noqa: BLE001 - no RBAC means no role-based admins
            pass
    return None


# ------------------------------------------------------------ client lookup --

class ClientError(Exception):
    pass


#: Client metadata fetches in flight at once. Each runs on its own thread, so
#: a document served a byte at a time holds at most this many threads, never
#: a request worker.
_CLIENT_DOC_SLOTS = threading.BoundedSemaphore(4)


def _socket_of(response):
    """The socket under a streamed `requests` response, if it can be found."""
    raw = getattr(response, "raw", None)
    for path in (("_connection", "sock"), ("_fp", "fp", "raw", "_sock")):
        node = raw
        for attr in path:
            node = getattr(node, attr, None)
            if node is None:
                break
        if node is not None:
            return node
    return None


def _fetch_client_document(client_id: str) -> bytes:
    """The body at `client_id`, fetched within CLIENT_DOC_DEADLINE_SECONDS.

    `requests` times out each socket read, so a server sending a byte every
    few seconds never trips it. The fetch runs on a thread that is abandoned
    at the deadline, with its socket shut down so it ends too.
    """
    from potato.server_utils import url_guard

    if not _CLIENT_DOC_SLOTS.acquire(blocking=False):
        raise ClientError("too many connector lookups are in progress; try again")
    box: Dict[str, Any] = {"sockets": []}

    def work():
        try:
            response = url_guard.fetch(client_id, timeout=5, max_bytes=CLIENT_DOC_MAX_BYTES,
                                       headers={"Accept": "application/json"},
                                       on_socket=box["sockets"].append)
            box["response"] = response
            try:
                if response.url != client_id:
                    raise ClientError("the client metadata document redirected elsewhere")
                if response.status_code != 200:
                    raise ClientError(f"the client metadata document answered "
                                      f"{response.status_code}")
                box["body"] = url_guard.read_capped(response, CLIENT_DOC_MAX_BYTES,
                                                    deadline=CLIENT_DOC_DEADLINE_SECONDS)
            finally:
                response.close()
        except BaseException as e:  # noqa: BLE001 - handed to the caller
            box["error"] = e
        finally:
            _CLIENT_DOC_SLOTS.release()

    worker = threading.Thread(target=work, name="potato-cimd-fetch", daemon=True)
    worker.start()
    worker.join(CLIENT_DOC_DEADLINE_SECONDS)
    if worker.is_alive():
        # Every socket the fetch opened, so one stalled before its headers
        # (no response yet) is ended as surely as one stalled mid-body.
        sockets = list(box["sockets"])
        late = _socket_of(box.get("response"))
        if late is not None:
            sockets.append(late)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        logger.info("Client metadata fetch for %s passed %s s", client_id,
                    CLIENT_DOC_DEADLINE_SECONDS)
        raise ClientError("could not fetch the client metadata document")
    error = box.get("error")
    if isinstance(error, ClientError):
        raise error
    if error is not None:
        # The reason stays in the log. On this unauthenticated page it said
        # what internal hostnames resolve to and which ports answer.
        logger.info("Client metadata fetch for %s failed: %s", client_id, error)
        raise ClientError("could not fetch the client metadata document")
    return box["body"]


def resolve_client(client_id: str) -> Dict[str, Any]:
    """The client's metadata, from its Client ID Metadata Document.

    The client_id is an https URL; the document there must name the same
    client_id and list the redirect URIs. Fetched through the SSRF guard
    (no private addresses, size and time capped) and cached for an hour. A
    dynamically registered client is read from the store instead.
    """
    import time

    from potato.mcp_server import oauth_store

    config = _config()
    allowed_hosts = _oauth_settings().get("allowed_client_hosts")
    cached = oauth_store.get_client(config, client_id)
    if cached and cached.get("_dynamic"):
        # A self-registered client has no host to check. With an allowlist
        # set, the admin asked for the listed connectors only.
        if allowed_hosts:
            raise ClientError("this study accepts only the connectors in "
                              "mcp.oauth.allowed_client_hosts")
        return cached

    parts = urlsplit(client_id)
    if parts.scheme != "https" or not parts.hostname or parts.path in ("", "/"):
        raise ClientError("client_id must be an https URL to the client's "
                          "metadata document, with a path")
    # Before the cache, so adding the allowlist takes effect at once.
    if allowed_hosts and parts.hostname not in allowed_hosts:
        raise ClientError(f"{parts.hostname} is not in mcp.oauth.allowed_client_hosts")
    if cached and time.time() - cached.get("_fetched_at", 0) < CLIENT_DOC_CACHE_SECONDS:
        return cached

    body = _fetch_client_document(client_id)
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ClientError("the client metadata document is not JSON")
    if not isinstance(doc, dict) or doc.get("client_id") != client_id:
        raise ClientError("the client metadata document must name the same client_id")
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        raise ClientError("the client metadata document lists no redirect_uris")
    if any(not _safe_redirect_uri(u) for u in uris):
        raise ClientError("the client metadata document lists an unsafe redirect URI")
    method = doc.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise ClientError("only public clients (token_endpoint_auth_method: none) "
                          "are supported")
    metadata = {"client_id": client_id, "redirect_uris": uris,
                "client_name": str(doc.get("client_name") or parts.hostname)[:80],
                "client_uri": doc.get("client_uri")}
    oauth_store.save_client(config, client_id, metadata)
    return metadata


# ------------------------------------------------------------------ metadata --

@oauth_bp.route("/.well-known/oauth-protected-resource/mcp", methods=["GET"])
@oauth_bp.route("/.well-known/oauth-protected-resource", methods=["GET"])
def protected_resource_metadata():
    """RFC 9728: where to get a token for /mcp."""
    if not _enabled():
        return _oauth_error("not_found", "OAuth is not enabled for this study", 404)
    return jsonify({
        "resource": _resource(),
        "authorization_servers": [_base()],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["mcp"],
        "resource_name": _config().get("annotation_task_name") or "Potato study",
    })


@oauth_bp.route("/.well-known/oauth-authorization-server", methods=["GET"])
@oauth_bp.route("/.well-known/oauth-authorization-server/mcp", methods=["GET"])
def authorization_server_metadata():
    """RFC 8414."""
    if not _enabled():
        return _oauth_error("not_found", "OAuth is not enabled for this study", 404)
    base = _base()
    body = {
        "issuer": base,
        "authorization_endpoint": base + AUTHORIZE_PATH,
        "token_endpoint": base + TOKEN_PATH,
        "revocation_endpoint": base + REVOKE_PATH,
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["mcp"],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }
    if _oauth_settings().get("allow_dynamic_registration"):
        body["registration_endpoint"] = base + REGISTER_PATH
    return jsonify(body)


# ----------------------------------------------------------------- authorize --

_AUTH_FIELDS = ("response_type", "client_id", "redirect_uri", "state",
                "code_challenge", "code_challenge_method", "resource", "scope")


def _validate_authorize(params: Dict[str, str]) -> Tuple[Optional[Dict], Optional[Any]]:
    """(client, None) or (None, response). Errors before the redirect URI is
    known to belong to the client are shown, never redirected: redirecting to
    an unchecked URI is an open redirector."""
    client_id = params.get("client_id") or ""
    redirect_uri = params.get("redirect_uri") or ""
    if not client_id or not redirect_uri:
        return None, _error_page("The request is missing client_id or redirect_uri.")
    try:
        client = resolve_client(client_id)
    except ClientError as e:
        return None, _error_page(f"This connector could not be identified: {e}.")
    if not _redirect_allowed(client["redirect_uris"], redirect_uri):
        return None, _error_page("The redirect address is not one this connector "
                                 "registered.")
    # From here on, errors go back to the client.
    if params.get("response_type") != "code":
        return None, _redirect_error(params, "unsupported_response_type",
                                     "response_type must be code")
    if params.get("code_challenge_method") != "S256" or \
            not (43 <= len(params.get("code_challenge") or "") <= 128):
        return None, _redirect_error(params, "invalid_request",
                                     "PKCE with code_challenge_method S256 is required")
    resource = params.get("resource")
    if resource and resource.rstrip("/") != _resource():
        return None, _redirect_error(params, "invalid_target",
                                     f"resource must be {_resource()}")
    return client, None


def _redirect_error(params, error, description):
    query = {"error": error, "error_description": description, "iss": _base()}
    if params.get("state"):
        query["state"] = params["state"]
    return _with_query(params["redirect_uri"], query)


def _with_query(uri: str, query: Dict[str, str]):
    sep = "&" if urlsplit(uri).query else "?"
    response = redirect(uri + sep + urlencode(query), code=302)
    return _no_store(response)


def _error_page(message: str, status: int = 400):
    response = make_response(render_template(
        "mcp_consent.html", mode="error", message=message,
        task=_config().get("annotation_task_name", "Potato")), status)
    return _secure_page(response)


def _secure_page(response):
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(response)


def _roles_carrying(permission: str) -> List[str]:
    """The built-in roles whose permissions include `permission`, lowest first."""
    from potato.server_utils.rbac import DEFAULT_ROLE_PERMISSIONS

    return [r for r in ROLE_ORDER if permission in DEFAULT_ROLE_PERMISSIONS.get(r, set())]


def _consent_choices(admin: Optional[str] = None) -> Dict[str, Any]:
    from potato.annotator_origin import parse_machine_annotators
    from potato.mcp_server.live_tools import AUTHORING_TOOLS, TOOLS

    config = _config()
    settings = config.get("mcp") or {}
    oauth = settings.get("oauth") or {}
    max_role = oauth.get("max_role", "annotator")
    roles = ROLE_ORDER[:ROLE_ORDER.index(max_role) + 1] if max_role in ROLE_ORDER \
        else ("annotator",)
    if admin is not None:
        roles = tuple(r for r in roles if r in approvable_roles(admin))
    destructive = set(settings.get("destructive") or [])
    tools = [{"name": t, "summary": TOOLS[t].summary, "destructive": t in destructive,
              "writes": TOOLS[t].writes_annotations, "group": TOOLS[t].group,
              "roles": _roles_carrying(TOOLS[t].permission)}
             for t in (settings.get("tools") or []) if t in TOOLS]
    # Authoring tools describe Potato and check YAML the caller sends; they
    # read nothing from the study, so every role may use them. They are still
    # listed, so the admin sees all a grant includes.
    tools += [{"name": t, "summary": AUTHORING_TOOLS[t], "destructive": False,
               "writes": False, "group": "authoring", "roles": list(ROLE_ORDER)}
              for t in (settings.get("tools") or []) if t in AUTHORING_TOOLS]
    for t in tools:
        t["min_role"] = t["roles"][0] if t["roles"] else None
    machines = [{"id": m.id, "kind": m.kind, "model": m.model}
                for m in parse_machine_annotators(config).values()]
    days = int(oauth.get("max_grant_days") or DEFAULT_MAX_GRANT_DAYS)
    return {"roles": list(roles), "tools": tools, "machines": machines,
            "max_days": days, "default_days": min(30, days)}


@oauth_bp.route(AUTHORIZE_PATH, methods=["GET", "POST"])
def authorize():
    if not _enabled():
        return _error_page("OAuth is not enabled for this study.", 404)
    source = request.values
    params = {k: source.get(k) for k in _AUTH_FIELDS if source.get(k) is not None}
    client, failure = _validate_authorize(params)
    if failure is not None:
        return failure

    if request.method == "POST" and request.form.get("admin_key") is not None:
        # Signing in on the consent page itself, with the admin key.
        from potato.server_utils.admin_key import get_admin_api_key

        who = request.remote_addr or "?"
        wait = _sign_in_wait(who)
        if wait:
            unit = "second" if wait == 1 else "seconds"
            response = _render_consent(
                params, client, status=429,
                error=f"Too many wrong admin keys. Try again in {wait} {unit}.")
            response.headers["Retry-After"] = str(int(wait))
            return response
        expected = get_admin_api_key(_config())
        presented = request.form.get("admin_key") or ""
        if expected and _same(presented, expected):
            _SIGN_IN_FAILURES.pop(who, None)
            from potato.server_utils.admin_key import remember_admin_key
            remember_admin_key(session, presented)
        else:
            _note_sign_in_failure(who)
            _audit("oauth_admin_key_refused", remote=who)
            return _render_consent(params, client, error="That admin key is not right.",
                                   status=403)
        return _render_consent(params, client)

    admin = admin_identity()
    if request.method == "GET" or admin is None:
        return _render_consent(params, client)

    # POST: the admin's decision.
    nonce = session.pop("mcp_oauth_nonce", None)
    if not nonce or not _same(nonce, request.form.get("nonce") or ""):
        return _error_page("This consent form expired. Start the connection again "
                           "from the connector.", 400)
    if request.form.get("decision") != "approve":
        _audit("oauth_denied", client_id=client["client_id"], by=admin)
        return _redirect_error(params, "access_denied", "The admin declined")

    choices = _consent_choices(admin)
    role = request.form.get("role") or "annotator"
    if role not in choices["roles"]:
        return _render_consent(params, client, error="Pick one of the offered roles.",
                               status=400)
    machine_id = request.form.get("machine_id") or ""
    if machine_id and machine_id not in {m["id"] for m in choices["machines"]}:
        return _render_consent(params, client, error="Pick a declared machine annotator.",
                               status=400)
    # A tool the role cannot use would only fail later with a 403, so the
    # grant keeps the ones it can and the page names the ones it dropped.
    usable = {t["name"] for t in choices["tools"] if role in t["roles"]
              and (machine_id or not t["writes"])}
    picked = set(request.form.getlist("tools"))
    tools = sorted(picked & usable)
    if not tools:
        message = "Choose at least one tool."
        if picked:
            message = (f"None of the chosen tools works with the {role} role"
                       + ("" if machine_id else " and no machine annotator")
                       + ". Pick a higher role, a machine annotator, or other tools.")
        return _render_consent(params, client, error=message, status=400)
    try:
        days = float(request.form.get("days") or choices["default_days"])
    except ValueError:
        days = choices["default_days"]
    days = max(1.0, min(days, float(choices["max_days"])))

    from potato.mcp_server import oauth_store

    config = _config()
    grant_id = oauth_store.create_grant(
        config, client_id=client["client_id"], client_name=client["client_name"],
        machine_id=machine_id or None, role=role, tools=tools, days=days,
        approved_by=admin)
    code = oauth_store.create_code(
        config, grant_id=grant_id, client_id=client["client_id"],
        redirect_uri=params["redirect_uri"], code_challenge=params["code_challenge"],
        resource=params.get("resource"))
    _audit("oauth_granted", client_id=client["client_id"], grant_id=grant_id,
           machine_id=machine_id or None, role=role, tools=tools, days=days, by=admin)
    query = {"code": code, "iss": _base()}
    if params.get("state"):
        query["state"] = params["state"]
    return _with_query(params["redirect_uri"], query)


def _render_consent(params, client, error: Optional[str] = None, status: int = 200):
    admin = admin_identity()
    nonce = secrets.token_urlsafe(24)
    session["mcp_oauth_nonce"] = nonce
    choices = _consent_choices(admin)
    can_approve = bool(admin) and bool(choices["roles"])
    if admin and not choices["roles"] and error is None:
        # The sign-in form, not an approval form with no role to pick.
        error = ("Your account can't approve connections: approving one hands "
                 "out a role, and yours does not carry the permissions of any "
                 "role offered here. Sign in with the admin key instead.")
    redirect_host = urlsplit(params["redirect_uri"]).netloc
    response = make_response(render_template(
        "mcp_consent.html", mode="consent" if can_approve else "signin",
        task=_config().get("annotation_task_name", "Potato"),
        client=client, client_host=urlsplit(client["client_id"]).hostname,
        redirect_host=redirect_host, params=params, nonce=nonce, error=error,
        choices=choices, action=AUTHORIZE_PATH), status)
    return _secure_page(response)


# --------------------------------------------------------------------- token --

def _pkce_ok(verifier: str, challenge: str) -> bool:
    if not verifier or not (43 <= len(verifier) <= 128):
        return False
    computed = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii", "ignore")).digest()).rstrip(b"=").decode()
    return _same(computed, challenge)


@oauth_bp.route(TOKEN_PATH, methods=["POST"])
def token():
    if not _enabled():
        return _oauth_error("invalid_request", "OAuth is not enabled", 404)
    from potato.mcp_server import oauth_store

    config = _config()
    form = request.form
    grant_type = form.get("grant_type")
    client_id = form.get("client_id") or ""

    if grant_type == "authorization_code":
        record = oauth_store.redeem_code(config, form.get("code") or "")
        if record is None:
            return _oauth_error("invalid_grant", "The code is unknown, used or expired")
        if not _same(record["client_id"], client_id):
            oauth_store.revoke_grant(config, record["grant_id"])
            return _oauth_error("invalid_grant", "The code was issued to another client")
        if record["redirect_uri"] != (form.get("redirect_uri") or ""):
            return _oauth_error("invalid_grant", "redirect_uri does not match")
        if not _pkce_ok(form.get("code_verifier") or "", record["code_challenge"]):
            oauth_store.revoke_grant(config, record["grant_id"])
            return _oauth_error("invalid_grant", "PKCE verification failed")
        resource = form.get("resource")
        if resource and resource.rstrip("/") != _resource():
            return _oauth_error("invalid_target", f"resource must be {_resource()}")
        try:
            tokens = oauth_store.issue_tokens(config, record["grant_id"])
        except ValueError:
            return _oauth_error("invalid_grant", "The grant has ended")
        _audit("oauth_token_issued", client_id=client_id, grant_id=record["grant_id"])
        return _no_store(make_response(jsonify(tokens)))

    if grant_type == "refresh_token":
        # A public client names itself on every refresh (OAuth 2.1 §4.3.1).
        # Without it the binding check below had nothing to compare.
        if not client_id:
            return _oauth_error("invalid_request", "client_id is required")
        outcome: Dict[str, Any] = {}
        tokens = oauth_store.rotate_refresh(config, form.get("refresh_token") or "",
                                            outcome)
        if tokens is None:
            # A replay ends the grant, which an admin will want to find.
            _audit("oauth_refresh_refused", client_id=client_id, **outcome)
            return _oauth_error("invalid_grant", "The refresh token is unknown, "
                                "used, revoked or expired")
        grant = oauth_store.get_grant(config, tokens.pop("_grant_id"))
        if grant and not _same(grant["client_id"], client_id):
            oauth_store.revoke_grant(config, grant["grant_id"])
            _audit("oauth_refresh_refused", client_id=client_id,
                   grant_id=grant["grant_id"], reason="another_client")
            return _oauth_error("invalid_grant", "The refresh token belongs to another client")
        _audit("oauth_token_refreshed", client_id=client_id,
               grant_id=grant["grant_id"] if grant else None)
        return _no_store(make_response(jsonify(tokens)))

    return _oauth_error("unsupported_grant_type",
                        "grant_type must be authorization_code or refresh_token")


@oauth_bp.route(REVOKE_PATH, methods=["POST"])
def revoke():
    """RFC 7009: always 200, whether or not the token existed."""
    if _enabled():
        from potato.mcp_server import oauth_store

        token_value = request.form.get("token")
        if token_value:
            oauth_store.revoke_token(_config(), token_value)
    return _no_store(make_response("", 200))


@oauth_bp.route(REGISTER_PATH, methods=["POST"])
def register_client():
    """RFC 7591, only when the admin allows it. Approval still needs an admin."""
    if not _enabled() or not _oauth_settings().get("allow_dynamic_registration"):
        return _oauth_error("invalid_request", "Dynamic registration is not enabled; "
                            "use a client ID metadata document", 404)
    body = request.get_json(silent=True) or {}
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or \
            not all(isinstance(u, str) and _safe_redirect_uri(u) for u in uris):
        return _oauth_error("invalid_redirect_uri", "redirect_uris must be https "
                            "or loopback addresses")
    if body.get("token_endpoint_auth_method", "none") != "none":
        return _oauth_error("invalid_client_metadata", "only public clients are supported")
    if _oauth_settings().get("allowed_client_hosts"):
        return _oauth_error("invalid_client_metadata", "this study accepts only the "
                            "connectors in mcp.oauth.allowed_client_hosts", 403)
    from potato.mcp_server import oauth_store

    # Registration needs no sign-in, so it is capped: each one is a row an
    # admin never asked for.
    import time

    now = time.time()
    who = request.remote_addr or "?"
    mine = [t for t in _REGISTRATIONS.get(who, []) if now - t < 3600]
    if len(mine) >= DYNAMIC_CLIENTS_PER_ADDRESS_PER_HOUR or \
            oauth_store.recent_dynamic_clients(_config(), 3600) >= DYNAMIC_CLIENTS_PER_HOUR:
        return _oauth_error("temporarily_unavailable", "Too many registrations; "
                            "try again later", 429)
    mine.append(now)
    _REGISTRATIONS[who] = mine
    if len(_REGISTRATIONS) > 10000:  # never an unbounded table
        _REGISTRATIONS.clear()

    client_id = "dyn_" + secrets.token_urlsafe(16)
    metadata = {"client_id": client_id, "redirect_uris": uris,
                "client_name": str(body.get("client_name") or "Unnamed connector")[:80],
                "client_uri": body.get("client_uri")}
    oauth_store.save_client(_config(), client_id, metadata, dynamic=True)
    _audit("oauth_client_registered", client_id=client_id)
    return _no_store(make_response(jsonify({
        **metadata, "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"]}), 201))


# -------------------------------------------------------------------- grants --

@oauth_bp.route(GRANTS_PATH, methods=["GET"])
def grants_page():
    admin = admin_identity()
    if admin is None:
        # Inside the study's URL prefix when it runs behind one.
        return redirect(request.script_root + "/admin")
    from potato.mcp_server import oauth_store

    nonce = secrets.token_urlsafe(24)
    session["mcp_grants_nonce"] = nonce
    grants = oauth_store.list_grants(_config(), include_revoked=True) if _enabled() else []
    from datetime import datetime, timezone

    def day(ts):
        return (datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d")
                if ts else None)

    for g in grants:
        g["expires_display"] = day(g.get("expires_at"))
        g["created_display"] = day(g.get("created_at"))
        g["last_used_display"] = day(g.get("last_used_at")) or "never"
    response = make_response(render_template(
        "mcp_grants.html", grants=grants, nonce=nonce, enabled=_enabled(),
        task=_config().get("annotation_task_name", "Potato")))
    return _secure_page(response)


@oauth_bp.route(GRANTS_PATH + "/<grant_id>/revoke", methods=["POST"])
def revoke_grant_route(grant_id: str):
    admin = admin_identity()
    if admin is None:
        return jsonify({"error": "Admin sign-in required"}), 403
    nonce = session.get("mcp_grants_nonce")
    if not nonce or not _same(nonce, request.form.get("nonce") or ""):
        return jsonify({"error": "This page expired; reload it"}), 400
    from potato.mcp_server import oauth_store

    revoked = oauth_store.revoke_grant(_config(), grant_id)
    _audit("oauth_grant_revoked", grant_id=grant_id, by=admin)
    return redirect(request.script_root + GRANTS_PATH
                    + ("?revoked=" + grant_id if revoked else ""), code=303)


def _audit(event: str, **fields) -> None:
    from potato.mcp_server.live_handlers import audit

    audit(event, **fields)


def register_oauth_routes(flask_app, config) -> bool:
    """Register the OAuth endpoints and the grants page. Idempotent.

    Registered whenever the MCP surface is, so the grants page exists to say
    OAuth is off; every OAuth endpoint answers 404 until `mcp.oauth.enabled`.
    """
    if "mcp_oauth" in flask_app.blueprints:
        return True
    flask_app.register_blueprint(oauth_bp)
    return True
