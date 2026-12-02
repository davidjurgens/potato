"""A study that signs workers in from their link refuses /register by default.

The link carries the worker id and no password. Before this, anyone who knew a
worker's id could register it first with a password of their own: the link
then landed the worker in that account (a takeover), and after the crowd-link
fix it refused the worker instead (a lockout). The home page of these studies
asks for the link rather than showing a form, so /register is reachable only by
a direct POST. `login.allow_registration: true` turns it back on.
"""

import uuid

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "negative"]}]

# Two ways a config makes the home page sign people in from a link.
CROWD_CONFIGS = {
    "url_direct": {"login": {"type": "url_direct", "url_argument": "PROLIFIC_PID"}},
    "provider_generic": {"crowdsourcing": {
        "provider": "generic", "generic": {"id_param": "PROLIFIC_PID"}}},
}


def _start(tag, additional):
    cfg = TestConfigManager(f"crowd_reg_{tag}", SCHEMES, num_items=3,
                            require_password=True, additional_config=additional)
    cfg.__enter__()
    srv = FlaskTestServer(config_file=cfg.config_path)
    if not srv.start():
        cfg.__exit__(None, None, None)
        pytest.fail("server did not start")
    return cfg, srv


def _signed_in(session, server):
    r = session.get(f"{server.base_url}/api/current_instance",
                    allow_redirects=False, timeout=10)
    return r.status_code == 200


@pytest.fixture(scope="module", params=sorted(CROWD_CONFIGS))
def crowd_server(request):
    cfg, srv = _start(request.param, CROWD_CONFIGS[request.param])
    yield srv
    srv.stop()
    cfg.__exit__(None, None, None)


def test_registering_a_worker_id_is_refused(crowd_server):
    worker = "5f3a" + uuid.uuid4().hex[:20]
    with requests.Session() as squatter:
        r = squatter.post(f"{crowd_server.base_url}/register",
                          data={"email": worker, "pass": "chosen-by-squatter"},
                          timeout=10)
        assert r.status_code == 403
        assert "study link" in r.text
        assert not _signed_in(squatter, crowd_server)
        squatter.post(f"{crowd_server.base_url}/auth",
                      data={"email": worker, "pass": "chosen-by-squatter"},
                      timeout=10)
        assert not _signed_in(squatter, crowd_server)
    # The worker's own link still works afterwards.
    with requests.Session() as s:
        s.get(f"{crowd_server.base_url}/", params={"PROLIFIC_PID": worker},
              timeout=10)
        assert _signed_in(s, crowd_server)


def test_allow_registration_turns_it_back_on():
    cfg, srv = _start("opt_in", {"login": {
        "type": "url_direct", "url_argument": "PROLIFIC_PID",
        "allow_registration": True}})
    try:
        name = "researcher_" + uuid.uuid4().hex[:8]
        with requests.Session() as s:
            r = s.post(f"{srv.base_url}/register",
                       data={"email": name, "pass": "pw-1"}, timeout=10)
            assert r.status_code == 200
            assert _signed_in(s, srv)
    finally:
        srv.stop()
        cfg.__exit__(None, None, None)


def test_a_study_without_link_login_still_registers():
    cfg, srv = _start("no_link", {})
    try:
        name = "annotator_" + uuid.uuid4().hex[:8]
        with requests.Session() as s:
            r = s.post(f"{srv.base_url}/register",
                       data={"email": name, "pass": "pw-1"}, timeout=10)
            assert r.status_code == 200
            assert _signed_in(s, srv)
    finally:
        srv.stop()
        cfg.__exit__(None, None, None)
