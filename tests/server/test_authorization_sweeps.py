"""Authorization checked across every route, not route by route.

GHSA-m7j5, GHSA-x2hq and GHSA-ch53 were the same mistake in three places: a
route that forgot a check its neighbours make. A test per route cannot catch
the next one, because the next one is a route nobody has written yet. These
sweeps walk the live url_map instead, so a route added tomorrow is covered the
day it is registered:

* an annotator calls every route naming an item outside their queue (in the
  path, the query and the JSON body); no response may carry that item's text
  or another annotator's answer, and no write may land on it;
* a role holding only ``view_admin_dashboard`` calls every admin write and
  every export; each must refuse it.

The per-report regression checks sit beside the sweeps, with positive
controls so a route that refuses everyone does not pass.
"""

import os
import re

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (issue_account, cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

N_ITEMS = 6
#: Each item's text carries a token only that item has, so a response that
#: contains it carries that item.
TOKEN = re.compile(r"kwcanary(\d)")
OTHER_ANSWER = "othersecretanswer"

SCHEMES = [
    {"name": "rating", "annotation_type": "radio", "labels": ["good", "bad"],
     "description": "Rating"},
    {"name": "ents", "annotation_type": "span", "labels": ["PER"],
     "description": "Entities"},
    {"name": "note", "annotation_type": "text", "description": "Note"},
]

#: Routes the sweep does not call: they end the session or the process, or
#: serve files that are not item content.
SWEEP_SKIP = re.compile(r"/logout|shutdown|^/static|^/test-(audio|video|image)/")


def _login(base, user):
    s = requests.Session()
    issue_account(user, "pw")
    s.post(f"{base}/register", data={"email": user, "pass": "pw"}, timeout=10)
    s.post(f"{base}/auth", data={"email": user, "pass": "pw"}, timeout=10)
    return s


def _fill(rule, value):
    path = rule.rule
    for arg in rule.arguments:
        path = re.sub(r"<(?:[^:<>]+:)?%s>" % re.escape(arg), value, path)
    return path


class TestItemAccessSweep:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        test_dir = create_test_directory("authz_item_sweep")
        items = [{"id": f"item{i}", "text": f"kwcanary{i} the quick brown fox"}
                 for i in range(1, N_ITEMS + 1)]
        data = create_test_data_file(test_dir, items)
        keywords = os.path.join(test_dir, "keywords.tsv")
        with open(keywords, "w") as f:
            f.write("Word\tLabel\tSchema\n")
            f.write("kwcanary*\tPER\tents\n")
        cfg = create_test_config(
            test_dir, SCHEMES, data_files=[data],
            max_annotations_per_user=1,
            max_annotations_per_item=1,
            assignment_strategy="fixed_order",
            admin_api_key="authz-sweep-key",
            additional_config={"keyword_highlights_file": "keywords.tsv"},
        )
        srv = FlaskTestServer(port=9491, config_file=cfg)
        if not srv.start():
            pytest.fail("Failed to start server")
        base = srv.base_url
        cls = request.cls
        cls.server_obj = srv
        cls.app = srv._wsgi_server.app
        cls.base = base

        # Another annotator answers their item first, so a leak of someone
        # else's answer shows up as OTHER_ANSWER.
        other = _login(base, "other")
        other.get(f"{base}/annotate", timeout=10)
        cls.other_item = other.get(f"{base}/api/current_instance", timeout=10).json()["instance_id"]
        r = other.post(f"{base}/updateinstance", json={
            "instance_id": cls.other_item,
            "annotations": {"note:text_box": OTHER_ANSWER}}, timeout=10)
        assert r.status_code == 200, r.text

        cls.session = _login(base, "ann")
        cls.session.get(f"{base}/annotate", timeout=10)
        cls.assigned = cls.session.get(
            f"{base}/api/current_instance", timeout=10).json()["instance_id"]
        assert cls.assigned != cls.other_item
        # An item nobody holds, and the item another annotator holds.
        cls.unassigned = next(f"item{i}" for i in range(N_ITEMS, 0, -1)
                              if f"item{i}" not in (cls.assigned, cls.other_item))
        yield
        srv.stop()
        cleanup_test_directory(test_dir)

    # -- the reported routes, with positive controls ------------------------

    def test_spans_route_serves_only_the_annotators_own_items(self):
        own = self.session.get(f"{self.base}/api/spans/{self.assigned}", timeout=10)
        assert own.status_code == 200 and f"kwcanary{self.assigned[-1]}" in own.text
        for target in (self.unassigned, self.other_item):
            r = self.session.get(f"{self.base}/api/spans/{target}", timeout=10)
            assert r.status_code == 403, (target, r.status_code, r.text[:200])
            assert not TOKEN.search(r.text)

    def test_keyword_highlights_serve_only_the_annotators_own_items(self):
        own = self.session.get(f"{self.base}/api/keyword_highlights/{self.assigned}", timeout=10)
        assert own.status_code == 200
        assert f"kwcanary{self.assigned[-1]}" in own.text, own.text[:300]
        r = self.session.get(f"{self.base}/api/keyword_highlights/{self.unassigned}", timeout=10)
        assert r.status_code == 403 and not TOKEN.search(r.text)

    def test_calibration_refuses_an_unassigned_item(self):
        own = self.session.get(f"{self.base}/api/calibration",
                               params={"instance_id": self.assigned}, timeout=10)
        assert own.status_code == 200
        r = self.session.get(f"{self.base}/api/calibration",
                             params={"instance_id": self.unassigned}, timeout=10)
        assert r.status_code == 403

    def test_critique_refuses_an_unassigned_item(self):
        r = self.session.post(f"{self.base}/api/critique_annotations",
                              json={"instance_id": self.unassigned, "schema": "x"}, timeout=10)
        assert r.status_code == 403

    def test_submit_annotation_writes_only_to_the_annotators_own_items(self):
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        before = ism.item_annotation_counts[self.unassigned]
        for _ in range(2):
            r = self.session.post(f"{self.base}/submit_annotation", json={
                "instance_id": self.unassigned,
                "annotations": {"rating": {"good": "good"}}}, timeout=10)
            assert r.status_code == 403, r.text
        assert ism.item_annotation_counts[self.unassigned] == before
        assert "ann" not in ism.instance_annotators[self.unassigned]
        assert self.unassigned not in ism.completed_instance_ids

        # The annotator's own item still saves, and saving twice counts once.
        for _ in range(2):
            r = self.session.post(f"{self.base}/submit_annotation", json={
                "instance_id": self.assigned,
                "annotations": {"rating": {"good": "good"}}}, timeout=10)
            assert r.status_code == 200, r.text
        assert "ann" in ism.instance_annotators[self.assigned]
        assert ism.item_annotation_counts[self.assigned] == 1

    def test_submit_annotation_refuses_before_the_annotation_phase(self):
        from potato.phase import UserPhase
        from potato.user_state_management import get_user_state_manager
        s = _login(self.base, "early")
        state = get_user_state_manager().get_user_state("early")
        state.advance_to_phase(UserPhase.CONSENT, None)
        r = s.post(f"{self.base}/submit_annotation", json={
            "instance_id": self.unassigned,
            "annotations": {"rating": {"good": "good"}}}, timeout=10)
        assert r.status_code == 403, r.text

    # -- the sweep ----------------------------------------------------------

    def test_no_route_hands_an_annotator_another_item(self):
        """Every registered route, every method, the target id everywhere."""
        from potato.item_state_management import get_item_state_manager
        from potato.user_state_management import get_user_state_manager

        own = self.assigned[-1]
        s = self.session
        leaks, called = [], 0
        for target in (self.unassigned, self.other_item):
            ids = {"instance_id": target, "id": target, "item_id": target,
                   "instance": target}
            for rule in sorted(self.app.url_map.iter_rules(), key=lambda r: r.rule):
                if SWEEP_SKIP.search(rule.rule):
                    continue
                url = self.base + _fill(rule, target)
                for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                    try:
                        if method == "GET":
                            r = s.get(url, params=ids, timeout=15, allow_redirects=False)
                        else:
                            r = s.request(method, url, params=ids, json=ids, timeout=15,
                                          allow_redirects=False)
                    except requests.RequestException:
                        s = _login(self.base, "ann")
                        continue
                    called += 1
                    found = {n for n in TOKEN.findall(r.text) if n != own}
                    if found or OTHER_ANSWER in r.text:
                        leaks.append(f"{method} {rule.rule} -> {r.status_code} "
                                     f"items {sorted(found)}"
                                     f"{' + answer' if OTHER_ANSWER in r.text else ''}")
                    if r.status_code == 401 or "/login" in r.headers.get("Location", ""):
                        s = _login(self.base, "ann")
        assert called > 300, f"the sweep reached only {called} routes"
        assert not leaks, "Routes that hand an annotator another item:\n  " + "\n  ".join(leaks)

        # Nothing the sweep sent landed on the other items.
        ism = get_item_state_manager()
        state = get_user_state_manager().get_user_state("ann")
        for target in (self.unassigned, self.other_item):
            assert "ann" not in ism.instance_annotators[target], target
            assert target not in (state.get_all_annotations() or {}), target
            assert not state.get_span_annotations(target), target


VIEWER = "viewer1"
ADJUDICATOR = "adj1"
ADMIN = "boss1"


class TestAdminPermissionSweep:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        test_dir = create_test_directory("authz_admin_sweep")
        data = create_test_data_file(
            test_dir, [{"id": f"item{i}", "text": f"text {i}"} for i in range(1, 4)])
        cfg = create_test_config(
            test_dir, SCHEMES[:1], data_files=[data],
            admin_api_key="authz-admin-key",
            additional_config={
                # Mounted at /datasets, behind admin_required: admin routes
                # outside /admin.
                "datasets": {"enabled": True},
                "rbac": {
                "enabled": True,
                "roles": {"viewer": ["view_admin_dashboard"]},
                "user_role_assignments": {VIEWER: "viewer", ADJUDICATOR: "adjudicator",
                                          ADMIN: "admin"},
            }},
        )
        srv = FlaskTestServer(port=9493, config_file=cfg)
        if not srv.start():
            pytest.fail("Failed to start server")
        request.cls.app = srv._wsgi_server.app
        request.cls.base = srv.base_url
        yield
        srv.stop()
        cleanup_test_directory(test_dir)

    def test_a_view_only_role_cannot_export(self):
        viewer = _login(self.base, VIEWER)
        assert viewer.get(f"{self.base}/admin/api/overview", timeout=10).status_code == 200
        for path in ("/admin/api/data/manifest", "/admin/api/data/archive"):
            r = viewer.get(self.base + path, timeout=30)
            assert r.status_code == 403, (path, r.status_code)
        r = viewer.post(f"{self.base}/admin/api/export", json={"format": "jsonl"}, timeout=30)
        assert r.status_code == 403

    def test_export_data_is_what_lets_a_role_export(self):
        """The built-in adjudicator holds export_data and not the dashboard."""
        adj = _login(self.base, ADJUDICATOR)
        r = adj.get(f"{self.base}/admin/api/data/manifest", timeout=30)
        assert r.status_code == 200, r.text[:200]

    def test_every_admin_write_and_export_refuses_a_view_only_role(self):
        """Every admin route this server registers, under /admin or not."""
        from potato.server_utils.admin_permissions import EXPORT_READS

        viewer = _login(self.base, VIEWER)
        admin = _login(self.base, ADMIN)
        let_in, refused_admin, checked, outside_admin = [], [], 0, 0
        for rule in sorted(self.app.url_map.iter_rules(), key=lambda r: r.rule):
            if not _is_admin_guarded(rule, self.app.view_functions.get(rule.endpoint)):
                continue
            if "/logout" in rule.rule:
                continue
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                if method == "GET" and rule.endpoint not in EXPORT_READS:
                    continue
                url = self.base + _fill(rule, "item1")
                r = viewer.request(method, url, json={}, timeout=30, allow_redirects=False)
                checked += 1
                outside_admin += "/admin" not in rule.rule
                if r.status_code not in (401, 403):
                    let_in.append(f"{method} {rule.rule} -> {r.status_code}")
                ra = admin.request(method, url, json={}, timeout=30, allow_redirects=False)
                if ra.status_code == 403 and "permission" in ra.text:
                    refused_admin.append(f"{method} {rule.rule}")
        assert checked > 15, f"only {checked} admin writes are registered here"
        assert outside_admin > 3, ("the sweep reached no admin route mounted outside "
                                   "/admin (the /datasets blueprint is enabled here)")
        assert not let_in, ("A view_admin_dashboard-only role got past these:\n  "
                            + "\n  ".join(let_in))
        assert not refused_admin, ("The floor refused the built-in admin role:\n  "
                                   + "\n  ".join(refused_admin))


def _is_admin_guarded(rule, view):
    """Admin by where it is mounted, or by the guard on the view.

    Read from the route itself, not from admin_permissions, so the floor's
    own idea of an admin route is what is under test.
    """
    from potato.server_utils.rbac import Permission
    return (rule.rule.startswith("/admin") or "/admin/" in rule.rule
            or getattr(view, "potato_required_permission", None)
            == Permission.VIEW_ADMIN_DASHBOARD)


#: Auth markers the OpenAPI scanner records for an admin guard.
ADMIN_MARKERS = {"admin_required", "_admin_required", "require_permission",
                 "inline:admin_api_key", "inline:admin_access"}

#: Operations behind an admin marker that are not admin-only, with the reason.
NOT_ADMIN_ONLY = {
    # Annotators record verdicts on their own items; the admin branch needs
    # manage_study in the view.
    ("POST", "/api/model-review/verdict"),
    # Recording playback, a read.
    ("GET", "/recordings/file/{relative}"),
}


class TestAdminPermissionTable:
    """Every admin operation the server can register, from the OpenAPI scan.

    The scan records each operation's guards from the source, independently
    of the floor, and covers blueprints a test server does not enable.
    """

    def _apps(self):
        import logging
        from flask import Flask
        from potato.flask_server import create_app
        from potato.server_utils.openapi_spec import OPTIONAL_BLUEPRINTS
        logging.disable(logging.CRITICAL)
        try:
            apps = [create_app()]
            for module_path, attr, _gate in OPTIONAL_BLUEPRINTS:
                module = __import__(module_path, fromlist=[attr])
                scratch = Flask(f"authz_probe_{attr}")
                scratch.register_blueprint(getattr(module, attr))
                apps.append(scratch)
        finally:
            logging.disable(logging.NOTSET)
        return apps

    def _operations(self):
        """(method, rule, view) for each admin-guarded operation."""
        import json
        from potato.server_utils.openapi_spec import _flask_path_to_openapi
        spec_path = os.path.join(os.path.dirname(__file__), "..", "..", "docs",
                                 "api-reference", "openapi.json")
        with open(spec_path) as f:
            paths = json.load(f)["paths"]
        ops = []
        for app in self._apps():
            for rule in app.url_map.iter_rules():
                spec_ops = paths.get(_flask_path_to_openapi(rule.rule)[0], {})
                for method in rule.methods - {"HEAD", "OPTIONS"}:
                    auth = set((spec_ops.get(method.lower()) or {}).get("x-potato-auth", []))
                    if (auth & ADMIN_MARKERS or rule.rule.startswith("/admin")) and \
                            (method, _flask_path_to_openapi(rule.rule)[0]) not in NOT_ADMIN_ONLY:
                        ops.append((method, rule, app.view_functions[rule.endpoint]))
        return ops

    def _effective(self, method, rule, view):
        """What a view_admin_dashboard holder must also hold to get through."""
        from potato.server_utils.admin_permissions import required_permission
        from potato.server_utils.rbac import Permission
        floor = required_permission(rule.endpoint, method, rule.rule, view)
        own = getattr(view, "potato_required_permission", None)
        if own and own != Permission.VIEW_ADMIN_DASHBOARD:
            return own
        return floor

    def test_every_admin_write_needs_more_than_the_dashboard(self):
        open_writes = sorted(
            f"{method} {rule.rule} ({rule.endpoint})"
            for method, rule, view in self._operations()
            if method != "GET" and "/logout" not in rule.rule
            and rule.endpoint != "curation.api_search"
            and self._effective(method, rule, view) is None)
        assert not open_writes, (
            "Admin writes a view_admin_dashboard-only role can make. Guard them with "
            "require_permission, or list them in admin_permissions:\n  "
            + "\n  ".join(open_writes))

    def test_every_admin_export_needs_export_data(self):
        from potato.server_utils.rbac import Permission
        looks_like_export = re.compile(r"export|download|archive|dump|manifest")
        not_exports = {"admin_api_export_formats"}  # the list of formats, no data
        missing = sorted(
            f"{rule.rule} ({rule.endpoint})" for method, rule, view in self._operations()
            if method == "GET" and looks_like_export.search(rule.rule)
            and rule.endpoint not in not_exports
            and self._effective(method, rule, view) != Permission.EXPORT_DATA)
        assert not missing, ("Admin exports that do not need export_data. Add them to "
                             "admin_permissions.EXPORT_READS, or to this test's "
                             "not_exports if they return no study data:\n  "
                             + "\n  ".join(missing))

    def test_table_names_only_routes_that_exist(self):
        from potato.server_utils.admin_permissions import (
            EXPORT_READS, INLINE_ADMIN_ENDPOINTS, WRITE_PERMISSIONS)
        endpoints = {r.endpoint for a in self._apps() for r in a.url_map.iter_rules()}
        stale = sorted((set(WRITE_PERMISSIONS) | EXPORT_READS | INLINE_ADMIN_ENDPOINTS)
                       - endpoints)
        assert not stale, f"admin_permissions names endpoints that no longer exist: {stale}"


class TestLiveSessionsDoNotWidenAccess:
    """A collab session must not become a way to read or write any item."""

    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        test_dir = create_test_directory("authz_collab")
        items = [{"id": f"item{i}", "text": f"kwcanary{i} the quick brown fox"}
                 for i in range(1, 5)]
        data = create_test_data_file(test_dir, items)
        cfg = create_test_config(
            test_dir, SCHEMES[:1], data_files=[data],
            max_annotations_per_user=1, max_annotations_per_item=1,
            assignment_strategy="fixed_order", admin_api_key="authz-collab-key",
            additional_config={"collab": {"enabled": True},
                               "rooms": {"enabled": True}},
        )
        srv = FlaskTestServer(port=9495, config_file=cfg)
        if not srv.start():
            pytest.fail("Failed to start server")
        cls = request.cls
        cls.base = srv.base_url
        cls.eve = _login(cls.base, "eve")
        cls.eve.get(f"{cls.base}/annotate", timeout=10)
        cls.own = cls.eve.get(f"{cls.base}/api/current_instance", timeout=10).json()["instance_id"]
        cls.other = next(f"item{i}" for i in range(4, 0, -1) if f"item{i}" != cls.own)
        yield
        srv.stop()
        cleanup_test_directory(test_dir)

    def _create(self, s, ids, **headers):
        return s.post(f"{self.base}/collab/api/create", json={"item_ids": ids},
                      headers={"Origin": self.base, **headers}, timeout=10)

    def test_a_participant_cannot_start_a_session_on_someone_elses_item(self):
        r = self._create(self.eve, [self.other])
        assert r.status_code == 403, r.text
        assert not TOKEN.search(r.text)
        assert self._create(self.eve, [self.own]).status_code == 200

    def test_a_session_does_not_let_a_member_write_outside_their_queue(self):
        from potato.item_state_management import get_item_state_manager
        # The admin starts a session over an item that is not eve's.
        r = self._create(self.eve, [self.other], **{"X-API-Key": "authz-collab-key"})
        assert r.status_code == 200, r.text
        sid = r.json()["session"]["session_id"] if "session_id" in r.json()["session"] \
            else r.json()["url"].rsplit("/", 1)[-1]
        self.eve.post(f"{self.base}/collab/api/{sid}/join", json={},
                      headers={"Origin": self.base}, timeout=10)
        # Reading the session's item through it is what a session is for.
        read = self.eve.get(f"{self.base}/api/spans/{self.other}", params={"collab": sid},
                            timeout=10)
        assert read.status_code == 200, read.text
        # Writing it into eve's own record through /submit_annotation is not.
        r = self.eve.post(f"{self.base}/submit_annotation", json={
            "instance_id": self.other, "annotations": {"rating": {"good": "good"}},
            "collab": {"sid": sid}}, headers={"X-Potato-Collab": sid}, timeout=10)
        assert r.status_code == 403, r.text
        assert "eve" not in get_item_state_manager().instance_annotators[self.other]

    def test_the_first_n_is_the_first_n_of_the_participants_own_queue(self):
        """Over the whole dataset, a large N reached every item."""
        from potato.item_state_management import get_item_state_manager
        for body in ({"count": 50}, {}):
            r = self.eve.post(f"{self.base}/collab/api/create", json=body,
                              headers={"Origin": self.base}, timeout=10)
            assert r.status_code == 200, r.text
            sid = r.json()["url"].rsplit("/", 1)[-1]
            assert r.json()["session"]["item_ids"] == [self.own], (body, r.json()["session"])
            read = self.eve.get(f"{self.base}/api/spans/{self.other}",
                                params={"collab": sid}, timeout=10)
            assert read.status_code in (403, 404) and not TOKEN.search(read.text)
            # The team answer cannot land on an item outside the session.
            w = self.eve.post(f"{self.base}/updateinstance", json={
                "instance_id": self.other, "annotations": {"rating:::good": "good"},
                "collab": {"sid": sid, "base_rev": 0}},
                headers={"X-Potato-Collab": sid, "Origin": self.base}, timeout=10)
            assert w.status_code in (403, 404), w.text
        team = [u for u in get_item_state_manager().instance_annotators[self.other]
                if u.startswith("team")]
        assert not team, team

    def test_a_participants_room_holds_only_their_own_items(self):
        for body in ({"room_type": "norming", "n_items": 10},
                     {"room_type": "huddle"}):
            r = self.eve.post(f"{self.base}/rooms/api/create", json=body,
                              headers={"Origin": self.base}, timeout=10)
            if r.status_code != 200:
                # Nothing of eve's to put in it (no disagreements on her item).
                assert r.status_code == 400, r.text
                continue
            room_id = r.json()["room_id"]
            state = self.eve.get(f"{self.base}/rooms/api/{room_id}/state", timeout=10).json()
            assert set(state["item_ids"]) <= {self.own}, (body, state["item_ids"])
        r = self.eve.post(f"{self.base}/rooms/api/create",
                          json={"room_type": "norming", "item_ids": [self.other]},
                          headers={"Origin": self.base}, timeout=10)
        assert r.status_code == 403, r.text
