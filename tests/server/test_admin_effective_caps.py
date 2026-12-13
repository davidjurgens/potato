"""
The admin dashboard reports, and live-edits, the caps assignment actually uses.

Four ways it did not:

* The Instances tab measured completion against
  ``config["max_annotations_per_item"]``. With the cap set through
  ``num_annotators_per_item`` (the canonical key, and the one a live edit
  writes) that key is absent, so every annotated item read 100% and counted
  as completed in the filter and the summary.
* The overview's System Information read the same absent keys and showed
  "No limit" for a cap set through ``num_annotators_per_item`` or a per-user
  limit set through ``per_annotator_quota.default``.
* With ``per_annotator_quota.default`` set, a live ``max_annotations_per_user``
  edit was answered "success" and echoed back, but changed nobody's limit:
  the quota default is read first.
* Raising the per-item cap live did not reopen items already retired at the
  old cap, so they stayed unassignable.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"name": "q", "description": "Q", "annotation_type": "radio", "labels": ["a", "b"]}]


def _start(name, items, extra):
    test_dir = create_test_directory(name)
    data_file = create_test_data_file(test_dir, items)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"assignment_strategy": "fixed_order", **extra})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    return srv, test_dir


def _admin(server):
    return {"X-API-Key": server.admin_api_key}


def _get(server, path, **params):
    r = requests.get(f"{server.base_url}{path}", params=params, headers=_admin(server))
    assert r.status_code == 200, r.text
    return r.json()


def _post_config(server, body):
    return requests.post(f"{server.base_url}/admin/api/config", json=body,
                         headers=_admin(server))


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _annotate(server, session, instance_id, label="a"):
    r = session.post(f"{server.base_url}/updateinstance",
                     json={"instance_id": instance_id,
                           "annotations": {f"q:::{label}": "true"}})
    assert r.status_code == 200, r.text


class TestCapFromNumAnnotatorsPerItem:
    """num_annotators_per_item: 3, and no max_annotations_per_item key."""

    @pytest.fixture(scope="class")
    def server(self):
        srv, test_dir = _start(
            "admin_effective_caps_nap",
            [{"id": f"i{n}", "text": f"Item {n}"} for n in range(4)],
            {"num_annotators_per_item": 3, "max_annotations_per_user": 4})
        alice = _login(srv, "alice")
        _annotate(srv, alice, "i0")
        yield srv
        srv.stop()
        cleanup_test_directory(test_dir)

    def _rows(self, server, **params):
        data = _get(server, "/admin/api/instances", page_size=50, sort_by="id",
                    sort_order="asc", **params)
        return {row["id"]: row for row in data["instances"]}, data["summary"]

    def test_completion_is_measured_against_the_items_cap(self, server):
        rows, summary = self._rows(server)
        assert rows["i0"]["annotation_count"] == 1
        # One of three, not 100%.
        assert rows["i0"]["completion_percentage"] == pytest.approx(33.3)
        assert rows["i1"]["completion_percentage"] == 0
        assert summary["completed_instances"] == 0
        assert summary["incomplete_instances"] == 4

    def test_completed_filter_uses_the_same_cap(self, server):
        rows, _ = self._rows(server, filter_completion="completed")
        assert rows == {}
        rows, _ = self._rows(server, filter_completion="incomplete")
        assert set(rows) == {"i0", "i1", "i2", "i3"}

    def test_overview_reports_the_cap_in_use(self, server):
        cfg = _get(server, "/admin/api/overview")["config"]
        assert cfg["max_annotations_per_item"] == 3
        assert cfg["max_annotations_per_user"] == 4

    def test_per_user_limit_is_editable_without_a_quota_default(self, server):
        body = _get(server, "/admin/api/config")
        assert body["max_annotations_per_user_editable"] is True

    def test_a_live_cap_change_moves_the_percentage(self, server):
        try:
            assert _post_config(server, {"max_annotations_per_item": 1}).status_code == 200
            rows, summary = self._rows(server)
            assert rows["i0"]["completion_percentage"] == 100
            assert summary["completed_instances"] == 1
            assert _get(server, "/admin/api/overview")["config"]["max_annotations_per_item"] == 1
        finally:
            assert _post_config(server, {"max_annotations_per_item": 3}).status_code == 200

    def test_an_uncapped_item_has_no_percentage_and_is_never_complete(self, server):
        try:
            assert _post_config(server, {"max_annotations_per_item": -1}).status_code == 200
            rows, summary = self._rows(server)
            assert rows["i0"]["completion_percentage"] is None
            assert summary["completed_instances"] == 0
            assert summary["incomplete_instances"] == 4
            assert summary["uncapped_instances"] == 4
            done, _ = self._rows(server, filter_completion="completed")
            assert done == {}
            # Sorting by completion still works with no percentages.
            _get(server, "/admin/api/instances", sort_by="completion_percentage")
        finally:
            assert _post_config(server, {"max_annotations_per_item": 3}).status_code == 200


class TestPerAnnotatorQuotaDefault:
    """per_annotator_quota.default sets every annotator's limit."""

    @pytest.fixture(scope="class")
    def server(self):
        srv, test_dir = _start(
            "admin_effective_caps_quota",
            [{"id": f"i{n}", "text": f"Item {n}"} for n in range(6)],
            {"max_annotations_per_user": 5, "num_annotators_per_item": 2,
             "per_annotator_quota": {"default": 3}})
        yield srv
        srv.stop()
        cleanup_test_directory(test_dir)

    def test_get_reports_the_quota_default_and_locks_the_field(self, server):
        body = _get(server, "/admin/api/config")
        assert body["max_annotations_per_user"] == 3
        assert body["max_annotations_per_user_editable"] is False

    def test_overview_reports_the_quota_default(self, server):
        assert _get(server, "/admin/api/overview")["config"]["max_annotations_per_user"] == 3

    def test_an_edit_to_the_unread_field_is_refused(self, server):
        from potato.user_state_management import get_user_state_manager
        _login(server, "quota_user")
        usm = get_user_state_manager()
        assert usm.get_user_state("quota_user").get_max_assignments() == 3

        r = _post_config(server, {"max_annotations_per_user": 1})
        assert r.status_code == 409
        assert "per_annotator_quota.default" in r.json()["error"]
        # Nothing changed, and GET does not claim it did.
        assert usm.get_max_annotations_per_user() == 5
        assert usm.get_user_state("quota_user").get_max_assignments() == 3
        assert _get(server, "/admin/api/config")["max_annotations_per_user"] == 3

    def test_the_other_fields_are_still_editable(self, server):
        from potato.item_state_management import get_item_state_manager
        r = _post_config(server, {"max_annotations_per_item": 4})
        assert r.status_code == 200, r.text
        assert get_item_state_manager().max_annotations_per_item == 4
        assert r.json()["config"]["max_annotations_per_user_editable"] is False


class TestRaisingTheCapReopensRetiredItems:
    """One item, cap 1: once annotated it is retired. Raising the cap to 2
    must make it assignable to a new annotator."""

    @pytest.fixture(scope="class")
    def server(self):
        srv, test_dir = _start(
            "admin_effective_caps_reopen",
            [{"id": "only", "text": "The only item"}],
            {"num_annotators_per_item": 1})
        yield srv
        srv.stop()
        cleanup_test_directory(test_dir)

    def test_an_item_retired_at_the_old_cap_is_assignable_again(self, server):
        from potato.item_state_management import get_item_state_manager
        from potato.user_state_management import get_user_state_manager
        ism = get_item_state_manager()
        usm = get_user_state_manager()

        alice = _login(server, "alice")
        _annotate(server, alice, "only")
        assert "only" not in ism.get_remaining_instance_ids()

        # At cap 1 nobody else gets it.
        _login(server, "bob")
        assert "only" not in usm.get_user_state("bob").get_assigned_instance_ids()

        r = _post_config(server, {"max_annotations_per_item": 2})
        assert r.status_code == 200, r.text
        assert "only" in ism.get_remaining_instance_ids()
        assert "only" not in ism.completed_instance_ids

        carol = _login(server, "carol")
        assert "only" in usm.get_user_state("carol").get_assigned_instance_ids()
        _annotate(server, carol, "only", "b")
        # Full again at the new cap: retired once more.
        assert "only" not in ism.get_remaining_instance_ids()
        assert ism.instance_annotators["only"] == {"alice", "carol"}


class TestReopenedItemsKeepTheirPlaceUnderFixedOrder:
    """Three items, cap 1, one item per annotator, fixed_order. Alice takes
    i0 and Bob i1, retiring both. After the cap rises to 2 the next
    annotator must get i0, the first item in the study, not i2 (which a
    reopened-at-the-end queue would serve first)."""

    @pytest.fixture(scope="class")
    def server(self):
        srv, test_dir = _start(
            "admin_effective_caps_order",
            [{"id": f"i{n}", "text": f"Item {n}"} for n in range(3)],
            {"num_annotators_per_item": 1, "max_annotations_per_user": 1})
        yield srv
        srv.stop()
        cleanup_test_directory(test_dir)

    def test_the_first_study_item_is_served_first(self, server):
        from potato.item_state_management import get_item_state_manager
        from potato.user_state_management import get_user_state_manager
        usm = get_user_state_manager()

        for user, item in (("alice", "i0"), ("bob", "i1")):
            session = _login(server, user)
            assert set(usm.get_user_state(user).get_assigned_instance_ids()) == {item}
            _annotate(server, session, item)
        assert list(get_item_state_manager().get_remaining_instance_ids()) == ["i2"]

        assert _post_config(server, {"max_annotations_per_item": 2}).status_code == 200
        assert list(get_item_state_manager().get_remaining_instance_ids()) == ["i0", "i1", "i2"]

        _login(server, "carol")
        assert set(usm.get_user_state("carol").get_assigned_instance_ids()) == {"i0"}
