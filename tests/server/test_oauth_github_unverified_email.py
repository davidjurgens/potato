"""GitHub sign-in takes the account's primary email from /user/emails only
when GitHub has verified it. A new account's primary address stays
unverified until its owner confirms it, so anyone can add another person's
address and, before this, sign in as that person's SSO account.

The server runs in this process, so the provider's client is replaced with
a stand-in that answers the three GitHub API calls."""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.oauth_test_utils import github_provider, make_oauth_config
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)


class _Resp:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class _FakeGitHub:
    def __init__(self, emails):
        self.emails = emails

    def authorize_access_token(self):
        return {"access_token": "t"}

    def get(self, path, token=None):
        if path == "user":
            return _Resp({"login": "mallory", "id": 7, "email": None})
        if path == "user/emails":
            return _Resp(self.emails)
        return _Resp([])


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("oauth_github_unverified_email")
    data_file = create_test_data_file(test_dir, [{"id": "i1", "text": "x"}])
    config_path = create_test_config(
        test_dir,
        [{"annotation_type": "radio", "name": "s", "description": "?",
          "labels": ["a", "b"]}],
        data_files=[data_file],
        authentication=make_oauth_config(providers={"github": github_provider()}),
        require_password=False, secret_key="test-oauth-secret")
    srv = FlaskTestServer(config_file=config_path)
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("Failed to start server")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _sign_in(server, monkeypatch, emails):
    from potato.authentication import UserAuthenticator
    backend = UserAuthenticator.get_instance().get_oauth_backend()
    monkeypatch.setattr(backend, "get_oauth_client", lambda provider: _FakeGitHub(emails))
    s = requests.Session()
    r = s.get(server.base_url + "/auth/callback/github?code=c&state=s",
              allow_redirects=False)
    return r, UserAuthenticator.get_instance().is_valid_username("victim@example.org")


def test_an_unverified_primary_email_does_not_sign_in(server, monkeypatch):
    r, registered = _sign_in(server, monkeypatch, [
        {"email": "victim@example.org", "primary": True, "verified": False}])
    assert r.status_code == 200
    assert "Could not determine your user identity" in r.text
    assert not registered


def test_a_verified_primary_email_signs_in(server, monkeypatch):
    r, registered = _sign_in(server, monkeypatch, [
        {"email": "victim@example.org", "primary": True, "verified": True}])
    assert r.status_code in (302, 303), r.text[:300]
    assert registered
