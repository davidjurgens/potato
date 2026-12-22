"""The permission an admin request needs beyond reading the dashboard.

``view_admin_dashboard`` is read access (docs/auth-users/roles_and_permissions.md).
Every admin route checks it, and most of them check nothing stronger, because
the guard each one calls defaults to it. So a custom role holding only that
permission could download the study archive (GHSA-ch53), start paid judge and
training runs, refresh data sources and send test webhooks.

:func:`admin_permission_floor` runs before every request and closes that in
one place. An admin route is one under an admin path, one behind
``require_permission(view_admin_dashboard)`` wherever it is mounted (the
``admin_required`` of /datasets, /solo, /boundary, /judge_calibration and the
rest), or one in :data:`INLINE_ADMIN_ENDPOINTS`. A caller the dashboard check
lets in must also hold the permission this module names for the route:

* a write (any method but GET and HEAD) on an admin route needs the
  permission in :data:`WRITE_PERMISSIONS`, or ``manage_study`` when the route
  is not listed, so a new admin write is closed until someone decides
  otherwise;
* a read in :data:`EXPORT_READS` hands over the data rather than showing the
  dashboard, and needs ``export_data``.

A caller the dashboard check does not let in is left to the route's own
guard, which answers them as it always has; an adjudicator reaching the
codebook routes is one such caller.

The floor only adds a requirement. A route still runs its own check, and the
shared admin key and loopback debug mode pass every permission as before.
"""

from __future__ import annotations

from typing import Optional

from potato.server_utils.rbac import Permission

#: Admin writes whose permission is not ``manage_study``. ``None`` means the
#: dashboard check is enough: the route changes nothing (a search sent as a
#: POST) or acts only on the caller's own session.
WRITE_PERMISSIONS = {
    # Ending the caller's own admin session.
    "admin_logout": None,
    # A search with its query in the body.
    "curation.api_search": None,
    # Assignment.
    "admin_api_config": Permission.MANAGE_ASSIGNMENT,
    "admin_api_set_user_instances": Permission.MANAGE_ASSIGNMENT,
    "admin_api_reclaim_instance": Permission.MANAGE_ASSIGNMENT,
    "review_workflow.review_assign_api": Permission.MANAGE_ASSIGNMENT,
    "review_workflow.review_move_api": Permission.MANAGE_ASSIGNMENT,
    "review_workflow.review_rework_api": Permission.MANAGE_ASSIGNMENT,
    "eval_admin.control_assignment": Permission.MANAGE_ASSIGNMENT,
    # Accounts and participant contact details.
    "admin_reset_password": Permission.MANAGE_USERS,
    # Lifting a quality-control block reopens a participant's task.
    "admin_api_unblock_user": Permission.MANAGE_USERS,
    "admin_create_reset_token": Permission.MANAGE_USERS,
    "admin_api_schedule_contact_delete": Permission.MANAGE_USERS,
    "admin_api_schedule_close_round": Permission.MANAGE_USERS,
    "admin_api_schedule_tick": Permission.MANAGE_USERS,
    # The data leaving the server.
    "admin_api_export": Permission.EXPORT_DATA,
    "admin_api_create_snapshot": Permission.EXPORT_DATA,
    "publish.api_preview": Permission.EXPORT_DATA,
    "publish.api_start": Permission.EXPORT_DATA,
    # Codebook changes, which adjudicators make too.
    "codebook.admin_merge": Permission.ADJUDICATE,
    "codebook.admin_split": Permission.ADJUDICATE,
    "codebook.admin_confirm_proposal": Permission.ADJUDICATE,
    "codebook.admin_reject_proposal": Permission.ADJUDICATE,
}

#: Crowd-platform writes, by blueprint: every route in it pays or messages
#: participants.
WRITE_BLUEPRINT_PERMISSIONS = {
    "crowd_admin": Permission.MANAGE_CROWDSOURCING,
}

#: Admin reads that return the study's data as a file or a full dump.
EXPORT_READS = frozenset({
    "admin_api_data_manifest",
    "admin_api_data_archive",
    "admin_perspectivist_export",
    "arena.api_export_dpo",
    "publish.api_download",
    "boundary.export",
    "psychometrics.export",
    "thinkaloud.export",
    "truth_serum.export",
    "solo_mode.api_export",
    "datasets.api_export_dataset",
    "datasets.api_optimize_export",
    "datasets.api_export_rewards",
    "datasets.redteam_export",
})

#: Admin routes outside /admin whose guard is written inline in the view, so
#: it carries no mark the floor can read. Routes behind require_permission
#: carry one (``potato_required_permission``) and need no entry here.
INLINE_ADMIN_ENDPOINTS = frozenset({
    "shutdown",
    "training_api.register_backend",
})

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_admin_path(path: str) -> bool:
    return path == "/admin" or path.startswith("/admin/") or "/admin/" in path


def is_admin_route(endpoint: Optional[str], path: str, view=None) -> bool:
    """An admin route: under an admin path, behind the dashboard permission, or listed."""
    if not endpoint:
        return False
    return (is_admin_path(path)
            or getattr(view, "potato_required_permission", None)
            == Permission.VIEW_ADMIN_DASHBOARD
            or endpoint in INLINE_ADMIN_ENDPOINTS)


def required_permission(endpoint: Optional[str], method: str, path: str,
                        view=None) -> Optional[str]:
    """The permission this request needs beyond the dashboard check, or None."""
    if not is_admin_route(endpoint, path, view):
        return None
    if method.upper() in _READ_METHODS:
        return Permission.EXPORT_DATA if endpoint in EXPORT_READS else None
    if endpoint in WRITE_PERMISSIONS:
        return WRITE_PERMISSIONS[endpoint]
    blueprint = endpoint.split(".", 1)[0] if "." in endpoint else None
    if blueprint in WRITE_BLUEPRINT_PERMISSIONS:
        return WRITE_BLUEPRINT_PERMISSIONS[blueprint]
    return Permission.MANAGE_STUDY


def admin_override_allowed(request, session) -> bool:
    """Whether the caller may use an admin override on a participant route.

    Collab, rooms and the live agents let an admin act on sessions and items
    that are not theirs, from routes that participants use too, so the floor
    cannot key on the endpoint. A read needs the dashboard permission, as
    before; a write needs ``manage_study``, as every other admin write does.
    """
    from potato.server_utils.rbac import get_rbac_manager
    needed = (Permission.VIEW_ADMIN_DASHBOARD
              if request.method.upper() in _READ_METHODS
              else Permission.MANAGE_STUDY)
    try:
        return bool(get_rbac_manager().check(needed, request, session))
    except Exception:  # noqa: BLE001 - no RBAC state: not an admin
        return False


def admin_permission_floor():
    """``before_request`` hook: refuse a dashboard-only caller a write or an export."""
    from flask import current_app, jsonify, request, session

    view = current_app.view_functions.get(request.endpoint) if request.endpoint else None
    needed = required_permission(request.endpoint, request.method, request.path, view)
    if needed is None:
        return None
    from potato.server_utils.rbac import get_rbac_manager
    try:
        rbac = get_rbac_manager()
        # Loopback debug mode is the admin, and the floor is about roles.
        # (check() withholds adjudicate in debug, which would close the
        # codebook writes that debug opens today.)
        if rbac._debug_enabled(request):
            return None
        if rbac.check(needed, request, session):
            return None
        if not rbac.check(Permission.VIEW_ADMIN_DASHBOARD, request, session):
            # Not a dashboard user: the route's own guard decides.
            return None
    except Exception:  # noqa: BLE001 - no RBAC state: the route decides
        return None
    message = f"This needs the {needed} permission"
    return jsonify({"status": "error", "error": message, "message": message}), 403
