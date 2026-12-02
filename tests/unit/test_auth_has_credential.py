"""has_credential: whether an account signs in with a password or SSO.

The URL-direct crowd login refuses an account for which this is True, so a
study link naming a researcher's or admin's account does not sign in as it
(tests/server/test_crowd_link_password_account.py drives the route).
"""

import pytest

from potato.authentication import (
    ClerkAuthBackend,
    DatabaseAuthBackend,
    InMemoryAuthBackend,
)
from potato.auth_backends.oauth_backend import OAuthBackend
from tests.helpers.oauth_test_utils import google_provider, make_oauth_config


@pytest.fixture(params=["in_memory", "database"])
def backend(request, tmp_path):
    if request.param == "in_memory":
        return InMemoryAuthBackend()
    return DatabaseAuthBackend(f"sqlite:///{tmp_path / 'users.db'}")


def test_a_password_account_has_a_credential(backend):
    backend.add_user("researcher", "pw")
    assert backend.has_credential("researcher") is True


def test_a_passwordless_worker_has_none(backend):
    backend.add_user("worker-17", None)
    assert backend.is_valid_username("worker-17")
    assert backend.has_credential("worker-17") is False


def test_an_unknown_name_has_none(backend):
    assert backend.has_credential("ghost") is False


def test_every_clerk_account_has_one():
    clerk = ClerkAuthBackend(api_key="k", frontend_api="f")
    clerk.users["user_1"] = {"status": "active"}
    assert clerk.has_credential("user_1") is True
    assert clerk.has_credential("ghost") is False


class TestOAuth:
    @pytest.fixture
    def oauth(self):
        return OAuthBackend(make_oauth_config(
            providers={"google": google_provider()}, allow_local_login=True))

    def test_an_sso_identity_has_one(self, oauth):
        oauth.users["alice@example.edu"] = {"provider": "google"}
        assert oauth.has_credential("alice@example.edu") is True

    def test_a_local_password_account_has_one(self, oauth):
        assert oauth.add_user("local-admin", "pw") == "Success"
        assert oauth.has_credential("local-admin") is True

    def test_a_local_passwordless_account_has_none(self, oauth):
        assert oauth.add_user("worker-9", None) == "Success"
        assert oauth.has_credential("worker-9") is False
