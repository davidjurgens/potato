"""The request-wide guards added after the December route audit.

* One cross-site check for every state-changing route that rides the
  session cookie, and for the sign-in forms (login CSRF).
* Logging out ends every copy of the session cookie, not only the
  browser's own.
* The admin key is never stored in the (signed, unencrypted) cookie.
* /admin/api/export refuses options that name a path on the server.
* Memos follow the item rule.
* Web-agent recordings belong to the user who started them.
"""

import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

SCHEMES = [{"name": "rating", "annotation_type": "radio", "labels": ["good", "bad"],
            "description": "Rating"}]
ADMIN_KEY = "global-guards-admin-key"
EVIL = "https://evil.example"


def _login(base, user, pw="pw"):
    s = requests.Session()
    s.post(f"{base}/register", data={"email": user, "pass": pw}, timeout=10)
    s.post(f"{base}/auth", data={"email": user, "pass": pw}, timeout=10)
    return s


def _own_item(s, base):
    s.get(f"{base}/annotate", timeout=10)
    return s.get(f"{base}/api/current_instance", timeout=10).json()["instance_id"]


class TestGlobalGuards:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("audit_global_guards")
        data = create_test_data_file(d, [{"id": f"item{i}", "text": f"t{i}"}
                                         for i in range(1, 9)])
        cfg = create_test_config(
            d, SCHEMES, data_files=[data], admin_api_key=ADMIN_KEY,
            assignment_strategy="fixed_order", max_annotations_per_user=1,
            max_annotations_per_item=1,
            additional_config={"annotation_ui": {"memos": True}})
        srv = FlaskTestServer(port=9865, config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.base = srv.base_url
        request.cls.app = srv._wsgi_server.app
        yield
        srv.stop()
        cleanup_test_directory(d)

    # -- cross-site requests ------------------------------------------------

    def test_a_cross_site_write_with_the_cookie_is_refused(self):
        s = _login(self.base, "csrf_victim")
        own = _own_item(s, self.base)
        body = {"instance_id": own, "annotations": {"rating:::good": "true"}}
        forged = s.post(f"{self.base}/updateinstance", json=body,
                        headers={"Origin": EVIL}, timeout=10)
        assert forged.status_code == 403
        same = s.post(f"{self.base}/updateinstance", json=body,
                      headers={"Origin": self.base}, timeout=10)
        assert same.status_code == 200, same.text

    def test_a_header_authenticated_call_is_not_a_browser_forgery(self):
        r = requests.post(f"{self.base}/admin/api/cache/clear",
                          headers={"X-API-Key": ADMIN_KEY, "Origin": EVIL}, timeout=10)
        assert r.status_code != 403 or "Cross-origin" not in r.text

    def test_login_csrf_is_refused_without_a_cookie(self):
        r = requests.post(f"{self.base}/auth", data={"email": "x", "pass": "y"},
                          headers={"Origin": EVIL}, timeout=10, allow_redirects=False)
        assert r.status_code == 403

    def test_a_link_from_another_site_asks_before_logging_out(self):
        s = _login(self.base, "logout_csrf_user")
        _own_item(s, self.base)
        r = s.get(f"{self.base}/logout", headers={"Sec-Fetch-Site": "cross-site"},
                  timeout=10, allow_redirects=False)
        assert r.status_code == 200 and 'id="confirm-logout"' in r.text
        assert s.get(f"{self.base}/api/current_instance", timeout=10).status_code == 200
        # Without Sec-Fetch-Site, a foreign Referer is read the same way.
        r = s.get(f"{self.base}/logout", headers={"Referer": EVIL + "/page"},
                  timeout=10, allow_redirects=False)
        assert 'id="confirm-logout"' in r.text
        # The page's own link logs out at once, and so does the confirm button.
        r = s.get(f"{self.base}/logout", headers={"Sec-Fetch-Site": "same-origin"},
                  timeout=10, allow_redirects=False)
        assert r.status_code == 302
        s2 = _login(self.base, "logout_csrf_user")
        s2.post(f"{self.base}/logout", headers={"Origin": self.base}, timeout=10)
        r = s2.get(f"{self.base}/api/current_instance", timeout=10)
        assert r.status_code in (401, 403) or "instance_id" not in r.text

    def test_a_cross_site_logout_without_the_cookie_deletes_nothing(self):
        # A cross-site POST arrives without the Lax cookie. Clearing the empty
        # session answered with a Set-Cookie that deleted the real one.
        r = requests.post(f"{self.base}/logout", headers={"Origin": EVIL},
                          timeout=10, allow_redirects=False)
        assert r.status_code == 403
        assert "Max-Age=0" not in r.headers.get("Set-Cookie", "")
        r = requests.get(f"{self.base}/logout", headers={"Sec-Fetch-Site": "cross-site"},
                         timeout=10, allow_redirects=False)
        assert "Max-Age=0" not in r.headers.get("Set-Cookie", "")
        assert "session=;" not in r.headers.get("Set-Cookie", "")

    # -- schema names -------------------------------------------------------

    def test_an_item_save_refuses_schema_names_that_cannot_be_stored(self):
        # The name becomes an export column: "=..." runs in a spreadsheet.
        s = _login(self.base, "unsafe_schema_user")
        own = _own_item(s, self.base)
        hdr = {"Origin": self.base}

        def stored():
            return json.dumps(s.get(f"{self.base}/get_annotations",
                                    params={"instance_id": own}, timeout=10).json())

        for bad in ("=HYPERLINK(1)", "@SUM(1)", "a\nb", "x" * 129, "+cmd",
                    " =1+1", " =1+1", "＝1+1", "q x"):
            r = s.post(f"{self.base}/updateinstance", headers=hdr, timeout=10, json={
                "instance_id": own,
                "annotations": {"rating:::good": "good", f"{bad}:::x": "y"}})
            assert r.status_code == 400, (bad, r.text)
        assert "good" not in stored()          # refused whole, nothing written
        r = s.post(f"{self.base}/updateinstance", headers=hdr, timeout=10, json={
            "instance_id": own, "schema": "=x", "state": [], "type": "label"})
        assert r.status_code == 400
        # A display's own schema name (pdf_anchors, a per-turn scheme) is not
        # in annotation_schemes and is still stored.
        r = s.post(f"{self.base}/updateinstance", headers=hdr, timeout=10, json={
            "instance_id": own,
            "annotations": {"rating:::good": "good", "turn_helpfulness:::3": "3"}})
        assert r.status_code == 200, r.text
        assert "good" in stored() and "turn_helpfulness" in stored()

    # -- sessions -----------------------------------------------------------

    def test_logout_ends_a_copied_cookie_too(self):
        original = _login(self.base, "revoked_user")
        _own_item(original, self.base)
        copy = requests.Session()
        copy.cookies.update(original.cookies)
        assert copy.get(f"{self.base}/api/current_instance", timeout=10).status_code == 200
        original.get(f"{self.base}/logout", timeout=10)
        r = copy.get(f"{self.base}/api/current_instance", timeout=10)
        assert r.status_code in (401, 403) or "instance_id" not in r.text
        # Signing in again works.
        again = _login(self.base, "revoked_user")
        assert again.get(f"{self.base}/api/current_instance", timeout=10).status_code == 200

    def test_logout_ends_the_cookie_from_the_sign_in_response(self):
        # That cookie had no stamp (stamped only on the next request), so it
        # outlived a later logout.
        s = requests.Session()
        s.post(f"{self.base}/register", data={"email": "fresh_copy", "pass": "pw"}, timeout=10)
        r = s.post(f"{self.base}/auth", data={"email": "fresh_copy", "pass": "pw"},
                   timeout=10, allow_redirects=False)
        copy = requests.Session()
        copy.cookies.update(s.cookies)          # straight from the sign-in response
        s.get(f"{self.base}/annotate", timeout=10)
        s.get(f"{self.base}/logout", timeout=10)
        r = copy.get(f"{self.base}/api/current_instance", timeout=10)
        assert r.status_code in (401, 403) or "instance_id" not in r.text

    def test_a_cookie_from_before_stamps_is_ended_by_a_logout(self):
        # Cookies issued before the upgrade carry no stamp at all.
        user = "legacy_cookie_user"
        s = _login(self.base, user)
        s.get(f"{self.base}/annotate", timeout=10)
        legacy = self.app.session_interface.get_signing_serializer(self.app).dumps(
            {"username": user, "_permanent": True})
        s.get(f"{self.base}/logout", timeout=10)
        old = requests.Session()
        old.cookies.set("session", legacy)
        r = old.get(f"{self.base}/api/current_instance", timeout=10)
        assert r.status_code in (401, 403) or "instance_id" not in r.text

    def test_the_admin_key_is_not_in_the_cookie(self):
        s = requests.Session()
        r = s.get(f"{self.base}/admin", headers={"X-API-Key": ADMIN_KEY}, timeout=10)
        assert r.status_code == 200
        cookie = s.cookies.get("session")
        assert cookie
        data = self.app.session_interface.get_signing_serializer(self.app).loads(cookie)
        assert ADMIN_KEY not in json.dumps(data, default=str)
        # The marker still signs the dashboard in.
        assert s.get(f"{self.base}/admin", timeout=10).status_code == 200

    # -- export options -----------------------------------------------------

    @pytest.mark.parametrize("options", [
        {"filename": "../../escaped.json"}, {"corpus_dir": "/tmp"}, {"synonyms": "/etc/hosts"},
    ])
    def test_export_refuses_options_that_name_a_server_path(self, options):
        r = requests.post(f"{self.base}/admin/api/export",
                          json={"format": "csv", "options": options},
                          headers={"X-API-Key": ADMIN_KEY}, timeout=30)
        assert r.status_code == 400, r.text

    # -- memos ----------------------------------------------------------------

    def test_memos_follow_the_item_rule(self):
        author = _login(self.base, "memo_author")
        own = _own_item(author, self.base)
        r = author.post(f"{self.base}/api/memos",
                        json={"instance_id": own, "body": "MEMOCANARY", "visibility": "shared"},
                        headers={"Origin": self.base}, timeout=10)
        assert r.status_code == 200, r.text
        other = _login(self.base, "memo_other")
        assert _own_item(other, self.base) != own
        r = other.get(f"{self.base}/api/memos", params={"instance_id": own}, timeout=10)
        assert r.status_code == 403
        assert "MEMOCANARY" not in r.text


class TestWebAgentRecordingsHaveOwners:
    def test_another_user_cannot_touch_a_recording(self, tmp_path):
        from flask import Flask

        from potato.routes_web_agent import _sessions, web_agent_bp

        app = Flask(__name__)
        app.secret_key = "test"
        app.config["task_dir"] = str(tmp_path)
        app.register_blueprint(web_agent_bp)
        owner, other = app.test_client(), app.test_client()
        with owner.session_transaction() as s:
            s["username"] = "owner"
        with other.session_transaction() as s:
            s["username"] = "other"
        sid = owner.post("/api/web_agent/start_session", json={"url": "https://example.org"}
                         ).get_json()["session_id"]
        assert len(sid) >= 32
        assert other.post("/api/web_agent/save_step", json={"session_id": sid, "step": {}}
                          ).status_code == 404
        assert other.post("/api/web_agent/end_session", json={"session_id": sid}
                          ).status_code == 404
        assert owner.post("/api/web_agent/save_step", json={"session_id": sid, "step": {}}
                          ).status_code == 200
        _sessions.pop(sid, None)
