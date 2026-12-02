"""A sign-in with no password must fail when the task requires passwords.

GHSA-w8g6-25f8-rx4h: POST /auth without a ``pass`` field reached
``UserAuthenticator.authenticate(username, None)``. With
``require_password`` on, that passed ``None`` through to the backend, and
both password backends read ``None`` as a passwordless sign-in and returned
True. Anyone who knew a username got that user's session.
"""

import pytest

import potato.authentication as auth_module
from potato.authentication import UserAuthenticator


def _authenticator(tmp_path, method, require_password):
    auth_config = {}
    if method == "database":
        auth_config = {"database_url": f"sqlite:///{tmp_path / 'users.db'}"}
    auth = UserAuthenticator(
        user_config_path=str(tmp_path / "no_user_config.json"),
        auth_method=method,
        auth_config=auth_config,
        require_password=require_password,
    )
    auth.add_user("alice", "alice_pw")
    return auth


@pytest.fixture(params=["in_memory", "database"])
def method(request):
    return request.param


@pytest.fixture
def install(monkeypatch):
    def _install(auth):
        monkeypatch.setattr(auth_module, "USER_AUTHENTICATOR_SINGLETON", auth)
        return auth
    return _install


class TestPasswordRequired:
    def test_missing_password_is_refused(self, tmp_path, method, install):
        install(_authenticator(tmp_path, method, require_password=True))
        assert UserAuthenticator.authenticate("alice", None) is False

    @pytest.mark.parametrize("password", ["", ["alice_pw"], 0])
    def test_empty_or_non_string_password_is_refused(self, tmp_path, method,
                                                      install, password):
        install(_authenticator(tmp_path, method, require_password=True))
        assert UserAuthenticator.authenticate("alice", password) is False

    def test_wrong_password_is_refused(self, tmp_path, method, install):
        install(_authenticator(tmp_path, method, require_password=True))
        assert UserAuthenticator.authenticate("alice", "nope") is False

    def test_right_password_signs_in(self, tmp_path, method, install):
        install(_authenticator(tmp_path, method, require_password=True))
        assert UserAuthenticator.authenticate("alice", "alice_pw") is True

    def test_is_valid_password_refuses_none(self, tmp_path, method, install):
        auth = install(_authenticator(tmp_path, method, require_password=True))
        assert auth.is_valid_password("alice", None) is False


class TestPasswordless:
    """``require_password: false`` still signs in by username alone."""

    def test_missing_password_signs_in(self, tmp_path, method, install):
        install(_authenticator(tmp_path, method, require_password=False))
        assert UserAuthenticator.authenticate("alice", None) is True

    def test_unknown_user_still_fails(self, tmp_path, method, install):
        install(_authenticator(tmp_path, method, require_password=False))
        assert UserAuthenticator.authenticate("ghost", None) is False
