"""A crowd link must not sign in as an account that has a password.

A URL-direct crowd login takes the worker id from the link and starts a
session under it with no password, which is how Prolific, MTurk and similar
panels hand workers over. An account someone registered with a password
(a researcher, an admin) is not a crowd worker, and naming it in a link
must not sign in as it.
"""

import uuid

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "negative"]}]
PASSWORD = "synthetic-password-2"


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "crowd_link_password_account", SCHEMES, num_items=3,
        require_password=True,
        additional_config={
            # The researcher account below is registered through /register,
            # which a crowd study refuses unless the config opts in.
            "login": {"type": "url_direct", "url_argument": "PROLIFIC_PID",
                      "allow_registration": True},
        },
    ) as cfg:
        srv = FlaskTestServer(config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        yield srv
        srv.stop()


def _signed_in(session, server):
    r = session.get(f"{server.base_url}/api/current_instance",
                    allow_redirects=False, timeout=10)
    return r.status_code == 200


def test_a_crowd_link_naming_a_password_account_gets_no_session(server):
    owner = "researcher_" + uuid.uuid4().hex[:8]
    with requests.Session() as s:
        r = s.post(f"{server.base_url}/register",
                   data={"email": owner, "pass": PASSWORD}, timeout=10)
        assert r.status_code == 200
        assert _signed_in(s, server)
    with requests.Session() as attacker:
        attacker.get(f"{server.base_url}/", params={"PROLIFIC_PID": owner}, timeout=10)
        assert not _signed_in(attacker, server)


def test_a_crowd_link_for_a_worker_still_works(server):
    worker = "worker_" + uuid.uuid4().hex[:8]
    with requests.Session() as s:
        s.get(f"{server.base_url}/", params={"PROLIFIC_PID": worker}, timeout=10)
        assert _signed_in(s, server)
        # The same worker coming back through the link gets back in.
    with requests.Session() as again:
        again.get(f"{server.base_url}/", params={"PROLIFIC_PID": worker}, timeout=10)
        assert _signed_in(again, server)
