"""/admin/api/decision_assist/promotion keeps library errors out of the
response (CodeQL py/stack-trace-exposure, 2.16.0). The route catches any
exception from comparing or promoting models and returned
"<ExceptionType>: <message>"; that text is now logged instead."""

import logging
from unittest.mock import MagicMock, patch

from flask import Flask


def test_a_comparison_error_is_logged_not_returned(caplog):
    from potato import routes
    from potato.ai import decision_promotion as dp

    def broken(config, states):
        raise OSError(2, "No such file or directory", "/srv/models/laya/run-7/adapter.bin")

    usm = MagicMock()
    usm.get_user_ids.return_value = []
    app = Flask(__name__)
    with app.test_request_context("/admin/api/decision_assist/promotion", method="GET"), \
            patch.object(routes.admin_dashboard, "check_admin_access", return_value=True), \
            patch.object(routes, "get_user_state_manager", return_value=usm), \
            patch.object(dp, "settings", return_value={"enabled": True}), \
            patch.object(dp, "read_pointer", return_value={}), \
            patch.object(dp, "compare", broken), \
            caplog.at_level(logging.ERROR):
        body, status = routes.admin_api_decision_promotion()
    assert status == 500
    assert body.get_json() == {"error": "Comparing the decision models failed; see the server log"}
    assert "/srv/models" not in body.get_data(as_text=True)
    assert "/srv/models/laya/run-7/adapter.bin" in caplog.text
