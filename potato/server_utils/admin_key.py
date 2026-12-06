"""
Admin API Key Resolution

Shared utility for resolving the admin API key from config, environment,
or auto-generated key file. Used by both routes.py and admin.py to ensure
consistent authentication across all admin endpoints.
"""

import ipaddress
import os
import hmac
import logging

logger = logging.getLogger(__name__)

# Cache for auto-generated admin API key
_generated_admin_api_key = None


def get_admin_api_key(config):
    """Get the admin API key from config, environment variable, or auto-generate one.

    Priority order:
    1. Config file: admin_api_key setting
    2. Environment variable: POTATO_ADMIN_API_KEY
    3. Auto-generated: Creates a random key and saves it to {task_dir}/admin_api_key.txt

    Args:
        config: The application config dict.

    Returns:
        str or None: The admin API key, or None if generation fails.
    """
    global _generated_admin_api_key

    # Check config first
    configured_key = config.get("admin_api_key")
    if configured_key:
        return configured_key

    # Check environment variable
    env_key = os.environ.get("POTATO_ADMIN_API_KEY")
    if env_key:
        return env_key

    # Return cached generated key if we have one
    if _generated_admin_api_key:
        return _generated_admin_api_key

    # Auto-generate a key and save it to task directory
    task_dir = config.get("task_dir", ".")
    if not task_dir:
        task_dir = "."

    key_file_path = os.path.join(task_dir, "admin_api_key.txt")

    # Check if a key file already exists (from previous run)
    if os.path.exists(key_file_path):
        try:
            with open(key_file_path, 'r', encoding='utf-8') as f:
                existing_key = f.read().strip()
                if existing_key:
                    _generated_admin_api_key = existing_key
                    _restrict_to_owner(key_file_path)
                    logger.info(f"Loaded existing admin API key from {key_file_path}")
                    return _generated_admin_api_key
        except Exception as e:
            logger.warning(f"Could not read existing admin API key file: {e}")

    # Generate a new key
    import secrets
    _generated_admin_api_key = secrets.token_urlsafe(32)

    # Save to file, readable only by this user: the key is a full admin
    # credential, and the umask's default mode let every local user read it.
    try:
        fd = os.open(key_file_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(_generated_admin_api_key)
        _restrict_to_owner(key_file_path)
        logger.info(f"Generated admin API key and saved to {key_file_path}")
        logger.info(f"Use this key to access the admin dashboard at /admin")
    except Exception as e:
        # Never the key itself: logs are shipped, shared and pasted into
        # issues, and a logged key is an admin login for whoever reads them.
        logger.warning(
            f"Could not save the generated admin API key to {key_file_path}: {e}. "
            "The admin dashboard and admin API cannot be reached with it. Set "
            "admin_api_key in the config or POTATO_ADMIN_API_KEY in the "
            "environment, and restart.")

    return _generated_admin_api_key


def _restrict_to_owner(path):
    """Make a key file readable by its owner only, where the platform allows.
    A file written by an older Potato has the umask's mode, usually 0644."""
    try:
        if os.stat(path).st_mode & 0o077:
            os.chmod(path, 0o600)
    except OSError:
        pass


def admin_api_key_source(config):
    """Where the key that ``get_admin_api_key`` returns comes from.

    ``"config"``, ``"env"`` or ``"file"``, in the same priority order. The
    admin login page used to say the key was in ``admin_api_key.txt`` even
    when the config file set ``admin_api_key`` inline, so an administrator
    who followed the instruction looked for a file that was never written.
    """
    if config.get("admin_api_key"):
        return "config"
    if os.environ.get("POTATO_ADMIN_API_KEY"):
        return "env"
    return "file"


def is_loopback_bind(config) -> bool:
    """True when the server is bound to loopback only.

    The debug conveniences are for a server only the developer can reach. On
    any other interface they are a way in for whoever else can connect.
    """
    host = str(config.get("host", "0.0.0.0")).strip()
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        # A hostname we cannot classify. Treat as not-loopback: the failure
        # mode of guessing wrong in the other direction is an open admin API.
        return False


#: Headers a reverse proxy adds. A request carrying one came from elsewhere,
#: whatever its socket address says.
_FORWARDING_HEADERS = ("X-Forwarded-For", "X-Real-IP", "Forwarded")


def request_is_local(request) -> bool:
    """True when this request came from this machine: a loopback peer, and no
    proxy header saying it was forwarded from somewhere else."""
    try:
        if any(request.headers.get(h) for h in _FORWARDING_HEADERS):
            return False
        return ipaddress.ip_address(request.remote_addr or "").is_loopback
    except (ValueError, AttributeError, TypeError):
        return False


def debug_grants_admin(config, request=None) -> bool:
    """Whether `debug: true` should bypass admin authentication for this call.

    Debug bypassing the admin key is deliberate and documented, but it was
    unconditional, so a server started with `debug: true` on the default
    0.0.0.0 bind handed the admin dashboard and the admin API to anyone who
    could reach the port. It applies to requests from this machine: the
    request must come over loopback with no forwarding header, on any bind.
    A loopback bind is not enough by itself, because a reverse proxy or tunnel
    on the same host forwards other machines' requests to 127.0.0.1. Other
    callers need the admin API key, as without debug. With no request at all
    (a check made outside a request), a loopback bind still grants it.
    """
    if not config.get("debug", False):
        return False
    if request is None:
        try:
            from flask import has_request_context, request as current
            request = current if has_request_context() else None
        except Exception:
            request = None
    if request is None:
        return is_loopback_bind(config)
    return request_is_local(request) and _browser_cannot_be_borrowed(request)


def _loopback_host(request) -> bool:
    """The Host the request was sent to names this machine."""
    raw = (getattr(request, "host", "") or "").lower()
    if raw.startswith("["):            # [::1]:8000
        host = raw[1:].split("]", 1)[0]
    else:                              # localhost:8000
        host = raw.rsplit(":", 1)[0]
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _browser_cannot_be_borrowed(request) -> bool:
    """A loopback request from the developer's own browser, not one a web
    page made that browser send.

    The debug bypass trusts the socket address. A page on another site can
    still reach a debug server on localhost through the developer's
    browser: by DNS rebinding (its own hostname re-resolved to 127.0.0.1,
    so the browser treats the answers as same-origin and lets the page read
    them) or by a plain cross-site form post. So the Host header must name
    this machine, and a write must not come from another origin.
    """
    # A stand-in request with no Host at all (a caller below the routes)
    # carries no browser to borrow; the socket rule above already applied.
    if getattr(request, "host", None) is None:
        return True
    if not _loopback_host(request):
        return False
    if getattr(request, "method", "GET") in ("POST", "PUT", "PATCH", "DELETE"):
        try:
            from potato.server_utils.origin_check import is_same_origin
            return is_same_origin(request)
        except Exception:  # noqa: BLE001
            return False
    return True


def validate_admin_api_key(provided_key, config):
    """Validate an admin API key against the configured or auto-generated key.

    Args:
        provided_key: The API key provided in the request.
        config: The application config dict.

    Returns:
        bool: True if the key is valid, or debug mode is on and the request
        comes from this machine (see debug_grants_admin).
    """
    if debug_grants_admin(config):
        return True

    expected_key = get_admin_api_key(config)
    if not expected_key:
        logger.warning("Could not obtain admin API key")
        return False

    # Use constant-time comparison to prevent timing attacks
    return hmac.compare_digest(str(provided_key or ""), expected_key)


# --------------------------------------------------------------------------
# The admin key in the session cookie
# --------------------------------------------------------------------------
#
# Signing in to the dashboard with the key stored the key itself in the
# session. Flask's cookie session is signed, not encrypted: anyone holding
# the cookie (a HAR file, a proxy log, a shared machine) read the permanent
# master key out of it with base64, and logging out did not take it back.
# The session now holds a marker derived from the key, which proves the key
# was presented and cannot be turned back into it.

_SESSION_MARKER = "admin_key_marker"
_LEGACY_SESSION_KEY = "admin_api_key"


def _key_marker(key: str) -> str:
    import hashlib
    import hmac as _hmac
    return _hmac.new(str(key).encode("utf-8"), b"potato-admin-session-v1",
                     hashlib.sha256).hexdigest()


def remember_admin_key(session, key: str) -> None:
    """Record in the session that the admin key was presented."""
    session.pop(_LEGACY_SESSION_KEY, None)
    session[_SESSION_MARKER] = _key_marker(key)


def session_admin_key(session, config=None):
    """The configured admin key when this session presented it, else None.

    Callers compare the result against the key as they compared the stored
    key before, so every check keeps its own rules. A session from before
    this change still holding the raw key is moved to the marker.
    """
    import hmac as _hmac
    if session is None:
        return None
    try:
        expected = get_admin_api_key(config)
    except Exception:  # noqa: BLE001 - no key configured
        return None
    if not expected:
        return None
    legacy = session.get(_LEGACY_SESSION_KEY)
    if legacy is not None:
        session.pop(_LEGACY_SESSION_KEY, None)
        if _hmac.compare_digest(str(legacy), str(expected)):
            session[_SESSION_MARKER] = _key_marker(expected)
    marker = session.get(_SESSION_MARKER)
    if marker and _hmac.compare_digest(str(marker), _key_marker(expected)):
        return expected
    return None
