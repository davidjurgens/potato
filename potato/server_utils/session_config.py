"""Flask session configuration — signing key and cookie lifetime.

Split out of ``flask_server.configure_app`` and ``routes.configure_routes``, which
carried byte-identical copies of this logic with two different
``session_lifetime_days`` defaults (2 and 7). Because ``configure_app`` calls
``configure_routes`` and then overwrites the lifetime, the live server got 2 and
the in-process test harness — which builds the app through ``configure_routes``
alone — got 7. Both now go through here.
"""

import hashlib
import hmac
import logging
import os
import secrets
from datetime import timedelta

logger = logging.getLogger(__name__)

DEFAULT_SESSION_LIFETIME_DAYS = 2


def resolve_secret_key(config: dict):
    """Return the configured Flask signing key, or None to use an ephemeral one.

    Resolution order is ``config["secret_key"]`` then ``POTATO_SECRET_KEY``.

    An explicitly supplied key is honoured whether or not ``persist_sessions`` is
    set. Previously the key was read *only* under ``persist_sessions``, so a
    deployment that set ``POTATO_SECRET_KEY`` and nothing else silently got a
    random per-process key instead — which under more than one server process
    means a session cookie signed by one process is rejected by the others, and
    users get logged out at random.
    """
    return config.get("secret_key") or os.environ.get("POTATO_SECRET_KEY") or None


def study_scope(config: dict) -> str:
    """What tells this study apart from another on the same machine: its
    name and the folder its annotations are written to. Every process of one
    study shares both."""
    out = config.get("output_annotation_dir") or config.get("task_dir") or "."
    return "%s\n%s" % (config.get("annotation_task_name") or "",
                        os.path.realpath(str(out)))


def study_signing_key(secret_key, config: dict) -> str:
    """The key this study signs its cookies and tokens with, derived from the
    configured one.

    A session holds only a username. Two studies started with one
    ``POTATO_SECRET_KEY`` (exported once in a shell, or set in a shared
    environment file) used to accept each other's cookies: register as
    ``pi`` in an open study, and the cookie signed you in as ``pi``, with
    that account's roles, in the other. Deriving the key per study makes
    each study refuse the other's cookies, proxy tokens and SAML state.
    """
    raw = secret_key.encode("utf-8") if isinstance(secret_key, str) else bytes(secret_key)
    return hmac.new(raw, b"potato-study-session\n" + study_scope(config).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def configure_session(app, config: dict) -> None:
    """Set ``app.secret_key`` and the permanent-session lifetime from config."""
    secret_key = resolve_secret_key(config)

    if secret_key:
        app.secret_key = study_signing_key(secret_key, config)
    elif config.get("persist_sessions", False):
        raise ValueError(
            "persist_sessions is enabled but no secret_key is configured. "
            "Set 'secret_key' in your config file or POTATO_SECRET_KEY environment variable."
        )
    else:
        # No key configured and sessions need not survive a restart: a fresh
        # random key per process is the safe default.
        app.secret_key = secrets.token_hex(32)

    lifetime_days = config.get("session_lifetime_days", DEFAULT_SESSION_LIFETIME_DAYS)
    app.permanent_session_lifetime = timedelta(days=lifetime_days)

    configure_cookie_flags(app, config)

    scope_session_cookie_to_prefix(app)


_SAMESITE_VALUES = {"lax": "Lax", "strict": "Strict", "none": "None"}


def _is_crowd_deployment(config: dict) -> bool:
    crowd = config.get("crowdsourcing") or {}
    login_type = (config.get("login") or {}).get("type", "standard")
    return bool(isinstance(crowd, dict) and crowd.get("provider")) or \
        login_type in ("url_direct", "prolific")


def configure_cookie_flags(app, config: dict) -> None:
    """Set the session cookie's SameSite and Secure attributes.

    SameSite=Lax keeps the browser from sending the session cookie with a POST
    from another site, which is what a cross-site request forgery needs. It is
    the default unless the deployment is a crowd study: a platform such as
    MTurk shows the task inside its own page, and a Lax cookie is not sent from
    inside another site's frame. Crowd deployments keep the browser default
    unless ``session_cookie_samesite`` says otherwise; ``None`` there needs
    ``session_cookie_secure`` and HTTPS.
    """
    configured = config.get("session_cookie_samesite")
    if configured is not None:
        value = _SAMESITE_VALUES.get(str(configured).strip().lower())
        if value is None:
            raise ValueError("session_cookie_samesite must be Lax, Strict or None, "
                             f"not {configured!r}")
        app.config["SESSION_COOKIE_SAMESITE"] = value
    elif not _is_crowd_deployment(config):
        app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    secure = bool(config.get("session_cookie_secure", False))
    if app.config.get("SESSION_COOKIE_SAMESITE") == "None" and not secure:
        raise ValueError("session_cookie_samesite: None requires "
                         "session_cookie_secure: true (browsers drop the cookie otherwise)")
    app.config["SESSION_COOKIE_SECURE"] = secure
    if "session_cookie_secure" not in config:
        # Not set: mark the cookie Secure whenever the request arrived over
        # https (directly, or through a proxy ProxyFix trusts). With the flag
        # off by default, one http:// request to an https study sent the
        # session in clear text.
        _install_secure_on_https(app)


def _install_secure_on_https(app) -> None:
    from flask.sessions import SecureCookieSessionInterface

    installed = getattr(app, "session_interface", None)
    if installed is None or getattr(installed, "_potato_secure_on_https", False):
        return
    base = type(installed)
    if not issubclass(base, SecureCookieSessionInterface):
        return

    class SecureOnHttpsSessionInterface(base):
        _potato_secure_on_https = True
        # Potato's own: the prefix-scoping and static-skipping overrides
        # extend it rather than standing down for a deployment's interface.
        _potato_owned = True

        def get_cookie_secure(self, app):
            from flask import has_request_context, request
            if has_request_context() and request.is_secure:
                return True
            return super().get_cookie_secure(app)

    app.session_interface = SecureOnHttpsSessionInterface()


def scope_session_cookie_to_prefix(app) -> None:
    """Scope the session cookie to the deployment prefix.

    Two studies behind one nginx -- ``/app1`` and ``/app2`` on one host -- each
    sign the ``session`` cookie with their own key. Flask scopes that cookie to
    ``SESSION_COOKIE_PATH`` or ``APPLICATION_ROOT``, and both default to ``/``.
    So the browser keeps one cookie for the whole host, each login overwrites
    the other study's cookie, and neither process can verify the other's
    signature. The victim study bounces the annotator back to its login page.
    One study alone never shows this. Adding the second breaks both.

    The prefix reaches Flask as the WSGI ``SCRIPT_NAME``, which both proxy
    mechanisms converge on: ``POTATO_URL_PREFIX`` sets it directly and ProxyFix
    derives it from ``X-Forwarded-Prefix``. ``request.script_root`` surfaces the
    value, so one read covers both. An explicit ``SESSION_COOKIE_PATH`` still
    wins, and a deployment without a prefix keeps ``/``.
    """
    from flask import has_request_context, request
    from flask.sessions import SecureCookieSessionInterface

    # Idempotent: ``configure_routes`` can run more than once on one app in the
    # test harness, and a second wrap would nest the subclass again.
    if getattr(app, "_potato_prefix_scoped_session", False):
        return

    # A deployment that installs a session backend of its own (server-side
    # sessions, for example) owns its own cookie path. So does a stub app that
    # has no session interface at all, which is what the unit tests for key
    # resolution pass in.
    installed = getattr(app, "session_interface", None)
    if installed is None:
        return
    if type(installed) is not SecureCookieSessionInterface and not getattr(
            installed, "_potato_owned", False):
        return

    class _PrefixScopedSessionInterface(type(installed)):
        # Lets Potato's other session override extend this one instead of
        # mistaking it for an interface the deployment supplied.
        _potato_owned = True

        def get_cookie_path(self, app):
            configured = app.config.get("SESSION_COOKIE_PATH")
            if configured:
                return configured
            if has_request_context() and request.script_root:
                return request.script_root
            return super().get_cookie_path(app)

    app.session_interface = _PrefixScopedSessionInterface()
    app._potato_prefix_scoped_session = True
