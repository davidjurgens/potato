"""POST /auth without a password must not sign in (GHSA-w8g6-25f8-rx4h).

With require_password on (the default), a sign-in that left out the "pass"
field reached the backend as a None password, which the backends read as a
passwordless sign-in. Knowing a username was enough to take over its
session. This replays the reported request against a running study.
"""

import uuid

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager as ConfigManager

PASSWORD = "synthetic-password-1"


@pytest.fixture(scope="module")
def server():
    schemes = [{"name": "choice", "annotation_type": "radio",
                "description": "Choose", "labels": ["first", "second"]}]
    with ConfigManager("login_requires_password_field", schemes,
                       require_password=True) as cfg:
        flask_server = FlaskTestServer(config_file=cfg.config_path)
        assert flask_server.start()
        try:
            yield flask_server
        finally:
            flask_server.stop()


@pytest.fixture
def alice(server):
    username = "alice_" + uuid.uuid4().hex[:10]
    with requests.Session() as owner:
        response = owner.post(server.base_url + "/register",
                              data={"email": username, "pass": PASSWORD}, timeout=10)
        assert response.status_code == 200
        # Her own session can read her current item.
        assert owner.get(server.base_url + "/api/current_instance",
                         timeout=10).status_code == 200
    return username


def _signed_in(server, session):
    """Whether this session belongs to a signed-in user."""
    response = session.get(server.base_url + "/api/current_instance",
                           allow_redirects=False, timeout=10)
    return response.status_code == 200


@pytest.mark.parametrize("form", [
    {"action": "login"},                       # the reported request
    {"action": "login", "pass": ""},
    {"action": "login", "pass[]": PASSWORD},   # reported as same as omitted
    {"action": "login", "pass": "wrong-password"},
], ids=["omitted", "empty", "array-name", "wrong"])
def test_sign_in_without_her_password_is_refused(server, alice, form):
    with requests.Session() as attacker:
        attacker.post(server.base_url + "/auth", data={"email": alice, **form},
                      allow_redirects=False, timeout=10)
        assert "session" not in attacker.cookies or not _signed_in(server, attacker)


def test_sign_in_with_her_password_still_works(server, alice):
    with requests.Session() as owner:
        owner.post(server.base_url + "/auth",
                   data={"email": alice, "pass": PASSWORD, "action": "login"},
                   allow_redirects=False, timeout=10)
        assert _signed_in(server, owner)
