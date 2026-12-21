"""SAML sign-in through the real routes must not enter a local password account.

With local sign-in allowed alongside SAML, anyone can register a name before
its owner first signs in through the institution. The IdP later asserting that
name must get a refusal, as OAuth's callback already gave, not a session in
the account whose password someone else chose.
"""

import os

import pytest
import requests

pytest.importorskip("onelogin.saml2", reason="SAML needs python3-saml (the saml extra)")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.saml_idp import TestIdP  # noqa: E402
from tests.helpers.test_utils import (  # noqa: E402
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"annotation_type": "radio", "name": "sentiment",
            "description": "Sentiment", "labels": ["positive", "negative"]}]
EPPN = "urn:oid:1.3.6.1.4.1.5923.1.1.1.6"


@pytest.fixture(scope="module")
def idp():
    return TestIdP()


@pytest.fixture(scope="module")
def server(idp):
    test_dir = create_test_directory("saml_password_account")
    metadata = os.path.join(test_dir, "idp-metadata.xml")
    with open(metadata, "w") as handle:
        handle.write(idp.metadata_xml())
    data = create_test_data_file(test_dir, [{"id": "a", "text": "One."},
                                            {"id": "b", "text": "Two."}])
    config = create_test_config(
        test_dir, SCHEMES, data_files=[data], require_password=True,
        secret_key="saml-pw-test-secret",
        authentication={
            "method": "saml",
            "allow_local_login": True,
            "saml": {"display_name": "Test University",
                     "idp_metadata_file": metadata,
                     "user_identity_attribute": EPPN},
        })
    srv = FlaskTestServer(config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _sso_sign_in(server, idp, name):
    s = requests.Session()
    r = s.get(f"{server.base_url}/saml/login", allow_redirects=False, timeout=10)
    assert r.status_code == 302, r.text[:300]
    rid = idp.request_id_from_redirect(r.headers["Location"])
    acs, aud = f"{server.base_url}/saml/acs", f"{server.base_url}/saml/metadata"
    assertion = idp.sign(idp.assertion(
        in_response_to=rid, acs=acs, audience=aud, name_id="opaque-1",
        attributes={EPPN: [name]}))
    r = s.post(acs, data={"SAMLResponse": idp.response(assertion, acs=acs,
                                                       in_response_to=rid)},
               allow_redirects=False, timeout=10)
    return s, r


def _signed_in(s, server):
    page = s.get(f"{server.base_url}/annotate", allow_redirects=False, timeout=10)
    return page.status_code == 200 and 'id="instance_id"' in page.text


def _local(server, name, password):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": name, "pass": password},
           timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": name, "pass": password},
           timeout=10)
    return s


def test_sso_into_a_preregistered_password_account_is_refused(server, idp):
    attacker = _local(server, "victim@uni.test", "attacker-pw")
    assert _signed_in(attacker, server)

    victim, r = _sso_sign_in(server, idp, "victim@uni.test")
    assert r.status_code == 403, r.text[:300]
    assert "signs in with a password" in r.text
    assert not _signed_in(victim, server)

    from potato.authentication import UserAuthenticator
    backend = UserAuthenticator.get_instance().get_saml_backend()
    assert "victim@uni.test" not in backend.users


def test_an_unclaimed_name_still_signs_in_through_sso(server, idp):
    s, r = _sso_sign_in(server, idp, "fresh@uni.test")
    assert r.status_code == 302, r.text[:300]
    assert _signed_in(s, server)
    # And signs in again on a later visit.
    s2, r2 = _sso_sign_in(server, idp, "fresh@uni.test")
    assert r2.status_code == 302 and _signed_in(s2, server)


def test_local_registration_cannot_take_an_sso_name(server, idp):
    _sso_sign_in(server, idp, "first@uni.test")
    late = _local(server, "first@uni.test", "pw")
    assert not _signed_in(late, server)
