"""No web sign-in may start a session under a declared machine's id.

/register refused the id, but the passwordless sign-in form did not: a person
typed the machine's id at / and was signed in as it, ticked its consent, and
the machine's MCP token then found the study past a consent it never gave.
Crowd links and single sign-on start sessions by other routes, so the session
gate ends any of them. `web_login: true` on a declaration lifts all of it,
because the simulator signs its machines in through these same pages.
This holds in a study with MCP on; without it, declared ids sign in as before.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

MACHINE = "sign-in-bot"
SIMULATED = "sim_user_0000"
SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "negative"]}]


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "machine_id_sign_in", SCHEMES, num_items=3,
        require_password=False,
        additional_config={
            # Registration is on so the /register refusals for machine ids
            # are reachable; a crowd study refuses /register by default.
            "login": {"type": "url_direct", "url_argument": "PROLIFIC_PID",
                      "allow_registration": True},
            # With MCP on, a declared id is reserved unless its entry says
            # otherwise (tests/unit/test_machine_web_login.py has the matrix).
            "mcp": {"enabled": True, "allow_debug": True, "tools": ["get_task_spec"]},
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": MACHINE, "kind": "llm"},
                {"id": SIMULATED, "kind": "llm", "web_login": True}]},
        },
    ) as cfg:
        srv = FlaskTestServer(port=9751, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        yield srv
        srv.stop()


def _signed_in_as(session, server):
    """The user /annotate serves, or None when it sends the browser home."""
    r = session.get(f"{server.base_url}/annotate", timeout=10, allow_redirects=False)
    if r.status_code in (301, 302, 303):
        return None
    return r.text


class TestTheSignInForm:
    def test_the_passwordless_form_refuses_a_machine_id(self, server):
        s = requests.Session()
        r = s.post(f"{server.base_url}/auth", data={"email": MACHINE, "pass": ""},
                   timeout=10)
        assert r.status_code == 403
        assert "That username is reserved on this task." in r.text
        assert _signed_in_as(s, server) is None

    @pytest.mark.parametrize("variant", ["Sign-In-Bot", "SIGN-IN-BOT", " sign-in-bot"])
    def test_letter_case_does_not_get_around_it(self, server, variant):
        s = requests.Session()
        r = s.post(f"{server.base_url}/auth", data={"email": variant, "pass": ""},
                   timeout=10)
        assert r.status_code == 403
        assert _signed_in_as(s, server) is None

    def test_a_person_still_signs_in(self, server):
        s = requests.Session()
        s.post(f"{server.base_url}/auth", data={"email": "a-person", "pass": ""},
               timeout=10)
        assert _signed_in_as(s, server) is not None

    def test_web_login_lets_the_simulator_sign_in(self, server):
        s = requests.Session()
        r = s.post(f"{server.base_url}/register",
                   data={"email": SIMULATED, "pass": "pw"}, timeout=10)
        assert "That username is reserved on this task." not in r.text
        s.post(f"{server.base_url}/auth", data={"email": SIMULATED, "pass": "pw"},
               timeout=10)
        assert _signed_in_as(s, server) is not None


class TestOtherWaysIn:
    def test_a_crowd_link_under_a_machine_id_gets_no_session(self, server):
        s = requests.Session()
        s.get(f"{server.base_url}/", params={"PROLIFIC_PID": MACHINE}, timeout=10)
        assert _signed_in_as(s, server) is None

    def test_a_crowd_link_for_a_person_still_works(self, server):
        s = requests.Session()
        s.get(f"{server.base_url}/", params={"PROLIFIC_PID": "worker-17"}, timeout=10)
        assert _signed_in_as(s, server) is not None
