"""Handlers that catch an unexpected exception answer with the operation that
failed, not the exception's text.

About a hundred handlers returned ``str(e)`` (GitHub code scanning,
py/stack-trace-exposure). The text of a library error can carry absolute
paths, hosts and ports, or a provider's error body. Each test makes one
representative handler fail with such a message and checks the response.
"""

from unittest.mock import MagicMock, patch

import flask
import pytest

SECRET = "/srv/private/annotation_output/alice/user_state.json"


def _boom(*_a, **_k):
    raise RuntimeError(f"cannot open {SECRET}: permission denied")


def _body(response):
    body, status = response if isinstance(response, tuple) else (response, 200)
    if isinstance(body, dict):
        return body, status
    return body.get_json(), status


def test_admin_dashboard_method():
    from potato.admin import AdminDashboard

    dash = AdminDashboard.__new__(AdminDashboard)
    dash.logger = MagicMock()
    dash.check_admin_access = lambda: True
    with patch("potato.admin.get_user_state_manager", _boom):
        payload, status = AdminDashboard.get_dashboard_overview(dash)

    assert status == 500
    assert SECRET not in str(payload)
    assert "dashboard overview" in payload["error"]
    dash.logger.exception.assert_called_once()


def test_admin_route_with_its_own_except():
    from potato import routes

    app = flask.Flask(__name__)
    with patch.object(routes, "validate_admin_api_key", lambda _k: True), \
            patch("potato.ai.icl_labeler.get_icl_labeler", _boom), \
            app.test_request_context("/admin/api/icl/status"):
        payload, status = _body(routes.admin_api_icl_status())

    assert status == 500
    assert SECRET not in str(payload)
    assert "see the server log" in payload["error"]


def test_web_proxy_frameable_check():
    """A logged-in annotator's request: the reason names the failure class,
    not the connection error's text."""
    from potato import web_proxy

    app = flask.Flask(__name__)
    app.secret_key = "t"
    handler = getattr(web_proxy.check_frameable, "__wrapped__",
                      web_proxy.check_frameable)
    with patch("potato.server_utils.url_guard.fetch", _boom), \
            app.test_request_context("/api/web_agent/check_frameable?url=https://example.org"):
        payload, _status = _body(handler())

    assert payload["frameable"] is False
    assert SECRET not in payload["reason"]
    assert "RuntimeError" in payload["reason"]


def test_web_proxy_blocked_address_hides_the_resolution():
    """url_guard's reason says what a hostname resolved to; the browser gets
    only that the address is not allowed."""
    from potato import web_proxy
    from potato.server_utils import url_guard

    def refuse(*_a, **_k):
        raise url_guard.URLNotAllowed("host 'intranet' resolves to 10.0.0.7 (private)")

    app = flask.Flask(__name__)
    handler = getattr(web_proxy.check_frameable, "__wrapped__",
                      web_proxy.check_frameable)
    with patch("potato.server_utils.url_guard.fetch", refuse), \
            app.test_request_context("/api/web_agent/check_frameable?url=https://intranet"):
        payload, _status = _body(handler())

    assert "not allowed" in payload["reason"]
    assert "10.0.0.7" not in payload["reason"]


@pytest.mark.parametrize("text", [
    f"cannot read {SECRET}",
    f"File {SECRET} is not a gzip file",
])
def test_public_error_keeps_the_message_and_drops_the_directory(text):
    from potato.server_utils.public_errors import public_error

    out = public_error(RuntimeError(text))
    assert "/srv/private" not in out
    assert "user_state.json" in out
