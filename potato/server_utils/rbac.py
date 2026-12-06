"""
Role-Based Access Control (RBAC)

Generalizes Potato's historically ad-hoc authorization (a single shared admin
API key + an adjudicator allow-list + a quota-only ``user_roles`` map) into a
coherent role -> permission model.

Design goals
------------
* **Backward compatible.** With no ``rbac`` config block, behavior is identical
  to before: the shared ``admin_api_key`` is the only way to reach admin
  endpoints, ``adjudicator_users`` still authorizes adjudicators, and the
  ``user_roles`` map remains a pure workload-quota label. Nothing new is granted.
* **Superuser bypass preserved.** A valid ``admin_api_key`` (or debug mode)
  always passes every permission check, exactly as today.
* **Single entry point.** ``RBACManager.check(permission, request, session)`` is
  the one function every guard calls, and ``require_permission(...)`` is the one
  decorator that replaces the previously-duplicated ``admin_required`` copies.

The permission set is a small closed enum; roles map to sets of these
permissions. Roles come from (in precedence order) explicit
``rbac.user_role_assignments``, SSO/OAuth claim mappings, the legacy
``adjudicator_users`` allow-list, and finally the quota ``user_roles`` map (only
when the role name actually names a permissioned role -- otherwise a label like
``"novice"`` confers nothing, preserving existing semantics).
"""

import logging
import threading
from functools import wraps

logger = logging.getLogger(__name__)


class Permission:
    """Closed set of permission strings checked across the app."""

    VIEW_ADMIN_DASHBOARD = "view_admin_dashboard"
    MANAGE_ASSIGNMENT = "manage_assignment"
    MANAGE_CROWDSOURCING = "manage_crowdsourcing"
    MANAGE_USERS = "manage_users"
    ADJUDICATE = "adjudicate"
    EXPORT_DATA = "export_data"
    ANNOTATE = "annotate"
    # Admin writes with no narrower permission: running scoring, judge and
    # training jobs, refreshing data sources, clearing caches, sending a test
    # webhook. view_admin_dashboard is read access and never covers these.
    MANAGE_STUDY = "manage_study"

    ALL = frozenset(
        {
            VIEW_ADMIN_DASHBOARD,
            MANAGE_ASSIGNMENT,
            MANAGE_CROWDSOURCING,
            MANAGE_USERS,
            ADJUDICATE,
            EXPORT_DATA,
            ANNOTATE,
            MANAGE_STUDY,
        }
    )


# Built-in role -> permissions. Config ``rbac.roles`` is merged over this.
DEFAULT_ROLE_PERMISSIONS = {
    "admin": set(Permission.ALL),
    "adjudicator": {
        Permission.ADJUDICATE,
        Permission.EXPORT_DATA,
        Permission.ANNOTATE,
    },
    "annotator": {Permission.ANNOTATE},
}


class RBACManager:
    """Resolves roles and permissions for users from config.

    The manager is immutable after construction; it holds a reference to the
    application config so it can consult the shared admin key for the superuser
    bypass.
    """

    def __init__(self, config):
        self.config = config or {}
        rbac = self.config.get("rbac") or {}
        if not isinstance(rbac, dict):
            logger.warning("rbac config is not a mapping; ignoring")
            rbac = {}

        self.enabled = bool(rbac.get("enabled", bool(rbac)))

        # role -> set(permissions), defaults merged with config overrides.
        self.role_permissions = {
            name: set(perms) for name, perms in DEFAULT_ROLE_PERMISSIONS.items()
        }
        for role, perms in (rbac.get("roles") or {}).items():
            if isinstance(perms, (list, tuple, set)):
                self.role_permissions[role] = {str(p) for p in perms}

        # Explicit user -> role assignments (highest-precedence role source).
        self._user_role_assignments = dict(rbac.get("user_role_assignments") or {})

        # SSO/OAuth claim -> role mapping (e.g. "org:my-org" -> "adjudicator").
        self._sso_role_mapping = dict(rbac.get("sso_role_mapping") or {})

        # Legacy quota-only roles: user -> role label. These confer permissions
        # ONLY when the label names a permissioned role; otherwise ignored here.
        self._quota_user_roles = dict(self.config.get("user_roles") or {})

        # Legacy adjudicator allow-list -> implicit "adjudicator" role.
        adj = self.config.get("adjudication") or {}
        self._adjudicator_users = set(adj.get("adjudicator_users") or [])

    # ------------------------------------------------------------------
    # Role / permission resolution
    # ------------------------------------------------------------------
    def get_roles_for_user(self, username, sso_claims=None):
        """Return the set of role names that apply to ``username``.

        Sources, unioned (an explicit assignment does not suppress others, but
        it guarantees at least that role):
          1. ``rbac.user_role_assignments``
          2. ``rbac.sso_role_mapping`` matched against ``sso_claims``
          3. legacy ``adjudicator_users`` -> ``adjudicator``
          4. quota ``user_roles`` -- only if the label names a permissioned role
        """
        roles = set()
        if not username:
            return roles

        assigned = self._user_role_assignments.get(username)
        if assigned:
            roles.add(assigned)

        for claim in sso_claims or []:
            mapped = self._sso_role_mapping.get(claim)
            if mapped:
                roles.add(mapped)

        if username in self._adjudicator_users:
            roles.add("adjudicator")

        quota_role = self._quota_user_roles.get(username)
        if quota_role and quota_role in self.role_permissions:
            roles.add(quota_role)

        return roles

    def reserved_usernames(self):
        """Case-folded usernames the config gives a permission beyond annotating.

        A role is attached to a bare username, so whoever creates the
        account first holds it. These names are reserved: no self-service
        path (registration, passwordless sign-in, a crowd link) may create
        them, and none may sign in to them without a password. An admin
        issues the account with ``POST /admin/create_reset_token``.
        """
        names = set(self._user_role_assignments) | set(self._adjudicator_users) \
            | set(self._quota_user_roles)
        # Only a name that gets more than an annotator has: a worker given
        # the annotator role registers as before.
        reserved = {str(n).strip().casefold() for n in names
                    if self.get_permissions_for_user(n) - {Permission.ANNOTATE}}
        # Solo mode's owner runs the whole study (solo_mode.owner).
        solo = self.config.get("solo_mode") if isinstance(self.config, dict) else None
        if isinstance(solo, dict) and solo.get("enabled") and solo.get("owner"):
            reserved.add(str(solo["owner"]).strip().casefold())
        return reserved

    def is_reserved_username(self, username) -> bool:
        if not username:
            return False
        return str(username).strip().casefold() in self.reserved_usernames()

    def get_permissions_for_user(self, username, sso_claims=None):
        """Union of permissions across all of the user's roles."""
        perms = set()
        for role in self.get_roles_for_user(username, sso_claims):
            perms |= self.role_permissions.get(role, set())
        return perms

    def has_permission(self, username, permission, sso_claims=None):
        return permission in self.get_permissions_for_user(username, sso_claims)

    # ------------------------------------------------------------------
    # Superuser (shared admin key) bypass
    # ------------------------------------------------------------------
    def _debug_enabled(self, request=None):
        # The same rule as admin_key.debug_grants_admin: the debug admin
        # bypass is for requests from this machine. Checking the bare flag
        # here undid that rule: every admin route falls back to this check, so
        # debug on 0.0.0.0 (or behind gunicorn) gave anonymous callers full
        # admin.
        from potato.server_utils.admin_key import debug_grants_admin
        return debug_grants_admin(self.config, request)

    def _extract_api_key(self, request, session):
        api_key = None
        try:
            api_key = request.headers.get("X-API-Key")
        except Exception:
            api_key = None
        if not api_key and session is not None:
            from potato.server_utils.admin_key import session_admin_key
            api_key = session_admin_key(session, self.config)
        return api_key

    def has_valid_admin_key(self, request, session):
        """True only if a real shared admin key was provided and matches.

        Unlike ``admin_key.validate_admin_api_key`` this deliberately does NOT
        treat debug mode as a pass: debug is handled separately in ``check`` so
        that it opens the admin-dashboard tier without silently conferring the
        adjudicator role (which was gated independently before RBAC).
        """
        import hmac

        # Lazy import to avoid a circular dependency at module load.
        from potato.server_utils.admin_key import get_admin_api_key

        # Resolved first, and unconditionally, because this call is what
        # auto-generates the key and writes it to {task_dir}/admin_api_key.txt.
        # Returning early on a missing header meant an unauthenticated request
        # was told "Admin authentication required" while the file naming the
        # required key did not yet exist -- and presenting a WRONG key created
        # it, which is the wrong way round. Anyone whose first admin request
        # was to a route gated here had nowhere to read the answer.
        expected_key = get_admin_api_key(self.config)
        api_key = self._extract_api_key(request, session)
        if not api_key or not expected_key:
            return False
        return hmac.compare_digest(str(api_key), str(expected_key))

    def is_admin_superuser(self, request, session):
        """True if the request carries a valid admin API key (or debug mode).

        Mirrors the pre-RBAC admin check so key-based admins keep full access.
        Retained for backward compatibility; note ``check`` does NOT use this
        blanket bypass for the ``ADJUDICATE`` permission (see below).
        """
        return self.has_valid_admin_key(request, session) or self._debug_enabled(request)

    # ------------------------------------------------------------------
    # Single authorization entry point
    # ------------------------------------------------------------------
    def check(self, permission, request, session):
        """Return True if this request is authorized for ``permission``.

        Order:
          1. A valid shared admin key is a full superuser (all permissions).
          2. Debug mode opens the admin-dashboard tier exactly as before RBAC,
             but NOT the ``ADJUDICATE`` role -- that gate was always separate
             (the legacy ``adjudicator_users`` allow-list), so debug must not
             turn every logged-in user into an adjudicator.
          3. Otherwise, the logged-in user's role-derived permissions.
        """
        if self.has_valid_admin_key(request, session):
            return True

        if permission in mcp_granted_permissions():
            return True

        if self._debug_enabled(request) and permission != Permission.ADJUDICATE:
            return True

        username = session.get("username") if session is not None else None
        if not username:
            return False

        sso_claims = None
        if session is not None:
            sso_claims = session.get("sso_claims")
        return self.has_permission(username, permission, sso_claims)


# ---------------------------------------------------------------------------
# MCP agent authorization
# ---------------------------------------------------------------------------
#
# The MCP surface authorizes a call before dispatching it: the token's role is
# checked against the tool's declared permission in `mcp_server.routes`. A tool
# whose handler then calls an admin-gated method hit a *second* gate that only
# knows about admin API keys and browser sessions, and an agent has neither --
# so `live_get_agreement`, granted to an admin-role token and logged as such,
# came back "Admin access required". Two authorization systems disagreeing
# about the same caller.
#
# The MCP gate publishes what it granted here, for the duration of one request,
# and this is the only writer.

def grant_mcp_permissions(permissions):
    """Record what the MCP gate authorized for the current request."""
    try:
        from flask import g
        g._mcp_granted_permissions = frozenset(permissions or ())
    except Exception:  # pragma: no cover - no app context, nothing to grant
        pass


def mcp_granted_permissions():
    """Permissions the MCP gate granted this request, or an empty set."""
    try:
        from flask import g, has_request_context
        if not has_request_context():
            return frozenset()
        return getattr(g, "_mcp_granted_permissions", frozenset())
    except Exception:  # pragma: no cover
        return frozenset()


# ---------------------------------------------------------------------------
# Singleton management
# ---------------------------------------------------------------------------
_RBAC_MANAGER = None
_RBAC_LOCK = threading.Lock()


def init_rbac_manager(config):
    """Initialize (or reinitialize) the singleton RBACManager."""
    global _RBAC_MANAGER
    with _RBAC_LOCK:
        _RBAC_MANAGER = RBACManager(config)
    return _RBAC_MANAGER


def is_reserved_username(username) -> bool:
    """Whether ``username`` is named in the config with a permission.

    See :meth:`RBACManager.reserved_usernames`. False when RBAC state cannot
    be built, so a broken config does not lock people out of signing up.
    """
    try:
        return get_rbac_manager().is_reserved_username(username)
    except Exception:  # noqa: BLE001
        return False


def get_rbac_manager():
    """Get the singleton RBACManager, lazily building it from the app config.

    Lazy construction keeps this safe for code paths (and tests) that reach a
    guard before startup has explicitly initialized the manager.
    """
    global _RBAC_MANAGER
    if _RBAC_MANAGER is None:
        with _RBAC_LOCK:
            if _RBAC_MANAGER is None:
                try:
                    from potato.flask_server import config as _config
                except Exception:
                    _config = {}
                _RBAC_MANAGER = RBACManager(_config)
    return _RBAC_MANAGER


def clear_rbac_manager():
    """Clear the singleton (for testing)."""
    global _RBAC_MANAGER
    with _RBAC_LOCK:
        _RBAC_MANAGER = None


# ---------------------------------------------------------------------------
# Reusable decorator (replaces the duplicated admin_required copies)
# ---------------------------------------------------------------------------
def require_permission(permission):
    """Decorator factory gating an endpoint on a single permission.

    Returns JSON 403 when the request lacks the permission (preserving the
    historical ``admin_required`` contract, which always returned 403). The
    shared admin key and debug mode always pass (handled inside
    ``RBACManager.check``).
    """

    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            from flask import request, session, jsonify

            mgr = get_rbac_manager()
            if mgr.check(permission, request, session):
                return f(*args, **kwargs)
            return jsonify({"error": "Admin authentication required"}), 403

        # Read by admin_permissions' floor, which needs to know an admin
        # route wherever it is mounted, not only under /admin.
        decorated_function.potato_required_permission = permission
        return decorated_function

    return decorator
