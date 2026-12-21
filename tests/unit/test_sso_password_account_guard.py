"""An identity provider never signs anyone in to a local password account.

Whoever registered a name locally holds its password. If an SSO sign-in that
asserts the same name (an email, a GitHub login, an ePPN) were let into that
account, the person who registered it first would share the SSO user's
session, annotations and roles. The refusal lives in each backend's SSO branch
so every provider path gets it; OAuth's callback had it and SAML's did not.

A passwordless account is different: that is a roster row an administrator
made for the SSO user to claim, and SSO must still sign it in.
"""

import pytest

from potato.authentication import SSO_PASSWORD_ACCOUNT_REFUSAL
from potato.auth_backends.oauth_backend import OAuthBackend
from tests.helpers.oauth_test_utils import google_provider, make_oauth_config

SAML_ATTRS = {"urn:oid:1.3.6.1.4.1.5923.1.1.1.6": ["victim@uni.test"]}


def _oauth():
    return OAuthBackend(make_oauth_config(
        {"google": google_provider()}, allow_local_login=True))


def _saml():
    pytest.importorskip("onelogin.saml2", reason="SAML needs python3-saml")
    from potato.auth_backends.saml_backend import SAMLBackend
    return SAMLBackend({"method": "saml", "allow_local_login": True,
                        "saml": {"idp_metadata_file": "unused.xml"}})


def _sso_kwargs(kind):
    if kind == "oauth":
        return {"oauth_provider": "google", "oauth_profile": {"email": "victim@uni.test"}}
    return {"saml_attributes": SAML_ATTRS}


@pytest.fixture(params=["oauth", "saml"])
def backend(request):
    return request.param, (_oauth() if request.param == "oauth" else _saml())


def test_sso_is_refused_for_a_local_password_account(backend):
    kind, b = backend
    assert b.add_user("victim@uni.test", "attacker-pw") == "Success"
    result = b.add_user("victim@uni.test", None, **_sso_kwargs(kind))
    assert result == SSO_PASSWORD_ACCOUNT_REFUSAL
    # The name stays a local account: not marked as the provider's identity.
    assert "victim@uni.test" not in b.users
    assert b.has_settable_password("victim@uni.test")


def test_sso_still_claims_a_passwordless_roster_row(backend):
    kind, b = backend
    assert b.add_user("listed@uni.test", None) == "Success"
    assert b.add_user("listed@uni.test", None, **_sso_kwargs(kind)) == "Success"
    assert "listed@uni.test" in b.users


def test_a_returning_sso_identity_signs_in_again(backend):
    kind, b = backend
    assert b.add_user("back@uni.test", None, **_sso_kwargs(kind)) == "Success"
    assert b.add_user("back@uni.test", None, **_sso_kwargs(kind)) == "Success"


def test_a_new_sso_identity_signs_in(backend):
    kind, b = backend
    assert b.add_user("new@uni.test", None, **_sso_kwargs(kind)) == "Success"
    assert "new@uni.test" in b.users


# ------------------------------------------------------------ after restart --
#
# A restart rebuilds the accounts from the user file. The SSO backends keep
# local password accounts in a separate store, and the save used to read only
# the SSO store, so local accounts were written without their password. With
# require_password on they then failed to load, and their names were free for
# an SSO sign-in to take.


def _restartable(kind, path):
    from potato.authentication import UserAuthenticator
    if kind == "oauth":
        method, cfg = "oauth", make_oauth_config(
            {"google": google_provider()}, allow_local_login=True)
    else:
        pytest.importorskip("onelogin.saml2", reason="SAML needs python3-saml")
        method, cfg = "saml", {"method": "saml", "allow_local_login": True,
                               "saml": {"idp_metadata_file": "unused.xml"}}
    return lambda: UserAuthenticator(user_config_path=path, auth_method=method,
                                     auth_config=cfg, require_password=True)


@pytest.fixture(params=["oauth", "saml"])
def restart(request):
    import json
    import os
    from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
    test_dir = create_test_directory(f"sso_restart_{request.param}")
    path = os.path.join(test_dir, "users.jsonl")
    with open(path, "w") as f:
        f.write(json.dumps({"username": "listed@uni.test", "password": ""}) + "\n")
    yield request.param, path, _restartable(request.param, path)
    cleanup_test_directory(test_dir)


def test_a_restart_keeps_local_passwords_and_sso_identities_apart(restart):
    import json
    kind, path, make = restart
    before = make()
    assert before.add_user("victim@uni.test", "attacker-pw") == "Success"
    assert before.add_user("sso@uni.test", None, **_sso_kwargs(kind)) == "Success"
    before.save_user_config()

    rows = {r["username"]: r for r in map(json.loads, open(path))}
    assert rows["victim@uni.test"]["password"].count("$") == 1, rows["victim@uni.test"]
    assert rows["sso@uni.test"]["password"] == ""

    after = make().auth_backend
    # The local account loaded, with its password, and is still refused to SSO.
    assert after.authenticate("victim@uni.test", "attacker-pw")
    assert not after.authenticate("victim@uni.test", "wrong")
    assert after.add_user("victim@uni.test", None,
                          **_sso_kwargs(kind)) == SSO_PASSWORD_ACCOUNT_REFUSAL
    # The SSO identity is still one: no password login, no password to set.
    assert "sso@uni.test" in after.users
    assert not after.authenticate("sso@uni.test", "")
    assert not after.has_settable_password("sso@uni.test")
    assert after.add_user("sso@uni.test", None, **_sso_kwargs(kind)) == "Success"
    # The roster row an admin wrote is still there for its owner to claim.
    assert after.add_user("listed@uni.test", None, **_sso_kwargs(kind)) == "Success"
