"""Study media is served to signed-in people only.

``/media/<path>`` and the routes beside it (the media proxy, point clouds,
depth maps, deep-zoom tiles, IIIF, episodes, trace screenshots, waveforms)
answered anyone who could reach the port, with or without a session. A
filename such as ``image_0001.jpg`` is easy to guess, so held-out and
medical images were open to the internet. ``/media/volume`` already asked
for a login; the family now does as one.

:func:`media_login_gate` runs before every request and refuses an anonymous
request to any endpoint in :data:`MEDIA_ENDPOINTS`. A signed-in participant,
an admin (key or role), and loopback debug pass, as on ``/media/volume``.
"""

from __future__ import annotations

#: Endpoints that serve study files. Checked by name, so a route moved to
#: another path keeps its gate; tests/server/test_anonymous_access_sweep.py
#: walks the url_map and fails on a media route missing from here.
MEDIA_ENDPOINTS = frozenset({
    "serve_media",
    "media_proxy",
    "media_info",
    "media_point_cloud",
    "media_depth",
    "media_tile_descriptor",
    "media_tile_image",
    "media_iiif_info",
    "media_iiif_image",
    "episode_manifest",
    "episode_list",
    "serve_trace_screenshot",
    "get_waveform_data",
})


#: Other routes the annotation page calls that answered without a session:
#: the study's schemes and colours, a debug page, the AI assistant (a 500
#: with no session), the chat widget's config.
SIGNED_IN_ENDPOINTS = MEDIA_ENDPOINTS | frozenset({
    "get_span_colors",
    "get_annotation_schemas",
    "test_span_colors",
    "ai_assistant",
    "chat_config",
})


def media_login_gate():
    """``before_request`` hook: 401 for an anonymous request to any endpoint
    in :data:`SIGNED_IN_ENDPOINTS`."""
    from flask import jsonify, request, session

    if request.endpoint not in SIGNED_IN_ENDPOINTS:
        return None
    if session.get("username"):
        return None
    try:
        from potato.server_utils.rbac import Permission, get_rbac_manager
        rbac = get_rbac_manager()
        # Loopback debug, as the admin floor and /media/volume allow it.
        if rbac._debug_enabled(request):
            return None
        if rbac.check(Permission.VIEW_ADMIN_DASHBOARD, request, session):
            return None
    except Exception:  # noqa: BLE001 - no config or RBAC state: not signed in
        pass
    response = jsonify({"error": "Authentication required"})
    response.status_code = 401
    response.headers["Cache-Control"] = "no-store"
    return response
