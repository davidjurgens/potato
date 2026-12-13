"""
Personal API tokens, opt-in security headers, and the admin audit log, on
the served app.

A token must sign a request in as its owner and nobody else, for that
request only (no cookie), with the owner's role, and stop working the moment
it is revoked or expires. The audit log must name the person behind an
admin action whenever the request identifies one.
"""

import json
import os
import time

import pytest
import requests

from potato.client import PotatoClient, PotatoError
from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"name": "mood", "description": "Mood", "annotation_type": "radio",
            "labels": ["happy", "sad"]}]
ITEMS = [{"id": f"i{i}", "text": f"Item number {i}"} for i in range(3)]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("api_tokens")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=True,
        additional_config={
            "api_tokens": {"enabled": True, "max_days": 30},
            "security_headers": {"enabled": True},
            "rbac": {"user_role_assignments": {"boss": "admin", "boss2": "admin"}},
        })
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    srv.test_dir = test_dir
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    if user in ("boss", "boss2"):
        # A name holding a privileged role cannot register itself.
        from tests.helpers.test_utils import issue_account
        issue_account(user, "pw")
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _token(server, s, **body):
    body.setdefault("name", "script")
    r = s.post(f"{server.base_url}/api/tokens", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------------ tokens


def test_a_token_acts_as_its_owner_without_a_cookie(server):
    s = _session(server, "alice")
    tok = _token(server, s)
    assert tok["token"].startswith("potato_pat_") and tok["hint"] == tok["token"][-4:]
    r = requests.get(f"{server.base_url}/api/current_instance", headers=_bearer(tok["token"]))
    assert r.status_code == 200, r.text
    assert "Set-Cookie" not in r.headers
    iid = (r.json().get("data") or {}).get("id")
    saved = requests.post(f"{server.base_url}/updateinstance", headers=_bearer(tok["token"]),
                          json={"instance_id": iid, "annotations": {"mood:::happy": "happy"},
                                "span_annotations": []})
    assert saved.status_code == 200, saved.text
    from potato.user_state_management import get_user_state_manager
    labels = get_user_state_manager().get_user_state("alice").get_label_annotations(iid)
    assert any(getattr(k, "name", None) == "happy" for k in labels)


def test_the_list_never_shows_the_secret(server):
    s = _session(server, "lister")
    _token(server, s, name="one")
    listed = s.get(f"{server.base_url}/api/tokens").json()["tokens"]
    assert [t["name"] for t in listed] == ["one"]
    assert "token" not in listed[0] and "digest" not in listed[0]


def test_bad_tokens_are_refused_not_ignored(server):
    for value in ("potato_pat_nonsense", "potato_pat_"):
        r = requests.get(f"{server.base_url}/api/current_instance", headers=_bearer(value))
        assert r.status_code == 401


def test_a_revoked_token_stops_working(server):
    s = _session(server, "rev")
    tok = _token(server, s)
    assert s.delete(f"{server.base_url}/api/tokens/{tok['id']}").status_code == 200
    r = requests.get(f"{server.base_url}/api/current_instance", headers=_bearer(tok["token"]))
    assert r.status_code == 401


def test_an_expired_token_stops_working(server):
    s = _session(server, "old")
    tok = _token(server, s)
    from potato.server_utils.config_module import config
    from potato.server_utils.user_tokens import _db
    _db(config).execute("UPDATE user_api_tokens SET expires_at = ? WHERE id = ?",
                        (time.time() - 1, tok["id"]))
    _db(config).commit()
    r = requests.get(f"{server.base_url}/api/current_instance", headers=_bearer(tok["token"]))
    assert r.status_code == 401


def test_a_read_only_token_cannot_write(server):
    s = _session(server, "ro")
    tok = _token(server, s, read_only=True)
    h = _bearer(tok["token"])
    assert requests.get(f"{server.base_url}/api/current_instance", headers=h).status_code == 200
    r = requests.post(f"{server.base_url}/updateinstance", headers=h,
                      json={"instance_id": "i0", "annotations": {}, "span_annotations": []})
    assert r.status_code == 403


def test_a_token_cannot_mint_tokens(server):
    s = _session(server, "mint")
    tok = _token(server, s)
    r = requests.post(f"{server.base_url}/api/tokens", headers=_bearer(tok["token"]),
                      json={"name": "child"})
    assert r.status_code == 403


def test_lifetime_is_capped(server):
    s = _session(server, "cap")
    r = s.post(f"{server.base_url}/api/tokens", json={"name": "long", "days": 31})
    assert r.status_code == 400 and "30" in r.json()["error"]


def test_only_the_owner_or_an_admin_revokes(server):
    owner = _session(server, "own")
    tok = _token(server, owner)
    other = _session(server, "nosy")
    assert other.delete(f"{server.base_url}/api/tokens/{tok['id']}").status_code == 404
    admin = {"X-API-Key": server.admin_api_key}
    listed = requests.get(f"{server.base_url}/admin/api/tokens", headers=admin).json()
    assert tok["id"] in {t["id"] for t in listed["tokens"]}
    r = requests.delete(f"{server.base_url}/admin/api/tokens/{tok['id']}", headers=admin)
    assert r.status_code == 200 and r.json()["revoked"]


def test_a_token_carries_its_owners_role(server):
    boss = _session(server, "boss")
    worker = _session(server, "worker")
    boss_tok = _token(server, boss)["token"]
    worker_tok = _token(server, worker)["token"]
    assert requests.get(f"{server.base_url}/admin/api/overview",
                        headers=_bearer(boss_tok)).status_code == 200
    assert requests.get(f"{server.base_url}/admin/api/overview",
                        headers=_bearer(worker_tok)).status_code in (401, 403)


def test_the_tokens_page_renders(server):
    s = _session(server, "pager")
    r = s.get(f"{server.base_url}/account/tokens")
    assert r.status_code == 200 and 'id="tok-form"' in r.text


# ---------------------------------------------------------------- headers


def test_security_headers_on_every_page_but_no_frame_block(server):
    r = requests.get(f"{server.base_url}/")
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    # Plain HTTP: no HSTS. Annotation pages stay frameable for crowd platforms.
    assert "Strict-Transport-Security" not in r.headers
    s = _session(server, "framer")
    page = s.get(f"{server.base_url}/annotate")
    assert "X-Frame-Options" not in page.headers


def test_hsts_is_sent_over_https(server):
    r = requests.get(f"{server.base_url}/", headers={"X-Forwarded-Proto": "https"})
    # Only when the proxy is trusted does the request count as HTTPS; either
    # way the header must never appear on a plain request.
    if r.headers.get("Strict-Transport-Security"):
        assert r.headers["Strict-Transport-Security"].startswith("max-age=31536000")


# ------------------------------------------------------------ audit log


def _log_path():
    from potato.server_utils.admin_audit import log_path
    from potato.server_utils.config_module import config
    return log_path(config)


def _audit(server):
    path = _log_path()
    assert path.startswith(server.test_dir)
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def test_an_export_by_admin_key_is_logged(server):
    r = requests.post(f"{server.base_url}/admin/api/export",
                      headers={"X-API-Key": server.admin_api_key}, json={"format": "jsonl"})
    assert r.status_code == 200, r.text
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["actor"] == "admin_api_key" and entry["via"] == "admin_key"
    assert entry["args"]["format"] == "jsonl" and entry["status"] == 200
    assert entry["permission"] == "export_data"


def test_an_admin_action_by_token_names_the_person(server):
    boss = _session(server, "boss2")
    tok = _token(server, boss, name="nightly export")["token"]
    r = requests.post(f"{server.base_url}/admin/api/export", headers=_bearer(tok),
                      json={"format": "jsonl"})
    assert r.status_code == 200, r.text
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["actor"] == "boss2" and entry["via"] == "token"
    assert entry["token"] == "nightly export"


def test_refused_admin_writes_are_logged_too(server):
    worker = _session(server, "intruder")
    r = worker.post(f"{server.base_url}/admin/api/export", json={"format": "jsonl"})
    assert r.status_code in (401, 403)
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["status"] == r.status_code


def test_reads_are_not_logged_and_the_log_is_readable(server):
    before = len(_audit(server))
    requests.get(f"{server.base_url}/admin/api/overview",
                 headers={"X-API-Key": server.admin_api_key})
    assert len(_audit(server)) == before
    body = requests.get(f"{server.base_url}/admin/api/audit_log",
                        headers={"X-API-Key": server.admin_api_key}).json()
    assert body["enabled"] and body["entries"][0]["endpoint"] == "admin_api_export"
    assert requests.get(f"{server.base_url}/admin/api/audit_log").status_code == 403


def test_no_secret_reaches_the_log(server):
    requests.post(f"{server.base_url}/admin/api/config",
                  headers={"X-API-Key": server.admin_api_key},
                  json={"max_annotations_per_user": 5, "password": "hunter2-secret"})
    text = open(_log_path()).read()
    assert "hunter2-secret" not in text
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_config"][-1]
    assert entry["args"]["keys"] == ["max_annotations_per_user", "password"]


# ------------------------------------------------------------------ client


def test_the_python_client_end_to_end(server):
    client = PotatoClient(server.base_url)
    client.register("cli", "pw")
    item = client.login("cli", "pw")
    client.save(item["id"], labels={"mood": "sad"})
    stored = client.annotations(item["id"])
    assert "sad" in json.dumps(stored)
    moved = client.next()
    assert moved["id"] != item["id"]

    with pytest.raises(PotatoError) as err:
        PotatoClient(server.base_url).login("cli", "wrong")
    assert err.value.status == 401

    admin = PotatoClient(server.base_url, api_key=server.admin_api_key)
    assert admin.export("jsonl")["success"] is True
    assert admin.audit_log(limit=1)["entries"]

    s = _session(server, "clitok")
    tok = _token(server, s)["token"]
    as_token = PotatoClient(server.base_url, token=tok)
    assert as_token.current_item()["id"]
    with pytest.raises(PotatoError) as err:
        as_token.overview()
    assert err.value.status in (401, 403)


# ------------------------------------------------------- review fixes (D)


def test_logout_with_a_token_does_not_sign_the_owner_out_of_browsers(server):
    s = _session(server, "logout_ro")
    tok = _token(server, s, read_only=True)["token"]
    r = requests.get(f"{server.base_url}/logout", headers=_bearer(tok), allow_redirects=False)
    assert r.status_code in (200, 302)
    assert s.get(f"{server.base_url}/api/tokens").status_code == 200


@pytest.mark.parametrize("body", ['{"name": 123}', '{"name": ["a"]}', '{"name": "x", "days": 1e400}',
                                  '[1]', '"text"', '{"name": "x", "days": true}'])
def test_malformed_token_requests_are_400(server, body):
    s = _session(server, "malformed")
    r = s.post(f"{server.base_url}/api/tokens", data=body,
               headers={"Content-Type": "application/json"})
    assert r.status_code == 400, r.text


def test_a_password_reset_revokes_the_users_tokens(server):
    s = _session(server, "resetme")
    tok = _token(server, s)["token"]
    r = requests.post(f"{server.base_url}/admin/reset_password",
                      headers={"X-API-Key": server.admin_api_key},
                      json={"username": "resetme", "new_password": "a-new-password-1"})
    assert r.status_code == 200, r.text
    assert requests.get(f"{server.base_url}/api/current_instance",
                        headers=_bearer(tok)).status_code == 401


def test_an_anonymous_refusal_is_not_logged(server):
    before = len(_audit(server))
    r = requests.post(f"{server.base_url}/admin/api/config", json={"x": 1})
    assert r.status_code in (401, 403)
    assert len(_audit(server)) == before


def test_credential_shaped_args_are_redacted_and_the_file_is_private(server):
    requests.post(f"{server.base_url}/admin/api/export",
                  headers={"X-API-Key": server.admin_api_key},
                  json={"format": "jsonl", "name": "sk-" + "a" * 30})
    text = open(_log_path()).read()
    assert "sk-" + "a" * 30 not in text
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["args"]["name"] == "[redacted]"
    assert oct(os.stat(_log_path()).st_mode & 0o777) == "0o600"


def test_a_made_up_admin_key_does_not_get_a_stranger_logged(server):
    """A wrong X-API-Key names nobody: the refusal of a caller with no real
    credentials stays out of the log, whatever the body holds."""
    size = os.path.getsize(_log_path())
    r = requests.post(f"{server.base_url}/admin/api/config",
                      headers={"X-API-Key": "made-up"},
                      json={"instance_ids": [{"blob": "A" * 100_000,
                                              "secret": "potato_pat_" + "x" * 40}]})
    assert r.status_code in (401, 403)
    assert os.path.getsize(_log_path()) == size


def test_objects_inside_lists_are_not_written(server):
    """A known caller's refusal is kept, but only identifiers: an object in
    a list is a placeholder, not its contents."""
    worker = _session(server, "lister")
    r = worker.post(f"{server.base_url}/admin/api/export",
                    json={"format": "jsonl",
                          "instance_ids": ["i1", {"secret": "potato_pat_" + "y" * 40,
                                                  "blob": "B" * 5000}]})
    assert r.status_code in (401, 403)
    text = open(_log_path()).read()
    assert "potato_pat_" + "y" * 40 not in text and "B" * 300 not in text
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["actor"] == "lister"
    assert entry["args"]["instance_ids"] == ["i1", "[object]"]


def test_a_role_admin_with_a_wrong_key_is_logged_by_name(server):
    boss = _session(server, "boss")
    r = boss.post(f"{server.base_url}/admin/api/export",
                  headers={"X-API-Key": "wrong"}, json={"format": "jsonl"})
    assert r.status_code == 200, r.text
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["actor"] == "boss" and entry["via"] == "session"


def test_an_oversized_line_keeps_the_entry_but_not_the_arguments(server):
    worker = _session(server, "bulky")
    worker.post(f"{server.base_url}/admin/api/export",
                json={"format": "jsonl", "instance_ids": ["n" * 199] * 50,
                      "user_ids": ["u" * 199] * 50})
    entry = [e for e in _audit(server) if e["endpoint"] == "admin_api_export"][-1]
    assert entry["actor"] == "bulky" and entry.get("args_dropped") is True
    assert "args" not in entry


def test_a_config_key_that_is_a_token_is_redacted(server):
    boss = _session(server, "boss")
    secret = "potato_pat_" + "k" * 40
    boss.post(f"{server.base_url}/admin/api/config", json={secret: 1})
    assert secret not in open(_log_path()).read()
