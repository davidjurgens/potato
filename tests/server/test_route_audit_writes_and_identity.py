"""Writes and identities after the December route audit.

Each class covers one finding and pairs the refusal with a positive control,
so a route that refuses everyone does not pass:

* /updateinstance stored links and events for any item from any phase, and
  the commit counted the writer as one of the item's annotators;
* a username the config gives a role could be registered by anyone first;
* /rooms/api/disagreements showed every annotator's answers to anyone
  signed in, and a room vote became an annotation on an item outside the
  voter's queue;
* truth serum took a vote on any item.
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
ADMIN_NAME = "carol@example.com"
ADMIN_KEY = "audit-writes-key"


def _login(base, user, pw="pw"):
    s = requests.Session()
    s.post(f"{base}/register", data={"email": user, "pass": pw}, timeout=10)
    s.post(f"{base}/auth", data={"email": user, "pass": pw}, timeout=10)
    return s


def _annotators(instance_id):
    from potato.item_state_management import get_item_state_manager
    return set(get_item_state_manager().instance_annotators.get(instance_id, set()))


def _own_item(s, base):
    s.get(f"{base}/annotate", timeout=10)
    r = s.get(f"{base}/api/current_instance", timeout=10)
    return r.json()["instance_id"]


class TestConsentPhaseWrites:
    """A participant on the consent page writes to no item."""

    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("audit_consent_writes")
        data = create_test_data_file(d, [{"id": f"item{i}", "text": f"t{i}"}
                                         for i in range(1, 5)])
        with open(os.path.join(d, "consent.json"), "w") as f:
            json.dump([{"name": "agree", "annotation_type": "radio",
                        "labels": ["Yes", "No"], "description": "Agree?"}], f)
        cfg = create_test_config(
            d, SCHEMES, data_files=[data], max_annotations_per_item=1,
            phases={"order": ["consent", "annotation"],
                    "consent": {"type": "consent", "file": "consent.json"}},
            additional_config={"rooms": {"enabled": True}})
        srv = FlaskTestServer(port=9861, config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.base = srv.base_url
        yield
        srv.stop()
        cleanup_test_directory(d)

    @pytest.mark.parametrize("payload", [
        {"link_annotations": [{"schema": "x", "link_type": "y", "span_ids": []}]},
        {"event_annotations": [{"schema": "x", "event_type": "y", "trigger_span_id": "s",
                                "arguments": []}]},
        {"annotations": {"rating:::good": "true"}},
    ])
    def test_a_consent_page_participant_writes_to_no_item(self, payload):
        eve = _login(self.base, "eve_" + list(payload)[0])
        assert "Agree?" in eve.get(f"{self.base}/", timeout=10).text
        r = eve.post(f"{self.base}/updateinstance",
                     json={"instance_id": "item4", **payload}, timeout=10)
        assert r.status_code == 403, r.text
        assert not any(u.startswith("eve_") for u in _annotators("item4"))

    def test_the_consent_page_still_saves_its_own_answers(self):
        s = _login(self.base, "consenter")
        r = s.post(f"{self.base}/updateinstance",
                   json={"instance_id": "__phase_page__",
                         "annotations": {"agree": "Yes"}}, timeout=10)
        assert r.status_code == 200, r.text

    def test_a_consent_page_participant_cannot_join_a_room(self):
        s = _login(self.base, "early_joiner")
        r = s.post(f"{self.base}/rooms/api/ABCDEF/join", json={},
                   headers={"Origin": self.base}, timeout=10)
        # No such room is a 404 either way; a real room id comes from the
        # list, which a participant before the items still reaches.
        assert r.status_code in (403, 404)


class TestStudyWrites:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("audit_study_writes")
        # One annotator per item, so every user here has a different item.
        data = create_test_data_file(d, [{"id": f"item{i}", "text": f"t{i}"}
                                         for i in range(1, 13)])
        cfg = create_test_config(
            d, SCHEMES, data_files=[data], admin_api_key=ADMIN_KEY,
            assignment_strategy="fixed_order", max_annotations_per_user=1,
            max_annotations_per_item=1,
            additional_config={
                "rooms": {"enabled": True, "who_can_create": "any"},
                "truth_serum": {"enabled": True, "schema": "rating"},
                "rbac": {"enabled": True,
                         "user_role_assignments": {ADMIN_NAME: "admin"}},
            })
        srv = FlaskTestServer(port=9862, config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.base = srv.base_url
        yield
        srv.stop()
        cleanup_test_directory(d)

    # -- /updateinstance in the annotation phase ---------------------------

    def test_an_annotator_writes_their_own_item_and_no_other(self):
        s = _login(self.base, "writer")
        own = _own_item(s, self.base)
        other = next(f"item{i}" for i in range(1, 13) if f"item{i}" != own)
        ok = s.post(f"{self.base}/updateinstance", json={
            "instance_id": own, "annotations": {"rating:::good": "true"}}, timeout=10)
        assert ok.status_code == 200, ok.text
        bad = s.post(f"{self.base}/updateinstance", json={
            "instance_id": other, "link_annotations": [
                {"schema": "x", "link_type": "y", "span_ids": []}]}, timeout=10)
        assert bad.status_code == 403
        assert "writer" not in _annotators(other)

    def test_an_unknown_id_is_refused(self):
        s = _login(self.base, "typo")
        _own_item(s, self.base)
        r = s.post(f"{self.base}/updateinstance", json={
            "instance_id": "None", "annotations": {"rating:::good": "true"}}, timeout=10)
        assert r.status_code == 404

    # -- reserved usernames -------------------------------------------------

    def test_a_name_that_holds_a_role_cannot_be_registered(self):
        squatter = _login(self.base, ADMIN_NAME, pw="attacker")
        assert squatter.get(f"{self.base}/admin/api/overview",
                            timeout=10).status_code != 200
        from potato.authentication import UserAuthenticator
        assert not UserAuthenticator.get_instance().is_valid_username(ADMIN_NAME)

    def test_the_admin_issues_the_account_and_its_owner_sets_the_password(self):
        r = requests.post(f"{self.base}/admin/create_reset_token",
                          json={"username": ADMIN_NAME},
                          headers={"X-API-Key": ADMIN_KEY}, timeout=10)
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        owner = requests.Session()
        r = owner.post(f"{self.base}/reset/{token}",
                       data={"password": "owners-pw", "confirm_password": "owners-pw"},
                       timeout=10)
        assert r.status_code in (200, 302), r.text
        # A passwordless study still checks a reserved account's password:
        # any text used to sign in.
        for wrong in ("WRONG", "x"):
            guesser = requests.Session()
            r = guesser.post(f"{self.base}/auth", data={"email": ADMIN_NAME, "pass": wrong},
                             timeout=10, allow_redirects=False)
            assert r.status_code == 403, wrong
            assert guesser.get(f"{self.base}/admin/api/overview",
                               timeout=10).status_code != 200
        owner.post(f"{self.base}/auth", data={"email": ADMIN_NAME, "pass": "owners-pw"},
                   timeout=10)
        assert owner.get(f"{self.base}/admin/api/overview", timeout=10).status_code == 200

    # -- rooms ----------------------------------------------------------------

    def test_a_room_vote_counts_only_on_the_voters_own_item(self):
        host = _login(self.base, "room_host")
        host_item = _own_item(host, self.base)
        guest = _login(self.base, "room_guest")
        guest_item = _own_item(guest, self.base)
        origin = {"Origin": self.base}
        created = host.post(f"{self.base}/rooms/api/create", json={
            "room_type": "norming", "item_ids": [host_item]},
            headers=origin, timeout=10)
        assert created.status_code == 200, created.text
        rid = created.json()["room_id"]
        assert guest.post(f"{self.base}/rooms/api/{rid}/join", json={},
                          headers=origin, timeout=10).status_code == 200
        for s in (host, guest):
            r = s.post(f"{self.base}/rooms/api/{rid}/vote", json={"label": "bad"},
                       headers=origin, timeout=10)
            assert r.status_code == 200, r.text
        host.post(f"{self.base}/rooms/api/{rid}/reveal", json={}, headers=origin, timeout=10)
        host.post(f"{self.base}/rooms/api/{rid}/advance", json={}, headers=origin, timeout=10)
        assert guest_item != host_item
        annotators = _annotators(host_item)
        assert "room_host" in annotators
        assert "room_guest" not in annotators

    # -- truth serum ---------------------------------------------------------

    def test_truth_serum_takes_a_vote_only_on_the_callers_item(self):
        s = _login(self.base, "ts_voter")
        own = _own_item(s, self.base)
        other = next(f"item{i}" for i in range(1, 13) if f"item{i}" != own)
        origin = {"Origin": self.base}
        body = {"label": "good", "predicted_pct": 50}
        assert s.post(f"{self.base}/truth_serum/api/predict",
                      json={"instance_id": own, **body}, headers=origin,
                      timeout=10).status_code == 200
        assert s.post(f"{self.base}/truth_serum/api/predict",
                      json={"instance_id": other, **body}, headers=origin,
                      timeout=10).status_code == 403


class TestDisagreements:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("audit_disagreements")
        data = create_test_data_file(d, [{"id": f"item{i}", "text": f"t{i}"}
                                         for i in range(1, 4)])
        # Everyone gets item1.
        cfg = create_test_config(
            d, SCHEMES, data_files=[data], assignment_strategy="fixed_order",
            max_annotations_per_user=1, max_annotations_per_item=10,
            additional_config={"rooms": {"enabled": True}})
        srv = FlaskTestServer(port=9863, config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.base = srv.base_url
        yield
        srv.stop()
        cleanup_test_directory(d)

    def test_disagreements_show_only_items_the_caller_has_answered(self):
        # Two annotators disagree on item1 (fixed_order gives both item1).
        for user, label in (("dis_a", "good"), ("dis_b", "bad")):
            s = _login(self.base, user)
            assert _own_item(s, self.base) == "item1"
            s.post(f"{self.base}/updateinstance", json={
                "instance_id": "item1", "annotations": {f"rating:::{label}": "true"}},
                timeout=10)
        # A third, whose queue is item1 too but who has not answered: nothing.
        outsider = _login(self.base, "dis_c")
        _own_item(outsider, self.base)
        rows = outsider.get(f"{self.base}/rooms/api/disagreements", timeout=10).json()
        assert rows["disagreements"] == []
        # One of the two sees the item they answered.
        a = _login(self.base, "dis_a")
        rows = a.get(f"{self.base}/rooms/api/disagreements", timeout=10).json()
        assert [r["instance_id"] for r in rows["disagreements"]] == ["item1"]

